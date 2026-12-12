"""Local, deterministic updater repairs. No GitHub calls or model requests."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import compatibility as fixes


class CompatibilityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / 'source'
        self.work = self.root / 'build'
        self.path = 'codex-rs/tui/src/feature.rs'
        for base in [self.source, self.work / 'source']:
            f = base / self.path
            f.parent.mkdir(parents=True)
            f.write_text('fn old() {}\n')
        self.git('init', '-q')
        self.git('config', 'user.name', 'Fixture')
        self.git('config', 'user.email', 'fixture@example.invalid')
        self.start = self.commit()

    def git(self, *cmd):
        return subprocess.check_output(['git', '-C', self.source, *cmd], text=True).strip()

    def commit(self):
        self.git('add', '.')
        self.git('commit', '-qm', 'Fixture')
        return self.git('rev-parse', 'HEAD')

    def test_port_needs_matching_old_blob_custom_blob_and_retained_path(self):
        f = self.source / self.path
        f.write_text('fn ported() {}\n')
        port = self.commit()
        config = self.source / fixes.CONFIG_PATH
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({'compatibility_commits': [port]}))
        custom = self.commit()
        self.assertEqual(fixes.known_edits(self.source, self.start, custom, {self.path}),
                         {self.path: f.read_bytes()})
        self.assertFalse(fixes.known_edits(self.source, self.start, custom, set()))
        self.assertFalse(fixes.known_edits(self.source, custom, custom, {self.path}))
        f.write_text('fn newer() {}\n')
        self.assertFalse(fixes.known_edits(self.source, self.start, self.commit(), {self.path}))

    def edits(self, spans, level='error', alternate=False):
        children = [{'spans': spans}] * (2 if alternate else 1)
        (self.work / 'compiler-errors.json').write_text(json.dumps([dict(level=level, children=children)]))
        return fixes.compiler_edits(self.source, self.work, {self.path})

    def test_only_unambiguous_applicable_errors_and_unchanged_inputs(self):
        good = dict(file_name='tui/src/feature.rs', byte_start=3, byte_end=6,
                    suggestion_applicability='MachineApplicable', suggested_replacement='new')
        self.assertEqual(self.edits([good]), {self.path: b'fn new() {}\n'})
        self.assertFalse(self.edits([good], alternate=True))
        self.assertFalse(self.edits([good], level='warning'))
        for bad in [dict(suggestion_applicability='MaybeIncorrect'), dict(file_name='../feature.rs'),
                    dict(file_name='/tmp/other.rs'), dict(file_name='core/src/other.rs'),
                    dict(suggested_replacement=None), dict(expansion={'macro_decl_name': 'm'})]:
            self.assertFalse(self.edits([good, dict(good, **bad)]))
        with self.assertRaisesRegex(RuntimeError, 'Overlapping'):
            self.edits([good, dict(good, byte_start=4)])
        (self.work / 'source' / self.path).write_text('different\n')
        with self.assertRaisesRegex(RuntimeError, 'no longer matches'):
            self.edits([good])

    def test_cargo_failure_records_errors_only(self):
        events = [dict(reason='compiler-message', message=dict(level=level, children=[]))
                  for level in ['warning', 'error']]
        command = [sys.executable, '-c', f'print({chr(10).join(map(json.dumps, events))!r}); exit(1)']
        with self.assertRaises(subprocess.CalledProcessError):
            fixes.build_with_diagnostics(command, self.source, None, self.work)
        self.assertEqual(json.loads((self.work / 'compiler-errors.json').read_text()),
                         [events[1]['message']])
