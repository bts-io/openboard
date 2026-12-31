"""GitHub checkout entry. Never import code from the uploaded job to obtain a permit."""
import hashlib
import json
from http.client import HTTPException
import os
from pathlib import Path
import platform
import sys
import time
from urllib.error import HTTPError
from urllib.request import build_opener, HTTPRedirectHandler, Request

# Seconds before each try to deliver an event. A short outage of the coordinator should not cost the result.
PAUSES = (0, 2, 10)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def poster(passes):
    """Each event goes with the pass for its own phase. They came with the code, before anything foreign could run."""
    def post(phase, body):
        url = os.environ['HOST'].rstrip('/') + '/tests/job/' + phase
        if not url.startswith('https://'):
            return False
        with build_opener(NoRedirect()).open(Request(url, data=json.dumps(body, allow_nan=False).encode(), headers={
            'Authorization': 'Bearer ' + passes[phase], 'Content-Type': 'application/json',
        }), timeout=60) as reply:
            return reply.status == 200 and json.load(reply).get('ok') is True
    return post


def profile():
    """The machine. A listing run measures the same before any foreign code runs."""
    return hashlib.sha256(json.dumps([sys.platform, platform.machine(), os.environ['ImageOS']]).encode()).hexdigest()


def launch(root, result, projection, runner, send):
    job = json.loads((root / 'job.json').read_bytes())
    permit = projection.get('launch')
    if not permit or job.get('format') != 2 or job != projection.get('job'):
        raise ValueError('Missing or changed Team job.')
    measured = None

    def authorize(phase, system, bundle, shard):
        nonlocal measured
        if phase not in ('setup', 'start') or shard != permit['shard']:
            return False
        measured = {'os': system, 'bundle': bundle, 'profile': profile()}
        try:
            return send(phase, measured) is True
        except (OSError, HTTPException, ValueError, KeyError):
            return False

    def record(event):
        if measured:
            body = {**measured, 'event': event}
            for pause in PAUSES:
                if pause:
                    time.sleep(pause)
                try:
                    if send('receipt', body) is True:
                        return
                    break
                except HTTPError as error:
                    with error:
                        if error.code < 500:
                            break
                        try:
                            reply = json.loads(error.read(4096))
                        except (OSError, HTTPException, ValueError, RecursionError):
                            continue
                        # The coordinator maps transport exceptions to 503 unavailable.
                        if isinstance(reply, dict) and reply.get('error') not in (None, 'unavailable'):
                            break
                except (OSError, HTTPException, ValueError, KeyError):
                    continue
        raise OSError('Team did not confirm the observation.')

    runner.main(root, result, launch=permit, authorize=authorize, record=record)


if __name__ == '__main__':
    # test.sh supplies the signed pass response before cloning any untrusted files.
    if sys.argv[1:] == ['--extract']:
        reply = json.loads(Path('pass.json').read_bytes())
        if 'projection' in reply:
            with Path('projection.json').open('x', encoding='utf-8') as out:
                json.dump(reply['projection'], out, allow_nan=False)
        sys.exit(0)
    if len(sys.argv) != 3:
        sys.exit(2)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import run
    try:
        # Read to its end, so that nothing started later finds a pass in the pipe.
        passes = json.loads(sys.stdin.read())
        launch(Path(sys.argv[1]), Path(sys.argv[2]), json.loads(Path('projection.json').read_bytes()), run, poster(passes))
    except (OSError, ValueError, KeyError):
        sys.exit(77)
