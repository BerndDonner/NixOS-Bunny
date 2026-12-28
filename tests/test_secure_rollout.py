"""Linux-side orchestration tests; real Windows ACLs need a classroom test."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from mct_vm import rollout, windows_acl

SID = 'S-1-5-21-1-2-3-1000'
SHA = 'a' * 64


class SecureRolloutTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.stage = self.root / 'staging'
        self.tools = self.root / 'tools'
        self.stage.mkdir(); self.tools.mkdir()
        self.source = self.root / 'src'; self.source.mkdir()
        (self.source / 'bunny01.vmdk.zst').write_bytes(b'compressed')
        self.layout = Mock()
        self.layout.resolve.return_value = SID
        self.layout.state.return_value = 'missing'
        self.layout.root = r'C:\MCT_VMS'
        self.layout.unc_root = str(self.root)
        self.layout.unc_staging = str(self.stage)
        self.layout.unc_tools = str(self.tools)
        self.layout.unc_disk = str(self.root / 'bunny01' / 'bunny01.vmdk')
        self.layout.staging = r'C:\MCT_VMS\staging\bunny01'
        self.layout.tools = r'C:\MCT_VMS\tools'
        self.options = dict(pc='PC01', vm='bunny01', windows_domain='GBS', windows_user='Test.User',
                            filename='bunny01.vmdk.zst', expected_sha=SHA, src_dir=str(self.source),
                            tools_dir=str(self.tools), target_dir=self.layout.root, retries=1,
                            ping_timeout_ms=1, force=False, dry_run=False, debug=False,
                            marker_ext='.sha256', unpack_timeout_sec=1, unpack_poll_sec=0.1,
                            emergency=False, emergency_manifest=None, logfile=None)
        self.archive = self.stage / 'bunny01.vmdk.zst'
        self.verified = self.stage / 'bunny01.vmdk.zst.sha256'
        self.published = self.stage / 'bunny01.vmdk.zst.deployed.sha256'
        self.events = []
        def copy(src, dest, filename, **kwargs):
            self.events.append(('copy', dest, filename))
            (Path(dest) / filename).write_bytes((Path(src) / filename).read_bytes())
        def unpack(**kwargs):
            self.events.append(('unpack', kwargs['target_dir']))
            (self.stage / 'bunny01.vmdk').write_bytes(b'disk')
        def publish(sid):
            self.assertFalse(self.published.exists())
            self.events.append(('publish', sid))
        self.layout.publish.side_effect = publish
        patches = {'Layout': Mock(return_value=self.layout), '_win_join': os.path.join,
                   'ping_host': Mock(return_value=True), '_copy_zstd_tool': Mock(),
                   'robocopy_one': Mock(side_effect=copy),
                   'remote_sha256_best_effort': Mock(return_value=SHA),
                   'remote_unpack_via_schtasks': Mock(side_effect=unpack)}
        self.patches = patches
        ctx = patch.multiple(rollout, **patches)
        ctx.start(); self.addCleanup(ctx.stop)

    def run_deploy(self, **kw):
        rollout.deploy_one(**(self.options | kw))

    def test_normal_publishes_only_after_verified_unpack(self):
        self.run_deploy()
        self.assertEqual(self.events, [('copy', str(self.stage), 'bunny01.vmdk.zst'),
                                       ('unpack', self.layout.staging), ('publish', SID)])
        self.assertEqual(self.verified.read_text().strip(), SHA)
        self.assertEqual(self.published.read_text().strip(), f'{SHA} {SID}')
        self.layout.initialize.assert_called_once_with(SID)

    def test_skip_requires_verified_archive_publication_and_acl(self):
        self.archive.write_bytes(b'compressed'); self.verified.write_text(SHA)
        self.published.write_text(f'{SHA} {SID}')
        self.layout.state.return_value = 'ready'
        self.run_deploy()
        self.assertEqual(self.events, [])
        self.layout.initialize.assert_called_once_with(SID)
        self.published.unlink()
        self.run_deploy()
        self.assertEqual(self.events, [('unpack', self.layout.staging), ('publish', SID)])

    def test_exam_preserves_existing_disk_even_on_force_or_emergency(self):
        self.archive.write_bytes(b"compressed")
        self.verified.write_text(SHA)
        exam_marker = self.stage / "bunny01.vmdk.zst.deployed.exam.sha256"
        exam_marker.write_text(f"{SHA} {SID}")
        self.layout.state.return_value = "ready"
        self.run_deploy(lockdown=True)
        for settings in ({"force": True}, {"emergency": True}):
            with self.assertRaisesRegex(RuntimeError, "Refusing to overwrite"):
                self.run_deploy(lockdown=True, **settings)
        exam_marker.unlink()
        with self.assertRaisesRegex(RuntimeError, "Refusing to overwrite"):
            self.run_deploy(lockdown=True)
        self.assertEqual(self.events, [])

    def test_classroom_never_replaces_exam_marker(self):
        (self.stage / "bunny01.vmdk.zst.deployed.exam.sha256").write_text(f"{SHA} {SID}")
        self.layout.state.return_value = "ready"
        with self.assertRaisesRegex(RuntimeError, "protected exam deployment"):
            self.run_deploy(force=True)
        self.assertEqual(self.events, [])

    def test_acl_failure_has_no_copy_or_task(self):
        self.layout.initialize.side_effect = RuntimeError('unexpected ACL')
        with self.assertRaisesRegex(RuntimeError, 'unexpected ACL'):
            self.run_deploy()
        self.assertEqual(self.events, [])
        self.patches['_copy_zstd_tool'].assert_not_called()

    def test_uncertain_task_blocks_even_emergency(self):
        (self.stage / 'task.pending').write_text('MCT_SecureRollout_Unpack_test')
        with self.assertRaisesRegex(RuntimeError, 'Uncertain previous SYSTEM task'):
            self.run_deploy(emergency=True)
        self.assertEqual(self.events, [])

    def test_failed_publication_never_marks_deployed(self):
        self.layout.publish.side_effect = RuntimeError('failed')
        with self.assertRaisesRegex(RuntimeError, 'failed'):
            self.run_deploy()
        self.assertFalse(self.published.exists())
        self.assertTrue(self.verified.exists())

    def test_exam_publication_delegates_identity_to_protected_helper(self):
        marker = self.stage / "bunny01.vmdk.zst.deployed.exam.sha256"
        def interrupted(sid, *, exam_sha):
            self.assertEqual((sid, exam_sha), (SID, SHA))
            # Model interruption after the protected helper persisted identity
            # and moved the disk, before returning to Python.
            marker.write_text(f"{exam_sha} {sid}")
            raise RuntimeError("interrupted publication")
        self.layout.publish.side_effect = interrupted
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            self.run_deploy(lockdown=True)
        self.assertEqual(marker.read_text(), f"{SHA} {SID}")
        self.assertFalse(self.published.exists())
        self.layout.state.return_value = "ready"
        self.run_deploy(lockdown=True)  # preserves disk, does not re-publish
        self.layout.publish.assert_called_once_with(SID, exam_sha=SHA)

    def test_exam_marker_precedes_disk_move_and_cleanup_is_exam_specific(self):
        # The Windows API itself needs the real NTFS acceptance test.
        script = windows_acl.HELPER.read_text()
        branch = script.split("if ($Action -eq 'publish-new') {", 1)[1]
        self.assertLess(branch.index("$stream.Flush($true)"), branch.index("[IO.File]::Move($stagedDisk,$disk)"))
        self.assertLess(branch.index("[IO.File]::Move($stagedDisk,$disk)"), branch.index("Set-Descriptor (Get-ItemSafe $final) 'student'"))
        self.assertIn("Assert-ProtectedFile $vmdk", script)
        self.assertIn(".deployed.exam.sha256", script)
        layout = windows_acl.Layout("PC01", r"C:\MCT_VMS", "sharky01")
        with patch.object(windows_acl, "_call") as call:
            layout.publish(SID, exam_sha=SHA, unverified=True)
        call.assert_called_once_with("publish-new", "PC01", r"C:\MCT_VMS", "sharky01", SID, SHA, "unverified")

    def test_emergency_uses_staging_and_invalidates_markers(self):
        self.verified.write_text(SHA); self.published.write_text(f'{SHA} {SID}')
        def unpack(**kwargs):
            Path(kwargs['out_vmdk_path']).write_bytes(b'disk')
        with patch.object(rollout, 'local_unpack_vmdk', side_effect=unpack):
            self.run_deploy(emergency=True, emergency_manifest=str(self.root / 'manifest.csv'))
        self.assertFalse(self.verified.exists()); self.assertFalse(self.published.exists())
        self.assertEqual(self.events[-1], ('publish', SID))
        self.patches['remote_sha256_best_effort'].assert_not_called()
        self.patches['remote_unpack_via_schtasks'].assert_not_called()

    def test_malformed_expected_digest_never_contacts_remote(self):
        for invalid in ("[" + SHA + "]", SHA[:32] + "-" + SHA[32:], SHA[:-1]):
            with self.subTest(digest=invalid), self.assertRaisesRegex(ValueError, "Invalid image name or expected SHA"):
                self.run_deploy(expected_sha=invalid)
        self.patches["ping_host"].assert_not_called()
        self.layout.initialize.assert_not_called()

    def test_dry_run_never_contacts_remote(self):
        self.run_deploy(dry_run=True)
        self.layout.initialize.assert_not_called()
        self.layout.resolve.assert_not_called()
        self.patches['ping_host'].assert_not_called()


class LayoutTests(unittest.TestCase):
    def test_paths_and_account_validation(self):
        layout = windows_acl.Layout('PC-01', r'C:\MCT_VMS', 'sharky01')
        self.assertEqual(layout.unc_disk, r'\\PC-01\C$\MCT_VMS\sharky01\sharky01.vmdk')
        self.assertEqual(layout.staging, r'C:\MCT_VMS\staging\sharky01')
        for path in ('C:\\', r'D:\MCT', r'C:\x\y', r'C:\NUL', r'C:\x&y', r'C:\x.', r'\\PC\share'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                windows_acl.validate_root(path)
        with patch.object(windows_acl, '_call', return_value=SID) as call:
            self.assertEqual(layout.resolve('GBS', 'Test.User'), SID)
            call.assert_called_once_with('resolve', 'GBS', 'Test.User')
        with self.assertRaises(ValueError):
            windows_acl.validate_account('GBS', r'Other\user')

    def test_task_guard_retained_on_uncertain_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(rollout, '_to_unc', return_value=tmp):
            options = dict(pc='PC01', kind='HashPS', component='bunny01', exe='powershell',
                           arguments='', cwd='C:\\MCT_VMS', timeout_sec=1, poll_sec=.1,
                           logfile=None, guard_dir='C:\\MCT_VMS')
            with patch.object(rollout.subprocess, 'run', return_value=Mock(returncode=1, stdout='', stderr='RPC error')):
                with self.assertRaisesRegex(RuntimeError, 'cleanup failed'):
                    rollout.run_remote_task(**options)
            guard = Path(tmp) / 'task.pending'
            self.assertTrue(guard.exists()); guard.unlink()
            with patch.object(rollout.subprocess, 'run', return_value=Mock(returncode=0, stdout='{"result":0}', stderr='')):
                rollout.run_remote_task(**options)
            self.assertFalse(guard.exists())


if __name__ == '__main__':
    unittest.main()
