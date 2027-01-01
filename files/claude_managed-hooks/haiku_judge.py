"""Ask Haiku one OK / NG question on behalf of a hook; imported, never run."""

import json
import os
import subprocess


class JudgeError(Exception):
    """Why no verdict came back, in words that hold neither the instructions nor the material."""


def describe(error: Exception) -> str:
    """One line for a hook to show about its own failure."""
    if isinstance(error, JudgeError):
        return str(error)
    # the messages of these two errors would carry the whole command line
    if isinstance(error, subprocess.TimeoutExpired):
        return f"{error.cmd[0]} が時間切れ"
    if isinstance(error, subprocess.CalledProcessError):
        return f"{error.cmd[0]} が終了コード {error.returncode} で失敗"
    return f"{type(error).__name__}: {error}".splitlines()[0]


def ask(system: str, material: str, timeout: float) -> tuple[str, dict]:
    """The verdict and the whole JSON reply, for a caller that also needs the cost."""
    try:
        # each flag stays on the line of its value
        # fmt: off
        answer = subprocess.run(
            ["claude", "-p", "--model", "haiku", "--effort", "low", "--safe-mode", "--tools", "",
             "--strict-mcp-config", "--no-session-persistence", "--output-format", "json", "--system-prompt", system],
            input=material,
            capture_output=True, text=True, timeout=timeout, check=True, cwd="/", env={**os.environ, "CLAUDE_HOOK_CHILD": "1"},
        )
        # fmt: on
        reply = json.loads(answer.stdout)
        verdict = reply["result"].strip()
        if verdict != "OK" and not verdict.startswith("NG"):
            raise ValueError("答えが OK でも NG でもない")
    except Exception as error:
        raise JudgeError(describe(error)) from None
    return verdict, reply


def judge(system: str, material: str, timeout: float) -> str:
    """Haiku's reply: `OK`, or text that starts with `NG`."""
    return ask(system, material, timeout)[0]
