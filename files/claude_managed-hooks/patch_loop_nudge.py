#!/usr/bin/env python3
"""Nudge toward the design-and-advice skill's repeated-defects file when the git history of the file shows a run of growing fixes.

PreToolUse on Write/Edit. Counts, never guesses at the edit itself: the commits of this file in the last
14 days whose subject starts with a repairing verb. When each of the last two made the file at least ten lines
longer (added minus removed), the next one is the third of a run. Tells it once per session and file
(additionalContext, no denial). Any error -> exit 0.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile

DAYS, RUN, GROWTH = 14, 2, 10
REPAIR = re.compile(
    r"(?:[^:]*:\s*)?(Fix|Repair|Correct|Handle|Close|Stop|Prevent|Avoid|Cover|Accept|Allow|Reject|Catch|Guard|"
    r"Harden|Tighten|Restore|Recognize|Treat)\b"
)


def growing_fixes(path: str, now: str = "now") -> list[tuple[str, int]]:
    """Repairing commits of this file, newest first: (subject, lines added minus removed)."""
    out = subprocess.run(
        ["git", "log", f"--since={now} - {DAYS} days", f"--until={now}", "--numstat", "--format=@%s", "--", path],
        cwd=os.path.dirname(path) or ".",
        capture_output=True,
        text=True,
        timeout=5,
        check=True,
    ).stdout
    found: list[tuple[str, int]] = []
    subject = ""
    for line in out.splitlines():
        if line.startswith("@"):
            subject = line[1:]
        elif line.strip() and REPAIR.match(subject):
            added, removed, _ = line.split("\t", 2)
            if added != "-":
                found.append((subject, int(added) - int(removed)))
    return found


def message(path: str, fixes: list[tuple[str, int]]) -> str | None:
    if len(fixes) < RUN or any(net < GROWTH for _, net in fixes[:RUN]):
        return None
    listed = " / ".join(f"{subject} (+{net})" for subject, net in fixes[:3])
    return (
        f"[patch-loop] {os.path.basename(path)} は、直近 {DAYS} 日で {len(fixes)} 回直され、続けて行数が増えている: {listed}。"
        "次の修正を書く前に `design-and-advice` skill の repeated-defects.md (/etc/claude-code/skills/design-and-advice/repeated-defects.md) を Read し、合図を数えてから、直すか設計を替えるかを決める。"
    )


def main() -> int:
    payload = json.load(sys.stdin)
    path = os.path.realpath((payload.get("tool_input") or {}).get("file_path") or "")
    if payload.get("tool_name") not in ("Write", "Edit") or not os.path.isfile(path):
        return 0
    seen = os.path.join(tempfile.gettempdir(), f"patch-loop-{os.getuid()}-{payload.get('session_id', '')}")
    if os.path.exists(seen) and path in open(seen).read().splitlines():
        return 0
    text = message(path, growing_fixes(path))
    if text:
        with open(seen, "a") as f:
            f.write(path + "\n")
        out = {"hookEventName": "PreToolUse", "additionalContext": text}
        print(json.dumps({"hookSpecificOutput": out}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)
