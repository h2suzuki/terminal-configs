#!/usr/bin/env python3
"""Shim installed as git, gh, sudo, ...: hand argv, cwd and stdio to the lsh broker."""

import json
import os
import signal
import socket
import sys

KEEP_ENV = ("HOME", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TZ", "USER", "LOGNAME", "GIT_PAGER", "PAGER",
            "NO_COLOR", "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")


def main() -> int:
    prog = os.path.basename(sys.argv[0])
    sock_path = os.environ.get("LSH_SOCK")
    if not sock_path:
        sys.stderr.write(f"[lsh] {prog}: broker が見つからない（LSH_SOCK が消えている）。この呼び出しは host で実行できない\n")
        return 126
    req = {"argv": [prog, *sys.argv[1:]], "cwd": os.getcwd(),
           "env": {k: os.environ[k] for k in KEEP_ENV if k in os.environ}}
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(sock_path)
    socket.send_fds(s, [(json.dumps(req) + "\n").encode()], [0, 1, 2])
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    data = b""
    while not data.endswith(b"\n"):
        chunk = s.recv(4096)
        if not chunk:
            break
        data += chunk
    return int(json.loads(data or b'{"exit": 125}')["exit"])


if __name__ == "__main__":
    sys.exit(main())
