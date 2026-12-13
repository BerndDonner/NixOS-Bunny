"""Temporary recovery tests; real NTFS/SMB/VMware requires Windows."""
import io
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from mct_vm import emergency_acl as recovery, windows_acl, stage, cli

SID = 'S-1-5-21-1-2-3-1000'


class EmergencyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.csv = root / 'rollout-sharky.csv'
        self.csv.write_text('pcname,id,course,forgejo,full_name,email,windows_user\n'
                            'PC01,00,I3A,f0,Test Zero,x@example.org,user0\n'
                            'PC02,01,I3A,f1,Test One,y@example.org,user1\n'
                            '#PC03,02,I3A,f2,Test Two,z@example.org,user2\n'
                            'PC04,03,E3A,f3,Test Three,t@example.org,user3\n')
        self.cfg = SimpleNamespace(mode='lockdown', arch='amd64', assignments_file=self.csv,
                                   host_prefix='sharky', rollout_windows_domain='GBS',
                                   rollout_windows_vm_directory=r'C:\MCT_VMS', logs_dir=root / 'logs',
                                   run=SimpleNamespace(rollout_include=['I3A'], rollout_exclude=[], dry_run=False))
        self.stdout = io.StringIO()
        self.enterContext(redirect_stdout(self.stdout))
        self.resolve = self.enterContext(patch.object(windows_acl.Layout, 'resolve', return_value=SID))
        self.apply = self.enterContext(patch.object(windows_acl.Layout, 'emergency_acl', return_value='BEFORE directory: ACL\nFullControl verified'))
        self.confirm = self.enterContext(patch('builtins.input', return_value='FULL CONTROL'))

    def run_recovery(self):
        # Do not change global os.name: pathlib must keep POSIX semantics here.
        with patch.object(recovery, 'os', SimpleNamespace(name='nt')):
            return recovery.emergency_acl(self.cfg)

    def test_selection_and_audit(self):
        self.cfg.run.rollout_include = ['00']
        self.assertEqual(self.run_recovery(), 0)
        self.resolve.assert_called_once_with('GBS', 'user0')
        self.apply.assert_called_once_with(SID)
        audit = next(self.cfg.logs_dir.glob('emergency-acl-*.log')).read_text()
        self.assertIn('sharky00 on PC01', audit)
        self.assertIn('BEFORE directory: ACL', audit)
        self.assertNotIn('sharky01', audit)

    def test_class_selection_continues_after_failure(self):
        self.apply.side_effect = [RuntimeError('first failed'), 'Already relaxed']
        self.assertEqual(self.run_recovery(), 1)
        self.assertEqual(self.apply.call_count, 2)
        self.assertIn('1 successful, 1 failed', self.stdout.getvalue())

    def test_exclusion_dry_run_no_remote_access(self):
        self.cfg.run.rollout_exclude = ['01']
        self.cfg.run.dry_run = True
        self.assertEqual(self.run_recovery(), 0)
        self.resolve.assert_not_called(); self.apply.assert_not_called(); self.confirm.assert_not_called()
        self.assertIn('sharky00', self.stdout.getvalue())
        self.assertNotIn('sharky01', self.stdout.getvalue())
        self.assertFalse(self.cfg.logs_dir.exists())

    def test_cancel_no_remote_access(self):
        self.confirm.return_value = 'no'
        self.assertEqual(self.run_recovery(), 1)
        self.resolve.assert_not_called(); self.apply.assert_not_called()
        self.assertFalse(self.cfg.logs_dir.exists())

    def test_invalid_mode_and_mapping(self):
        self.cfg.mode = 'classroom'
        with self.assertRaisesRegex(ValueError, 'lockdown'):
            self.run_recovery()
        self.cfg.mode = 'lockdown'
        self.csv.write_text(self.csv.read_text().replace('PC02,01', ',01'))
        with self.assertRaises(ValueError):
            self.run_recovery()
        self.confirm.assert_not_called(); self.apply.assert_not_called()

    def test_failed_sid_does_not_apply_to_that_pc(self):
        self.resolve.side_effect = [RuntimeError('AD unavailable'), SID]
        self.assertEqual(self.run_recovery(), 1)
        self.apply.assert_called_once_with(SID)

    def test_command_is_not_pipeline_and_is_staged(self):
        self.assertIn('emergency-acl', cli.COMMANDS)
        self.assertNotIn('emergency-acl', cli.PIPELINE)
        self.assertIn('scripts/mct_vm/emergency_acl.py', stage.DEPLOYMENT_FILES)


class EmergencyLayoutTests(unittest.TestCase):
    def test_only_emergency_action(self):
        layout = windows_acl.Layout('PC01', r'C:\MCT_VMS', 'sharky00')
        with patch.object(windows_acl, '_call', return_value='OK') as call:
            self.assertEqual(layout.emergency_acl(SID), 'OK')
            call.assert_called_once_with('emergency-acl', 'PC01', r'C:\MCT_VMS', 'sharky00', SID)
        with self.assertRaises(ValueError):
            layout.emergency_acl('invalid')
