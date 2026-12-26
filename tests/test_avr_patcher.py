"""Simulate ELF metadata for both host architectures; not an AVR hardware test."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "modules/scripts/mct-patch-avr.sh"
MOCK = r'''
import json, os, sys
from pathlib import Path
name = Path(sys.argv[0]).name
if name == "uname":
    print(os.environ["TEST_ARCH"])
elif name == "arduino-cli":
    # The explicit override must not call the default configuration.
    if os.environ.get("TEST_NO_CLI"):
        sys.exit(99)
    print(os.environ["TEST_DATA"])
elif name == "nix-store":
    Path(sys.argv[2]).symlink_to(sys.argv[4])
else:
    p = Path(sys.argv[-1] + ".json")
    if not p.exists():
        sys.exit(1)
    data = json.loads(p.read_text())
    if name == "readelf":
        print("Machine: " + data["machine"])
    elif sys.argv[1] == "--print-interpreter":
        print(data["interp"])
    elif sys.argv[1] == "--print-rpath":
        print(data["rpath"])
    elif sys.argv[1] == "--set-interpreter":
        data["interp"], data["rpath"] = sys.argv[2], sys.argv[4]
        p.write_text(json.dumps(data))
    else:
        sys.exit(2)
'''


class AVRTest(unittest.TestCase):
    def test_explicit_dir_host_selection_gc_root_and_idempotency(self):
        for arch, loader, machine in (
            ("x86_64", "ld-linux-x86-64.so.2", "Advanced Micro Devices X86-64"),
            ("aarch64", "ld-linux-aarch64.so.1", "AArch64"),
        ):
            with self.subTest(arch=arch), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                store = root / "store"
                lib = store / "test-glibc-2.42/lib"
                lib.mkdir(parents=True)
                interp = lib / loader
                interp.touch(mode=0o755)
                # Change only the store-root literal for a sandboxed metadata
                # simulation. The actual Nix loader paths aren't available here.
                script = SCRIPT.read_text().replace("/nix/store/", str(store) + "/")
                bins = root / "bin"
                bins.mkdir()
                mock = bins / "mock"
                mock.write_text("#!" + sys.executable + "\n" + MOCK)
                mock.chmod(0o755)
                for name in ("uname", "arduino-cli", "nix-store", "patchelf", "readelf"):
                    (bins / name).symlink_to(mock)
                data = root / "Arduino data"
                chain = data / "packages/arduino/tools/avr-gcc/test"
                (chain / "bin").mkdir(parents=True)
                compiler = chain / "bin/avr-g++"
                compiler.write_text("#!/bin/sh\necho '#define __AVR_ATmega328P__ 1'\n")
                compiler.chmod(0o755)
                metadata = Path(str(compiler) + ".json")
                metadata.write_text(json.dumps({"interp": "/lib/" + loader, "rpath": "$ORIGIN",
                                                "machine": machine}))
                foreign = chain / "bin/foreign"
                foreign.touch(mode=0o755)
                foreign_meta = Path(str(foreign) + ".json")
                foreign_meta.write_text(json.dumps({"interp": "/lib/" + loader, "rpath": "",
                                                    "machine": "Other architecture"}))
                original_foreign = foreign_meta.read_bytes()
                env = dict(os.environ, PATH=f"{bins}:{os.environ['PATH']}", TEST_ARCH=arch,
                           MCT_AVR_INTERPRETER=str(interp), MCT_AVR_DATA_DIR=str(data),
                           TEST_NO_CLI="1")
                for count in (1, 0):
                    result = subprocess.run(["bash", "-euo", "pipefail", "-s"], input=script,
                                            env=env, capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn(f"OK ({count} executables patched)", result.stdout)
                    self.assertEqual(json.loads(metadata.read_text())["interp"], str(interp))
                    self.assertEqual(json.loads(metadata.read_text())["rpath"], f"{lib}:$ORIGIN")
                    self.assertEqual(foreign_meta.read_bytes(), original_foreign)
                self.assertEqual((chain / ".mct-gc-roots" / lib.parent.name).resolve(), lib.parent)


if __name__ == "__main__":
    unittest.main()
