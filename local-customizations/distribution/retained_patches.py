"""Record and replay the committed personal changes without editing their source."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from common import atomic_write, output, run


CONFIG_PATH = 'local-customizations/distribution/retained-changes.json'
WORKSPACE_LOCK = 'codex-rs/Cargo.lock'
BEHAVIOURS = frozenset({
    'guardian-and-permissions', 'execution-and-network', 'el2-control',
    'steering-and-sessions', 'models-and-persistence', 'terminal-and-desktop',
    'voice',
})
REQUIRED_CHECKS = frozenset({
    'voice-runtime', 'owner-defaults', 'owner-mcp', 'mcp-approvals',
    'steering', 'daybreak-defaults', 'fork-window', 'permission-profiles',
})
PATCHES = (
    ('native', ('codex-rs', ':(exclude)codex-rs/Cargo.lock')),
    ('helpers', ('.', ':(exclude)codex-rs')),
)


def encoded(data):
    return (json.dumps(data, indent=2, sort_keys=True) + '\n').encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def identifiers(values, label):
    if (not isinstance(values, list) or not values
            or any(not isinstance(value, str) or not value for value in values)
            or len(values) != len(set(values))):
        raise RuntimeError(f'The retained patch set has invalid {label}.')
    return values


def retained_config(source, custom):
    try:
        config = json.loads(output(['git', '-C', source, 'show', f'{custom}:{CONFIG_PATH}']))
    except (ValueError, subprocess.CalledProcessError) as error:
        raise RuntimeError('The committed source has no valid retained-changes record; nothing was installed.') from error
    if (not isinstance(config, dict) or config.get('schema') != 1
            or config.get('preserve_all_committed_changes') is not True):
        raise RuntimeError('The retained patch set must preserve all committed changes.')
    behaviours = config.get('retained_behaviours')
    if (not isinstance(behaviours, list)
            or any(not isinstance(item, dict) or not isinstance(item.get('description'), str)
                   or not item['description'].strip() for item in behaviours)):
        raise RuntimeError('The retained patch set has invalid behaviour descriptions.')
    names = identifiers([item.get('id') for item in behaviours], 'behaviour identifiers')
    checks = identifiers(config.get('required_checks'), 'required checks')
    if not BEHAVIOURS <= set(names) or not REQUIRED_CHECKS <= set(checks):
        raise RuntimeError('The retained patch set omits protected behaviours or their required checks.')
    return names, checks


def record_patchset(source, base, custom, folder, expected_tree):
    """Export exact diffs and prove they recreate the complete normalized source tree.

    Cargo.lock is deliberately handled by the updater's dependency reconciliation.
    Everything else is included, including files outside the native source tree.
    Patches live in the update state, so future diffs cannot contain earlier patch
    exports. The private index leaves the source checkout and real index alone.
    """
    source, folder = Path(source), Path(folder)
    behaviours, checks = retained_config(source, custom)
    patch_dir = folder / 'patches'
    patch_dir.mkdir(parents=True, exist_ok=True)
    patches = []
    for name, paths in PATCHES:
        patch = subprocess.check_output([
            'git', '-C', str(source), '-c', 'diff.algorithm=myers',
            '-c', 'diff.indentHeuristic=false', '-c', 'core.quotePath=true',
            'diff', '--binary', '--full-index', '--no-ext-diff', '--no-textconv',
            '--no-renames', '--no-color', '--no-relative', '--unified=3',
            '--src-prefix=a/', '--dst-prefix=b/', '-O/dev/null', base, custom,
            '--', *paths,
        ])
        filename = name + '.patch'
        atomic_write(patch_dir / filename, patch)
        patches.append({'id': name, 'path': filename, 'sha256': digest(patch),
                        'size_bytes': len(patch)})
    if not any(item['size_bytes'] for item in patches):
        raise RuntimeError('The retained changes are empty; refusing to install bare upstream.')
    with tempfile.TemporaryDirectory(prefix='patch-index-', dir=folder) as temp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(temp) / 'index'))
        run(['git', '-C', source, 'read-tree', base], env=env)
        for item in patches:
            if item['size_bytes']:
                run(['git', '-C', source, 'apply', '--cached', '--binary',
                     str((patch_dir / item['path']).resolve())], env=env)
        tree = output(['git', '-C', source, 'write-tree'], env=env)
    if tree != expected_tree:
        raise RuntimeError('The retained patches do not recreate every committed custom change. Nothing was installed.')
    series = {
        'schema': 1, 'custom_source': custom, 'custom_base': base,
        'patchset_tree': tree, 'preserve_all_committed_changes': True,
        'retained_behaviours': behaviours, 'required_checks': checks,
        'separately_reconciled': [WORKSPACE_LOCK], 'patches': patches,
    }
    data = encoded(series)
    manifest = patch_dir / 'series.json'
    atomic_write(manifest, data)
    return {
        'custom_source': custom, 'custom_base': base,
        'patchset_sha256': digest(data), 'patchset_manifest': str(manifest),
        'patchset_tree': tree, 'retained_behaviours': behaviours,
        'required_checks': checks,
    }


def verify_patchset(folder, report_metadata):
    """Reject missing or altered patches before a saved candidate is reused."""
    manifest = Path(folder) / 'patches/series.json'
    try:
        raw = manifest.read_bytes()
        series = json.loads(raw)
        if (report_metadata.get('patchset_manifest') != str(manifest)
                or digest(raw) != report_metadata.get('patchset_sha256')
                or series.get('schema') != 1
                or series.get('preserve_all_committed_changes') is not True
                or series.get('separately_reconciled') != [WORKSPACE_LOCK]):
            raise ValueError('Manifest identity differs')
        for key in ('custom_source', 'custom_base', 'patchset_tree',
                    'retained_behaviours', 'required_checks'):
            if series.get(key) != report_metadata.get(key):
                raise ValueError(f'Recorded {key} differs')
        names = identifiers(series.get('retained_behaviours'), 'behaviour identifiers')
        checks = identifiers(series.get('required_checks'), 'required checks')
        if not BEHAVIOURS <= set(names) or not REQUIRED_CHECKS <= set(checks):
            raise ValueError('Protected requirements differ')
        patches = series.get('patches')
        if not isinstance(patches, list) or len(patches) != len(PATCHES):
            raise ValueError('Patch list differs')
        for item, (name, _paths) in zip(patches, PATCHES):
            if (not isinstance(item, dict) or item.get('id') != name
                    or item.get('path') != name + '.patch'
                    or not re.fullmatch(r'[0-9a-f]{64}', item.get('sha256', ''))):
                raise ValueError('Patch identity differs')
            patch = (manifest.parent / item['path']).read_bytes()
            if digest(patch) != item['sha256'] or len(patch) != item.get('size_bytes'):
                raise ValueError(f'{name} patch differs')
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError) as error:
        raise RuntimeError('The retained patch set changed or is incomplete. Nothing was installed.') from error
    return series
