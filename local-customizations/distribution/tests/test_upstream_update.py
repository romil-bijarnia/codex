"""Offline integration fixtures for custom sections and upstream changes."""
import contextlib
import copy
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import common
import upstream_update as updater


class UpstreamUpdateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.release = {'tag_name': 'rust-v2.0.1-alpha.2', 'prerelease': True, 'draft': False,
                        'assets': [{'name': 'codex-package-' + common.CONFIG['resource_target'] + '.tar.gz',
                                    'digest': 'sha256:' + 'a' * 64}]}

    def git(self, root, *args):
        return subprocess.check_output(['git', '-C', str(root), *args], text=True,
                                       stderr=subprocess.PIPE).strip()

    def commit(self, root, message):
        self.git(root, 'add', '.')
        self.git(root, 'commit', '-qm', message)
        return self.git(root, 'rev-parse', 'HEAD')

    def fixture(self, overlapping=False, sibling_upstream=False, renamed=False, workspace_lock=False):
        root = self.home / 'repo';root.mkdir()
        self.git(root, 'init', '-q', '-b', 'main')
        self.git(root, 'config', 'user.name', 'Fixture')
        self.git(root, 'config', 'user.email', 'fixture@example.invalid')
        lines = [f'line {i}\n' for i in range(40)]
        (root / 'native.rs').write_text(''.join(lines))
        if workspace_lock:
            (root / 'codex-rs').mkdir()
            (root / updater.WORKSPACE_LOCK).write_text('version = 1\n')
        common_base = self.commit(root, 'Common ancestor')
        old = list(lines)
        if sibling_upstream:
            old[15] = 'old release only\n'
            (root / 'native.rs').write_text(''.join(old))
            base = self.commit(root, 'Upstream baseline')
        else:
            base = common_base
        nested = root / 'local-customizations/distribution';nested.mkdir(parents=True)
        manifest = dict(common.CONFIG, upstream_commit=base)
        (nested / 'manifest.json').write_text(json.dumps(manifest))
        rules = json.loads((common.ROOT / 'retained-changes.json').read_text())
        rules.pop('compatibility_commits', None)  # The fixture has its own git history.
        (nested / 'retained-changes.json').write_text(json.dumps(rules))
        (root / 'custom_tool.rs').write_text('additional interface\n')
        local_lines = list(old);local_lines[3] = 'custom permission behaviour\n'
        (root / 'native.rs').write_text(''.join(local_lines))
        if workspace_lock:
            (root / updater.WORKSPACE_LOCK).write_text('version = 2\n')
        custom = self.commit(root, 'Custom harness')
        self.git(root, 'checkout', '-q', '--detach', common_base if sibling_upstream else base)
        upstream_lines = list(lines)
        upstream_lines[30] = 'new upstream feature\n'
        if overlapping:
            upstream_lines[3] = 'conflicting upstream permission behaviour\n'
        (root / 'native.rs').write_text(''.join(upstream_lines))
        if renamed:
            self.git(root, 'mv', 'native.rs', 'moved.rs')
        if workspace_lock:
            (root / updater.WORKSPACE_LOCK).write_text('version = 3\n')
        upstream = self.commit(root, 'New upstream release')
        self.git(root, 'tag', self.release['tag_name'])
        self.git(root, 'checkout', '-q', 'main')
        return root, custom, upstream

    def prepare(self, root, custom, folder, continuation=False, release=None, conflict_policy='stop'):
        real_run = common.run
        def local_fetch(args, **kwargs):
            args = list(args)
            if 'fetch' in args:
                args[-2] = root
            return real_run(args, **kwargs)
        # All Git operations are real; only the upstream network URL is replaced.
        with patch.object(updater, 'run', side_effect=local_fetch), \
             patch.dict('os.environ', GIT_AUTHOR_NAME='Fixture', GIT_AUTHOR_EMAIL='fixture@example.invalid',
                        GIT_COMMITTER_NAME='Fixture', GIT_COMMITTER_EMAIL='fixture@example.invalid'):
            return updater.prepare_candidate(root, custom, release or self.release, folder,
                                             continuation=continuation, conflict_policy=conflict_policy)

    def test_installed_other_branch_is_not_used_as_a_second_customization_source(self):
        root, custom, _ = self.fixture()
        home = self.home / 'profile'
        package = home / 'packages/standalone/releases/old'
        package.mkdir(parents=True)
        (package.parent.parent / 'current').symlink_to(package)
        (package / 'custom-build.json').write_text(json.dumps({
            'upstream_release': 'rust-v2.0.0', 'source_commit': 'f' * 40,
            'upstream_commit': 'e' * 40}))
        args = SimpleNamespace(channel='latest', check=False, prepare_only=True)
        with patch.dict('os.environ', CODEX_HOME=str(home)), \
             patch.object(updater, 'latest_release', return_value=self.release), \
             patch.object(updater, 'source_root', return_value=root), \
             patch.object(updater, 'custom_revision', return_value=custom), \
             patch.object(updater, 'prepare_candidate', return_value=(root, custom)) as prepare, \
             contextlib.redirect_stdout(io.StringIO()):
            updater.update(args)
        prepare.assert_called_once_with(root, custom, self.release,
            home / 'state/codex-customizations/updates' / (self.release['tag_name'] + '-' + custom[:12]),
            conflict_policy='custom')

    def test_other_source_branch_is_not_implicitly_published_to_main(self):
        root, _, _ = self.fixture()
        self.git(root, 'checkout', '-q', '-b', 'unrelated')
        with patch.object(updater, 'run') as run:
            with self.assertRaisesRegex(RuntimeError, 'configured main'):
                updater.custom_revision(root)
            run.assert_not_called()

    def test_only_live_published_launcher_changes_can_reuse_the_native_build(self):
        root, native, _ = self.fixture()
        launcher = root / 'local-customizations/distribution/bin/codex+1'
        launcher.parent.mkdir()
        launcher.write_text('new launcher')
        updated = self.commit(root, 'Fix voice launcher')
        receipt = {'source_commit': native}
        self.assertFalse(updater.installed_source_matches(root, receipt, updated))
        self.git(root, 'update-ref', 'refs/remotes/origin/main', updated)
        self.assertTrue(updater.installed_source_matches(root, receipt, updated))
        (root / 'native.rs').write_text('changed')
        changed = self.commit(root, 'Native change')
        self.git(root, 'update-ref', 'refs/remotes/origin/main', changed)
        self.assertFalse(updater.installed_source_matches(root, receipt, changed))

    def test_verification_only_commit_does_not_force_native_rebuild(self):
        root, native, _ = self.fixture()
        check = root / 'local-customizations/distribution/checks/owner.py'
        check.parent.mkdir();check.write_text('correct owner test environment\n')
        verified = self.commit(root, 'Fix only verification setup')
        installed = {'source_commit': native, 'verification_source_commit': verified}
        self.assertTrue(updater.installed_source_matches(root, installed, verified))
        code = root / 'codex-rs/native.rs';code.parent.mkdir();code.write_text('changed native code\n')
        changed = self.commit(root, 'Native behaviour change')
        installed['verification_source_commit'] = changed
        self.assertFalse(updater.installed_source_matches(root, installed, changed))

    def test_latest_is_semantic_not_api_order_or_publication_time(self):
        old = dict(self.release, tag_name='rust-v2.0.1-alpha.1')
        other_series = dict(self.release, tag_name='rust-v1.99.0-alpha.99')
        with patch.object(updater, 'api', return_value=[old, other_series, self.release]):
            self.assertEqual(updater.latest_release('latest'), self.release)
        stable = dict(self.release, tag_name='rust-v2.0.0', prerelease=False)
        with patch.object(updater, 'api', return_value=[self.release, stable]):
            self.assertEqual(updater.latest_release('stable'), stable)
        self.assertGreater(updater.version_key('rust-v2.0.1'), updater.version_key('rust-v2.0.1-alpha.99'))
        self.assertGreater(updater.version_key('rust-v2.0.1-alpha.10'), updater.version_key('rust-v2.0.1-alpha.9'))

    def test_temporary_release_lookup_failure_is_retried_locally(self):
        failure = subprocess.CalledProcessError(1, ['gh', 'api'])
        with patch.object(updater, 'api', side_effect=[failure, [self.release]]) as api, \
             patch.object(updater.time, 'sleep') as sleep, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(updater.latest_release('latest'), self.release)
        self.assertEqual(api.call_count, 2)
        sleep.assert_called_once_with(1)

    def test_alpha_channel_selects_newest_alpha_even_with_newer_stable_present(self):
        old_alpha = dict(self.release, tag_name='rust-v2.0.1-alpha.1')
        stable = dict(self.release, tag_name='rust-v2.1.0', prerelease=False)
        wrong_flag = dict(self.release, tag_name='rust-v3.0.0-alpha.1', prerelease=False)
        draft = dict(self.release, tag_name='rust-v4.0.0-alpha.1', draft=True)
        with patch.object(updater, 'api', return_value=[stable, old_alpha, self.release, wrong_flag, draft]):
            self.assertEqual(updater.latest_release('alpha'), self.release)
        with patch.object(updater, 'api', return_value=[stable]):
            with self.assertRaisesRegex(RuntimeError, 'channel alpha'):
                updater.latest_release('alpha')

    def test_personal_launcher_refresh_resumes_the_original_command(self):
        root, custom, _ = self.fixture()
        self.git(root, 'remote', 'add', 'origin', 'https://github.com/' + common.REPO + '.git')
        self.git(root, 'checkout', '-qb', 'published')
        launcher = root / 'local-customizations/distribution/bin/codex'
        launcher.parent.mkdir()
        launcher.write_text('#!/usr/bin/env python3\n')
        launcher.chmod(0o755)
        newer = self.commit(root, 'Update launcher')
        self.git(root, 'update-ref', 'refs/remotes/origin/main', newer)
        self.git(root, 'checkout', '-q', 'main')
        with patch.object(updater.os, 'execv') as restart, \
             patch.object(sys, 'argv', ['upstream_update.py', '--channel', 'alpha']):
            # An edit made while the fetch was running must survive.
            local = root / 'extra.txt'
            local.write_text('unsaved')
            with self.assertRaisesRegex(RuntimeError, 'Cannot refresh'):
                updater.refresh_launcher(root, newer)
            self.assertEqual(local.read_text(), 'unsaved')
            self.assertEqual(self.git(root, 'rev-parse', 'HEAD'), custom)
            local.unlink()
            updater.refresh_launcher(root, newer)
            self.assertEqual(self.git(root, 'rev-parse', 'HEAD'), newer)
            updater.refresh_launcher(root, newer)
            restart.assert_called_once_with(sys.executable,
                [sys.executable, '-B', str(launcher), 'update', '--channel', 'alpha'])

    def test_replay_repairs_accepts_new_surroundings_but_never_overwrites_later_custom_edits(self):
        root, _, _ = self.fixture()
        path = 'codex-rs/tui/src/feature.rs'
        file = root / path
        file.parent.mkdir(parents=True)
        original = ''.join(f'// context {i}\n' for i in range(20)) + 'open(old);\n'
        file.write_text(original)
        broken = self.commit(root, 'Candidate before the fix')
        file.write_text(original.replace('open(old)', 'open(new)'))
        self.commit(root, 'Apply staged compatibility fixes for rust-v2.0.1-alpha.2')
        file.write_text('// newer personal change\n' + file.read_text())
        custom = self.commit(root, 'Extend customization')
        self.git(root, 'checkout', '-q', '--detach', broken)
        file.write_text('// new upstream change\n' + original)
        candidate = self.commit(root, 'Upstream changed other lines')
        self.assertEqual(updater.replay_repairs(root, candidate, custom, {path}),
                         {path: file.read_bytes().replace(b'open(old)', b'open(new)')})
        self.assertEqual(updater.replay_repairs(root, candidate, custom, set()), {})
        self.assertEqual(updater.replay_repairs(root, custom, custom, {path}), {})
        self.git(root, 'checkout', '-q', 'main')
        file.write_text(original.replace('open(old)', 'open(my_new_choice)'))
        changed = self.commit(root, 'Replace the compatibility fix deliberately')
        self.assertEqual(updater.replay_repairs(root, candidate, changed, {path}), {})
        self.assertEqual(self.git(root, 'status', '--porcelain'), '')

    def test_interrupted_tag_fetch_does_not_block_the_next_plain_update(self):
        root, custom, _ = self.fixture()
        folder = self.home / 'update'
        with patch.object(updater, 'fetch_target', side_effect=subprocess.CalledProcessError(1, ['git', 'fetch'])):
            with self.assertRaises(subprocess.CalledProcessError):
                self.prepare(root, custom, folder, conflict_policy='custom')
        self.assertFalse((folder / 'source').exists())
        source, commit = self.prepare(root, custom, folder, conflict_policy='custom')
        self.assertEqual(self.git(source, 'rev-parse', 'HEAD'), commit)
        self.assertEqual(self.git(root, 'rev-parse', 'HEAD'), custom)

    def test_same_file_keeps_custom_section_and_new_upstream_section(self):
        root, custom, upstream = self.fixture()
        source, commit = self.prepare(root, custom, self.home / 'update')
        content = (source / 'native.rs').read_text()
        self.assertIn('custom permission behaviour', content)
        self.assertIn('new upstream feature', content)
        self.assertEqual((source / 'custom_tool.rs').read_text(), 'additional interface\n')
        self.assertEqual(self.git(root, 'rev-parse', 'HEAD'), custom)
        self.assertEqual(self.git(root, 'status', '--porcelain'), '')
        self.assertEqual(self.git(source, 'rev-list', '--parents', '-n', '1', commit).split(),
                         [commit, custom, upstream])
        manifest = json.loads((source / 'local-customizations/distribution/manifest.json').read_text())
        self.assertEqual(json.loads((self.home / 'update/result.json').read_text())['integration_method'], 'direct')
        self.assertEqual(manifest['upstream_commit'], upstream)
        self.assertEqual(manifest['upstream_channel'], 'alpha')
        self.assertEqual(manifest['resource_sha256'], 'a' * 64)

    def test_uses_the_recorded_base_even_when_official_releases_diverged(self):
        root, custom, upstream = self.fixture(sibling_upstream=True)
        source, commit = self.prepare(root, custom, self.home / 'update')
        content = (source / 'native.rs').read_text()
        self.assertIn('custom permission behaviour', content)
        self.assertIn('new upstream feature', content)
        self.assertNotIn('old release only', content)
        self.assertEqual(self.git(source, 'rev-list', '--parents', '-n', '1', commit).split(),
                         [commit, custom, upstream])

    def test_follows_an_upstream_rename_while_preserving_the_custom_change(self):
        root, custom, _ = self.fixture(renamed=True)
        source, _ = self.prepare(root, custom, self.home / 'update')
        self.assertFalse((source / 'native.rs').exists())
        self.assertIn('custom permission behaviour', (source / 'moved.rs').read_text())
        self.assertIn('new upstream feature', (source / 'moved.rs').read_text())

    def test_overlapping_section_reports_conflict_without_choosing_a_side(self):
        root, custom, _ = self.fixture(overlapping=True)
        folder = self.home / 'update'
        with self.assertRaisesRegex(RuntimeError, 'No side was discarded'):
            self.prepare(root, custom, folder)
        result = json.loads((folder / 'result.json').read_text())
        self.assertEqual(result['status'], 'source_conflict')
        self.assertEqual(result['conflicts'], ['native.rs'])
        self.assertFalse(result['installed'])
        self.assertEqual(self.git(root, 'rev-parse', 'HEAD'), custom)
        self.assertIn('custom permission behaviour', (root / 'native.rs').read_text())
        with patch.object(updater, 'run') as run:
            with self.assertRaisesRegex(RuntimeError, 'recorded source conflict'):
                updater.prepare_candidate(root, custom, self.release, folder)
            run.assert_not_called()

    def test_custom_priority_wins_overlap_and_preserves_unrelated_upstream_feature(self):
        root, custom, upstream = self.fixture(overlapping=True)
        folder = self.home / 'update'
        source, candidate = self.prepare(root, custom, folder, conflict_policy='custom')
        text = (source / 'native.rs').read_text()
        self.assertIn('custom permission behaviour', text)
        self.assertIn('new upstream feature', text)
        self.assertNotIn('conflicting upstream permission behaviour', text)
        self.assertEqual(json.loads((folder / 'result.json').read_text())['integration_method'], 'three-way')
        self.assertEqual(self.git(source, 'status', '--porcelain'), '')
        self.assertEqual(self.git(source, 'rev-list', '--parents', '-n', '1', candidate).split(),
                         [candidate, custom, upstream])
        self.assertEqual(json.loads((folder / 'result.json').read_text())['conflict_policy'], 'custom')
        with self.assertRaisesRegex(RuntimeError, 'different conflict policy'):
            self.prepare(root, custom, folder, conflict_policy='stop')

    def test_custom_priority_keeps_custom_deletion_over_upstream_modification(self):
        root, _, _ = self.fixture()
        (root / 'native.rs').unlink()
        custom = self.commit(root, 'Delete a custom interface')
        folder = self.home / 'update'
        source, _ = self.prepare(root, custom, folder, conflict_policy='custom')
        self.assertFalse((source / 'native.rs').exists())
        report = json.loads((folder / 'result.json').read_text())
        self.assertEqual(report['custom_priority_paths'], [
            {'path': 'native.rs', 'action': 'custom-deletion'}])
        self.assertEqual(self.git(source, 'status', '--porcelain'), '')

    def test_custom_priority_keeps_custom_modification_over_upstream_deletion(self):
        root, custom, upstream = self.fixture()
        self.git(root, 'checkout', '-q', '--detach', upstream)
        (root / 'native.rs').unlink()
        upstream = self.commit(root, 'Delete upstream interface')
        self.git(root, 'tag', '-f', self.release['tag_name'], upstream)
        self.git(root, 'checkout', '-q', 'main')
        folder = self.home / 'update'
        source, _ = self.prepare(root, custom, folder, conflict_policy='custom')
        self.assertIn('custom permission behaviour', (source / 'native.rs').read_text())
        report = json.loads((folder / 'result.json').read_text())
        self.assertEqual(report['custom_priority_paths'], [
            {'path': 'native.rs', 'action': 'custom-version'}])
        self.assertEqual(self.git(source, 'status', '--porcelain'), '')

    def test_staged_resolution_prepares_the_exact_merge_and_reuses_it(self):
        root, custom, upstream = self.fixture(overlapping=True)
        folder = self.home / 'update'
        with self.assertRaisesRegex(RuntimeError, 'Resolve in'):
            self.prepare(root, custom, folder)
        source = folder / 'source'
        self.assertEqual(len(self.git(source, 'ls-files', '-u', '--', 'native.rs').splitlines()), 3)
        self.assertTrue((source / 'custom_tool.rs').is_file(), 'non-conflicting custom work is retained')
        with self.assertRaisesRegex(RuntimeError, 'Resolve and stage all conflicts'):
            self.prepare(root, custom, folder, continuation=True)
        native = source / 'native.rs'
        native.write_text(''.join(f'line {i}\n' for i in range(40)))
        native.write_text(native.read_text().replace('line 3\n', 'custom permissions and new upstream feature\n'))
        with self.assertRaisesRegex(RuntimeError, 'Resolve and stage all conflicts'):
            self.prepare(root, custom, folder, continuation=True)
        self.git(source, 'add', 'native.rs')
        (source / 'unrelated').write_text('not in review')
        with self.assertRaisesRegex(RuntimeError, 'untracked'):
            self.prepare(root, custom, folder, continuation=True)
        (source / 'unrelated').unlink()
        _, candidate = self.prepare(root, custom, folder, continuation=True)
        self.assertEqual(self.git(source, 'rev-list', '--parents', '-n', '1', candidate).split(),
                         [candidate, custom, upstream])
        self.assertEqual(self.prepare(root, custom, folder, continuation=True), (source, candidate))
        self.assertEqual(self.git(root, 'rev-parse', 'HEAD'), custom)
        self.assertEqual(self.git(root, 'status', '--porcelain'), '')
        result = json.loads((folder / 'result.json').read_text())
        self.assertEqual(result['status'], 'prepared')
        self.assertFalse(result['installed'])

    def test_resume_rejects_changed_release_resources_and_moved_tag(self):
        root, custom, _ = self.fixture(overlapping=True)
        folder = self.home / 'update'
        with self.assertRaisesRegex(RuntimeError, 'Resolve in'):
            self.prepare(root, custom, folder)
        source = folder / 'source'
        self.git(source, 'checkout', '--theirs', '--', 'native.rs')
        self.git(source, 'add', 'native.rs')
        changed = copy.deepcopy(self.release)
        changed['assets'][0]['digest'] = 'sha256:' + 'b' * 64
        with self.assertRaisesRegex(RuntimeError, 'pinned release'):
            self.prepare(root, custom, folder, continuation=True, release=changed)
        self.git(root, 'tag', '-f', self.release['tag_name'], custom)
        with self.assertRaisesRegex(RuntimeError, 'upstream tag moved'):
            self.prepare(root, custom, folder, continuation=True)

    def test_semantic_lock_conflict_is_put_in_the_index_and_explicitly_resumed(self):
        root, custom, _ = self.fixture(workspace_lock=True)
        folder = self.home / 'update'
        with patch.object(updater, 'reconcile_workspace_lock',
                          side_effect=updater.WorkspaceLockConflict('Dependencies conflict')):
            with self.assertRaisesRegex(RuntimeError, 'Resolve and stage'):
                self.prepare(root, custom, folder)
        source = folder / 'source'
        self.assertEqual(len(self.git(source, 'ls-files', '-u', '--', updater.WORKSPACE_LOCK).splitlines()), 3)
        self.assertEqual(json.loads((folder / 'result.json').read_text())['conflict_kind'],
                         'workspace-dependencies')
        with self.assertRaisesRegex(RuntimeError, 'Resolve and stage all conflicts'):
            self.prepare(root, custom, folder, continuation=True)
        (source / updater.WORKSPACE_LOCK).write_text('version = 4\n')
        self.git(source, 'add', updater.WORKSPACE_LOCK)
        with patch.object(updater, 'reconcile_workspace_lock') as lock:
            self.prepare(root, custom, folder, continuation=True)
            self.assertTrue(lock.call_args.kwargs['resolved'])
        self.assertEqual((source / updater.WORKSPACE_LOCK).read_text(), 'version = 4\n')

    def test_resume_uses_pinned_tag_even_when_a_newer_release_exists(self):
        custom = 'a' * 40
        (self.home / 'updates').mkdir()
        for tag, state in ((self.release['tag_name'], 'prepared'), ('rust-v2.0.1-alpha.3', 'source_conflict')):
            folder = self.home / 'updates' / f'{tag}-{custom[:12]}'
            folder.mkdir()
            (folder / 'result.json').write_text(json.dumps(dict(
                status=state, custom_source=custom, upstream_release=tag, customization_policy='personal-fork-only')))
        with self.assertRaisesRegex(RuntimeError, 'Specify codex update --continue RELEASE'):
            updater.pending_release(self.home, custom, '', 'latest')
        with patch.object(updater, 'api', return_value=self.release) as api:
            self.assertEqual(updater.pending_release(self.home, custom, self.release['tag_name'], 'latest'),
                             self.release)
            api.assert_called_once_with(f"repos/{common.CONFIG['upstream_repository']}/releases/tags/{self.release['tag_name']}")

    def test_same_release_prepare_only_does_not_request_backend_handover(self):
        import manage
        root, custom, _ = self.fixture()
        home = self.home / 'profile'
        package = home / 'packages/standalone/releases/old'
        package.mkdir(parents=True)
        (package.parent.parent / 'current').symlink_to(package)
        (package / 'custom-build.json').write_text(json.dumps({
            'upstream_release': self.release['tag_name'], 'source_commit': custom,
            'binary_sha256': {name: 'c' for name in ('codex', 'codex-exec-server', 'codex-code-mode-host')}}))
        with patch.dict('os.environ', CODEX_HOME=str(home)), \
             patch.object(updater, 'latest_release', return_value=self.release), \
             patch.object(updater, 'source_root', return_value=root), \
             patch.object(updater, 'custom_revision', return_value=custom), \
             patch.object(updater, 'sha256', return_value='c'), \
             patch.object(updater, 'prepare_candidate') as prepare, \
             patch.object(manage, 'start_backend_rollout') as backend, \
             contextlib.redirect_stdout(io.StringIO()):
            updater.update(SimpleNamespace(channel='latest', check=False, prepare_only=True))
        backend.assert_not_called()
        prepare.assert_not_called()

    def test_repeated_preparation_reuses_clean_exact_candidate(self):
        root, custom, _ = self.fixture()
        folder = self.home / 'update'
        first = self.prepare(root, custom, folder)
        with patch.object(updater, 'run') as run:
            self.assertEqual(updater.prepare_candidate(root, custom, self.release, folder), first)
            run.assert_not_called()

    def test_downgrade_and_unknown_provenance_are_rejected(self):
        package = self.home / 'selected';package.mkdir()
        with self.assertRaisesRegex(RuntimeError, 'source receipt'):
            updater.check_downgrade(self.release, package)
        receipt = package / 'custom-build.json'
        receipt.write_text(json.dumps({'upstream_release': 'rust-v3.0.0'}))
        with self.assertRaisesRegex(RuntimeError, 'downgrade'):
            updater.check_downgrade(self.release, package)
        receipt.write_text(json.dumps({'upstream_release': 'rust-v2.0.0'}))
        self.assertEqual(updater.check_downgrade(self.release, package)['upstream_release'], 'rust-v2.0.0')

    def test_resource_without_exact_digest_is_not_accepted(self):
        for assets in ([], [dict(self.release['assets'][0], digest=None)], self.release['assets'] * 2):
            with self.subTest(assets=assets), self.assertRaises(RuntimeError):
                updater.resource_digest(dict(self.release, assets=assets))

    def test_saved_patch_tampering_prevents_candidate_reuse(self):
        root, custom, _ = self.fixture()
        folder = self.home / 'update'
        self.prepare(root, custom, folder)
        patch_file = folder / 'patches/helpers.patch'
        patch_file.write_bytes(patch_file.read_bytes() + b'corruption\n')
        with self.assertRaisesRegex(RuntimeError, 'patch|digest|hash'):
            updater.prepare_candidate(root, custom, self.release, folder)

    def test_one_update_runs_patch_build_check_publish_install_in_order(self):
        self.exercise_pipeline()

    def test_compiler_repair_replans_before_checks_and_install(self):
        self.exercise_pipeline(repair=True)

    def test_failed_protection_check_keeps_working_installation(self):
        self.exercise_pipeline(failure='missing-check')

    def test_wrong_patch_receipt_keeps_working_installation(self):
        self.exercise_pipeline(failure='wrong-patches')

    def test_failed_build_keeps_working_installation(self):
        self.exercise_pipeline(failure='build')

    def test_failed_build_can_resume_with_one_staged_fix(self):
        self.exercise_pipeline(failure='fix-and-resume')

    def test_build_diagnostic_is_private_bounded_and_survives_check(self):
        args = SimpleNamespace(channel='alpha', check=False)
        script = self.home / 'broken.py'
        script.write_text("import sys\nprint('line\\n' * 500)\n"
                          "print('build failed: Bearer private-value', file=sys.stderr)\n"
                          "sys.exit(1)\n")
        with self.assertRaises(subprocess.CalledProcessError), \
             contextlib.redirect_stdout(io.StringIO()), updater.update_attempt(self.home, args):
            updater.run_step([sys.executable, '-u', script], env=None)
        path = self.home / 'last-failure.json'
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        data = json.loads(path.read_text())
        self.assertNotIn('private-value', path.read_text())
        self.assertIn('build failed', data['output'])
        self.assertLessEqual(len(data['output'].splitlines()), 160)
        args.check = True
        with self.assertRaises(RuntimeError), updater.update_attempt(self.home, args):
            raise RuntimeError('transient check failed')
        self.assertEqual(json.loads(path.read_text()), data)

    def test_prepared_checkout_rejects_unstaged_or_repinned_fixes(self):
        root, custom, _ = self.fixture()
        folder = self.home / 'candidate'
        source, commit = self.prepare(root, custom, folder)
        pin = source / updater.MANIFEST
        pin.write_text('{}')
        with self.assertRaisesRegex(RuntimeError, 'unstaged'):
            self.prepare(root, custom, folder, continuation=True)
        self.git(source, 'add', updater.MANIFEST)
        with self.assertRaisesRegex(RuntimeError, 'repinned'):
            self.prepare(root, custom, folder, continuation=True)
        self.assertEqual(self.git(source, 'rev-parse', 'HEAD'), commit)

    def test_failed_source_publication_keeps_working_installation(self):
        self.exercise_pipeline(failure='push')

    def exercise_pipeline(self, failure=None, repair=False):
        root, custom, _ = self.fixture()
        if repair:
            target = root / 'codex-rs/cli/src/main.rs'
            target.parent.mkdir(parents=True)
            target.write_text('fn old() {}\n')
            custom = self.commit(root, 'Retain local CLI')
        home = self.home / 'profile'
        old = home / 'packages/standalone/releases/old'
        old.mkdir(parents=True)
        selected = old.parent.parent / 'current'
        selected.symlink_to(old)
        (old / 'custom-build.json').write_text(json.dumps({
            'upstream_release': 'rust-v2.0.0', 'source_commit': custom}))
        steps = []
        original_run = common.run

        def mechanical_step(arguments, **kwargs):
            args = [str(arg) for arg in arguments]
            if args[0] == 'git':
                if 'fetch' in args and args[-2].startswith('https://github.com/'):
                    args[-2] = str(root)
                if 'push' in args:
                    steps.append('push')
                    if failure == 'push':
                        raise subprocess.CalledProcessError(1, args)
                    return subprocess.CompletedProcess(args, 0)
                return original_run(args, **kwargs)
            if 'unittest' in args:
                steps.append('updater-checks')
            elif 'plan' in args:
                steps.append('plan')
                plan = Path(args[args.index('--out') + 1])
                plan.write_text(json.dumps({'source_commit': args[args.index('--revision') + 1]}))
            elif 'build' in args:
                steps.append('build-and-behaviour-checks')
                if failure == 'build' or (failure == 'fix-and-resume' and steps.count('plan') == 1):
                    raise subprocess.CalledProcessError(1, args, output='broken native.rs')
                plan = json.loads(Path(args[args.index('--plan') + 1]).read_text())
                if repair:
                    work = Path(args[args.index('--work') + 1])
                    if steps.count('build-and-behaviour-checks') == 1:
                        target = work / 'source/codex-rs/cli/src/main.rs'
                        target.parent.mkdir(parents=True)
                        target.write_text('fn old() {}\n')
                        span = dict(file_name='cli/src/main.rs', byte_start=3, byte_end=6,
                                    suggestion_applicability='MachineApplicable', suggested_replacement='new')
                        errors = [dict(level='error', children=[dict(spans=[span])])]
                        (work / 'compiler-errors.json').write_text(json.dumps(errors))
                        raise subprocess.CalledProcessError(1, args)
                    self.assertEqual((work.parent / 'source/codex-rs/cli/src/main.rs').read_text(), 'fn new() {}\n')
                    self.assertEqual(self.git(work.parent / 'source', 'rev-parse', 'HEAD'), plan['source_commit'])
                result = dict(plan, real_model_requests=0,
                              check_suites=list(plan['required_custom_checks']))
                if failure == 'missing-check':
                    result['check_suites'].remove('owner-mcp')
                elif failure == 'wrong-patches':
                    result['patchset_sha256'] = '0' * 64
                out = Path(args[args.index('--out') + 1])
                out.mkdir(parents=True)
                (out / 'release-manifest.json').write_text(json.dumps(result))
                package = Path(args[args.index('--work') + 1]) / 'official/package'
                package.mkdir(parents=True)
                (package / 'codex-package.json').write_text('{}')
            elif 'install-package' in args:
                steps.append('install')
                candidate = Path(args[args.index('--package') + 1])
                selected.unlink()
                selected.symlink_to(candidate)
            else:
                self.fail('Unexpected updater operation: ' + repr(args))
            return subprocess.CompletedProcess(args, 0)

        with patch.dict('os.environ', CODEX_HOME=str(home), GIT_AUTHOR_NAME='Fixture',
                        GIT_AUTHOR_EMAIL='fixture@example.invalid', GIT_COMMITTER_NAME='Fixture',
                        GIT_COMMITTER_EMAIL='fixture@example.invalid'), \
             patch.object(updater, 'latest_release', return_value=self.release), \
             patch.object(updater, 'source_root', return_value=root), \
             patch.object(updater, 'custom_revision', return_value=custom), \
             patch.object(updater, 'run_step', side_effect=mechanical_step), \
             patch.object(updater, 'run', side_effect=mechanical_step), \
             contextlib.redirect_stdout(io.StringIO()):
            args = SimpleNamespace(channel='stable', check=False, prepare_only=False)
            if failure:
                with self.assertRaises((RuntimeError, subprocess.CalledProcessError)):
                    updater.update(args)
                self.assertEqual(selected.resolve(), old)
                self.assertNotIn('install', steps)
                if failure != 'push':
                    self.assertNotIn('push', steps)
                if failure == 'fix-and-resume':
                    state = home / 'state/codex-customizations'
                    failed = json.loads((state / 'last-failure.json').read_text())
                    self.assertEqual(failed['stage'], 'build and package checks')
                    self.assertIn('broken native.rs', failed['output'])
                    folder = Path(failed['candidate'])
                    source = folder / 'source'
                    target = source / 'native.rs'
                    target.write_text(target.read_text() + 'compatibility fix\n')
                    self.git(source, 'add', 'native.rs')
                    args.continue_update = failed['release']
                    args.channel = 'alpha'
                    with patch.object(updater, 'api', return_value=self.release):
                        updater.update(args)
                    result = json.loads((folder / 'result.json').read_text())
                    self.assertEqual(result['repairs'][0]['kind'], 'staged')
                    self.assertTrue(result['installed'])
                    self.assertEqual(steps, ['updater-checks', 'plan', 'build-and-behaviour-checks'] * 2
                                     + ['push', 'install'])
                    self.assertIn('compatibility fix', (root / 'native.rs').read_text())
            else:
                updater.update(args)
                build_steps = ['plan', 'build-and-behaviour-checks'] * (2 if repair else 1)
                self.assertEqual(steps, ['updater-checks', *build_steps, 'push', 'install'])
                self.assertNotEqual(selected.resolve(), old)
                report = json.loads(next((home / 'state/codex-customizations/updates').glob('*/result.json')).read_text())
                self.assertTrue(report['installed'])
                self.assertIn('guardian-and-permissions', report['retained_behaviours'])
                self.assertIn('owner-mcp', report['required_checks'])
                self.assertEqual(self.git(root, 'rev-parse', 'HEAD'), report['source_commit'])
                self.assertIn('custom permission behaviour', (root / 'native.rs').read_text())
                self.assertIn('new upstream feature', (root / 'native.rs').read_text())
        self.assertEqual(self.git(root, 'status', '--porcelain'), '')

    def test_plain_command_defaults_to_alpha_and_custom_priority(self):
        with patch.object(sys, 'argv', ['codex update']), patch.object(updater, 'update') as update:
            self.assertEqual(updater.main(), 0)
        self.assertEqual(update.call_args.args[0].channel, 'alpha')
        self.assertEqual(update.call_args.args[0].conflicts, 'custom')

    def test_alpha_pin_and_manifest_keep_exact_identity_and_voice_checks(self):
        config = dict(common.CONFIG, upstream_channel='alpha', upstream_release=self.release['tag_name'])
        with patch.dict(common.CONFIG, config):
            pin = common.release_pin()
            manifest = dict(pin, source_commit='b' * 40, voice_build_commit='b' * 40,
                            version=common.package_version('b' * 40),
                            official_resources_tag=self.release['tag_name'],
                            check_suites=['voice-runtime'], required_local_checks=['voice-runtime'])
            common.validate_release_manifest(manifest)
            for key, value in [('upstream_commit', 'f' * 40), ('check_suites', []),
                               ('voice_build_commit', 'c' * 40), ('compiled_version', '2.0.0')]:
                with self.subTest(key=key), self.assertRaises(RuntimeError):
                    common.validate_release_manifest(dict(manifest, **{key: value}))
            with self.assertRaises(RuntimeError):
                common.stable_release_pin()


if __name__ == '__main__':
    unittest.main()
