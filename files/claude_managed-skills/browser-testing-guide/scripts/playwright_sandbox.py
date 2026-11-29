#!/usr/bin/env python3
"""Run playwright-cli inside an agent sandbox, optionally holding the call so the browser outlives it."""

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.parse

REFUSED = {
    "kill-all": "他の作業のブラウザーまで止める",
    "close-all": "同じ作業ディレクトリの他の作業のセッションまで閉じる",
}


def main() -> int:
    hold = "--hold" in sys.argv[1:]
    args = [a for a in sys.argv[1:] if a != "--hold"]
    command, session, words = None, "default", iter(args)
    for word in words:
        if word in ("-s", "--session"):
            session = next(words, session)
        elif word.startswith(("-s=", "--session=")):
            session = word.split("=", 1)[1]
        elif not word.startswith("-") and command is None:
            command = word
    if command in REFUSED:
        print(
            f"{command} は{REFUSED[command]}ので使わない。`-s={session} close` で閉じる",
            file=sys.stderr,
        )
        return 2
    if hold and command not in ("open", "attach"):
        print("--hold は open か attach にだけ付ける", file=sys.stderr)
        return 2
    if not os.access(
        os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), os.W_OK
    ):
        os.environ["XDG_CACHE_HOME"] = os.path.join(
            tempfile.gettempdir(), "playwright-cli-cache"
        )
    if command not in ("open", "attach"):
        return subprocess.run(["playwright-cli", *args], check=False).returncode

    options = {}
    # Root-owned files show up under another uid here, so Chrome's SUID helper aborts at start.
    if os.stat("/").st_uid != 0:
        options["chromiumSandbox"] = False
    proxy = urllib.parse.urlsplit(
        os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or ""
    )
    if proxy.username:
        options["proxy"] = {
            "server": f"{proxy.scheme}://{proxy.netloc.rpartition('@')[2]}",
            "username": urllib.parse.unquote(proxy.username),
            "password": urllib.parse.unquote(proxy.password or ""),
            # Without loopback in the bypass list, Playwright sends local dev servers to the proxy too.
            "bypass": os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or "",
        }
    # The config may carry the proxy password, so it lives only until the browser has started.
    fd, config = tempfile.mkstemp(prefix="playwright-sandbox-", suffix=".json")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump({"browser": {"launchOptions": options}}, f)
        at = args.index(command) + 1
        rc = subprocess.run(
            ["playwright-cli", *args[:at], f"--config={config}", *args[at:]],
            check=False,
        ).returncode
    finally:
        os.unlink(config)
    if rc != 0 or not hold:
        return rc
    print(f"保持中: 別の呼び出しから -s={session} で操作し、close で終える", flush=True)
    while True:
        listing = subprocess.run(
            ["playwright-cli", "list"], capture_output=True, text=True, check=False
        )
        if listing.returncode != 0:
            print(
                f"playwright-cli list rc={listing.returncode}: {listing.stderr.strip()}",
                file=sys.stderr,
            )
            return listing.returncode
        if f"- {session}:" not in listing.stdout.splitlines():
            return 0
        time.sleep(5)


if __name__ == "__main__":
    sys.exit(main())
