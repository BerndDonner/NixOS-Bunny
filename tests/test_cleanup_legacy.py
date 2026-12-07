"""Pure logic tests for the standalone legacy cleanup."""
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "cleanup_legacy", Path(__file__).resolve().parents[1] / "scripts" / "cleanup-legacy.py")
cleanup = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = cleanup
spec.loader.exec_module(cleanup)


class CleanupTests(unittest.TestCase):
    def test_csv_union_and_commented_assignments(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            header = "pcname,id,full_name,windows_user\n"
            (root / "rollout-bunny.csv").write_text(header + "PC-01,01,Student A,a\n#PC-02,02,Student B,b\n")
            (root / "rollout-sharky.csv").write_text(header + "pc-01,03,Student C,c\n")
            targets = cleanup.targets_from_csvs(root)
            self.assertEqual(len(targets), 2)
            self.assertEqual(targets[0].names, {"Student A", "Student C"})
            self.assertEqual(targets[0].vms, {"bunny01", "sharky03", "bunny01-lockdown", "bunny03-lockdown"})

    def test_task_classification(self):
        def task(path, args):
            return {"path": path, "state": 3,
                    "xml": "<Task><Actions><Exec><Command>cmd.exe</Command><Arguments>"
                           + args + "</Arguments></Exec></Actions></Task>"}
        name = r"\MCT_Rollout_Unpack_bunny01_123"
        self.assertEqual(cleanup.classify_task(task(name,
            r'/c "C:\Virtual_Machines\tools\mct-unpack-bunny01-123.cmd"')), ("old", True))
        self.assertEqual(cleanup.classify_task(task(name,
            r'/c "C:\MCT_VMS\tools\mct-unpack-bunny01-123.cmd"')), ("new", True))
        self.assertEqual(cleanup.classify_task(task(name, "/c other.cmd")), ("ambiguous", False))
        self.assertEqual(cleanup.classify_task(task(r"\OtherTask",
            r'/c "C:\Virtual_Machines\tools\other.cmd"')), ("ambiguous", False))

    def test_acl_baseline(self):
        current = "S-1-5-21-1-2-3-1000"
        rules = [{"sid": sid, "rights": rights, "allow": True, "inherited": True}
                 for sid, rights in {"S-1-5-18": 2032127, "S-1-5-32-544": 2032127,
                                     "S-1-5-32-545": 131241, "S-1-5-11": 197055}.items()]
        acl = {"owner": current, "current": current, "protected": False, "rules": rules}
        self.assertTrue(cleanup.acl_expected(acl))
        rules[0]["inherited"] = False
        self.assertFalse(cleanup.acl_expected(acl))


if __name__ == "__main__":
    unittest.main()
