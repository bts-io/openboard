#!/bin/bash
# Fetches the job that belongs to this run, runs it and hands the result back. Works with the bash 3.2 of macOS.
# Everybody can read this log, so it only says how far the run got. It never says whether a test passed.
set -uo pipefail
HOST=${HOST%/}
umask 077
tmp=$RUNNER_TEMP; ! command -v cygpath > /dev/null || tmp=$(cygpath -u "$tmp")
mkdir -p "$tmp/run" && cd "$tmp/run" || exit 1
ask() { # ask ROUTE FILE [curl options]: writes the answer to FILE and prints the HTTP status
  local what=$1 to=$2 status limit=300 identity=30; shift 2
  if [ "$what" != result ]; then
    limit=$((deadline - $(date +%s)))
    [ "$limit" -gt 0 ] || { echo 000; return; }
    [ "$limit" -ge 30 ] || identity=$limit
  fi
  printf 'header = "Authorization: bearer %s"\n' "$ACTIONS_ID_TOKEN_REQUEST_TOKEN" > id.conf
  curl -sSf --max-time "$identity" -K id.conf "$ACTIONS_ID_TOKEN_REQUEST_URL&audience=$HOST/tests/job/$what" 2> /dev/null |
    sed -nE 's/.*"value" *: *"([^"]+)".*/header = "Authorization: Bearer \1"/p' > job.conf
  if [ "$what" != result ]; then
    limit=$((deadline - $(date +%s)))
    [ "$limit" -le 300 ] || limit=300
  fi
  if [ "$limit" -gt 0 ] && [ -s job.conf ]; then
    status=$(curl -sS --max-time "$limit" -K job.conf -X POST -o "$to" -w '%{http_code}' "$@" "$HOST/tests/job/$what" 2> /dev/null)
  fi
  rm -f id.conf job.conf
  echo "${status:-000}"
}
send() {
  local try status
  for try in 1 2 3 4 5; do
    status=$(ask "$1" answer --data-binary "@$2")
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
field() { sed -nE "s/.*\"$1\" *: *\"([^\"]+)\".*/\1/p" pass.json; }
# This job can be faster than the note that ties its number to its code. That answers 425.
deadline=$(($(date +%s) + 60))
while :; do
  status=$(ask pass pass.json)
  case $status in 425|5??|000) ;; *) break ;; esac
  [ $(($(date +%s) + 5)) -lt "$deadline" ] || break
  sleep 5
done
[ "$status" = 200 ] || { echo "no code for this run"; exit 1; }
pass=$(field pass); remote=$(field remote); rm -f pass.json
[ -n "$pass" ] && [ -n "$remote" ] || { echo "no code for this run"; exit 1; }
GIT_TERMINAL_PROMPT=0 GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.extraHeader GIT_CONFIG_VALUE_0="Authorization: Bearer $pass" \
  git clone -q --no-checkout --depth 1 -c core.autocrlf=false -c core.longpaths=true "$remote" job > /dev/null 2>&1 || { echo "code not fetched"; exit 1; }
{
  mkdir -p job/.git/info && printf '%s\n' '* -text -filter -ident -working-tree-encoding' > job/.git/info/attributes &&
    git -C job checkout -q --force HEAD
} > /dev/null 2>&1 || { echo "code not fetched"; exit 1; }
pass=; remote=; rm -rf job/.git || exit 1
echo "code fetched"
python=$(command -v python3 || command -v python)
env -u ACTIONS_ID_TOKEN_REQUEST_TOKEN -u ACTIONS_ID_TOKEN_REQUEST_URL -u HOST -u RUNNER_TRACKING_ID \
  -u GITHUB_ENV -u GITHUB_PATH -u GITHUB_OUTPUT -u GITHUB_STATE -u GITHUB_STEP_SUMMARY \
  OC_PARTS=parts "$python" job/run.py job result.tar.gz > /dev/null 2>&1
deadline=$(($(date +%s) + 900))
[ -s result.tar.gz ] || { echo "stopped without a result"; exit 1; }
parts > /dev/null 2>&1
send result result.tar.gz && { echo "result handed back"; exit 0; }
echo "result not handed back"
exit 1
