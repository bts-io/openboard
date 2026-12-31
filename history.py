"""One reviewed Linux shard. Only run.main can supply the online start permit."""
import hashlib
import json
from pathlib import Path
import re
import stat
import tempfile
import time
from xml.etree import ElementTree


def versions(data):
    """The nine folders that the approved manifest names. This file is public, so it can't name them itself."""
    manifest = json.loads(data)
    if (not isinstance(manifest, dict) or set(manifest) != {'format', 'files'} or type(manifest['format']) is not int
            or manifest['format'] != 1 or not isinstance(manifest['files'], list)
            or not all(isinstance(row, dict) and set(row) == {'version', 'path', 'bytes', 'sha256'}
                       and isinstance(row['version'], str) and re.fullmatch('[0-9a-f]{40}', row['version'])
                       for row in manifest['files'])):
        raise ValueError('Unknown format of the history manifest.')
    names = {row['version'] for row in manifest['files']}
    if len(names) != 9:
        raise ValueError(f'Expected nine versions in the history manifest, found {len(names)}.')
    return names


def check_copies(root, digest):
    # Loader boundary. The projection digest separately covers every copied byte.
    copies = root / 'history-copies'
    found = {p.name for p in copies.iterdir()}
    if copies.is_symlink() or 'manifest.json' not in found:
        raise ValueError('Expected the replaced versions and their manifest.')
    for path in copies.rglob('*'):
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o111:
            raise ValueError('Expected a plain history file with one link and no execute bits.')
    data = (copies / 'manifest.json').read_bytes()
    # Nothing in the manifest counts before its digest is the approved one.
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError('Changed history manifest.')
    expected = versions(data)
    if found != {*expected, 'manifest.json'}:
        raise ValueError('Expected exactly the nine replaced versions of the manifest.')
    for version in expected:
        path = copies / version
        if path.is_symlink() or not any(p.is_file() and not p.is_symlink() for p in path.rglob('*')):
            raise ValueError(f'Missing history copy: {version}')


def titles(file, source):
    if re.search(r'\bwithHistory\s+as\b', source):
        raise ValueError(f'{file}: call withHistory by its own name.')
    names = re.findall(r'''^withHistory\(\s*(['"])(.*?)\1\s*,''', source, re.M)
    found = ['history: ' + name for _, name in names]
    if (len(found) != len(re.findall(r'\bwithHistory\s*\(', source)) or len(found) != len(set(found))
            or any('\\' in title for title in found)):
        raise ValueError(f'{file}: use distinct literal names for history tests.')
    return found


def check_cases(found, expected):
    for file in sorted(found.keys() | expected.keys()):
        if found.get(file) != expected.get(file):
            raise ValueError(f'{file}: expected {expected.get(file)}, found {found.get(file)}')


def select(declared, cases, not_run):
    wanted = set(cases)
    if not cases or len(wanted) != len(cases) or any(row['id'] in wanted for row in not_run):
        raise ValueError('Invalid history selection.')
    groups = {}
    for file, names in declared.items():
        selected = [title for title in names if f'{file}::{title}' in wanted]
        if selected:
            if not re.fullmatch(r'coordinator/tests/[\w.-]+\.test\.ts', file):
                raise ValueError(f'No Bun history target: {file}')
            groups[file] = selected
    if sum(map(len, groups.values())) != len(cases):
        raise ValueError('Unreviewed history case.')
    return groups


def prepare(root, launch, digest):
    check_copies(root, digest)
    found = {}
    for folder in ('coordinator/tests', 'live/tests'):
        for path in (root / folder).rglob('*.test.ts*'):
            file = path.relative_to(root).as_posix()
            names = titles(file, path.read_text(encoding='utf-8'))
            if names:
                found[file] = names
    check_cases(found, launch['declarations'])
    return select(found, launch['shard']['cases'], launch['notRun'])


class FailedCases(ValueError):
    def __init__(self, names):
        super().__init__(f'Missing or unsuccessful history cases: {sorted(names)}')
        self.names = names


def results(report, expected, excluded):
    if report.is_symlink() or not report.is_file() or report.stat().st_size > 20 * 1024 * 1024:
        raise ValueError('Missing or invalid history report.')
    root = ElementTree.parse(report).getroot()
    if root.tag not in ('testsuite', 'testsuites'):
        raise ValueError('Invalid history report.')
    passed, seen = set(), set()
    for case in root.iter('testcase'):
        name = case.attrib['name']
        if name in seen:
            raise ValueError(f'Duplicate history case: {name}')
        seen.add(name)
        tags = [node.tag for node in case if node.tag not in ('system-out', 'system-err', 'properties')]
        if name in excluded and tags == ['skipped']:
            continue
        if name not in expected or tags not in ([], ['failure'], ['error'], ['skipped']):
            raise ValueError(f'Unexpected history case: {name}')
        if not tags:
            passed.add(name)
    if missing := set(expected) - passed:
        raise FailedCases(missing)


def bun_env(env, digest):
    return {**env, 'KIT_HISTORY': 'replaced copies', 'KIT_HISTORY_MANIFEST_SHA256': digest}


def execute(root, launch, groups, log, limit, env, run, start, digest):
    # One report per file disambiguates equal titles. All files share the same
    # lease, time limit and start, including a one-case repair.
    until = time.monotonic() + limit
    passed, failed, unrun = [], [], []

    def first_start(at):
        nonlocal start
        if start is not None:
            start(at)
            start = None

    for file, names in groups.items():
        ids = [f'{file}::{name}' for name in names]
        remaining = until - time.monotonic()
        if remaining <= 0:
            unrun.extend(ids)
            continue
        excluded = launch['excluded'].get(file, []) + [n for n in launch['declarations'][file] if n not in names]
        pattern = '|'.join('^' + re.sub(r'([.*+?^${}()|\[\]\\])', r'\\\1', n) + '$' for n in names)
        with tempfile.TemporaryDirectory() as temp:
            report = Path(temp) / 'cases.xml'
            argv = ['bun', 'test', './' + file.removeprefix('coordinator/'), '-t', pattern,
                    '--reporter=junit', f'--reporter-outfile={report}']
            code = run(argv, root / 'coordinator', log, remaining, bun_env(env, digest), first_start)
            try:
                results(report, names, excluded)
                if code != 0:
                    raise ValueError(f'{file}: Bun did not exit successfully.')
                passed.extend(ids)
            except (OSError, KeyError, ValueError, ElementTree.ParseError) as error:
                with log.open('a', encoding='utf-8') as out:
                    print(f'{file}: {error}', file=out)
                # Only a well-formed report can preserve individual passes.
                failures = error.names if isinstance(error, FailedCases) else names
                for name, case in zip(names, ids):
                    (failed if name in failures else passed).append(case)
    status = 'failed' if failed else 'partial' if unrun else 'passed'
    return dict(status=status, passed=passed, failed=failed, unrun=unrun, skipped=[], exit=int(bool(failed)))


if __name__ == '__main__':
    raise SystemExit(2)
