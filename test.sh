#!/bin/bash
# Fetches the job that belongs to this run, runs it and hands the result back. Works with the bash 3.2 of macOS.
# Everybody can read this log, so it only says how far the run got. It never says whether a test passed.
set +x
set -uo pipefail
HOST=${HOST%/}
umask 077
trusted=$(CDPATH= cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P) || exit 1
python=$(type -P python3 || type -P python) || exit 1
case $python in /*) ;; *) exit 1 ;; esac
tmp=$RUNNER_TEMP; ! command -v cygpath > /dev/null || tmp=$(cygpath -u "$tmp")
mkdir "$tmp/run" && cd "$tmp/run" || exit 1
trap 'rm -f -- "$tmp/code-pass" pass.json projection.json names.json' EXIT
ask() { # ask ROUTE PASS FILE [curl options]: writes the answer to FILE and prints the HTTP status
  local what=$1 pass=$2 to=$3 status limit=300; shift 3
  if [ "$what" != result ]; then
    limit=$((deadline - $(date +%s)))
    [ "$limit" -le 300 ] || limit=300
  fi
  if [ "$limit" -gt 0 ] && [ -n "$pass" ]; then
    # The pass and the number go through a pipe. A process that a package left behind could read a file or an argument.
    status=$({
      printf 'header = "Authorization: Bearer %s"\n' "$pass"
      [ "$what" != pass ] || printf 'data-raw = "%s"\n' "$number"
    } | curl -sS --max-time "$limit" -K - -X POST -o "$to" -w '%{http_code}' "$@" "$HOST/tests/job/$what" 2> /dev/null)
  fi
  echo "${status:-000}"
}
send() {
  local try status pass=$files_pass
  [ "$1" != result ] || pass=$result_pass
  for try in 1 2 3 4 5; do
    status=$(ask "$1" "$pass" answer --data-binary "@$2")
    # 409 after a lost answer: the client checks the bytes.
    case $status in 200|409) return 0 ;; 5??|000) ;; *) return 1 ;; esac
    [ "$try" -lt 5 ] || break
    [ "$1" = result ] || [ $(($(date +%s) + 5)) -lt "$deadline" ] || break
    sleep 5
  done
  return 1
}
parts() {
  local file=1 part
  [ -f parts/list ] && send files parts/list || return
  while [ -d "parts/$file" ]; do
    part=1
    while [ -f "parts/$file/$part" ]; do
      send "part/$file/$part" "parts/$file/$part" || return
      part=$((part + 1))
    done
    file=$((file + 1))
  done
}
read_job() {
  "$python" -I -B - "$1" <<'PY'
import json, re, sys, time
from pathlib import Path

def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result

def read(name):
    path = Path(name)
    if path.is_symlink() or not path.is_file():
        sys.exit(1)
    return json.loads(path.read_bytes(), object_pairs_hook=unique)

def argv(value):
    return (isinstance(value, list) and value and value[0]
            and all(isinstance(arg, str) and '\0' not in arg for arg in value))

def plain_path(name):
    return (isinstance(name, str) and not re.search(r'[\\:\0]', name)
            and all(part not in ('', '.', '..') for part in name.split('/')))

def compact(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()

def covered(steps, cases):
    # The steps name every case of the shard once, file after file, in the shard's own order.
    if (not isinstance(steps, list) or not steps or not isinstance(cases, list)
            or not all(isinstance(case, str) for case in cases) or len(set(cases)) != len(cases)):
        return False
    files, at = set(), 0
    for step in steps:
        if (not isinstance(step, dict) or set(step) != {'file', 'cwd', 'command', 'recipe', 'argv'}
                or not plain_path(step['file']) or step['file'] in files or not isinstance(step['cwd'], str)
                or step['cwd'] and (step['cwd'][-1] != '/' or not plain_path(step['cwd'][:-1]))
                or not step['file'].startswith(step['cwd']) or not isinstance(step['recipe'], str) or not step['recipe']
                or not isinstance(step['argv'], list) or not argv([step['command'], *step['argv']])):
            return False
        files.add(step['file'])
        start, name = at, step['file'] + '::'
        while at < len(cases) and cases[at].startswith(name) and cases[at] != name:
            at += 1
        if at == start:
            return False
    return at == len(cases)

route = sys.argv[1]
if route != 'extract':
    # An absent projection is ordinary only when the download independently says format 1.
    job = read('job/job.json')
    if type(job['format']) is not int:
        sys.exit(1)
    if route == 'managed':
        if job['format'] != 2 or Path('job/job.json').read_bytes() != compact(read('projection.json')['job']):
            sys.exit(1)
    elif route == 'names':
        # The coordinator's own job for listing test names. It carries no grant.
        if job['format'] != 3 or Path('job/job.json').read_bytes() != compact(read('names.json')):
            sys.exit(1)
    elif route != 'ordinary' or job['format'] != 1:
        sys.exit(1)
    elif 'kit' in job or job.get('command') == ['python3', '../kit_build.py']:
        # The kit command and its build description must arrive together, never as a test.
        if (set(job) != {'format', 'folder', 'setup', 'limit', 'command', 'build', 'kit'}
                or job['folder'] != '' or job['setup'] != [] or type(job['limit']) is not int or job['limit'] != 1800
                or job['command'] != ['python3', '../kit_build.py']):
            sys.exit(1)
        build, kit = job['build'], job['kit']
        if (not isinstance(build, dict) or set(build) != {'commit', 'tree', 'part', 'output'}
                or build['output'] != 'files' or type(build['part']) is not int or not 0 < build['part'] <= 50_000_000
                or not isinstance(kit, dict) or set(kit) != {'job', 'target', 'sourceTree', 'versions', 'tools', 'steps', 'made', 'drop', 'outputs'}
                or kit['target'] not in ('coordinator', 'page') or not re.fullmatch('run-[a-f0-9]{32}', kit['job'])
                or not all(re.fullmatch('[a-f0-9]{40}', value) for value in (build['commit'], build['tree'], kit['sourceTree']))):
            sys.exit(1)
        versions, tools, steps = kit['versions'], kit['tools'], kit['steps']
        if (not isinstance(versions, dict) or not versions or not all(map(plain_path, versions))
                or not all(isinstance(v, str) and v for v in versions.values())
                or not isinstance(tools, dict) or set(tools) != {'node', 'bun', 'url', 'sha256'}
                or not all(isinstance(v, str) and v for v in tools.values())
                or not tools['url'].startswith('https://') or not re.fullmatch('[a-f0-9]{64}', tools['sha256'])
                or not plain_path(kit['made']) or not isinstance(kit['drop'], list)
                or not isinstance(kit['outputs'], list) or not kit['outputs']):
            sys.exit(1)
        names = kit['outputs'] + kit['drop']
        if not all(map(plain_path, names)) or len(set(names)) != len(names):
            sys.exit(1)
        if (not isinstance(steps, list) or len(steps) < 2
                or steps[0] != {'folder': '', 'command': ['npm', 'install', '-g', 'bun@' + tools['bun']]}):
            sys.exit(1)
        install = ['bun', 'install', '--frozen-lockfile']
        final = (['node_modules/.bin/wrangler', 'deploy', '--dry-run', '--outdir', 'dist']
                 if kit['target'] == 'coordinator' else ['node_modules/.bin/vite', 'build'])
        for step in steps[1:]:
            if not isinstance(step, dict) or set(step) != {'folder', 'command'} or not plain_path(step['folder']):
                sys.exit(1)
        if (any(step['command'] not in (install, [*install, '--production']) for step in steps[1:-1])
                or steps[-1]['command'] != final or kit['made'] != steps[-1]['folder'] + '/dist'):
            sys.exit(1)
    elif job.keys() - {'format', 'folder', 'limit', 'command', 'setup', 'build'}:
        sys.exit(1)
    sys.exit(0)

reply = read('pass.json')
token, remote, passes = reply['pass'], reply['remote'], reply['passes']
purposes = {'result', 'setup', 'start', 'receipt'} if 'projection' in reply else {'result'}
if (reply.keys() - {'pass', 'remote', 'passes', 'projection', 'names'}
        or not isinstance(passes, dict) or passes.keys() - {'files'} != purposes
        or not all(isinstance(value, str) and re.fullmatch(r'[\w-]+', value, re.ASCII) for value in passes.values())
        or not re.fullmatch(r'[!-~]+', token)
        or not re.fullmatch(r'https?://[\w.:-]+/[^@?#\s\\]+', remote)):
    sys.exit(1)
projection = Path('projection.json')
managed, listing = 'projection' in reply, 'names' in reply
if projection.is_symlink() or projection.exists() != managed or managed and listing:
    sys.exit(1)
if listing:
    job = reply['names']
    if (list(job) != ['format', 'limit', 'setup', 'files'] or type(job['format']) is not int or job['format'] != 3
            or type(job['limit']) is not int or not 0 < job['limit'] <= 3600
            or not isinstance(job['setup'], list) or not all(map(argv, job['setup']))
            or not isinstance(job['files'], list) or not job['files']):
        sys.exit(1)
    with open('names.json', 'xb') as out:
        out.write(compact(job))
if managed:
    data = read('projection.json')
    job, launch = data['job'], data['launch']
    shard = launch['shard']
    folder = job['folder']
    if (re.search(r'[\\:\0]', folder) or (folder and any(p in ('', '.', '..') for p in folder.removesuffix('/').split('/')))
            or not argv(job['command']) or not isinstance(job['setup'], list) or not all(map(argv, job['setup']))
            or not isinstance(shard['argv'], list) or not isinstance(shard['setup'], list) or 'excluded' in shard):
        sys.exit(1)
    fields = ['format', 'folder', 'limit', 'command', 'setup']
    if shard['recipe'] == 'history-junit-v1':
        fields.append('historyManifest')
        if (shard['command'] != 'history.py' or sys.platform != 'linux' or job['folder']
                or not re.fullmatch('[a-f0-9]{64}', job['historyManifest'])):
            sys.exit(1)
    elif shard['command'] == 'history.py':
        sys.exit(1)
    if 'group' in (shard['command'], job['command'][0]) or shard['recipe'] == 'group-v1' or 'steps' in shard:
        fields.append('steps')
        if (shard['command'] != 'group' or shard['recipe'] != 'group-v1' or shard['argv'] or shard['cwd']
                or job['steps'] != shard['steps'] or not covered(shard['steps'], shard['cases'])):
            sys.exit(1)
    if (json.dumps(data, allow_nan=False) != json.dumps(reply['projection'], allow_nan=False)
            or set(data) != {'job', 'launch'} or list(job) != fields
            or type(job['format']) is not int or job['format'] != 2 or type(job['limit']) is not int or not 0 < job['limit'] < 2**53
            or type(launch['expires']) is not int or launch['expires'] <= time.time_ns() // 1_000_000
            or not all(re.fullmatch('[a-f0-9]{64}', launch[k]) for k in ('bundle', 'prepared'))
            or job['command'] != [shard['command'], *shard['argv']] or job['folder'] != shard['cwd']
            or job['setup'] != [json.loads(step) for step in shard['setup']]):
        sys.exit(1)
# A dash stands for a pass that this run does not have, because bash would drop an empty field.
print(token, remote, 'managed' if managed else 'names' if listing else 'ordinary',
      *(passes.get(name, '-') for name in ('result', 'files', 'setup', 'start', 'receipt')), sep='\t', end='')
PY
}
# The pass and the number are only here until the code is asked for. A second place that opens the same pass has another
# number, and then nobody gets anything for this run. A lost answer is asked for again with the same number.
code=$(cat "$tmp/code-pass" 2> /dev/null) && rm -f -- "$tmp/code-pass" && [ ! -e "$tmp/code-pass" ] || { echo "no code for this run"; exit 1; }
number=$("$python" -I -B -c 'import secrets; print(secrets.token_urlsafe(32), end="")') && [ "${#number}" = 43 ] || { echo "no code for this run"; exit 1; }
# GitHub can take a moment to show that this job runs. That answers 425.
deadline=$(($(date +%s) + 60))
while :; do
  status=$(ask pass "$code" pass.json)
  case $status in 425|5??|000) ;; *) break ;; esac
  [ $(($(date +%s) + 5)) -lt "$deadline" ] || break
  sleep 5
done
unset code number
[ "$status" = 200 ] || { echo "no code for this run"; exit 1; }
"$python" -I -B "$trusted/launcher.py" --extract > /dev/null 2>&1 || { echo "no code for this run"; exit 1; }
fields=$(read_job extract 2> /dev/null) || { echo "no code for this run"; exit 1; }
rm -f -- pass.json || exit 1
IFS=$'\t' read -r pass remote route result_pass files_pass setup_pass start_pass receipt_pass < <(printf '%s\n' "$fields")
unset fields
(
  unset HOST
  GIT_TERMINAL_PROMPT=0 GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.extraHeader GIT_CONFIG_VALUE_0="Authorization: Bearer $pass" \
    git clone -q --no-checkout --depth 1 -c core.autocrlf=false -c core.longpaths=true "$remote" job || exit 1
  mkdir -p job/.git/info && printf '%s\n' '* -text -filter -ident -working-tree-encoding' > job/.git/info/attributes &&
    git -C job checkout -q --force HEAD
) > /dev/null 2>&1 || { echo "code not fetched"; exit 1; }
unset pass remote
rm -rf job/.git || exit 1
echo "code fetched"
if read_job "$route" > /dev/null 2>&1; then
  unset KIT_HISTORY KIT_HISTORY_MANIFEST_SHA256
  if [ "$route" = managed ]; then
    # The passes for Team go through a pipe. No file, argument or environment holds them.
    printf '{"setup":"%s","start":"%s","receipt":"%s"}' "$setup_pass" "$start_pass" "$receipt_pass" |
      "$python" -I -B "$trusted/launcher.py" job result.tar.gz > /dev/null 2>&1
  else
    child=(PATH="$PATH" HOME="$HOME")
    for key in LANG TMPDIR SYSTEMROOT SystemRoot TEMP TMP COMSPEC USERPROFILE LOCALAPPDATA APPDATA PATHEXT; do
      [ -z "${!key-}" ] || child+=("$key=${!key}")
    done
    [ "${GITHUB_ACTIONS-}" != true ] || child+=(GITHUB_ACTIONS=true)
    if [ "$route" = names ]; then
      [ -z "${ImageOS-}" ] || child+=("ImageOS=$ImageOS")
      env -i "${child[@]}" "$python" -I -B "$trusted/names.py" job result.tar.gz names.json > /dev/null 2>&1
    else
      env -i "${child[@]}" OC_PARTS=parts "$python" -I -B job/run.py job result.tar.gz > /dev/null 2>&1
    fi
  fi
fi
deadline=$(($(date +%s) + 900))
[ -s result.tar.gz ] || { echo "stopped without a result"; exit 1; }
parts > /dev/null 2>&1
send result result.tar.gz && { echo "result handed back"; exit 0; }
echo "result not handed back"
exit 1
