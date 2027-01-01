#!/usr/bin/env python3
"""PreToolUse(Bash) hook: keep the user's nickname and personal identity out of what a commit records.

No nickname is written here: they are read at run time from the `## user の名称` section of the
personal guidance files. The commit message is also checked for the target repo's git identity.

Exit:
  0: not `git commit`, nothing found, or any parse / git error
  2: a nickname or identity in the message, or a nickname in a file the commit would record
"""

from __future__ import annotations

import itertools
import json
import os
import re
import shlex
import sys
from collections.abc import Iterable

import deny_drafts_commit as drafts
from check_dangling_refs import run_git

GUIDANCE_FILES = ("~/.claude/CLAUDE.md", "~/.codex/AGENTS.md")
SECTION_HEADING = "## user の名称"
NICKNAME = re.compile(r"(?:[A-Z]\.){2,}")
TOOLS = frozenset({"Bash", "exec_command", "shell_command"})
SHELLS = frozenset({"bash", "sh", "zsh", "dash"})
MAX_FILE_BYTES = 2_000_000
MAX_LISTED = 20

QUOTED = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'')
COMMIT = re.compile(r"\bgit\b(?:\s+-{1,2}\S+(?:[ =]\S+)?)*\s+commit\b(?![\w.-])")
# one shell word, quoted parts included
WORD = r"""(?:"(?:\\.|[^"\\])*"|'[^']*'|\\.|[^\s"'\\;&|<>])*"""
# what git itself records about who commits, and the -C path: none of it is message text
IDENTITY = re.compile(
    r"(?<!\S)(?:GIT_(?:AUTHOR|COMMITTER)_(?:NAME|EMAIL)=|--author(?:=|\s+)|-C\s+"
    r"""|-c\s+(?=["']?user\.(?:name|email)=))""" + WORD
)
MESSAGE_FILE = re.compile(r"(?:-[A-Za-z]*?F|--file(?:=|$))(.*)")
TRAILER = re.compile(
    r"""(?im)(?:^|(?<=["'])|(?<=\\n))[ \t]*(?:co-authored-by|signed-off-by):"""
    r"""(?:[^\n<>"]*<[^<>\n]*>|[^\n"']*)"""
)


def _matcher(words: Iterable[str]) -> re.Pattern | None:
    """Any of the words, unless an ASCII letter continues it; a nickname may drop its last period."""
    alternatives = [
        re.escape(w[:-1]) + r"(?:\.(?![A-Za-z])|(?![A-Za-z.]))"
        if NICKNAME.fullmatch(w)
        else re.escape(w) + r"(?![A-Za-z])"
        for w in sorted(words, key=len, reverse=True)
        if w  # an empty word would match everything
    ]
    if not alternatives:
        return None
    return re.compile(r"(?<![A-Za-z])(?:%s)" % "|".join(alternatives))


def _lines(text: str):
    """(line, whether it belongs to the name section) for every line of text."""
    inside = False
    for line in text.split("\n"):
        if line.startswith("## "):
            inside = line.rstrip() == SECTION_HEADING
        yield line, inside


def nickname_matcher() -> re.Pattern | None:
    """Matcher for the nicknames the personal guidance defines; None when it defines none."""
    names: set[str] = set()
    for path in GUIDANCE_FILES:
        try:
            with open(
                os.path.expanduser(path), encoding="utf-8", errors="replace"
            ) as f:
                text = f.read(MAX_FILE_BYTES)
        except OSError:
            continue
        for line, in_section in _lines(text):
            if in_section:
                names.update(NICKNAME.findall(line))
    return _matcher(names)


def _identity_matcher(repo: str) -> re.Pattern | None:
    values = []
    for key in ("user.name", "user.email"):
        proc = run_git(repo, "config", key)
        if proc is not None and proc.returncode == 0:
            values.append(proc.stdout.strip())
    return _matcher(values)


def _command(payload: object) -> tuple[str, str] | None:
    """(shell command, cwd) of a Claude Code or Codex shell call."""
    if not isinstance(payload, dict):
        return None
    tool_input = payload.get("tool_input")
    tool = str(payload.get("tool_name")).rsplit(".", 1)[-1]
    if tool not in TOOLS or not isinstance(tool_input, dict):
        return None
    command = tool_input.get("cmd") or tool_input.get("command")
    if isinstance(command, list):
        # `bash -lc SCRIPT` carries the script; any other argv is requoted into one command
        if len(command) > 2 and os.path.basename(command[0]) in SHELLS:
            command = command[2]
        else:
            command = shlex.join(command)
    if not isinstance(command, str):
        return None
    cwd = tool_input.get("workdir") or payload.get("cwd")
    return command, cwd if isinstance(cwd, str) else os.getcwd()


def _message_file(repo: str, args: list[str]) -> str:
    """Text of the file given with `-F` / `--file`; empty without one."""
    for arg, following in zip(args, [*args[1:], ""], strict=True):
        if option := MESSAGE_FILE.fullmatch(arg):
            path = os.path.join(repo, option.group(1) or following)
            return _read_text(path) or ""
    return ""


def _commits(command: str, cwd: str) -> list[tuple[str, list[str], str]]:
    """(repo, pathspecs after `--`, message file text) of each `git commit`; the cwd alone when the form is unknown."""
    found = []
    try:
        for argv in drafts.git_invocations(command):
            argv = [os.path.expanduser(os.path.expandvars(a)) for a in argv]
            repo, subcommand, args = drafts.split_global(argv, cwd)
            if subcommand == "commit":
                specs = args[args.index("--") + 1 :] if "--" in args else []
                # a redirection ends the pathspecs: git fails on a target outside the repo
                specs = itertools.takewhile(
                    lambda a: "<" not in a and ">" not in a, specs
                )
                found.append((repo, list(specs), _message_file(repo, args)))
    except ValueError:
        pass
    return found or [(cwd, [], "")]


def _read_text(path: str) -> str | None:
    """Leading part of a regular, non-binary file; None for anything else."""
    if os.path.islink(path) or not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as f:
            data = f.read(MAX_FILE_BYTES)
    except OSError:
        return None
    return None if b"\0" in data else data.decode("utf-8", errors="replace")


def _file_hits(repo: str, specs: list[str], nickname: re.Pattern) -> list[str]:
    """`path:line: word` for each nickname line of the changed files, outside the name section."""
    top = drafts.toplevel(repo)
    if top is None:
        return []
    head = run_git(top, "rev-parse", "--verify", "-q", "HEAD")
    base = "HEAD" if head is not None and head.returncode == 0 else "--cached"
    diff = ("diff", "--no-renames", "--diff-filter=d", "--name-only", "-z", base)
    proc = run_git(repo, *diff, "--", *specs)
    if proc is None or proc.returncode != 0:
        return []
    hits = []
    for name in filter(None, proc.stdout.split("\0")):
        text = _read_text(os.path.join(top, name))
        if text is None:
            continue
        hits += [
            f"{name}:{number}: {found.group(0)}"
            for number, (line, in_section) in enumerate(_lines(text), 1)
            if not in_section and (found := nickname.search(line))
        ]
    return hits


def _deny_text(in_message: set[str], in_files: list[str]) -> str:
    lines = ["deny-names-in-commit: コミットに残せない呼称・個人名があります。", ""]
    if in_message:
        lines += ["コミット本文:", *(f"  - {w}" for w in sorted(in_message)), ""]
    if in_files:
        lines += ["ファイル:", *(f"  - {hit}" for hit in in_files[:MAX_LISTED])]
        if len(in_files) > MAX_LISTED:
            lines.append(f"  - 他 {len(in_files) - MAX_LISTED} 件")
        lines.append("")
    lines += [
        "直し方: 該当箇所を「ユーザー」と書き直してから git commit を再実行してください。",
        "author / committer は git の設定が決めるので、 名前やメールアドレスを書く必要はありません。",
        "この hook はファイルも index も変更していません。",
    ]
    return "\n".join(lines) + "\n"


def run(payload: object) -> int:
    parsed = _command(payload)
    if parsed is None:
        return 0
    command, cwd = parsed
    executable = drafts.HEREDOC.sub(lambda m: "_" + m.group(2), command)
    if not COMMIT.search(QUOTED.sub("_", executable)):
        return 0
    nickname = nickname_matcher()
    command_text = IDENTITY.sub(" ", command)
    in_message: set[str] = set()
    in_files: list[str] = []
    for repo, specs, file_text in _commits(command, cwd):
        message = TRAILER.sub("", command_text + "\n" + file_text)
        for matcher in (nickname, _identity_matcher(repo)):
            if matcher:
                in_message.update(matcher.findall(message))
        if nickname:
            in_files += _file_hits(repo, specs, nickname)
    if not in_message and not in_files:
        return 0
    sys.stderr.write(_deny_text(in_message, in_files))
    return 2


def main() -> int:
    try:
        return run(json.loads(sys.stdin.read() or "{}"))
    except Exception:
        return 0


if __name__ == "__main__":
    sys.exit(main())
