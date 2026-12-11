"""Exercise real Git patch export/replay without network, builds or model calls."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import retained_patches as patches


CONFIG = json.loads((Path(patches.__file__).parent / 'retained-changes.json').read_text())


class RetainedPatchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.repo = self.home / 'source'
        self.repo.mkdir()
        self.git('init', '-q', '-b', 'main')
        self.git('config', 'user.name', 'Fixture')
        self.git('config', 'user.email', 'fixture@example.invalid')
        (self.repo / 'codex-rs').mkdir()
        (self.repo / 'codex-rs/native.rs').write_text('original\n')
        (self.repo / patches.WORKSPACE_LOCK).write_text('original lock\n')
        (self.repo / 'codex-rs/deleted.rs').write_text('delete this\n')
        (self.repo / 'codex-rs/renamed.rs').write_text('rename this\n')
        (self.repo / 'helper').write_text('ordinary helper\n')
        self.base = self.commit('Upstream baseline')
        self.config_path = self.repo / patches.CONFIG_PATH
        self.config_path.parent.mkdir(parents=True)
        self.config_path.write_text(json.dumps(CONFIG))
        (self.repo / 'codex-rs/native.rs').write_text('custom permission handling\n')
        (self.repo / patches.WORKSPACE_LOCK).write_text('changed dependency lock\n')
        (self.repo / 'codex-rs/deleted.rs').unlink()
        (self.repo / 'codex-rs/renamed.rs').rename(self.repo / 'codex-rs/new-name.rs')
        (self.repo / 'codex-rs/binary').write_bytes(bytes(range(256)))
        (self.repo / 'helper').write_text('custom helper\n')
        (self.repo / 'helper').chmod(0o755)
        (self.repo / 'not-native').write_text('also preserved\n')
        self.custom = self.commit('Personal changes')
        self.expected_tree = self.normalized_tree()
        self.folder = self.home / 'update'

    def git(self, *args, **kwargs):
        return subprocess.check_output(['git', '-C', str(self.repo), *args],
                                       text=True, stderr=subprocess.PIPE, **kwargs).strip()

    def commit(self, message):
        self.git('add', '.')
        self.git('commit', '-qm', message)
        return self.git('rev-parse', 'HEAD')

    def normalized_tree(self):
        with tempfile.TemporaryDirectory(dir=self.home) as temp:
            env = dict(os.environ, GIT_INDEX_FILE=str(Path(temp) / 'index'))
            self.git('read-tree', self.custom, env=env)
            blob = self.git('rev-parse', self.base + ':' + patches.WORKSPACE_LOCK)
            self.git('update-index', '--cacheinfo', f'100644,{blob},{patches.WORKSPACE_LOCK}', env=env)
            return self.git('write-tree', env=env)

    def record(self):
        return patches.record_patchset(self.repo, self.base, self.custom,
                                       self.folder, self.expected_tree)

    def test_replays_binary_deletion_rename_modes_and_every_helper_without_mutation(self):
        before_index = (self.repo / '.git/index').read_bytes()
        report = self.record()
        series = patches.verify_patchset(self.folder, report)
        tree = report['patchset_tree']
        self.assertEqual(tree, self.expected_tree)
        self.assertEqual(self.git('show', tree + ':codex-rs/native.rs'), 'custom permission handling')
        self.assertEqual(self.git('show', tree + ':codex-rs/new-name.rs'), 'rename this')
        self.assertNotIn('codex-rs/renamed.rs', self.git('ls-tree', '-r', '--name-only', tree))
        self.assertNotIn('codex-rs/deleted.rs', self.git('ls-tree', '-r', '--name-only', tree))
        binary = subprocess.check_output(['git', '-C', str(self.repo), 'show', tree + ':codex-rs/binary'])
        self.assertEqual(binary, bytes(range(256)))
        self.assertTrue(self.git('ls-tree', tree, '--', 'helper').startswith('100755'))
        self.assertEqual(self.git('show', tree + ':not-native'), 'also preserved')
        self.assertEqual(self.git('show', tree + ':' + patches.WORKSPACE_LOCK), 'original lock')
        self.assertEqual(self.git('status', '--porcelain'), '')
        self.assertEqual((self.repo / '.git/index').read_bytes(), before_index)
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.custom)
        self.assertEqual(series['separately_reconciled'], [patches.WORKSPACE_LOCK])
        self.assertIn('GIT binary patch', (self.folder / 'patches/native.patch').read_text())

    def test_repeated_export_has_same_hash_and_never_contains_previous_exports(self):
        first = self.record()
        second = self.record()
        self.assertEqual(first, second)
        self.assertNotIn('series.json', (self.folder / 'patches/helpers.patch').read_text())

    def test_rejects_incomplete_tree_even_if_patches_apply(self):
        with self.assertRaisesRegex(RuntimeError, 'recreate every'):
            patches.record_patchset(self.repo, self.base, self.custom,
                                    self.folder, self.git('rev-parse', self.base + '^{tree}'))

    def test_rejects_missing_or_weakened_retained_record(self):
        for change in ('missing', 'schema', 'preserve', 'behaviour', 'check'):
            with self.subTest(change=change):
                config = copy.deepcopy(CONFIG)
                if change == 'schema':
                    config['schema'] = 2
                elif change == 'preserve':
                    config['preserve_all_committed_changes'] = False
                elif change == 'behaviour':
                    config['retained_behaviours'].pop()
                elif change == 'check':
                    config['required_checks'].remove('owner-mcp')
                if change == 'missing':
                    self.config_path.unlink()
                else:
                    self.config_path.write_text(json.dumps(config))
                revision = self.commit('Fixture ' + change)
                with self.assertRaises(RuntimeError):
                    patches.record_patchset(self.repo, self.base, revision,
                                            self.home / change, self.expected_tree)

    def test_rejects_changed_patch_manifest_and_receipt(self):
        report = self.record()
        manifest = self.folder / 'patches/series.json'
        original_manifest = manifest.read_bytes()
        native = self.folder / 'patches/native.patch'
        original_patch = native.read_bytes()
        native.write_bytes(original_patch + b'tampered\n')
        with self.assertRaisesRegex(RuntimeError, 'changed or is incomplete'):
            patches.verify_patchset(self.folder, report)
        native.write_bytes(original_patch)
        manifest.write_bytes(original_manifest + b'\n')
        with self.assertRaises(RuntimeError):
            patches.verify_patchset(self.folder, report)
        manifest.write_bytes(original_manifest)
        for key in ('custom_source', 'custom_base', 'patchset_tree', 'retained_behaviours', 'required_checks'):
            changed = dict(report, **{key: 'different'})
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                patches.verify_patchset(self.folder, changed)
        native.unlink()
        with self.assertRaises(RuntimeError):
            patches.verify_patchset(self.folder, report)

    def test_empty_group_is_allowed_but_empty_complete_delta_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, 'changes are empty'):
            patches.record_patchset(self.repo, self.custom, self.custom,
                                    self.home / 'empty', self.git('rev-parse', self.custom + '^{tree}'))
        helper = self.repo / 'only-helper'
        helper.write_text('additional helper\n')
        custom = self.commit('Helper-only change')
        report = patches.record_patchset(self.repo, self.custom, custom,
                                        self.home / 'helper-only', self.git('rev-parse', custom + '^{tree}'))
        series = patches.verify_patchset(self.home / 'helper-only', report)
        self.assertEqual(series['patches'][0]['size_bytes'], 0)
        self.assertGreater(series['patches'][1]['size_bytes'], 0)


if __name__ == '__main__':
    unittest.main()
