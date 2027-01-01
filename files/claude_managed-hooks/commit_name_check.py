#!/usr/bin/env python3
"""PreToolUse(Bash) hook: Haiku reads a commit's message and changes, and stops one that names the user.

Nothing is looked up: what counts as a name is judged from the text alone.

Exit:
  0: not a `git commit`, no name found, or the check could not be done (additionalContext says why)
  2: the message or an added line names the user
"""

import json
import os
import re
import subprocess
import sys

import haiku_judge

COMMIT = re.compile(r"\bgit\b[^\n;|&]*\scommit(?![-\w./])")
DIFF_LIMIT = 60000  # characters; keeps Haiku 5.5 under its 100K-token price step
SYSTEM = """You check one `git commit` before it runs. You get the shell command, which holds the commit message, and the uncommitted changes of the repository. When the command names paths after `--`, only those files are committed.

Judge from the wording itself. The answer is NG when the commit message or an added line (`+`) points to the person who instructs the assistant by a real name, a nickname, initials or a personal email address. Commit text should call that person "the user" (ユーザー).
Everything else is OK, including people who are the subject of the content, authors cited as a source, products, companies and models, account names inside URLs and paths, author and committer fields, a license's copyright line, and a line that defines how to address the user ("call the user X", 対話相手は X と呼ぶ), which has to hold the name.

Reply with one line: `OK`, or `NG: ` and where it is (message, or file and line) without repeating the name."""


def git(cwd, *args, check=True):
    return subprocess.run(
        ["git", "-C", cwd, *args],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=4,
        check=check,
    )


def changes(cwd, command):
    """The uncommitted diff and the untracked files the command names; empty outside a repository."""
    top = git(cwd, "rev-parse", "--show-toplevel", check=False).stdout.rstrip("\n")
    if not top:
        return ""
    head = git(top, "rev-parse", "-q", "--verify", "HEAD", check=False).returncode == 0
    text = git(
        top, "diff", "HEAD" if head else "--cached", "--no-color", "--no-ext-diff"
    ).stdout
    for name in git(top, "ls-files", "-o", "--exclude-standard", "-z").stdout.split(
        "\0"
    ):
        path = os.path.join(top, name)
        # a link is committed as its target path, so what it points at is never read
        if os.path.basename(name) not in command or os.path.islink(path):
            continue
        try:  # a nested repository is listed as a directory and fails here
            with open(path, "rb") as f:
                data = f.read(DIFF_LIMIT)
        except OSError:
            continue
        if b"\0" not in data:
            lines = data.decode("utf-8", "replace").splitlines(keepends=True)
            text += f"\nnew file {name}\n" + "".join("+" + line for line in lines)
    return text


def main() -> int:
    if os.environ.get("CLAUDE_HOOK_CHILD"):
        return 0
    try:
        payload = json.load(sys.stdin)
        tool_input = payload["tool_input"]
        command = tool_input.get("command") or tool_input.get("cmd") or ""
        if isinstance(command, list):
            command = " ".join(map(str, command))
        if not COMMIT.search(command.replace("\\\n", " ")):
            return 0
        cwd = os.path.join(
            payload.get("cwd") or os.getcwd(), tool_input.get("workdir") or ""
        )
    except (ValueError, KeyError, TypeError, AttributeError):
        return 0
    try:
        text = changes(cwd, command)
        material = f"<command>\n{command}\n</command>\n<changes>\n{text[:DIFF_LIMIT]}\n</changes>"
        verdict = haiku_judge.judge(SYSTEM, material, 40)
    except Exception as e:
        reason = haiku_judge.describe(e)
    else:
        if verdict != "OK":
            sys.stderr.write(
                f"commit-name-check: コミットに利用者の名前があります。場所: {verdict[2:].lstrip(' :：')}\n"
                "その箇所を「ユーザー」と書き直して、もう一度コミットしてください。hook はファイルを変更していません。\n"
            )
            return 2
        if len(text) <= DIFF_LIMIT:
            return 0
        reason = f"差分が長く、先頭の {DIFF_LIMIT} 字だけを見た"
    note = (
        f"commit-name-check: 名前の検査が最後までできなかった ({reason})。コミットは通すので、"
        "本文と差分に利用者の名前が無いか自分で確かめてください。"
    )
    output = {
        "hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": note}
    }
    sys.stdout.write(json.dumps(output, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
