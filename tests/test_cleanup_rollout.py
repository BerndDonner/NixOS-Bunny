"""Cleanup orchestration uses synthetic mappings; NTFS checks require Windows."""
from dataclasses import replace
from io import StringIO
from pathlib import Path
import sys
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import Mock, call, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from mct_vm import cleanup, config, csv_model, windows_acl

SID = "S-1-5-21-1-2-3-1000"
SHA = "a" * 64
CSV = ",".join(csv_model.CANONICAL_FIELDS) + "\n" + (
    "PC1,00,I3A,alice,Alice,alice@example.invalid,Alice.Windows\n"
    "PC2,01,I3A,bob,Bob,bob@example.invalid,Bob.Windows\n"
    "#PC3,02,I3A,charlie,Charlie,charlie@example.invalid,Charlie.Windows\n"
    "PC4,03,E3A,dave,Dave,dave@example.invalid,Dave.Windows\n"
)


class CleanupRolloutTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        mapping = self.root / "rollout-sharky.csv"
        mapping.write_text(CSV)
        base = config.load_config()
        self.cfg = replace(base, mode="lockdown", arch="amd64", lockdown_prefix="sharky",
                           lockdown_assignments=mapping, logs_dir=self.root / "logs",
                           run=replace(base.run, rollout_include=("I3A",), rollout_exclude=(), dry_run=True))
        (self.root / "rollout-state.json").write_text(json.dumps({"school_targets": [
            {"vm": "sharky00", "pc": "PC1", "user": "Alice.Windows", "sha": SHA},
            {"vm": "sharky01", "pc": "PC2", "user": "Bob.Windows", "sha": SHA},
        ]}))
        checksum = patch.object(cleanup, "read_checksum_sidecar", return_value=SHA)
        checksum.start()
        self.addCleanup(checksum.stop)
        self.output = StringIO()
        out = redirect_stdout(self.output)
        out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)
        self.layouts = [Mock(pc="PC1", vm="sharky00"), Mock(pc="PC2", vm="sharky01")]
        for layout in self.layouts:
            layout.resolve.return_value = SID
            layout.cleanup.return_value = "SELECT paths\nDry run: no remote changes"
        mocks = patch.multiple(cleanup, validate_staged_medium=Mock(),
                               Layout=Mock(side_effect=self.layouts))
        mocks.start()
        self.addCleanup(mocks.stop)
        platform = patch.object(cleanup.sys, "platform", "win32")
        platform.start()
        self.addCleanup(platform.stop)

    def test_preview_selects_active_mapped_vms_only_and_inspects_remotely(self):
        with patch("builtins.input") as confirmation:
            self.assertEqual(cleanup.cleanup_rollout(self.cfg), 0)
        confirmation.assert_not_called()
        self.assertEqual(cleanup.Layout.call_args_list, [
            call("PC1", self.cfg.rollout_windows_vm_directory, "sharky00"),
            call("PC2", self.cfg.rollout_windows_vm_directory, "sharky01"),
        ])
        for layout, user in zip(self.layouts, ("Alice.Windows", "Bob.Windows")):
            layout.resolve.assert_called_once_with(self.cfg.rollout_windows_domain, user)
            layout.cleanup.assert_called_once_with(SID, expected_sha=SHA, dry_run=True)
            layout.initialize.assert_not_called()
        self.assertEqual(len(list(self.cfg.logs_dir.glob("cleanup-rollout-*.log"))), 1)
        self.assertIn("2 successful, 0 failed", self.output.getvalue())

    def test_scope_and_confirmation_refuse_before_remote_mutation(self):
        for cfg in (replace(self.cfg, mode="classroom"), replace(self.cfg, arch="arm64"),
                    replace(self.cfg, lockdown_prefix=self.cfg.classroom_prefix),
                    replace(self.cfg, lockdown_assignments=self.root / "rollout-sharky.sops.csv")):
            with self.subTest(cfg=cfg), self.assertRaises(ValueError):
                cleanup.cleanup_rollout(cfg)
        cfg = replace(self.cfg, run=replace(self.cfg.run, dry_run=False))
        with patch("builtins.input", return_value="no"):
            self.assertEqual(cleanup.cleanup_rollout(cfg), 1)
        for layout in self.layouts:
            layout.resolve.assert_not_called()
            layout.cleanup.assert_not_called()

    def test_apply_continues_after_failure_and_reports_nonzero(self):
        self.layouts[0].cleanup.side_effect = RuntimeError("VMware lock")
        self.layouts[1].cleanup.return_value = "DELETED image and directories"
        cfg = replace(self.cfg, run=replace(self.cfg.run, dry_run=False))
        with patch("builtins.input", return_value="DELETE EXAM VMS"):
            self.assertEqual(cleanup.cleanup_rollout(cfg), 1)
        for layout in self.layouts:
            layout.cleanup.assert_called_once_with(SID, expected_sha=SHA, dry_run=False)
        audit, = self.cfg.logs_dir.glob("cleanup-rollout-*.log")
        text = audit.read_text()
        self.assertIn("VMware lock", text)
        self.assertIn("DELETED image and directories", text)
        self.assertIn("1 successful, 1 failed", text)

    def test_unstaged_selection_fails_before_remote_access(self):
        cleanup.validate_staged_medium.side_effect = ValueError("Selected rollout VMs not staged")
        with self.assertRaisesRegex(ValueError, "not staged"):
            cleanup.cleanup_rollout(self.cfg)
        cleanup.Layout.assert_not_called()

    def test_all_staged_rows_even_when_rollout_filter_excludes_them(self):
        cfg = replace(self.cfg, run=replace(self.cfg.run, rollout_exclude=("00", "01")))
        self.assertEqual(cleanup.cleanup_rollout(cfg), 0)
        self.assertEqual(cleanup.Layout.call_count, 2)

    def test_cleanup_includes_failed_attempt_on_replacement_pc(self):
        self.cfg.logs_dir.mkdir()
        (self.cfg.logs_dir / "rollout-targets.jsonl").write_text(json.dumps(
            {"vm": "sharky00", "pc": "PC9", "user": "Alice.Windows", "sha": SHA}) + "\n")
        extra = Mock(pc="PC9", vm="sharky00")
        extra.resolve.return_value = SID
        extra.cleanup.return_value = "Already clean"
        cleanup.Layout.side_effect = self.layouts + [extra]
        self.assertEqual(cleanup.cleanup_rollout(self.cfg), 0)
        extra.cleanup.assert_called_once_with(SID, expected_sha=SHA, dry_run=True)

    def test_layout_calls_read_only_or_apply_helper(self):
        layout = windows_acl.Layout("PC1", r"C:\MCT_VMS", "sharky00")
        with patch.object(windows_acl, "_call", return_value="OK") as helper:
            self.assertEqual(layout.cleanup(SID, expected_sha=SHA, dry_run=True), "OK")
            self.assertEqual(layout.cleanup(SID, expected_sha=SHA, dry_run=False), "OK")
        self.assertEqual(helper.call_args_list, [
            call("cleanup-check", "PC1", r"C:\MCT_VMS", "sharky00", SID, SHA),
            call("cleanup", "PC1", r"C:\MCT_VMS", "sharky00", SID, SHA),
        ])


if __name__ == "__main__":
    unittest.main()
