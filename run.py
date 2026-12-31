"""Run the command in job.json on a GitHub machine: run.py JOB_FOLDER RESULT_FILE

Only legacy jobs can use the command line. The managed entry needs a trusted host adapter.
Only this script decides pass or fail. RESULT_FILE holds `exit-code` once the command has ended. Without it the run has
no result, for example after a failed setup. Nothing is printed, because everybody can read the log on GitHub.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
from contextlib import closing
from xml.etree import ElementTree

WINDOWS = os.name == 'nt'
SETUP_LIMIT = 1200
MOST = 20 * 1024 * 1024
TAIL = 5 * 1024 * 1024
JUNIT = ('coordinator-junit-v1', 'live-junit-v1')
NATIVE = ('board-libtest-v1', 'worker-unittest-v1', 'policy-unittest-v1', 'script-v1', 'audit-go-v1')


class ObservationJournal:
    """The trusted host owns this private directory outside the job and its transport.

    Delivery must acknowledge the exact committed observation. A missing reply leaves it
    pending. Reopen with the saved grant to flush, never to authorize or rerun a command.
    """
    def __init__(self, directory, grant, deliver):
        if (not directory.is_dir() or directory.is_symlink() or grant['status'] != 'reserved'
                or not all(grant.get(k) for k in ('release', 'os', 'plan', 'payload', 'shard', 'job', 'operation',
                                                  'attempt', 'generation', 'executor'))
                or not WINDOWS and (directory.stat().st_mode & 0o077 or directory.stat().st_uid != os.getuid())):
            raise ValueError('Missing private executor storage or reservation.')
        # A reissued lease or a different plan revision must not drain this outbox.
        identity = json.dumps(grant, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
        self.path = directory / (hashlib.sha256(identity).hexdigest() + '.sqlite')
        self.deliver = deliver
        if self.path.is_symlink():
            raise ValueError('Unexpected journal link.')
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('CREATE TABLE IF NOT EXISTS events (slot INTEGER PRIMARY KEY, body TEXT NOT NULL, ack INTEGER DEFAULT 0)')

    def record(self, event):
        slot = {'started': 1, 'unknown': 2}.get(event['status'], 3)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM events WHERE slot >= ?', (slot,)).fetchone():
                raise ValueError('This attempt already recorded that phase.')
            db.execute('INSERT INTO events(slot,body) VALUES(?,?)', (slot, json.dumps(event, allow_nan=False)))
        self.flush()

    def flush(self):
        with closing(sqlite3.connect(self.path)) as db:
            for slot, body in db.execute('SELECT slot,body FROM events WHERE ack=0 ORDER BY slot').fetchall():
                try:
                    if self.deliver(json.loads(body)) is not True:
                        return False
                except OSError:
                    return False
                with db:
                    db.execute('UPDATE events SET ack=1 WHERE slot=?', (slot,))
        return True


class Stopped(BaseException):
    pass


def stopped(*_):
    raise Stopped


def end(process):
    if WINDOWS:
        subprocess.run(['taskkill', '/F', '/T', '/PID', str(process.pid)], capture_output=True)
    else:
        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(10)
        except (ProcessLookupError, PermissionError, subprocess.TimeoutExpired):
            pass
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    process.wait()


def program(name, folder, windows):
    if not windows:
        return name
    if '/' in name or '\\' in name:
        return str(folder / name)
    return shutil.which(name)


def run(command, folder, log, limit, env, started=None):
    """Return the exit code, or None at the time limit."""
    with open(log, 'ab') as out:
        try:
            exe = program(command[0], folder, WINDOWS)
            if not exe:
                raise FileNotFoundError
            process = subprocess.Popen([exe, *command[1:]], cwd=folder, env=env, stdin=subprocess.DEVNULL,
                                       stdout=out, stderr=subprocess.STDOUT, start_new_session=not WINDOWS)
        except (FileNotFoundError, NotADirectoryError):
            out.write(f'{command[0]}: command not found\n'.encode('utf-8', 'replace'))
            return 127
        except OSError as error:
            out.write(f'{command[0]}: {error.strerror}\n'.encode('utf-8', 'replace'))
            return 126
        try:
            if started is not None:
                try:
                    started(time.time_ns() // 1_000_000)
                except Exception:
                    end(process)
                    raise
            return process.wait(limit)
        except subprocess.TimeoutExpired:
            end(process)
            return None
        except Stopped:
            end(process)
            raise


def pack(result, files, target):
    with tarfile.open(target, 'w:gz') as tar:
        for path in sorted(result.iterdir()):
            tar.add(path, arcname=path.name)
        if files:
            tar.add(files, arcname='files')


def disk_tree(code, env):
    with tempfile.TemporaryDirectory(dir=code.parent) as temp:
        store = Path(temp) / '.git'
        git = ['git', '--git-dir', str(store), '--work-tree', str(code)]
        env = dict(env, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')
        subprocess.run(['git', 'init', '-q', temp], check=True, env=env)
        (store / 'info/attributes').write_text('* -text -filter -ident -working-tree-encoding\n')
        subprocess.run([*git, 'add', '-Af'], cwd=code, check=True, env=env)
        return subprocess.check_output([*git, 'write-tree'], cwd=code, env=env).decode().strip()


def split(files, build, parts):
    folder = files / build['output']
    if files.is_symlink() or list(files.iterdir()) != [folder] or folder.is_symlink() or not folder.is_dir():
        raise ValueError('expected just the release folder')
    paths = sorted(folder.iterdir())
    if not 1 <= len(paths) <= 4 or any(p.is_symlink() or not p.is_file() or
                                     not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,99}', p.name) for p in paths):
        raise ValueError('expected one to four plain release files with valid names')
    sizes = [p.stat().st_size for p in paths]
    if not min(sizes) or sum(sizes) > 300_000_000:
        raise ValueError('a release file is empty or the files are too large')
    parts.mkdir()
    record = []
    for number, path in enumerate(paths, 1):
        dest = parts / str(number)
        dest.mkdir()
        digest, size, index = hashlib.sha256(), 0, 1
        with path.open('rb') as source:
            while data := source.read(build['part']):
                digest.update(data)
                size += len(data)
                (dest / str(index)).write_bytes(data)
                index += 1
        record.append({'name': path.name, 'size': size, 'sha256': digest.hexdigest()})
    (parts / 'list').write_text(json.dumps({'tree': build['tree'], 'files': record}), encoding='ascii')


def installed(setup):
    """The folders that the fixed setup commands fill. Read from the reviewed commands, never from the disk."""
    install = ['bun', 'install', '--frozen-lockfile', '--cwd']
    return [command[4] + '/node_modules' for command in setup
            if len(command) == 5 and command[:4] == install and re.fullmatch('[a-z]+', command[4])]


def raise_error(error):
    raise error


def measure(root, runner, skip=()):
    """Digest the actual projection, not the commit that was copied or the job's claims."""
    code = root / 'code'
    if not code.is_dir() or code.is_symlink():
        raise ValueError('Missing source directory.')
    left_out, paths = {code / name for name in skip}, []
    for folder, folders, files in os.walk(code, onerror=raise_error):
        folder = Path(folder)
        found = [folder / name for name in folders]
        if any(path in left_out and path.is_symlink() for path in found):
            raise ValueError('Unexpected link in place of the installed packages.')
        folders[:] = [path.name for path in found if path not in left_out]
        paths.extend(folder / name for name in [*folders, *files])
    digest = hashlib.sha256()
    for path in [runner, root / 'job.json', *sorted(paths, key=lambda p: p.as_posix())]:
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError('Unexpected file type.')
        name = 'runner' if path == runner else path.relative_to(root).as_posix()
        kind = 'dir' if path.is_dir() else 'exec' if path.stat().st_mode & 0o111 else 'file'
        content = hashlib.sha256()
        if kind != 'dir':
            with path.open('rb') as stream:
                while block := stream.read(1024 * 1024):
                    content.update(block)
        digest.update(json.dumps([name, kind, content.hexdigest()], separators=(',', ':')).encode() + b'\n')
    return digest.hexdigest()


def projection(root, runner, job):
    """Measure the review copy. The host supplies projectionJob, never a submitted job."""
    expected = json.dumps(job, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
    if (job['format'] != 2 or type(job['limit']) is not int or job['limit'] <= 0
            or not isinstance(job['setup'], list) or not all(isinstance(command, list) and command and command[0]
                and all(isinstance(arg, str) for arg in command) for command in job['setup'])
            or (root / 'job.json').read_bytes() != expected or any((root / 'code').rglob('node_modules'))):
        raise ValueError('The prepared projection does not contain the reviewed job.')
    digest = measure(root, runner)
    return {'job': hashlib.sha256(expected).hexdigest(), 'input': digest, 'prepared': digest, 'limit': job['limit']}


def native_evidence(log, recipe, ids, code):
    """One named target. Never infer coverage from a summary or exit alone."""
    unknown = {'status': 'unknown'}
    if not ids or len(ids) != len(set(ids)) or type(code) is not int:
        return unknown
    file = ids[0].partition('::')[0]
    if not file or any(not item.startswith(file + '::') for item in ids):
        return unknown
    try:
        if log.is_symlink() or not log.is_file() or log.stat().st_size > MOST:
            return unknown
        text = log.read_text(encoding='utf-8')
    except (OSError, UnicodeError):
        return unknown
    if recipe == 'script-v1':
        marker = 'PASS' if file == 'skills/orchestrate/scripts/test.sh' else 'passed:' + file
        lines = text.splitlines()
        if (ids != [file + '::' + file] or code != 0 or not lines or lines[-1] != marker
                or [line for line in lines if line == 'PASS' or line.startswith('passed:')] != [marker]):
            return unknown
        return dict(status='passed', passed=ids, failed=[], skipped=[], exit=0)
    if recipe == 'audit-go-v1':
        if ids != ['client/reverse-audit/audit_test.go::TestReverseAudit'] or code not in (0, 1):
            return unknown
        try:
            events = [json.loads(line) for line in text.splitlines()]
            if any(not isinstance(e, dict) or e.get('Package') != 'github.com/tailscale/tailcat'
                   or e.get('Test') not in (None, 'TestReverseAudit') for e in events):
                return unknown
            results = [(e.get('Test'), e['Action']) for e in events if e['Action'] not in ('start', 'output')]
        except (ValueError, KeyError):
            return unknown
        verdict = 'fail' if code else 'pass'
        if results != [('TestReverseAudit', 'run'), ('TestReverseAudit', verdict), (None, verdict)]:
            return unknown
        return dict(status='failed' if code else 'passed', passed=[] if code else ids,
                    failed=ids if code else [], skipped=[], exit=code)
    if recipe == 'board-libtest-v1':
        if code not in (0, 101) or re.findall(r'^running (\d+) tests?$', text, re.M) != [str(len(ids))]:
            return unknown
        rows = re.findall(r'^test ([\w:]+) \.\.\. (ok|FAILED|ignored)(?:, [^\n]*)?$', text, re.M)
        totals = re.findall(r'^test result: (ok|FAILED)\. (\d+) passed; (\d+) failed; (\d+) ignored; '
                            r'0 measured; \d+ filtered out; finished in [\d.]+s$', text, re.M)
        counts = tuple(str(sum(status == value for _, status in rows)) for value in ('ok', 'FAILED', 'ignored'))
        if totals != [('FAILED' if code else 'ok', *counts)]:
            return unknown
    elif recipe in ('worker-unittest-v1', 'policy-unittest-v1'):
        if code not in (0, 1) or re.findall(r'^Ran (\d+) tests? in [\d.]+s$', text, re.M) != [str(len(ids))]:
            return unknown
        module = '__main__' if recipe == 'worker-unittest-v1' else re.escape(Path(file).stem)
        rows = [(group + '.' + method, status) for method, group, status in re.findall(
            rf'^(test_\w+) \({module}\.(\w+)(?:\.\1)?\) \.\.\. (ok|FAIL|ERROR|skipped)(?: [^\n]*)?$', text, re.M)]
        counts = [f'{label}={n}' for value, label in [('FAIL', 'failures'), ('ERROR', 'errors'), ('skipped', 'skipped')]
                  if (n := sum(status == value for _, status in rows))]
        summary = ('FAILED' if code else 'OK') + (' (' + ', '.join(counts) + ')' if counts else '')
        if text.rstrip().splitlines()[-1] != summary:
            return unknown
    else:
        return unknown
    passed, failed, skipped = [], [], []
    for name, verdict in rows:
        dest = passed if verdict == 'ok' else skipped if verdict in ('ignored', 'skipped') else failed
        dest.append(f'{file}::{name}')
    if sorted(passed + failed + skipped) != sorted(ids) or bool(failed) != bool(code):
        return unknown
    status = 'failed' if failed else 'skipped' if not passed else 'partial' if skipped else 'passed'
    return dict(status=status, passed=passed, failed=failed, skipped=skipped, exit=code)


def case_evidence(report, ids, code, *, file=None, excluded=()):
    unknown = {'status': 'unknown'}
    if type(code) is not int or not 0 <= code <= 255 or not ids or len(ids) != len(set(ids)):
        return unknown
    passed, failed, skipped = [], [], []
    try:
        if not report.is_file() or report.is_symlink() or report.stat().st_size > MOST:
            return unknown
        root = ElementTree.parse(report).getroot()
        if root.tag not in ('testsuite', 'testsuites'):
            return unknown
        omitted = set()
        for case in root.iter('testcase'):
            title = case.attrib['name']
            name = (file or case.attrib['classname']) + '::' + title
            verdicts = [node.tag for node in case if node.tag not in ('system-out', 'system-err', 'properties')]
            if file and title in excluded and name not in ids and verdicts == ['skipped']:
                if title in omitted:
                    return unknown
                omitted.add(title)
                continue
            if len(verdicts) > 1 or (verdicts and verdicts[0] not in ('failure', 'error', 'skipped')):
                return unknown
            if verdicts and verdicts[0] != 'skipped':
                failed.append(name)
            elif verdicts:
                skipped.append(name)
            else:
                passed.append(name)
    except (OSError, KeyError, ElementTree.ParseError):
        return unknown
    if sorted(passed + failed + skipped) != sorted(ids) or bool(failed) != (code != 0):
        return unknown
    status = 'failed' if failed else 'skipped' if not passed else 'partial' if skipped else 'passed'
    return dict(status=status, passed=passed, failed=failed, skipped=skipped, exit=code)


def group_steps(shard):
    """Pair each reviewed file with its cases, or return None. The coordinator checks the same rules in `grouped`."""
    steps, cases = shard.get('steps'), shard['cases']
    if (shard['command'] != 'group' or shard['argv'] or shard['cwd'] or not isinstance(steps, list) or not steps
            or not cases or len(set(cases)) != len(cases)):
        return None
    pairs = []
    for step in steps:
        if (not isinstance(step, dict) or set(step) != {'file', 'cwd', 'command', 'argv', 'recipe'}
                or not isinstance(step['argv'], list)
                or not all(isinstance(x, str) for x in (step['file'], step['cwd'], step['command'], *step['argv']))
                or not step['file'] or not step['command'] or step['recipe'] not in JUNIT + NATIVE
                or not step['file'].startswith(step['cwd']) or step['file'].startswith('/') or '..' in step['file'].split('/')):
            return None
        ids = [case for case in cases if case.startswith(step['file'] + '::')]
        if not ids:
            return None
        pairs.append((step, ids))
    if len({step['file'] for step, _ in pairs}) != len(pairs) or [case for _, ids in pairs for case in ids] != cases:
        return None
    return pairs


def run_group(code, pairs, excluded, log, limit, env, work, start):
    """Run the reviewed files one after another under one start and one time limit.

    A file that ran without a clean report counts as failed. Nothing proves that it passed, and unrun would hide a
    crash or a file cut off at the time limit. Only a file whose process never began is unrun.
    """
    until = time.monotonic() + limit
    total = {'passed': [], 'failed': [], 'unrun': [], 'skipped': []}
    begun = 0

    def began(at):
        nonlocal begun
        begun += 1
        if begun == 1:
            start(at)

    for number, (step, ids) in enumerate(pairs, 1):
        remaining, before = until - time.monotonic(), begun
        # Native recipes are judged by their output, so no file may see the lines of another one.
        own, report = work / f'{number}.log', code / step['cwd'] / 'cases.xml'
        rc, problem = None, 'not reached before the time limit'
        if remaining > 0:
            own.touch()
            try:
                if step['recipe'] in JUNIT:
                    report.unlink(missing_ok=True)
            except OSError:
                problem = 'could not remove the report of an earlier file'
            else:
                rc = run([step['command'], *step['argv']], code / step['cwd'], own, remaining, env, began)
                problem = 'its command could not start'
        if begun == before:
            total['unrun'].extend(ids)
        else:
            if step['recipe'] in JUNIT:
                evidence = case_evidence(report, ids, rc, file=step['file'], excluded=excluded.get(step['file'], ()))
            else:
                evidence = native_evidence(own, step['recipe'], ids, rc)
            problem = evidence['status']
            if problem == 'unknown':
                problem = 'stopped at the time limit' if rc is None else f'no clean report, exit code {rc}'
                total['failed'].extend(ids)
            else:
                for verdict in ('passed', 'failed', 'skipped'):
                    total[verdict].extend(evidence[verdict])
        with log.open('ab') as out:
            out.write(f"\n== {step['file']}: {problem}\n".encode())
            if own.is_file():
                with own.open('rb') as source:
                    shutil.copyfileobj(source, out)
    status = ('failed' if total['failed'] else 'skipped' if not total['passed']
              else 'partial' if total['unrun'] or total['skipped'] else 'passed')
    return dict(status=status, exit=int(bool(total['failed'])), **total)


def child_env(parent, shard):
    if shard is None:
        env = {k: v for k, v in parent.items() if k == 'GITHUB_ACTIONS' or not k.startswith(('GITHUB_', 'ACTIONS_'))}
    else:
        env = {k: v for k, v in parent.items() if k in ('PATH', 'HOME', 'LANG', 'TMPDIR', 'SYSTEMROOT', 'TEMP', 'TMP')}
        env.update(shard['env'])
        if WINDOWS:
            env['OS'] = 'Windows_NT'
            env['COMSPEC'] = str(Path(env['SYSTEMROOT']) / 'System32/cmd.exe')
    env.pop('KIT_HISTORY', None)
    env.pop('KIT_HISTORY_MANIFEST_SHA256', None)
    return env


def legacy_job(job):
    fields = {'format', 'folder', 'limit', 'command', 'setup', 'build'}
    if not isinstance(job, dict) or type(job.get('format')) is not int or job['format'] != 1:
        return False
    command = ['python3', '../kit_build.py']
    if 'kit' not in job:
        return set(job) <= fields and job.get('command') != command
    if (set(job) != fields | {'kit'} or job['folder'] != '' or job['setup'] != [] or job['command'] != command
            or type(job['limit']) is not int or not 0 < job['limit'] <= 1800):
        return False
    build, kit = job['build'], job['kit']
    if (not isinstance(build, dict) or set(build) != {'commit', 'tree', 'part', 'output'}
            or build['output'] != 'files' or type(build['part']) is not int or not 0 < build['part'] <= 50_000_000
            or not isinstance(kit, dict) or set(kit) != {'job', 'target', 'sourceTree', 'versions', 'tools',
                                                       'steps', 'made', 'drop', 'outputs'}):
        return False

    def strings(values):
        return all(isinstance(value, str) and value for value in values)

    tools = kit['tools']
    return (kit['target'] in ('coordinator', 'page') and isinstance(kit['job'], str)
            and re.fullmatch('run-[a-f0-9]{32}', kit['job']) is not None
            and all(isinstance(sha, str) and re.fullmatch('[a-f0-9]{40}', sha)
                    for sha in (build['commit'], build['tree'], kit['sourceTree']))
            and isinstance(kit['versions'], dict) and bool(kit['versions']) and strings(kit['versions'].values())
            and isinstance(tools, dict) and set(tools) == {'node', 'bun', 'url', 'sha256'} and strings(tools.values())
            and re.fullmatch('[a-f0-9]{64}', tools['sha256']) is not None
            and isinstance(kit['steps'], list) and bool(kit['steps'])
            and all(isinstance(step, dict) and set(step) == {'folder', 'command'} and isinstance(step['folder'], str)
                    and isinstance(step['command'], list) and step['command'] and strings(step['command']) for step in kit['steps'])
            and isinstance(kit['made'], str) and bool(kit['made']) and bool(kit['outputs'])
            and all(isinstance(kit[k], list) and strings(kit[k]) for k in ('drop', 'outputs')))


def main(job_folder, target, *, launch=None, authorize=None, record=None):
    """The trusted GitHub launcher checks the lease online and delivers events to Team."""
    job_folder, target = Path(job_folder).resolve(), Path(target).resolve()
    job = json.loads((job_folder / 'job.json').read_text(encoding='utf-8'))
    managed = launch is not None
    archive = managed and launch['shard'].get('recipe') == 'history-junit-v1'
    group = managed and launch['shard'].get('recipe') == 'group-v1'
    if managed:
        fields = {'format', 'folder', 'limit', 'command', 'setup'}
        if archive:
            fields.add('historyManifest')
        if group:
            fields.add('steps')
        if (not callable(authorize) or not callable(record) or job.get('format') != 2
                or set(job) != fields
                or type(job['limit']) is not int or job['limit'] <= 0):
            sys.exit(2)
        shard = launch['shard']
        recipe = shard.get('recipe')
        if recipe is not None and not archive and not group:
            sys.exit(2)
        if group:
            pairs = group_steps(shard)
            if pairs is None or job['steps'] != shard['steps']:
                sys.exit(2)
        if (job['command'] != [shard['command'], *shard['argv']] or job['folder'] != shard['cwd']
                or job['setup'] != [json.loads(step) for step in shard['setup']]
                or not (job_folder / 'code' / job['folder']).resolve().is_relative_to(job_folder / 'code')):
            sys.exit(2)
        system = {'darwin': 'macos', 'win32': 'windows', 'linux': 'linux'}.get(sys.platform)
        if archive and (system != 'linux' or shard['command'] != 'history.py' or job['folder']):
            sys.exit(2)
        # Packages that came with the code were never reviewed, and the second measurement would leave them out.
        if any((job_folder / 'code').rglob('node_modules')):
            sys.exit(2)
        bundle = measure(job_folder, Path(__file__).resolve())
        if (not system or launch['bundle'] != bundle or launch.get('prepared', bundle) != bundle
                or launch['expires'] <= time.time_ns() // 1_000_000
                or (job['setup'] and (not launch.get('prepared') or authorize('setup', system, bundle, shard) is not True))):
            sys.exit(2)
    elif not legacy_job(job):
        sys.exit(2)
    work = Path(tempfile.mkdtemp(dir=target.parent))
    result, files = work / 'result', work / 'files'
    result.mkdir()
    files.mkdir()
    note = result / 'note'
    reserve = work / 'reserve'
    logs = [result / 'output.log', result / 'setup.log']
    for path in [note, *logs]:
        path.touch()

    def say(text):
        if build:
            reserve.unlink(missing_ok=True)
        with open(note, 'a', encoding='utf-8') as out:
            out.write(text + '\n')

    build = job.get('build')
    started = None

    def observe(event):
        if archive:
            event.update(label='replaced copies', notRun=launch['notRun'])
        record(event)

    def on_start(at):
        nonlocal started
        started = at
        observe({'status': 'started', 'started': at, 'at': at})

    def not_started(**why):
        """Nothing was tested. Only this signed event lets Team repeat the group without asking anyone."""
        try:
            record({'status': 'not-started', 'at': time.time_ns() // 1_000_000, **why})
        except OSError:
            say('the coordinator did not confirm that this run never started')

    def test():
        code = job_folder / 'code'
        folder = code / job['folder']
        if not folder.is_dir():
            if build:
                say('these are not the files of this commit')
                return 75
            return say('the folder the command runs in is not in the copy')
        env = child_env(os.environ, shard if managed else None)
        parts = env.pop('OC_PARTS', None)
        if build:
            if not parts:
                say('the public runner cannot send release files yet')
                return 75
            env = {k: v for k, v in env.items() if k in ('PATH', 'HOME', 'LANG', 'TMPDIR')}
            try:
                if code.is_symlink() or disk_tree(code, env) != build['tree']:
                    say('these are not the files of this commit')
                    return 75
            except (OSError, subprocess.CalledProcessError):
                say('could not check the files of this commit')
                return 75
            env['OPEN_BOARD_COMMIT'] = build['commit']
        env['OC_TEST_FILES'] = str(files)
        until = time.monotonic() + SETUP_LIMIT
        # The output of a managed setup can hold private names, so it stays on the machine.
        setup_log = (work if managed else result) / 'setup.log'
        for number, command in enumerate(job['setup'], 1):
            if managed and time.time_ns() // 1_000_000 >= launch['expires']:
                not_started(reason='expired')
                return say('not tested, because the lease ended during the setup')
            if run(command, code, setup_log, max(1, until - time.monotonic()), env) != 0:
                if not managed:
                    return say('the setup failed, see setup.log')
                not_started(command=number)
                return say(f"not tested, because setup command {number} failed: {' '.join(command)}")
        if build:
            try:
                with reserve.open('xb') as space:
                    os.posix_fallocate(space.fileno(), 0, 50_000_000)
            except OSError:
                say('could not reserve disk space for the result')
                return 75
        if archive:
            import history
            try:
                digest = job['historyManifest']
                groups = history.prepare(code, launch, digest)
            except (OSError, ValueError, KeyError) as error:
                say(str(error))
                return 2
        if managed:
            reports = ([code / step['cwd'] / 'cases.xml' for step, _ in pairs if step['recipe'] in JUNIT] if group
                       else [files / 'cases.xml'])
            # Setup may install dependencies, but cannot supply the test's result or extend the lease.
            try:
                prepared = measure(job_folder, Path(__file__).resolve(), installed(job['setup']))
            except (OSError, ValueError):
                prepared = None
            if (files.is_symlink() or any(report.exists() or report.is_symlink() for report in reports)
                    or prepared != launch.get('prepared', bundle)):
                not_started(reason='changed')
                return say('not tested, because the setup changed the code')
            if launch['expires'] <= time.time_ns() // 1_000_000:
                not_started(reason='expired')
                return say('not tested, because the lease ended during the setup')
            if (authorize('start', system, prepared, shard) is not True
                    or launch['expires'] <= time.time_ns() // 1_000_000):
                sys.exit(2)
        if archive or group:
            if archive:
                evidence = history.execute(code, launch, groups, logs[0], job['limit'], env, run, on_start, digest)
            else:
                evidence = run_group(code, pairs, launch['excluded'], logs[0], job['limit'], env, work, on_start)
            if not started:
                return 77
            observe({**evidence, 'started': started, 'at': time.time_ns() // 1_000_000})
            return evidence['exit'] if not evidence['unrun'] else 124
        rc = run(job['command'], folder, result / 'output.log', job['limit'], env, on_start if managed else None)
        if managed:
            evidence = {'status': 'unknown'}
            if started and not files.is_symlink() and not folder.is_symlink():
                evidence = case_evidence(files / 'cases.xml', shard['cases'], rc)
            if started:
                evidence['started'] = started
            evidence['at'] = time.time_ns() // 1_000_000
            observe(evidence)
            if evidence['status'] == 'unknown':
                return 77
        if rc is None:
            say(f"stopped at the {job['limit']} second limit")
            return 124
        if build:
            if rc:
                say(f'the build ended with {rc}')
                return 1
            try:
                split(files, build, Path(parts))
            except ValueError as error:
                say(str(error))
                return 1
            except OSError:
                return say('could not prepare the release files for sending')
            return 0
        if rc < 0:
            return 128 - rc
        if rc > 255:
            # Windows codes go up to 32 bits. Cut to one byte, some of them would read as 0.
            say(f'the command ended with {rc}, reported as 1')
            return 1
        return rc

    try:
        rc = test()
    finally:
        if build:
            reserve.unlink(missing_ok=True)
    if rc is not None:
        (result / 'exit-code').write_text(f'{rc}\n', encoding='ascii')
    part = work / 'part'
    try:
        pack(result, None if build else files, part)
        large = part.stat().st_size > MOST
    except (OSError, tarfile.TarError):
        large = True
    if large:
        part.unlink(missing_ok=True)
        try:
            say('the full result could not be packed, so only the end of the log came back')
            for path in logs:
                if path.stat().st_size > TAIL:
                    with path.open('rb') as log:
                        log.seek(-TAIL, os.SEEK_END)
                        data = log.read(TAIL)
                    path.write_bytes(data)
            pack(result, None, part)
        except (OSError, tarfile.TarError):
            part.unlink(missing_ok=True)
            for path in logs:
                path.unlink(missing_ok=True)
            say('the logs could not be packed either')
            pack(result, None, part)
    # In one step, so a stopped run never leaves half a result.
    os.replace(part, target)


if __name__ == '__main__':
    for name in ('SIGINT', 'SIGTERM', 'SIGHUP'):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), stopped)
    try:
        if len(sys.argv) != 3 or sys.argv[1].startswith('--'):
            sys.exit(2)
        main(*sys.argv[1:])
    except Stopped:
        sys.exit(1)
