import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from mct_vm import assignments, csv_model, stage


class AssignmentTests(unittest.TestCase):
    def test_decrypt_in_memory(self):
        with tempfile.TemporaryDirectory() as temp:
            file = Path(temp) / 'rollout-bunny.csv.sops'
            file.write_bytes(b'encrypted-placeholder')
            text = ','.join(csv_model.CANONICAL_FIELDS) + '\nPC1,00,I3A,test,Test,test@example.invalid,Test.User\n'
            with patch.object(assignments.subprocess, 'run', return_value=Mock(returncode=0, stdout=text.encode(), stderr=b'')) as run:
                doc = csv_model.read_rollout_csv(file, host_prefix='bunny')
                self.assertEqual(doc.rows[0].raw['windows_user'], 'Test.User')
                self.assertEqual(doc.text, text)
                self.assertEqual(run.call_args.args[0][:2], ['sops', 'decrypt'])
                self.assertEqual(list(Path(temp).iterdir()), [file])

    def test_editor_precedence(self):
        with tempfile.TemporaryDirectory() as temp:
            file = Path(temp) / 'rollout-bunny.csv.sops'; file.touch()
            cfg = Mock(assignments_file=file); cfg.run.dry_run = False
            for env, expected in (({'EDITOR':'hx','VISUAL':'vim'}, 'vim'),
                                  ({'SOPS_EDITOR':'hx','VISUAL':'vim'}, 'hx'),
                                  ({'EDITOR':'hx'}, 'hx')):
                with patch.dict(os.environ, env, clear=True), patch.object(assignments.subprocess, 'run') as run, patch.object(csv_model, 'validate_identities'):
                    assignments.edit_assignments(cfg)
                    self.assertEqual(run.call_args.kwargs['env']['SOPS_EDITOR'], expected)
                    self.assertEqual(run.call_args.args[0][:2], ['sops', 'edit'])

    def test_staged_config_references_only_plaintext(self):
        with tempfile.TemporaryDirectory() as temp:
            file = Path(temp) / 'config.toml'
            source = Path(__file__).resolve().parents[1] / 'scripts/config/config.toml'
            file.write_bytes(source.read_bytes())
            stage._prepare_staged_config(file)
            self.assertIn('assignments = "rollout-bunny.csv"', file.read_text())
            self.assertIn('assignments = "rollout-sharky.csv"', file.read_text())
            self.assertNotIn('.csv.sops"', file.read_text())
            ignored = stage._repo_ignore('', ['hosts', 'rollout-bunny.csv.sops', '.sops.yaml', 'rollout-bunny.csv', 'scripts'])
            self.assertEqual(ignored, {'hosts','rollout-bunny.csv.sops','.sops.yaml','rollout-bunny.csv'})


if __name__ == '__main__':
    unittest.main()
