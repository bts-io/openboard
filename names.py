"""List test names on a GitHub machine: names.py JOB_FOLDER RESULT_FILE NAMES_FILE

NAMES_FILE holds the job as the coordinator sent it with the pass. No test runs here and nothing is reported to Team.
The answers go back word for word. The reviewer's command decides whether they are complete.
RESULT_FILE holds `exit-code` only when every file was asked. Nothing is printed, because everybody can read the log.
"""
import json
import os
from pathlib import Path
import shutil
import signal
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import launcher  # noqa: E402
import run  # noqa: E402

FIELDS = {'format', 'limit', 'setup', 'files'}
ANSWER = 5 * 1024 * 1024


def only_lists(command):
    """A second lock behind the coordinator's fixed commands. Each form names tests without running one."""
    tool, *args = command
    if tool == 'cargo':
        return args[:1] == ['test'] and '--' in args and args[args.index('--') + 1:] in (['--list'], ['--list', '--ignored'])
    if tool == 'bun':
        return len(args) == 6 and args[0] == 'test' and args[2:4] == ['-t', '(?!)']
    if tool == 'node_modules/.bin/vitest':
        return args[:1] == ['list'] and '--no-static-parse' in args and '--json=names.json' in args
    return tool == 'python3' and args[:2] == ['-B', '-c'] and len(args) == 4


def text(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > ANSWER:
        return None
    try:
        return path.read_bytes().decode('utf-8')
    except UnicodeDecodeError:
        return None


def ask(code, item, env, work, until):
    """One answer per command. A report left by an earlier file can never be read as this one's."""
    folder, log, answers = code / item['cwd'], work / 'one.log', []
    report = folder / item['report'] if item['report'] else None
    for command in item['commands']:
        log.unlink(missing_ok=True)
        if report:
            report.unlink(missing_ok=True)
        left = until - time.monotonic()
        exit = run.run(command, folder, log, left, env) if left > 0 else None
        answers.append({'exit': exit, 'output': text(log), 'report': text(report) if report else None})
    return answers


def main(job_folder, target, names):
    job_folder, target = Path(job_folder).resolve(), Path(target).resolve()
    job = json.loads(Path(names).read_bytes())
    expected = json.dumps(job, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()
    if (set(job) != FIELDS or job['format'] != 3 or type(job['limit']) is not int or not 0 < job['limit'] <= 3600
            or (job_folder / 'job.json').read_bytes() != expected or not job['files']
            or not all(only_lists(command) for item in job['files'] for command in item['commands'])):
        sys.exit(2)
    # Before any foreign code runs. The reviewer's command compares it with its own digest of the same copy.
    system = {'win32': 'windows', 'linux': 'linux'}[sys.platform]
    measured = run.measure(job_folder, Path(run.__file__).resolve())
    profile = launcher.profile() if hasattr(launcher, 'profile') else None
    code, env = job_folder / 'code', run.child_env(os.environ, {'env': {}})
    work = Path(tempfile.mkdtemp(dir=target.parent))
    result, files = work / 'result', work / 'files'
    result.mkdir()
    files.mkdir()
    until, done = time.monotonic() + run.SETUP_LIMIT, True
    # The output of a setup can hold private names, so it stays on the machine.
    for number, command in enumerate(job['setup'], 1):
        if run.run(command, code, work / 'setup.log', max(1, until - time.monotonic()), env) != 0:
            (result / 'note').write_text(f'nothing was listed, because setup command {number} failed\n', encoding='ascii')
            done = False
            break
    if done:
        until = time.monotonic() + job['limit']
        rows = [{'file': item['file'], 'answers': ask(code, item, env, work, until)} for item in job['files']]
        (files / 'names.json').write_text(json.dumps({'format': 1, 'os': system, 'measured': measured, 'profile': profile,
                                                     'files': rows}), encoding='ascii')
        (result / 'exit-code').write_text('0\n', encoding='ascii')
    part = work / 'part'
    run.pack(result, files, part)
    if part.stat().st_size > run.MOST:
        # Half an answer would look like a short list. Send none.
        shutil.rmtree(files)
        (result / 'exit-code').unlink(missing_ok=True)
        (result / 'note').write_text('the answers are too large to send\n', encoding='ascii')
        run.pack(result, None, part)
    os.replace(part, target)


if __name__ == '__main__':
    for name in ('SIGINT', 'SIGTERM', 'SIGHUP'):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), run.stopped)
    try:
        if len(sys.argv) != 4:
            sys.exit(2)
        main(*sys.argv[1:])
    except run.Stopped:
        sys.exit(1)
