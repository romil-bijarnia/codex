"""Repeat reviewed port changes and apply bounded rustc fixes in a private checkout."""
from collections import defaultdict
import json
from pathlib import Path
import re
import subprocess
import sys

from common import atomic_write, output, run
from retained_patches import CONFIG_PATH


def build_with_diagnostics(command, cwd, env, work):
    """Keep Cargo's progress and rendered diagnostics visible, saving only compiler errors."""
    args = [*command, '--message-format=json']
    errors = []
    with subprocess.Popen(args, cwd=cwd, env=env, stdout=subprocess.PIPE, text=True) as proc:
        for line in proc.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                print(line, end='')
                continue
            if event.get('reason') != 'compiler-message':
                continue
            message = event['message']
            if message.get('rendered'):
                print(message['rendered'], end='', file=sys.stderr)
            if message['level'] == 'error':
                errors.append(message)
    if proc.returncode:
        if errors:
            atomic_write(work / 'compiler-errors.json', json.dumps(errors))
        raise subprocess.CalledProcessError(proc.returncode, args)


def changed_files(source, base, tip):
    names = subprocess.check_output(['git', '-C', source, 'diff', '--no-renames',
                                     '--name-only', '-z', base, tip])
    return set(names.decode().split('\0')) - {''}


def known_edits(source, commit, custom, retained):
    """Only replay explicitly flagged, byte-identical preimages from reviewed history."""
    rules = json.loads(output(['git', '-C', source, 'show', f'{custom}:{CONFIG_PATH}']))
    edits = {}
    for port in rules.get('compatibility_commits', []):
        if not re.fullmatch('[0-9a-f]{40}', port):
            raise RuntimeError('Invalid compatibility commit in retained-changes.json.')
        run(['git', '-C', source, 'merge-base', '--is-ancestor', port, custom])
        raw = subprocess.check_output(['git', '-C', source, 'diff', '--raw', '--no-abbrev',
                                       '--no-renames', '--diff-filter=M', '-z', port + '^', port])
        fields = raw.split(b'\0')
        for info, name in zip(fields[::2], fields[1::2]):
            path = name.decode()
            old_mode, mode, before, after, _ = info.decode().split()
            if path not in retained or old_mode != ':' + mode or mode != '100644':
                continue
            if path != 'local-customizations/distribution/build.py' and not path.endswith('.rs'):
                continue
            if output(['git', '-C', source, 'ls-tree', commit, '--', path]).split()[:3] != [mode, 'blob', before]:
                continue
            # Never overwrite more recent personal edits with an older resolution.
            if output(['git', '-C', source, 'ls-tree', custom, '--', path]).split()[:3] != [mode, 'blob', after]:
                continue
            edits[path] = subprocess.check_output(['git', '-C', source, 'cat-file', 'blob', after])
    return edits


def compiler_edits(source, work, retained):
    """Accept a single unambiguous, machine-applicable repair per error, never warnings."""
    diagnostics = work / 'compiler-errors.json'
    if not diagnostics.is_file():
        return {}
    changes = defaultdict(set)
    originals = {}
    for error in json.loads(diagnostics.read_text()):
        if error.get('level') != 'error':
            continue
        suggestions = [child['spans'] for child in error.get('children', [])
                       if any(s.get('suggested_replacement') is not None for s in child.get('spans', []))]
        if len(suggestions) != 1:
            continue
        group = []
        for span in suggestions[0]:
            if (span.get('suggestion_applicability') != 'MachineApplicable'
                    or not isinstance(span.get('suggested_replacement'), str)
                    or span.get('expansion') is not None):
                break
            filename = Path(span['file_name'])
            if filename.is_absolute() or '..' in filename.parts or filename.suffix != '.rs':
                break
            path = (Path('codex-rs') / filename).as_posix()
            if (path not in retained or 'tests' in filename.parts
                    or filename.name == 'tests.rs' or filename.name.endswith('_tests.rs')):
                break
            if path not in originals:
                original = (source / path).read_bytes()
                if (work / 'source' / path).read_bytes() != original:
                    raise RuntimeError(f'Compiler input no longer matches {path}.')
                originals[path] = original
            start, end = span['byte_start'], span['byte_end']
            if not 0 <= start <= end <= len(originals[path]):
                raise RuntimeError(f'Invalid compiler edit for {path}.')
            group.append((path, start, end, span['suggested_replacement'].encode()))
        else:
            for path, start, end, replacement in group:
                changes[path].add((start, end, replacement))
    edits = {}
    for path, spans in changes.items():
        data = originals[path]
        limit = len(data) + 1
        for start, end, replacement in sorted(spans, reverse=True):
            if end > limit or start == limit:
                raise RuntimeError(f'Overlapping compiler fixes for {path}.')
            data = data[:start] + replacement + data[end:]
            limit = start
        if data != originals[path]:
            data.decode('utf-8')
            edits[path] = data
    return edits
