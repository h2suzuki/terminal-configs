#!/usr/bin/env python3
"""
Sandbox excluded-command hook for Bash.

SessionStart proactively injects the live excludedCommands roster once per session.
PreToolUse denies, every time, an excluded command in a form that misses the match
and falls back into the sandbox: path prefix, sudo and other wrappers, `git -C`, cd,
an assignment, `command`. PostToolUseFailure and
PostToolUse (a failure hidden by `; echo` or a pipe) answer sandbox-looking
output with the live excludedCommands roster, so a wrong calling form is not
misread as a sandbox limit, nor git's config-lock error as a held lock. A failure on a
credential-protected path gets a stronger answer: being unable to read one back
is not evidence of running inside the sandbox. Before a call that runs on the host,
the empty mode-444 .git/config.lock a sandbox mask leaves behind is removed.

A Bash call reaches the host only when every command in it is excluded, so an
excluded command behind cd, an assignment, `command` or `git -C` is denied.

Exit:
  0: pass, or advise with hookSpecificOutput.additionalContext (roster, failure answers)
  2: an excluded command in a form that stays in the sandbox is blocked

Always exits 0 on any unexpected error (fail-open).
"""

from __future__ import annotations

import json
import os
import re
import stat
import sys
import tempfile
import time
import unittest
from unittest import mock

import sandbox_exclusions
from sandbox_exclusions import (
    GIT_SANDBOXED_OPTION,
    SAFE_ENV,
    bare_form,
    host_run,
    claim_once,
    credential_paths,
    glob_match,
    load_patterns,
    roster_text,
    sandbox_restricts_commands,
)

# sandbox 制限と見分けがつかない失敗症状 — 誤帰属が起きるのはここ。
SANDBOX_SYMPTOM = re.compile(
    r"Permission denied|Operation not permitted|Read-only file system|"
    r"Could not resolve host|Network is unreachable|Connection timed out|"
    r"Temporary failure in name resolution|Device or resource busy|"
    r"\bEACCES\b|\bEPERM\b|\bEBUSY\b",
    re.IGNORECASE,
)
# git の config 書込失敗行 — 行頭で照合し、ソースや教訓の本文を読んだだけの出力には反応しない。
CONFIG_LOCK_SYMPTOM = re.compile(
    r"^(?:error|fatal): could not lock config file (.+): [^:\n]+$",
    re.IGNORECASE | re.MULTILINE,
)
CONFIG_LOCK_LESSON = (
    "/var/lib/claude-rag-memory/claude-lessons-learned/project/"
    "github.com-h2suzuki-scorer/feedback_sandbox_mask_leaks_git_config_lock.md"
)
# bwrap が ro-bind 先として作る空ファイルの mode。git 自身の lock は書込可能で作られる。
MASK_LEFTOVER_MODE = 0o444
ASSIGNMENT = re.compile(r"^\w+=\S*$")
# 照合前に剥がされない wrapper — 内側が除外コマンドでも sandbox に落ちる。
# timeout / time / nice / nohup / stdbuf は剥がされる側 (実測) なので入れない。 env は option や代入付きの時だけ扱う。
WRAPPERS = frozenset({"sudo", "env", "npx", "bunx", "uvx"})
BARE_ENV_STOP = re.compile(r"^-|\w+=")
DIR_CHANGERS = frozenset({"cd", "pushd", "popd"})
SANDBOXED_WHY = {
    "assignment": "先頭に変数代入 (LANG・NODE_ENV など一部の既知変数を除く) がある",
    "cd": "`cd` / `pushd` / `popd` を含む",
    "command": "`command` を前置している",
    "git -C": "`git -C` / `-c` / `--git-dir` を使っている (anthropics/claude-code#95455)",
}
# 文面は意図的に冗長: 止めた理由と再実行の手順を両方書き下すため trim しない
DENY_TEMPLATE = (
    "sandbox-exclusion-guard: {subject} を block しました。{cause}"
    "sandbox 内では `.git/config` / `.git/worktrees` への書込みと network が失敗し、"
    "その失敗は sandbox の制限と取り違えやすいため、実行前に止めました。\n\n"
    "Retry: 除外コマンド `{normalized}` だけを、別の Bash 呼び出しの segment 先頭に裸名で置いてください。 "
    "host で走るのは呼び出し内の全 command が除外コマンドの時だけで、 "
    "`cd … &&`・先頭の変数代入・`command`・wrapper はどれも呼び出しを sandbox に残します。 "
    "git は Bash tool の cwd の repo に対して `git <サブコマンド>` で実行し、 "
    "`git -C` / `-c` / `--git-dir` は使いません。 "
    "同じ project 内の別 directory なら、先に単独の `cd <dir>` の Bash 呼び出しで移ってから git を裸名で実行します。 "
    "project 外の directory は harness が cwd を戻す "
    "(実測: `cd /var/lib/claude-rag-memory/claude-lessons-learned` の後に"
    "「Shell cwd was reset to <元の cwd>」) ので、 "
    "EnterWorktree でその repo の worktree に入るか、 その repo 自身の session で行ってください。\n"
    "hook 自身はファイルを変更していません。\n"
)
SEPARATOR = re.compile(r"&&|\|\||[;|&\n]")  # top-level 制御演算子のみ
COMMENT = re.compile(r"#.*$", re.MULTILINE)
# $(...)/`...` は host 化不能ゆえマスクして segment 対象外にする (F1)。
SUBST = re.compile(r"\$\([^()]*\)|`[^`]*`")
QUOTED = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'')
HEREDOC = re.compile(
    r"<<-?\s*['\"]?(\w+)['\"]?([^\n]*)\n[\s\S]*?^[ \t]*\1\b",
    re.MULTILINE,
)


def _strip_heredoc(m: re.Match) -> str:
    """Replace heredoc body with `_`, keeping trailing shell code on the opener line."""
    return "_" + m.group(2)


def _wrapped_command(tokens: list[str], patterns: list[str]) -> str:
    """Return the excluded command a wrapper runs, past the wrapper's own options."""
    for position, token in enumerate(tokens):
        if token.startswith("-") or ASSIGNMENT.match(token) or "/" in token:
            continue
        candidate = " ".join(tokens[position:])
        if any(glob_match(candidate, pattern) for pattern in patterns):
            return candidate
    return ""


def _classify(cmd: str, patterns: list[str]) -> tuple[str, str, str]:
    """Return block/warn/sandboxed/pass, the excluded invocation, and its reason."""
    scanned = HEREDOC.sub(_strip_heredoc, cmd)
    scanned = QUOTED.sub("_", scanned)
    scanned = SUBST.sub("_", scanned)
    scanned = COMMENT.sub("", scanned)
    warning: tuple[str, str, str] | None = None
    excluded, changed_dir = "", False
    for segment in SEPARATOR.split(scanned):
        tokens = segment.strip().split()
        assigned = False
        while tokens and ASSIGNMENT.match(tokens[0]):
            assigned = tokens.pop(0).split("=", 1)[0] not in SAFE_ENV or assigned
        if not tokens:
            continue
        if tokens[0] in DIR_CHANGERS:
            changed_dir = True
            continue
        # 裸の `env` は照合前に剥がされる (実測)。 option や代入付きの env は wrapper のまま扱う。
        if (
            tokens[0] == "env"
            and len(tokens) > 1
            and not BARE_ENV_STOP.match(tokens[1])
        ):
            tokens.pop(0)
        via_command = tokens[0] == "command" and len(tokens) > 1
        if via_command:
            tokens.pop(0)
        program = tokens[0]
        basename = os.path.basename(program)
        if basename in WRAPPERS:
            nested = _wrapped_command(tokens[1:], patterns)
            if nested:
                if basename == "sudo":
                    return "block", nested, "sudo"
                if warning is None:
                    warning = "warn", nested, basename
            continue
        normalized = " ".join([basename, *tokens[1:]])
        if not any(glob_match(normalized, pattern) for pattern in patterns):
            continue
        if "/" in program:
            return "block", normalized, "path prefix"
        git_option = len(tokens) > 1 and GIT_SANDBOXED_OPTION.match(tokens[1])
        reason = (
            "command"
            if via_command
            else "assignment"
            if assigned
            else "git -C"
            if basename == "git" and git_option
            else ""
        )
        if reason and warning is None:
            warning = "sandboxed", normalized, reason
        excluded = excluded or normalized
    if warning is None and changed_dir and excluded:
        warning = "sandboxed", excluded, "cd"
    return warning or ("pass", "", "")


def _emit(event: str, msg: str) -> None:
    output: dict[str, str] = {"hookEventName": event, "additionalContext": msg}
    sys.stdout.write(
        json.dumps({"hookSpecificOutput": output}, ensure_ascii=False) + "\n"
    )


def _roster_suffix(payload: dict, patterns: list[str]) -> str:
    """Append the roster only when this session has not been shown it yet."""
    if not claim_once(payload, "roster"):
        return ""
    return "\n" + roster_text(patterns)


def _indirect_mentions(cmd: str, patterns: list[str]) -> list[str]:
    """Return excluded commands reached through a form that misses the match."""
    heads = {bare_form(p).split()[0] for p in patterns if bare_form(p)}
    scanned = QUOTED.sub(" ", SUBST.sub(" ", HEREDOC.sub(_strip_heredoc, cmd)))
    found: list[str] = []
    for segment in SEPARATOR.split(COMMENT.sub("", scanned)):
        tokens = segment.split()
        while tokens and ASSIGNMENT.match(tokens[0]):
            tokens.pop(0)
        if not tokens:
            continue
        leader = os.path.basename(tokens[0])
        # 剥がされる wrapper と裸名の先頭呼びは一致する — 誤検知させない。
        if "/" in tokens[0]:
            candidates = [leader]
        elif leader == "env" and len(tokens) > 1 and not BARE_ENV_STOP.match(tokens[1]):
            continue
        elif leader in WRAPPERS:
            candidates = [os.path.basename(t) for t in tokens[1:]]
        else:
            continue
        found.extend(n for n in candidates if n in heads and n not in found)
    return found


def _lock_paths(config: str, cwd: object) -> list[str]:
    """Where the lock git names may be: relative to cwd, or in the repo around cwd (git -C runs elsewhere)."""
    base = cwd if isinstance(cwd, str) else ""
    paths = [os.path.normpath(os.path.join(base, config)) + ".lock"]
    try:
        dirs = _git_dirs(base) if base else []
    except OSError:
        dirs = []
    paths += [p for d in dirs if (p := os.path.join(d, "config.lock")) not in paths]
    return paths


def _remove_mask_leftover(lock: str) -> bool:
    """Delete a lock that only the sandbox mask leaves: git creates its own locks writable."""
    try:
        st = os.lstat(lock)
        if not (
            stat.S_ISREG(st.st_mode)
            and st.st_size == 0
            and stat.S_IMODE(st.st_mode) == MASK_LEFTOVER_MODE
        ):
            return False
        os.unlink(lock)
    except OSError:
        return False
    return True


def _git_dirs(cwd: str) -> list[str]:
    """The git dir holding the config of the repo around cwd, and its common dir for a worktree."""
    here = os.path.abspath(cwd)
    while not os.path.lexists(dotgit := os.path.join(here, ".git")):
        if (parent := os.path.dirname(here)) == here:
            return []
        here = parent
    gitdir = dotgit
    if os.path.isfile(dotgit):
        with open(dotgit, encoding="utf-8") as f:
            pointer = f.read().strip()
        if not pointer.startswith("gitdir:"):
            return []
        gitdir = os.path.join(here, pointer.removeprefix("gitdir:").strip())
    dirs = [gitdir]
    try:
        with open(os.path.join(gitdir, "commondir"), encoding="utf-8") as f:
            dirs.append(os.path.normpath(os.path.join(gitdir, f.read().strip())))
    except OSError:
        pass
    return dirs


def _clear_before_host_run(payload: dict) -> None:
    """Remove the mask leftover a sandboxed Bash left on the host before git runs there."""
    cwd = payload.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        return
    try:
        dirs = _git_dirs(cwd)
    except OSError:
        return
    removed = [
        lock
        for d in dirs
        if _remove_mask_leftover(lock := os.path.join(d, "config.lock"))
    ]
    if removed:
        output = {
            "hookEventName": "PreToolUse",
            "additionalContext": (
                f"sandbox が host に残した `{removed[0]}` (0 byte・mode 444、git の作るロックではない) を"
                "この hook が削除した。コマンドはそのまま実行される。"
            ),
        }
        sys.stdout.write(
            json.dumps({"hookSpecificOutput": output}, ensure_ascii=False) + "\n"
        )


def _host_lock_message(locks: list[str]) -> str:
    """Answer a config-lock failure outside the sandbox with what the host really holds."""
    if removed := next((p for p in locks if _remove_mask_leftover(p)), ""):
        return (
            f"sandbox が host に残した `{removed}` (0 byte・mode 444) で git が失敗したので、"
            "この hook が削除した。sandbox 内の Bash を挟まずに、失敗したコマンドをすぐ再実行する。"
            f"\n教訓: {CONFIG_LOCK_LESSON}"
        )
    lock = next((p for p in locks if os.path.lexists(p)), "")
    if not lock:
        return (
            "sandbox の外で git が config のロックに失敗したが、この hook が host で確かめた "
            + "、".join(f"`{p}`" for p in locks)
            + " には無い。コマンドが別の repo を操作したなら、その repo の `.git/config.lock` を確かめ、"
            "無ければそのまま再実行する。"
            f"\n教訓: {CONFIG_LOCK_LESSON}"
        )
    st = os.lstat(lock)
    mtime = time.strftime("%H:%M:%S", time.localtime(st.st_mtime))
    # 文面は意図的に冗長: 確認済みの事実と、ユーザーに尋ねず片付ける手順を両方書き下すため trim しない
    return (
        f"sandbox の外で走ったコマンドが `{lock}` のロックに失敗した。これは sandbox の覆いではなく、"
        f"host に実在するファイルである (この hook が host で確認: {st.st_size} byte、"
        f"mode {stat.S_IMODE(st.st_mode):o}、mtime {mtime})。"
        " `fuser` / `lsof` と、同じ repo で作業中の隣 session の有無で保持者を確かめる。"
        "保持者が居なければ残骸なので、削除してよいかをユーザーに尋ねずに自分で削除し、"
        "sandbox 内の Bash を挟まずに失敗したコマンドをすぐ再実行する。"
        "作業中の session が居るなら、その session に確かめる。"
        f"\n教訓: {CONFIG_LOCK_LESSON}"
    )


def _handle_failure(payload: dict, patterns: list[str], cmd: str) -> int:
    """Answer a sandbox-looking Bash result, failed or masked by `; echo` / a pipe, before misattribution."""
    response = payload.get("tool_response") or {}
    if isinstance(response, str):
        response = {"output": response}
    if not isinstance(response, dict):
        return 0
    output = "\n".join(
        value
        for key in ("output", "stdout", "stderr", "error", "message", "tool_result")
        if isinstance(value := response.get(key), str)
    )
    if isinstance(payload.get("error"), str):
        output += "\n" + payload["error"]
    lock = CONFIG_LOCK_SYMPTOM.search(output)
    if not lock and not SANDBOX_SYMPTOM.search(output):
        return 0
    touched = [p for p in credential_paths() if p in cmd or p in output]
    # config-lock failures are answered every time, on the host or in the sandbox
    if lock and host_run(cmd, patterns):
        message = _host_lock_message(_lock_paths(lock.group(1), payload.get("cwd")))
    elif lock:
        # 文面は意図的に冗長: 「ロックされている」という誤読を、事実と次の行動で置き換えるため trim しない
        message = (
            "`could not lock config file` だけでは、誰かが `.git/config` をロックしている証拠になりません。"
            " sandbox は `.git/config` を書かせないために `.git/config.lock` へ `/dev/null` を"
            "読み取り専用で被せており、sandbox 内の git はほぼ必ずこのエラーになります。"
            " 本物のロックがあっても、sandbox 内からは見分けられません。"
            " まず git を正しく実行します (除外コマンドの git を Bash 呼び出しの先頭に裸名で置き、"
            "sandbox の外で走らせる)。 それでも同じエラーが出たら、host に `.git/config.lock` が実在します。"
            " その場合も、隣の session が居ないか、その repo で作業していないなら残骸なので、"
            "自分で消して続けます。 作業中の session が居るなら、その session に確かめてから扱います。"
            f"\n教訓: {CONFIG_LOCK_LESSON}"
        )
    elif touched:
        if not claim_once(payload, "failure-credential"):
            return 0
        message = (
            f"credential 保護 path (`{touched[0]}`) への操作が失敗しました。 これは "
            "sandbox の credential 保護による遮断で、 excludedCommands とは別の層です。\n"
            "**読み書きできないことは「今 sandbox 内で動いている」証拠になりません。** "
            "書き込んだ値を読み返せない事実から実行環境を推論しないでください。 同じ file "
            "でも、 一覧にある除外コマンド経由なら読めます (例: 認証情報を直接 cat すると "
            "拒否されるが、 対応する CLI を裸名で呼べば読める)。"
        )
    elif (verdict := _classify(cmd, patterns))[0] == "sandboxed":
        _, normalized, reason = verdict
        # 文面は意図的に冗長: 誤帰属の訂正と再実行の手順を両方書き下すため trim しない
        message = (
            f"この Bash 呼び出しは{SANDBOXED_WHY[reason]}ため、除外コマンド `{normalized}` を"
            "含んでいても sandbox 内で走りました。 この失敗は sandbox の制限ではなく、"
            "呼び方が原因です。 `git -C`・`cd`・先頭の変数代入・`command` を外し、作業 directory は "
            "Bash tool の cwd か、サブコマンドが受け付ける絶対 path 引数で指定して、"
            "除外コマンドだけを裸名で並べた別の Bash 呼び出しとして再実行してください。 "
            "この再実行より前に、コマンドをユーザーに渡さず、sandbox のせいと結論づけないでください。"
        )
    elif mentioned := _indirect_mentions(cmd, patterns):
        if not claim_once(payload, "failure-indirect"):
            return 0
        message = (
            f"失敗した command は除外コマンド {', '.join(f'`{m}`' for m in mentioned)} を "
            "segment 先頭以外で呼んでいます。 この形は除外に一致せず sandbox 内で走るため、"
            "この失敗は sandbox の制限ではなく呼び方が原因の可能性が高いです。"
        )
    else:
        if not claim_once(payload, "failure-generic"):
            return 0
        message = (
            "sandbox 制限と区別できない症状で Bash が失敗しました。 sandbox のせいと"
            "結論づける前に、 同じ作業を除外コマンドで行えないかを確認してください。"
        )
    _emit(
        payload.get("hook_event_name") or "PostToolUseFailure",
        message + _roster_suffix(payload, patterns),
    )
    return 0


def _run(payload: object, patterns: list[str] | None = None) -> int:
    if not isinstance(payload, dict):
        return 0
    patterns = load_patterns() if patterns is None else patterns
    event = payload.get("hook_event_name")
    if event == "SessionStart":
        if os.environ.get("CLAUDE_HOOK_CHILD"):
            return 0  # a one-off session spawned by another hook runs no session hooks
        if not claim_once(payload, "session-start-roster"):
            return 0
        _emit("SessionStart", roster_text(patterns))
        return 0
    if payload.get("tool_name") != "Bash":
        return 0
    tool_input = payload.get("tool_input") or {}
    if not isinstance(tool_input, dict):
        return 0
    cmd = tool_input.get("command") or ""
    if not isinstance(cmd, str):
        return 0
    if event in ("PostToolUseFailure", "PostToolUse"):
        return _handle_failure(payload, patterns, cmd)
    decision, normalized, reason = _classify(cmd, patterns)
    if decision == "pass":
        if host_run(cmd, patterns):
            _clear_before_host_run(payload)
        return 0
    if decision == "sandboxed":
        sys.stderr.write(
            DENY_TEMPLATE.format(
                subject=f"excluded command `{normalized}`",
                cause=f"この Bash 呼び出しは{SANDBOXED_WHY[reason]}ため、除外に一致せず sandbox 内で走ります。 ",
                normalized=normalized,
            )
        )
        return 2
    if decision == "warn":
        sys.stderr.write(
            DENY_TEMPLATE.format(
                subject=f"`{reason}` 経由の excluded command `{normalized}`",
                cause="wrapper は照合前に剥がされないため、この形は除外に一致せず sandbox 内で走ります。 ",
                normalized=normalized,
            )
        )
        return 2
    if reason == "sudo":
        detail = "`sudo` 前置は除外に一致せず、sandbox 内では権限昇格もできません"
    else:
        detail = "path 前置は除外に一致せず sandbox 内実行に落ちます"
    sys.stderr.write(
        f"sandbox-exclusion-guard: excluded command `{normalized}` を block しました。"
        f"{detail}。\n\n"
        f"Retry: `{normalized}` を segment 先頭に裸名で置いてください。 "
        "host で走るのは呼び出し内の全 command が除外コマンドの時だけで、 "
        "`cd x && <裸名> ...` や `FOO=1 <裸名> ...` は sandbox に残ります。\n"
    )
    return 2


def main() -> int:
    try:
        # 制限が無いなら何も読まず即 no-op — 空の roster は無効化の証拠ではない。
        if not sandbox_restricts_commands():
            return 0
        payload = json.loads(sys.stdin.read() or "{}")
        return _run(payload)
    except Exception:
        return 0


class GateTest(unittest.TestCase):
    """Detection matrix / mtime cache / executable bit. Run: python3 -m unittest sandbox_exclusion_guard"""

    PATTERNS = [
        "git *",
        "dsa_launcher *",
        "dsa *",
        "cargo test *",
        "node *codex-companion.mjs*",
    ]
    BLOCK = (
        "/usr/bin/git push",
        "tools/dsa_launcher restart db",
        "cd x && /usr/bin/git push",
        "sudo git push",
        "sudo dsa_launcher restart db",
        "sudo -u deploy git push",
        "VAR=x git push && /usr/bin/git push",
    )
    # 照合前に剥がされない wrapper — (呼び出し, wrapper, 正規化した除外コマンド)。
    WARN = (
        ("env FOO=1 dsa foo", "env", "dsa foo"),
        ("npx dsa foo", "npx", "dsa foo"),
        ("env -i git push", "env", "git push"),
    )
    # 除外に一致するが sandbox に残る形 — 毎回 block する。 (呼び出し, 理由, 正規化した除外コマンド)
    SANDBOXED = (
        ("VAR=val git push", "assignment", "git push"),
        ("FOO=1 BAR=2 dsa foo", "assignment", "dsa foo"),
        ("FOO=1 git push", "assignment", "git push"),
        ("cd app && git push", "cd", "git push"),
        ("pushd app && git push", "cd", "git push"),
        ("git push && popd", "cd", "git push"),
        ("command git push", "command", "git push"),
        ("git -C /repo push", "git -C", "git -C /repo push"),
        ("git -c k=v push", "git -C", "git -c k=v push"),
    )
    PASS = (
        "git push",
        "dsa_launcher restart db",
        "cargo test foo",
        "LANG=C git push",
        "env git push",
        "echo hi ; cargo test x",
        "git",
        "timeout 5 git push",
        "nohup dsa_launcher restart db",
        "nice -n 10 cargo test x",
        "git push && echo done",
        "git log | head",
        "VERSION=$(git describe)",
        "x=$(dsa foo)",
        "cargo build",
        "node app.js",
        "which git",
        "man dsa",
        'echo "cd x && git push"',
        "# git push",
        "result=$(cd /repo; tools/dsa_launcher status)",
        "echo `git status`",
        "# deploy\ngit push",
        "cd app && make",
    )

    def setUp(self):
        self.state_dir = tempfile.TemporaryDirectory()
        # latch state は共有 module 側 — patch 先を誤ると実 state を汚す。
        self.state_patch = mock.patch.object(
            sandbox_exclusions, "STATE_DIR", self.state_dir.name
        )
        self.state_patch.start()
        self.addCleanup(self.state_patch.stop)
        self.addCleanup(self.state_dir.cleanup)

    @staticmethod
    def _result(
        cmd: str,
        patterns: list[str],
        session_id: str | None = None,
        transcript_path: str | None = None,
    ) -> tuple[int, str, str]:
        import io
        from contextlib import redirect_stderr, redirect_stdout

        payload = {"tool_name": "Bash", "tool_input": {"command": cmd}}
        if session_id is not None:
            payload["session_id"] = session_id
        if transcript_path is not None:
            payload["transcript_path"] = transcript_path
        stdout = io.StringIO()
        stderr = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            result = _run(payload, patterns)
        return result, stdout.getvalue(), stderr.getvalue()

    @classmethod
    def _emit_for(cls, payload: dict) -> tuple[int, str, str]:
        import io
        from contextlib import redirect_stderr, redirect_stdout

        stdout = io.StringIO()
        stderr = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            result = _run(payload, cls.PATTERNS)
        return result, stdout.getvalue(), stderr.getvalue()

    def test_blocks_path_and_bare_sudo_invocations(self):
        for cmd in self.BLOCK:
            result, stdout, stderr = self._result(cmd, self.PATTERNS)
            self.assertEqual(result, 2, cmd)
            self.assertEqual(stdout, "", cmd)
            self.assertIn("excluded command", stderr, cmd)
            self.assertIn("segment 先頭", stderr, cmd)

    def test_blocks_wrapper_invocations_every_time(self):
        for cmd, wrapper, normalized in self.WARN:
            with self.subTest(cmd=cmd):
                for _ in range(2):
                    result, stdout, stderr = self._result(cmd, self.PATTERNS, "wrapper")
                    self.assertEqual((result, stdout), (2, ""))
                    self.assertIn(
                        f"sandbox-exclusion-guard: `{wrapper}` 経由の excluded command "
                        f"`{normalized}` を block しました。",
                        stderr,
                    )
                    self.assertIn("sandbox 内で走ります", stderr)
                    self.assertIn("Retry:", stderr)
                    self.assertIn("hook 自身はファイルを変更していません。", stderr)

    def test_blocks_sandboxed_forms_every_time(self):
        for cmd, reason, normalized in self.SANDBOXED:
            with self.subTest(cmd=cmd):
                self.assertEqual(host_run(cmd, self.PATTERNS), "")
                for _ in range(2):
                    result, stdout, stderr = self._result(
                        cmd, self.PATTERNS, "sandboxed"
                    )
                    self.assertEqual((result, stdout), (2, ""))
                    self.assertIn(
                        f"sandbox-exclusion-guard: excluded command `{normalized}` を block しました。",
                        stderr,
                    )
                    self.assertIn(SANDBOXED_WHY[reason], stderr)
                    self.assertIn("sandbox 内で走ります", stderr)
                    self.assertIn("hook 自身はファイルを変更していません。", stderr)

    def test_sandboxed_block_blames_the_calling_form_before_a_failure_can(self):
        _, _, stderr = self._result("git -C /repo worktree prune -v", self.PATTERNS)
        for text in (
            "`.git/config`",
            "`.git/worktrees`",
            "network",
            "sandbox の制限と取り違え",
            "Retry:",
            "`git <サブコマンド>`",
            "`git -C` / `-c` / `--git-dir`",
            "単独の `cd <dir>`",
            "EnterWorktree",
            "Shell cwd was reset to",
            "`cd … &&`",
        ):
            self.assertIn(text, stderr)

    def test_the_same_sandboxed_payload_is_blocked_twice_in_one_session(self):
        for _ in range(2):
            result, stdout, stderr = self._result(
                "git -C /repo push", self.PATTERNS, session_id="twice"
            )
            self.assertEqual((result, stdout), (2, ""))
            self.assertIn("sandbox-exclusion-guard:", stderr)
        self.assertEqual(os.listdir(self.state_dir.name), [])

    def test_retry_advice_says_cd_and_assignment_stay_sandboxed(self):
        _, _, stderr = self._result("/usr/bin/git push", self.PATTERNS)
        self.assertIn("sandbox に残ります", stderr)
        self.assertNotIn("そのまま使えます", stderr)

    def test_passes_host_and_nonmatching_invocations_silently(self):
        for cmd in self.PASS:
            result, stdout, stderr = self._result(cmd, self.PATTERNS)
            self.assertEqual(result, 0, cmd)
            self.assertEqual(stdout, "", cmd)
            self.assertEqual(stderr, "", cmd)

    def test_empty_patterns_allow_everything(self):
        self.assertEqual(self._result("npx git push", []), (0, "", ""))

    @staticmethod
    def _generic_failure(**extra) -> dict:
        return {
            "hook_event_name": "PostToolUseFailure",
            "tool_name": "Bash",
            "tool_input": {"command": "curl https://example.com"},
            "tool_response": {"stderr": "curl: Connection timed out"},
            **extra,
        }

    def test_failure_answer_repeats_without_a_latch_key(self):
        first = self._emit_for(self._generic_failure())
        second = self._emit_for(self._generic_failure())
        self.assertNotEqual(first[1], "")
        self.assertNotEqual(second[1], "")

    def test_transcript_path_is_a_latch_key_fallback(self):
        payload = self._generic_failure(transcript_path="/tmp/transcript")
        first = self._emit_for(payload)
        second = self._emit_for(payload)
        self.assertNotEqual(first[1], "")
        self.assertEqual(second, (0, "", ""))

    def test_failure_answer_is_emitted_when_latch_state_cannot_be_written(self):
        with mock.patch.object(os, "replace", side_effect=OSError):
            result, stdout, stderr = self._emit_for(
                self._generic_failure(session_id="unwritable")
            )
        self.assertEqual(result, 0)
        self.assertNotEqual(stdout, "")
        self.assertEqual(stderr, "")

    def test_session_start_emits_the_roster_once(self):
        payload = {"hook_event_name": "SessionStart", "session_id": "start"}
        result, stdout, stderr = self._emit_for(payload)
        self.assertEqual((result, stderr), (0, ""))
        output = json.loads(stdout)["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "SessionStart")
        self.assertIn("sandbox.excludedCommands", output["additionalContext"])
        self.assertIn("`git *`", output["additionalContext"])
        self.assertEqual(self._emit_for(payload), (0, "", ""))

    def test_failure_still_gets_the_roster_after_session_start(self):
        session_id = "start-then-failure"
        start = {"hook_event_name": "SessionStart", "session_id": session_id}
        failure = {
            "hook_event_name": "PostToolUseFailure",
            "tool_name": "Bash",
            "tool_input": {"command": "curl https://example.com"},
            "tool_response": {"stderr": "curl: Connection timed out"},
            "session_id": session_id,
        }
        self.assertNotEqual(self._emit_for(start)[1], "")
        result, stdout, stderr = self._emit_for(failure)
        self.assertEqual((result, stderr), (0, ""))
        context = json.loads(stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("sandbox のせいと", context)
        self.assertIn("`git *`", context)

    def test_failure_rejects_the_credential_store_inference(self):
        secret = os.path.join(os.path.expanduser("~"), ".config", "gh", "hosts.yml")
        payload = {
            "hook_event_name": "PostToolUseFailure",
            "tool_name": "Bash",
            "tool_input": {"command": f"cat {secret}"},
            "tool_response": {"stderr": f"cat: {secret}: Permission denied"},
            "session_id": "credential",
        }
        with mock.patch.object(
            sys.modules[__name__], "credential_paths", lambda: [secret]
        ):
            _, stdout, _ = self._emit_for(payload)
        context = json.loads(stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("証拠になりません", context)
        self.assertIn("推論しないでください", context)
        self.assertNotIn("呼び方が原因", context)

    def test_failure_answers_sandbox_symptoms_with_the_roster(self):
        payload = {
            "hook_event_name": "PostToolUseFailure",
            "tool_name": "Bash",
            "tool_input": {"command": "curl https://example.com"},
            "tool_response": {"stderr": "curl: Connection timed out"},
            "session_id": "generic",
        }
        result, stdout, stderr = self._emit_for(payload)
        self.assertEqual((result, stderr), (0, ""))
        context = json.loads(stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("sandbox のせいと", context)
        self.assertIn("`git *`", context)
        self.assertEqual(self._emit_for(payload), (0, "", ""))

    def test_failure_names_an_indirectly_called_excluded_command(self):
        payload = {
            "hook_event_name": "PostToolUseFailure",
            "tool_name": "Bash",
            "tool_input": {"command": "npx git push"},
            "tool_response": {"stderr": "fatal: Permission denied"},
            "session_id": "indirect",
        }
        _, stdout, _ = self._emit_for(payload)
        context = json.loads(stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("`git`", context)
        self.assertIn("呼び方が原因", context)

    def _ebusy_failure(self, cmd: str, session_id: str) -> dict:
        return {
            "hook_event_name": "PostToolUseFailure",
            "tool_name": "Bash",
            "tool_input": {"command": cmd},
            "tool_response": {
                "stderr": "error: failed to delete '.git/worktrees/x': Device or resource busy"
            },
            "session_id": session_id,
        }

    def test_failure_of_a_sandboxed_form_names_the_calling_form_every_time(self):
        payload = self._ebusy_failure("git -C /repo worktree prune -v", "ebusy")
        for _ in range(2):
            _, stdout, _ = self._emit_for(payload)
            context = json.loads(stdout)["hookSpecificOutput"]["additionalContext"]
            self.assertIn("git -C /repo worktree prune -v", context)
            self.assertIn(SANDBOXED_WHY["git -C"], context)
            self.assertIn("呼び方が原因", context)
            self.assertIn("ユーザーに渡さず", context)

    def test_failure_of_a_bare_form_does_not_blame_the_calling_form(self):
        payload = self._ebusy_failure("git worktree prune -v", "ebusy-bare")
        _, stdout, _ = self._emit_for(payload)
        context = json.loads(stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertNotIn(SANDBOXED_WHY["git -C"], context)
        self.assertNotIn("呼び方が原因", context)
        self.assertNotIn("ユーザーに渡さず", context)

    def test_failure_stays_silent_without_a_sandbox_symptom(self):
        payload = {
            "hook_event_name": "PostToolUseFailure",
            "tool_name": "Bash",
            "tool_input": {"command": "grep missing file"},
            "tool_response": {"stderr": "grep: file: No such file or directory"},
            "session_id": "unrelated",
        }
        self.assertEqual(self._emit_for(payload), (0, "", ""))

    def test_symptom_masked_by_a_zero_exit_is_answered(self):
        payload = {
            "hook_event_name": "PostToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "cp x /etc/y; echo rc=$?"},
            "tool_response": {"stdout": "cp: Read-only file system\nrc=1"},
            "session_id": "masked",
        }
        result, stdout, stderr = self._emit_for(payload)
        self.assertEqual((result, stderr), (0, ""))
        output = json.loads(stdout)["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "PostToolUse")
        self.assertIn("sandbox のせいと", output["additionalContext"])

    def test_config_lock_error_is_explained_as_a_mask_not_a_lock(self):
        error = "error: could not lock config file .git/config: File exists"
        payloads = (
            {
                "hook_event_name": "PostToolUse",
                "tool_input": {"command": "git config x.y 1; echo rc=$?"},
                "tool_response": {"stdout": error + "\nrc=255"},
            },
            {
                "hook_event_name": "PostToolUseFailure",
                "tool_input": {"command": "cd w && git worktree add ../w b"},
                "error": error,
            },
        )
        for i, payload in enumerate(payloads):
            with self.subTest(event=payload["hook_event_name"]):
                payload = {**payload, "tool_name": "Bash", "session_id": f"lock{i}"}
                _, stdout, _ = self._emit_for(payload)
                context = json.loads(stdout)["hookSpecificOutput"]["additionalContext"]
                self.assertIn("ロックしている証拠になりません", context)
                self.assertIn("sandbox の外で走らせる", context)
                self.assertIn("隣の session", context)
                self.assertIn(CONFIG_LOCK_LESSON, context)
                again = json.loads(self._emit_for(payload)[1])["hookSpecificOutput"]
                self.assertIn(
                    "ロックしている証拠になりません", again["additionalContext"]
                )

    def test_reading_the_error_text_does_not_spend_the_lock_answer(self):
        quoted = {
            "hook_event_name": "PostToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "cat hook.py"},
            "tool_response": {
                "stdout": '    error = "error: could not lock config file .git/config: File exists"\n'
                "- `could not lock config file` だけでは証拠にならない"
            },
            "session_id": "quoted",
        }
        self.assertEqual(self._emit_for(quoted), (0, "", ""))
        real = {
            **quoted,
            "tool_input": {"command": "git config x.y 1; echo rc=$?"},
            "tool_response": {
                "stdout": "error: could not lock config file .git/config: File exists"
            },
        }
        self.assertIn("ロックしている証拠になりません", self._emit_for(real)[1])

    def _repo_with_lock(self, mode: int, content: bytes = b"") -> tuple[str, str]:
        root = tempfile.mkdtemp(dir=self.state_dir.name)
        os.makedirs(os.path.join(root, ".git"))
        os.makedirs(os.path.join(root, "sub"))
        lock = os.path.join(root, ".git", "config.lock")
        with open(lock, "wb") as f:
            f.write(content)
        os.chmod(lock, mode)
        return root, lock

    def _host_lock_failure(self, root: str, session_id: str) -> str:
        payload = {
            "hook_event_name": "PostToolUseFailure",
            "tool_name": "Bash",
            "tool_input": {"command": "git worktree add ../w b"},
            "error": "error: could not lock config file .git/config: File exists",
            "cwd": root,
            "session_id": session_id,
        }
        result, stdout, stderr = self._emit_for(payload)
        self.assertEqual((result, stderr), (0, ""))
        return json.loads(stdout)["hookSpecificOutput"]["additionalContext"]

    def test_host_run_lock_failure_reports_the_real_file_every_time(self):
        root, lock = self._repo_with_lock(0o644, b"[core]\n")
        for _ in range(2):
            context = self._host_lock_failure(root, "host-real")
            self.assertIn("host に実在する", context)
            self.assertIn("mode 644", context)
            self.assertIn("ユーザーに尋ねずに自分で削除", context)
            self.assertIn(CONFIG_LOCK_LESSON, context)
        self.assertTrue(os.path.exists(lock))

    def test_host_run_lock_failure_removes_the_mask_leftover(self):
        root, lock = self._repo_with_lock(0o444)
        context = self._host_lock_failure(root, "host-mask")
        self.assertIn("この hook が削除した", context)
        self.assertFalse(os.path.lexists(lock))
        context = self._host_lock_failure(root, "host-mask")
        self.assertIn("には無い", context)
        self.assertIn("別の repo", context)

    def _pre_tool_use(self, cmd: str, cwd: str) -> str:
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": cmd},
            "cwd": cwd,
            "session_id": "pre",
        }
        result, stdout, stderr = self._emit_for(payload)
        self.assertEqual((result, stderr), (0, ""))
        return stdout

    def test_host_run_call_clears_the_mask_leftover_first(self):
        root, lock = self._repo_with_lock(0o444)
        stdout = self._pre_tool_use("git status", os.path.join(root, "sub"))
        self.assertFalse(os.path.lexists(lock))
        output = json.loads(stdout)["hookSpecificOutput"]
        self.assertIn("この hook が削除した", output["additionalContext"])
        self.assertNotIn("permissionDecision", output)
        self.assertEqual(self._pre_tool_use("git status", root), "")

    def test_leftover_is_kept_for_sandboxed_calls_and_real_locks(self):
        root, lock = self._repo_with_lock(0o444)
        self.assertEqual(self._pre_tool_use("git status | head", root), "")
        self.assertTrue(os.path.lexists(lock))
        for mode, content in ((0o644, b""), (0o444, b"[core]\n")):
            with self.subTest(mode=oct(mode), content=content):
                root, lock = self._repo_with_lock(mode, content)
                self.assertEqual(self._pre_tool_use("git status", root), "")
                self.assertTrue(os.path.lexists(lock))

    def _worktree_of(self, main: str) -> str:
        gitdir = os.path.join(main, ".git", "worktrees", "w")
        os.makedirs(gitdir)
        with open(os.path.join(gitdir, "commondir"), "w", encoding="utf-8") as f:
            f.write("../..\n")
        worktree = tempfile.mkdtemp(dir=self.state_dir.name)
        with open(os.path.join(worktree, ".git"), "w", encoding="utf-8") as f:
            f.write(f"gitdir: {gitdir}\n")
        return worktree

    def test_worktree_call_clears_the_common_dir_leftover(self):
        main, lock = self._repo_with_lock(0o444)
        self._pre_tool_use("git status", self._worktree_of(main))
        self.assertFalse(os.path.lexists(lock))

    def test_failure_from_a_worktree_finds_the_main_repo_lock(self):
        # git -C <main repo> names .git/config relative to the main repo, not the worktree cwd
        main, lock = self._repo_with_lock(0o644, b"[core]\n")
        context = self._host_lock_failure(self._worktree_of(main), "host-wt")
        self.assertIn(f"`{lock}`", context)
        self.assertIn("host に実在する", context)

    def test_clean_zero_exit_result_is_silent(self):
        payload = {
            "hook_event_name": "PostToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "git status"},
            "tool_response": {"stdout": "On branch main"},
            "session_id": "clean",
        }
        self.assertEqual(self._emit_for(payload), (0, "", ""))

    def test_roster_is_appended_only_once_per_session(self):
        first = self._emit_for(self._generic_failure(session_id="once"))
        indirect = {
            **self._generic_failure(session_id="once"),
            "tool_input": {"command": "npx git push"},
            "tool_response": {"stderr": "fatal: Permission denied"},
        }
        second = self._emit_for(indirect)
        self.assertIn("`git *`", first[1])
        self.assertIn("呼び方が原因", second[1])
        self.assertNotIn("`git *`", second[1])

    def test_no_op_returns_before_reading_stdin_when_unrestricted(self):
        import io
        from contextlib import redirect_stderr, redirect_stdout

        def explode():
            raise AssertionError("stdin was read after the no-op gate")

        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(
            sys.modules[__name__], "sandbox_restricts_commands", lambda: False
        ):
            with mock.patch.object(sys, "stdin", mock.Mock(read=explode)):
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    result = main()
        self.assertEqual((result, stdout.getvalue(), stderr.getvalue()), (0, "", ""))

    def test_file_is_executable(self):
        self.assertTrue(os.access(os.path.abspath(__file__), os.X_OK))


if __name__ == "__main__":
    sys.exit(main())
