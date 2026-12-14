"""Publish a CLI exit receipt independently of the web worker's lifetime.

The console writes the request inside its private job directory. No request is
accepted from HTTP, and neither arguments nor output may contain credentials.
A missing receipt is uncertainty, never permission to replay a remote write.
"""
import json
from pathlib import Path
import subprocess
import sys
from state import atomic_json, utc_now


def main():
    request, receipt = map(Path, sys.argv[1:3])
    data = json.loads(request.read_text())
    try:
        result = subprocess.run(data['argv'], capture_output=True, text=True, timeout=86400)
        value = {'returncode': result.returncode, 'stdout': result.stdout[-16384:],
                 'stderr': result.stderr[-4096:], 'finished_at': utc_now()}
    except Exception as error:
        value = {'returncode': None, 'uncertain': True, 'stderr': str(error), 'finished_at': utc_now()}
    atomic_json(receipt, value)


if __name__ == '__main__':
    main()
