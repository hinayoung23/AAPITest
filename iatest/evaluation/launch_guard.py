"""Wait for durable parent registration before executing an external runner.

This file runs by absolute path using only the standard library. It deliberately
does not read ahead from stdin: the target owns all bytes after the activation.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time


def main():
    deadline, token, *argv = sys.argv[1:]
    remaining = float(deadline) - time.time()
    if remaining <= 0 or not argv:
        return 125
    timer = threading.Timer(remaining, lambda: os._exit(125))
    timer.daemon = True
    timer.start()
    expected = (token + '\n').encode('ascii')
    received = bytearray()
    while len(received) < len(expected):
        part = os.read(0, 1)
        if not part:
            return 125
        received.extend(part)
    if received != expected or time.time() >= float(deadline):
        return 125
    timer.cancel()
    if os.name == 'nt':
        # Keep the registered supervisor alive for taskkill /T on Windows.
        return subprocess.call(argv, stdin=sys.stdin, stdout=sys.stdout, stderr=sys.stderr)
    os.execvpe(argv[0], argv, os.environ)


if __name__ == '__main__':
    raise SystemExit(main())
