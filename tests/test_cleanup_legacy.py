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
            self.assertEqual(cleanup.assigned_account(targets[0], "bunny01"), "a")
            self.assertEqual(cleanup.assigned_account(targets[0], "bunny03-lockdown"), "c")
            self.assertIsNone(cleanup.assigned_account(targets[0], "bunny02"))
            targets[0].accounts["bunny01"].add("other")
            self.assertIsNone(cleanup.assigned_account(targets[0], "bunny01"))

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


    def test_observed_directory_acl(self):
        admin = "S-1-5-32-544"
        rights = {admin: 2032127, "S-1-5-18": 2032127,
                  "S-1-5-32-545": 1179817, "S-1-5-11": 1245631}
        rules = [{"sid": sid, "rights": mask, "allow": True, "inherited": True,
                  "inheritance": 0 if sid == "S-1-5-11" else 3, "propagation": 0}
                 for sid, mask in rights.items()]
        extra = {"sid": "S-1-5-11", "rights": -536805376, "allow": True,
                 "inherited": True, "inheritance": 3, "propagation": 2}
        rules.append(extra)
        acl = {"owner": admin, "current": "S-1-5-21-1-2-3-1000",
               "protected": False, "rules": rules}
        self.assertTrue(cleanup.acl_expected(acl, directory=True))
        self.assertFalse(cleanup.acl_expected(acl))
        for key, bad in (("rights", -536805375), ("propagation", 0), ("inheritance", 1),
                         ("inherited", False), ("allow", False), ("sid", "S-1-1-0")):
            old = extra[key]
            extra[key] = bad
            self.assertFalse(cleanup.acl_expected(acl, directory=True), key)
            extra[key] = old
        rules.append(extra.copy())
        self.assertFalse(cleanup.acl_expected(acl, directory=True))
        rules.pop()
        rules[0]["propagation"] = 2
        self.assertFalse(cleanup.acl_expected(acl, directory=True))

    def test_assigned_student_owner(self):
        student = "S-1-5-21-1-2-3-2000"
        rules = [{"sid": sid, "rights": mask, "allow": True, "inherited": True,
                  "inheritance": 0, "propagation": 0}
                 for sid, mask in {"S-1-5-18": 2032127, "S-1-5-32-544": 2032127,
                                   "S-1-5-32-545": 1179817, "S-1-5-11": 1245631}.items()]
        acl = {"owner": student, "current": "S-1-5-21-1-2-3-1000",
               "protected": False, "rules": rules}
        self.assertFalse(cleanup.acl_expected(acl))
        self.assertTrue(cleanup.acl_expected(acl, student_owner=student))
        self.assertFalse(cleanup.acl_expected(acl, student_owner="S-1-5-21-1-2-3-2001"))
        self.assertFalse(cleanup.acl_expected(acl, directory=True, student_owner=student))
        rules[0]["inheritance"] = 3
        self.assertFalse(cleanup.acl_expected(acl, student_owner=student))
        rules[0]["inheritance"] = 0
        rules[0]["rights"] = 1
        self.assertFalse(cleanup.acl_expected(acl, student_owner=student))

    def test_historical_marker(self):
        name = "bunny00.vmdk.zst"
        h = b"a" * 64
        for data in (h, h + b"\r\n", h + b"  bunny00.vmdk.zst\r\n"):
            self.assertTrue(cleanup.valid_sha256_marker(data, name))
        for data in (h + b"  bunny01.vmdk.zst", h + b"  ../bunny00.vmdk.zst",
                     h + b"\n  bunny00.vmdk.zst", h + b"\n" + h, h + b" " * 256,
                     b"g" * 64):
            self.assertFalse(cleanup.valid_sha256_marker(data, name))


if __name__ == "__main__":
    unittest.main()
