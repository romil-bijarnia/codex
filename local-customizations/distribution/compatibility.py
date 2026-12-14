"""Repeat reviewed port changes and apply bounded rustc fixes in a private checkout."""
from collections import defaultdict
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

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


def replay_repairs(source, commit, custom, retained):
    """Reuse successful repairs from the fork even when other lines have moved.

    Both directions must apply with context. The inverse check on the personal
    tip prevents resurrecting a fix which the user removed or replaced later.
    Work in private indexes so failed patch probes cannot touch the checkout.
    """
    log = output(['git', '-C', source, 'log', '--first-parent', '-96', '--format=%H %s', custom])
    ports = [line[:40] for line in log.splitlines()
             if re.fullmatch(r'[0-9a-f]{40} Apply (?:staged|recorded|compiler) compatibility fixes for rust-v[0-9.a-z-]+', line)]
    if not ports:
        return {}
    edits = {}
    with tempfile.TemporaryDirectory(prefix='codex-replay-') as directory:
        def index(revision, name):
            env = dict(os.environ, GIT_INDEX_FILE=str(Path(directory) / name))
            run(['git', '-C', source, 'read-tree', revision], env=env)
            return env

        personal = index(custom, 'personal')
        merged = index(commit, 'merged')
        for port in ports:
            paths = retained & changed_files(source, port + '^', port)
            for path in sorted(paths):
                if (path in edits or not path.startswith('codex-rs/') or not path.endswith('.rs')
                        or 'tests' in Path(path).parts or path.endswith(('tests.rs', '_test.rs'))):
                    continue
                diff = subprocess.check_output([
                    'git', '-C', source, 'diff', '--no-renames', '--no-ext-diff', '--no-textconv',
                    '--no-color', '--diff-filter=M', '--src-prefix=a/', '--dst-prefix=b/',
                    port + '^', port, '--', path])
                if not diff or b'@@ ' not in diff or b'old mode ' in diff:
                    continue
                args = ['git', '-C', source, 'apply', '--cached', '--whitespace=nowarn']
                if subprocess.run([*args, '--reverse', '--check'], input=diff, env=personal,
                                  capture_output=True).returncode:
                    continue
                if subprocess.run(args, input=diff, env=merged, capture_output=True).returncode:
                    continue
                edits[path] = subprocess.check_output(['git', '-C', source, 'show', ':' + path], env=merged)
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
            path = _retained_rust(span, retained)
            if not path:
                break
            _check_input(source, work, originals, path)
            start, end = span['byte_start'], span['byte_end']
            if not 0 <= start <= end <= len(originals[path]):
                raise RuntimeError(f'Invalid compiler edit for {path}.')
            group.append((path, start, end, span['suggested_replacement'].encode()))
        else:
            for path, start, end, replacement in group:
                changes[path].add((start, end, replacement))
    return _apply_changes(originals, changes)


def _retained_rust(span, retained):
    filename = Path(span.get('file_name', ''))
    if (filename.is_absolute() or '..' in filename.parts or filename.suffix != '.rs'
            or 'tests' in filename.parts or filename.name == 'tests.rs'
            or filename.name.endswith('_tests.rs')):
        return None
    path = (Path('codex-rs') / filename).as_posix()
    return path if path in retained else None


def _check_input(source, work, originals, path):
    if path not in originals:
        original = (source / path).read_bytes()
        if (work / 'source' / path).read_bytes() != original:
            raise RuntimeError(f'Compiler input no longer matches {path}.')
        originals[path] = original


def _apply_changes(originals, changes):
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


# Deliberately small Rust subset. A receiver must be explicit and identical
# across revisions. Arguments can be paths, borrows, literals or simple getters.
_FUNCTION = re.compile(rb'(?m)^[ \t]*(?:pub(?:\([^)\n]*\))? +)?(?:async +)?fn +(\w+)\b')
_ARG = rb'(?:&(?:mut +)?)?(?:\w+(?:(?:\.|::)\w+)*(?:\(\))?|"[\w .-]*")'
_CALL = re.compile(rb'(?<![\w.:])((?:\w+(?:\.|::))*)(\w+)\('
                   rb'\s*((?:' + _ARG + rb'(?:\s*,\s*' + _ARG + rb')*\s*,?)?)\s*\)')


def _body(data, name):
    """Require a unique enclosing function, including across different impls."""
    declarations = [m for m in _FUNCTION.finditer(data) if m[1] == name]
    if len(declarations) != 1:
        return None
    start = data.find(b'{', declarations[0].end())
    if start < 0 or b';' in data[declarations[0].end():start]:
        return None
    depth = 1
    for brace in re.finditer(rb'[{}]', data[start + 1:]):
        depth += 1 if brace[0] == b'{' else -1
        if not depth:
            return data[start + 1:start + 1 + brace.start()]
    return None


def _arguments(call):
    return [arg.strip() for arg in call[3].split(b',') if arg.strip()]


def _port_call(data, before, after, code, span):
    start, end = span.get('byte_start', -1), span.get('byte_end', -1)
    if not 0 <= start < end <= len(data):
        return None
    callers = list(_FUNCTION.finditer(data, 0, start))
    if not callers or re.search(rb'#\[[^\]]*\btest\b|\bmod +tests\b', data[:start]):
        return None
    name = callers[-1][1]
    current, old, new = (_body(blob, name) for blob in (data, before, after))
    if None in (current, old, new) or old == new:
        return None
    offset = data.find(b'{', callers[-1].end()) + 1
    call = next((c for c in _CALL.finditer(current)
                 if c.start() <= start - offset < end - offset <= c.end()), None)
    if not call:
        return None

    # The custom branch can wrap or indent the call. It cannot change the
    # receiver or arguments. Upstream must change just that site in this body.
    def sites(body):
        return [c for c in _CALL.finditer(body) if c[1] == call[1] and c[2] == call[2]]

    previous = sites(old)
    if len(sites(current)) != 1 or len(previous) != 1 or _arguments(previous[0]) != _arguments(call):
        return None
    left, right = old[:previous[0].start()], old[previous[0].end():]
    if not new.startswith(left) or not new.endswith(right):
        return None
    replacement = _CALL.fullmatch(new, len(left), len(new) - len(right))
    if not replacement or replacement[1] != call[1]:
        return None
    old_args, new_args = _arguments(call), _arguments(replacement)
    if code == 'E0308':
        # Only the diagnosed argument may differ.
        if len(old_args) == len(new_args) and replacement[2] == call[2]:
            for i, arg in enumerate(re.finditer(_ARG, call[3])):
                pos = offset + call.start(3)
                if (start == pos + arg.start() and end == pos + arg.end()
                        and old_args[:i] + [new_args[i]] + old_args[i + 1:] == new_args):
                    return start, end, new_args[i]
    elif (start, end) == (offset + call.start(2), offset + call.end(2)):
        if code == 'E0061' and replacement[2] == call[2]:
            short, long = sorted((old_args, new_args), key=len)
            if any(long[:i] + long[i + 1:] == short for i in range(len(long))):
                return offset + call.start(), offset + call.end(), call[1] + call[2] + b'(' + b', '.join(new_args) + b')'
        elif code in ('E0599', 'E0425') and old_args == new_args:
            return start, end, replacement[2]
    return None


def upstream_edits(source, work, retained, base, upstream):
    """Use an isolated upstream call migration only where rustc flags the old call."""
    diagnostics = work / 'compiler-errors.json'
    if not diagnostics.is_file():
        return {}
    changes = defaultdict(set)
    originals, revisions = {}, {}
    for error in json.loads(diagnostics.read_text()):
        code = (error.get('code') or {}).get('code')
        primary = [s for s in error.get('spans', []) if s.get('is_primary')]
        if (error.get('level') != 'error' or code not in ('E0061', 'E0308', 'E0599', 'E0425')
                or len(primary) != 1 or primary[0].get('expansion') is not None
                or any(s.get('suggestion_applicability') == 'MachineApplicable'
                       for child in error.get('children', []) for s in child.get('spans', []))):
            continue
        path = _retained_rust(primary[0], retained)
        if not path:
            continue
        _check_input(source, work, originals, path)
        if path not in revisions:
            revisions[path] = [subprocess.check_output(['git', '-C', source, 'cat-file', 'blob', f'{rev}:{path}'])
                               for rev in (base, upstream)
                               if output(['git', '-C', source, 'ls-tree', rev, '--', path]).startswith('100644 blob ')]
        if len(revisions[path]) == 2:
            change = _port_call(originals[path], *revisions[path], code, primary[0])
            if change:
                changes[path].add(change)
    return _apply_changes(originals, changes)
