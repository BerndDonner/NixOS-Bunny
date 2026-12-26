"""Launch hook runs both patchers and retains diagnostics on failure."""
from pathlib import Path
import os
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "modules/scripts/mct-vscode-preflight.sh"


class VscodePreflightTest(unittest.TestCase):
    def test_runs_both_and_records_failure_without_blocking_editor(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first, second = root / "serial", root / "avr"
            for path, body in [(first, "echo serial-failure >&2; exit 9"),
                               (second, "echo AVR-GCC-OK")]:
                path.write_text("#!/bin/sh\n" + body + "\n")
                path.chmod(0o755)
            result = subprocess.run(["bash", "-euo", "pipefail", str(SCRIPT), str(first), str(second)],
                                    env=dict(os.environ, HOME=tmp, XDG_STATE_HOME=str(root / "state")),
                                    text=True, capture_output=True)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")
            self.assertIn("WARNING", result.stderr)
            log = (root / "state/mct/vscode-patches.log").read_text()
            self.assertIn("serial-failure", log)
            self.assertIn("FAILED: serial (exit 9)", log)
            self.assertIn("AVR-GCC-OK", log)
            self.assertIn("Completed", log)


if __name__ == "__main__":
    unittest.main()
