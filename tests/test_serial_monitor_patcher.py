"""Exercise the patcher's host selection, idempotency and atomic replacement.

These tests simulate ELF/patchelf metadata; they do not execute ARM64 binaries.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / 'lib/scripts/mct-patch-serial-monitor.sh'
if not SCRIPT.is_file():
    SCRIPT = REPO / 'modules/scripts/mct-patch-serial-monitor.sh'

MOCK = r'''
import json, os, sys
from pathlib import Path
name = Path(sys.argv[0]).name
if name == 'uname':
    print(os.environ['TEST_ARCH'])
elif name == 'nix-store':
    Path(sys.argv[2]).symlink_to(sys.argv[4])
else:
    p = Path(sys.argv[-1])
    data = json.loads(p.read_text())
    if name == 'readelf':
        print('Machine: ' + data['machine'])
    elif sys.argv[1] == '--print-needed':
        print('\n'.join(data['needed']))
    elif sys.argv[1] == '--print-rpath':
        print(data['rpath'])
    elif sys.argv[1] == '--set-rpath':
        if os.environ.get('TEST_PATCH_FAILURE'):
            sys.exit(1)
        data['rpath'] = sys.argv[2]
        p.write_text(json.dumps(data))
    else:
        sys.exit(2)
'''


class SerialMonitorPatcherTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        bin_dir = self.root / 'bin'
        bin_dir.mkdir()
        self.lib = self.root / 'gcc-runtime/lib'
        self.lib.mkdir(parents=True)
        (self.lib / 'libstdc++.so.6').touch()
        self.extension = self.root / '.vscode/extensions/ms-vscode.vscode-serial-monitor-0.13.1'
        self.bindings = self.extension / 'dist/node_modules/@serialport/bindings-cpp'
        self.bindings.mkdir(parents=True)
        mock = bin_dir / 'mock'
        mock.write_text('#!' + sys.executable + '\n' + MOCK)
        mock.chmod(0o755)
        for name in ('uname', 'readelf', 'patchelf', 'nix-store'):
            (bin_dir / name).symlink_to(mock)
        self.env = dict(os.environ, HOME=str(self.root), PATH=str(bin_dir) + ':' + os.environ['PATH'], MCT_SERIAL_MONITOR_LIB=str(self.lib))

    def binding(self, name, machine, needed=None):
        path = self.bindings / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'machine': machine, 'needed': needed or ['libstdc++.so.6', 'libc.so.6'], 'rpath': '$ORIGIN:/nix/store/old-gcc-14-lib/lib'}))
        return path

    def run_patcher(self, arch, **extra):
        return subprocess.run(['bash', '-euo', 'pipefail', str(SCRIPT)], env=dict(self.env, TEST_ARCH=arch, **extra), capture_output=True, text=True)

    def test_select_arch_preserve_rpath_and_idempotency(self):
        x86 = self.binding('prebuilds/linux-x64/node.napi.node', 'Advanced Micro Devices X86-64')
        arm = self.binding('prebuilds/linux-arm64/node.napi.node', 'AArch64')
        musl = self.binding('prebuilds/linux-arm64/node.musl.node', 'AArch64', ['libstdc++.so.6', 'libc.musl-aarch64.so.1'])
        unrelated = self.binding('prebuilds/linux-arm64/other.node', 'AArch64', ['libc.so.6'])
        unchanged = {f: f.read_bytes() for f in (x86, arm, musl, unrelated)}
        for arch, native, foreign in [('x86_64', x86, arm), ('aarch64', arm, x86)]:
            foreign_before = foreign.read_bytes()
            result = self.run_patcher(arch)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(native.read_text())['rpath'], str(self.lib) + ':$ORIGIN')
            self.assertEqual(foreign.read_bytes(), foreign_before)
            self.assertEqual(musl.read_bytes(), unchanged[musl])
            self.assertEqual(unrelated.read_bytes(), unchanged[unrelated])
            inode = native.stat().st_ino
            self.assertEqual(self.run_patcher(arch).returncode, 0)
            self.assertEqual(native.stat().st_ino, inode)
        self.assertEqual((self.extension / '.mct-gc-roots/gcc-runtime').resolve(), self.lib.parent)

    def test_failure_does_not_replace_binding(self):
        native = self.binding('native.node', 'AArch64')
        old = native.read_bytes()
        result = self.run_patcher('aarch64', TEST_PATCH_FAILURE='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(native.read_bytes(), old)
        self.assertFalse(list(self.bindings.glob('.mct-serial-monitor.*')))

    def test_missing_native_binding_warns_without_patching(self):
        native = self.binding('x86.node', 'Advanced Micro Devices X86-64')
        old = native.read_bytes()
        result = self.run_patcher('aarch64')
        self.assertEqual(result.returncode, 0)
        self.assertIn('No glibc Serial Monitor Node binding', result.stderr)
        self.assertEqual(native.read_bytes(), old)


if __name__ == '__main__':
    unittest.main()
