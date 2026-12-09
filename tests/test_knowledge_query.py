from argparse import Namespace
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tools.kq import cli, lint, search, units


class KnowledgeQueryTests(unittest.TestCase):
    def test_context_selects_all_validation_owners(self):
        root = Path(__file__).resolve().parents[1]
        output = io.StringIO()
        args = Namespace(paths=['linux/part3/bench/build_bench.py'], limit=0)
        with patch.object(cli, 'get_units', return_value=[]), redirect_stdout(output):
            cli.cmd_context(root, args)

        self.assertIn('targeted --component linux-bringup --component part3-recovery --dry-run',
                      output.getvalue())

    def test_lint_checks_working_tree_during_a_rename(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(['git', 'init', '-q', tmp], check=True)
            (root / 'old.md').write_text('# Old\n', encoding='utf-8')
            (root / 'README.md').write_text('[Old](old.md)\n', encoding='utf-8')
            subprocess.run(['git', '-C', tmp, 'add', '.'], check=True)

            (root / 'old.md').rename(root / 'renamed.md')
            (root / 'renamed.md').write_text('[Missing](missing.md)\n', encoding='utf-8')
            errors = lint.link_errors(root)

        self.assertEqual([(error['where'], error['check']) for error in errors],
                         [('README.md', 'broken-link'), ('renamed.md', 'broken-link')])

    def test_section_relation_applies_only_to_its_source_and_follows_target_anchor(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'evidence').mkdir()
            (root / 'evidence/relations.json').write_text(json.dumps([{
                'id': 'REL-001',
                'subject': 'trial.md#past-status',
                'relation': 'superseded-by',
                'objects': ['outcome.md#new-result'],
            }]), encoding='utf-8')
            relations = search.Relations(root)

        past, child = units.md_units('trial.md', '# Past status\nPending\n\n## Details\nContext')
        intro, result = units.md_units('outcome.md', '# Introduction\nIntro\n\n## New result\nDone')
        index = search.Index([past, child, intro, result], relations)
        self.addCleanup(index.db.close)

        self.assertIn('REL-001', search.banner(past, relations))
        self.assertEqual(search.banner(child, relations), '')
        self.assertEqual(index.expand([past, child], 'trial'), [past, result, child])
