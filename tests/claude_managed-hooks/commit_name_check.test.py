#!/usr/bin/env python3
"""Black-box tests for commit_name_check.py: a fake `claude` on PATH and throwaway git repositories.

Contract (each claim maps to the tests carrying its id):
  N1  only a `git commit` asks `claude`; other commands exit 0 silently
  N2  the reply OK lets the commit pass without output
  N3  a reply NG stops it (exit 2): stderr carries the location, the rewrite to ユーザー and that the
      hook changed no file
  N4  `claude` runs as Haiku at low effort, without tools, with JSON output, from `/`, marked as a hook
      child, for at most 40 seconds
  N5  its stdin holds the command (heredoc message included) and the uncommitted changes
  N6  untracked files named in the command are added as new lines; binaries, unreadable entries and
      symlink targets are not read
  N7  without HEAD the staged diff is sent; outside a repository only the command
  N8  the changes are cut at DIFF_LIMIT characters, and a commit that passes then says so
  N9  when the check cannot be done the commit passes and additionalContext says so with the reason
  N10 inside a hook child nothing happens
  N11 Codex payloads (`cmd`, a command list, `workdir`) are read
  N12 both clients register the hook
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

FILES = Path(__file__).resolve().parents[2] / "files"
HOOK = FILES / "claude_managed-hooks" / "commit_name_check.py"
DIFF_LIMIT = 60000
COMMIT = "git commit -m 'docs: Update'"

FAKE_CLAUDE = f"""#!{sys.executable}
import json, os, sys, time
with open(os.environ["FAKE_LOG"], "w") as f:
    json.dump({{"argv": sys.argv[1:], "stdin": sys.stdin.read(), "cwd": os.getcwd(),
               "child": os.environ.get("CLAUDE_HOOK_CHILD")}}, f)
time.sleep(float(os.environ.get("FAKE_SLEEP", "0")))
sys.stderr.write("boom\\nsecond line\\n")
sys.stdout.write(os.environ["FAKE_STDOUT"])
sys.exit(int(os.environ.get("FAKE_RC", "0")))
"""

# loaded through PYTHONPATH: records the time limit asked for `claude` and can shorten the wait
TIMEOUT_PROBE = """\
import os, subprocess
_run = subprocess.run
def run(argv, **kwargs):
    if argv[0] == "claude":
        with open(os.environ["FAKE_LOG"] + ".timeout", "w") as f:
            f.write(str(kwargs.get("timeout")))
        kwargs["timeout"] = float(os.environ.get("FAKE_TIMEOUT") or kwargs["timeout"])
    return _run(argv, **kwargs)
subprocess.run = run
"""


def reply(verdict: str) -> str:
    return json.dumps({"type": "result", "result": verdict})


class HookCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name).resolve()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        fake = self.bin / "claude"
        fake.write_text(FAKE_CLAUDE)
        fake.chmod(0o755)
        (self.tmp / "sitecustomize.py").write_text(TIMEOUT_PROBE)
        self.log = self.tmp / "claude.json"
        self.env = {
            **{k: v for k, v in os.environ.items() if k != "CLAUDE_HOOK_CHILD"},
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "PYTHONPATH": str(self.tmp),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CEILING_DIRECTORIES": str(self.tmp),
            "FAKE_LOG": str(self.log),
            "FAKE_STDOUT": reply("OK"),
        }
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.write("docs/a.md", "intro\n")
        self.git("add", ".")
        self.git("commit", "-qm", "base")

    def git(self, *args: str) -> None:
        identity = (
            "-c",
            "user.name=Jane Placeholder",
            "-c",
            "user.email=someone@example.com",
        )
        subprocess.run(
            ["git", "-C", str(self.repo), *identity, *args],
            env=self.env,
            capture_output=True,
            check=True,
            timeout=60,
        )

    def write(self, name: str, content: str | bytes) -> Path:
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode() if isinstance(content, str) else content)
        return path

    def run_hook(
        self, command: object = COMMIT, *, payload: dict | None = None, **env: str
    ):
        payload = payload or {
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "cwd": str(self.repo),
        }
        return subprocess.run(
            [sys.executable, str(HOOK)],
            input=json.dumps(payload),
            env={**self.env, **env},
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )

    def call(self) -> dict:
        self.assertTrue(self.log.exists(), "claude was not asked")
        return json.loads(self.log.read_text())

    def section(self, name: str) -> str:
        stdin = self.call()["stdin"]
        return stdin.split(f"<{name}>\n", 1)[1].rsplit(f"\n</{name}>", 1)[0]

    def assert_passes_silently(self, out) -> None:
        self.assertEqual((out.returncode, out.stdout, out.stderr), (0, "", ""))

    def assert_unchecked(self, out) -> str:
        """N9: allowed, and the reason reaches the model as one line."""
        self.assertEqual(out.returncode, 0, out.stderr)
        specific = json.loads(out.stdout)["hookSpecificOutput"]
        self.assertEqual(specific["hookEventName"], "PreToolUse")
        self.assertNotIn("permissionDecision", specific)
        context = specific["additionalContext"]
        self.assertIn("名前の検査が最後までできなかった", context)
        self.assertIn("自分で確かめてください", context)
        self.assertNotIn("\n", context)
        self.assertLess(len(context), 400)
        return context


class DetectionTest(HookCase):
    def test_n1_other_commands_do_not_ask_claude(self):
        for command in (
            "ls",
            "git status",
            "git commit-graph write",
            "git commit-tree HEAD^{tree}",
            "cat .git/hooks/pre-commit",
            "git add commit.txt",
            "git status; echo commit",
        ):
            with self.subTest(command=command):
                self.assert_passes_silently(self.run_hook(command))
                self.assertFalse(self.log.exists())

    def test_n1_commit_spellings_ask_claude(self):
        for command in (
            COMMIT,
            "git -c core.editor=true commit --amend --no-edit",
            "git add docs/a.md && git commit -m x",
            "git -C . \\\n  commit -m x",
            'echo "$(git commit)"',
        ):
            with self.subTest(command=command):
                self.log.unlink(missing_ok=True)
                self.assert_passes_silently(self.run_hook(command))
                self.assertEqual(self.section("command"), command)

    def test_n10_hook_child_does_nothing(self):
        self.assert_passes_silently(self.run_hook(CLAUDE_HOOK_CHILD="1"))
        self.assertFalse(self.log.exists())

    def test_unreadable_payload_passes(self):
        for body in ("{not json", "[]", "{}", '{"tool_input": "git commit"}'):
            with self.subTest(body=body):
                out = subprocess.run(
                    [sys.executable, str(HOOK)],
                    input=body,
                    env=self.env,
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=60,
                )
                self.assert_passes_silently(out)
                self.assertFalse(self.log.exists())


class VerdictTest(HookCase):
    def test_n2_ok_passes(self):
        self.assert_passes_silently(self.run_hook())
        self.call()

    def test_n3_ng_stops_with_the_location(self):
        out = self.run_hook(FAKE_STDOUT=reply("NG: docs/a.md line 2\n"))
        self.assertEqual((out.returncode, out.stdout), (2, ""), out.stderr)
        self.assertIn("docs/a.md line 2", out.stderr)
        self.assertNotIn("NG", out.stderr)
        self.assertIn("「ユーザー」と書き直して", out.stderr)
        self.assertIn("hook はファイルを変更していません", out.stderr)

    def test_n4_claude_is_a_cheap_toolless_child(self):
        self.run_hook()
        call = self.call()
        argv = call["argv"]
        self.assertEqual(argv[0], "-p")
        for flag, value in (
            ("--model", "haiku"),
            ("--effort", "low"),
            ("--tools", ""),
            ("--output-format", "json"),
        ):
            self.assertEqual(argv[argv.index(flag) + 1], value, flag)
        for flag in ("--safe-mode", "--strict-mcp-config", "--no-session-persistence"):
            self.assertIn(flag, argv)
        self.assertIn("Reply with one line", argv[argv.index("--system-prompt") + 1])
        self.assertEqual((call["cwd"], call["child"]), ("/", "1"))
        self.assertEqual(Path(f"{self.log}.timeout").read_text(), "40")


class ChangesTest(HookCase):
    def test_n5_command_and_uncommitted_changes_are_sent(self):
        self.write("docs/a.md", "intro\nunstaged-line\n")
        self.write("docs/b.md", "staged-line\n")
        self.git("add", "docs/b.md")
        command = "git commit -F - <<'EOF'\ndocs: Update\n\nbody by A.B.\nEOF"
        self.run_hook(command)
        self.assertEqual(self.section("command"), command)
        self.assertIn("\n+unstaged-line\n", self.section("changes"))
        self.assertIn("\n+staged-line\n", self.section("changes"))

    def test_n6_untracked_files_named_in_the_command_are_sent(self):
        self.write("new/named.md", "first\nsecond\n")
        self.write("new/other.md", "unnamed-content\n")
        self.run_hook("git add new/named.md && git commit -m x")
        changes = self.section("changes")
        self.assertIn("new file new/named.md\n+first\n+second\n", changes)
        self.assertNotIn("unnamed-content", changes)

    def test_n6_named_files_are_found_from_a_subdirectory(self):
        self.write("new/named.md", "first\n")
        self.run_hook(
            payload={
                "tool_input": {"command": "git add ../new/named.md && git commit -m x"},
                "cwd": str(self.repo / "docs"),
            }
        )
        self.assertIn("new file new/named.md\n+first\n", self.section("changes"))

    def test_n6_binaries_links_and_directories_are_skipped(self):
        self.write("blob.bin", b"binary-content\0\1")
        outside = self.tmp / "outside.txt"
        outside.write_text("outside-content\n")
        (self.repo / "link.txt").symlink_to(outside)
        subprocess.run(
            ["git", "init", "-q", str(self.repo / "nested")],
            env=self.env,
            check=True,
            timeout=60,
        )
        self.write("nested/x", "x\n")
        self.write("plain.txt", "plain-content\n")
        out = self.run_hook(
            "git add blob.bin link.txt nested plain.txt && git commit -m x"
        )
        self.assert_passes_silently(out)
        changes = self.section("changes")
        self.assertIn("+plain-content", changes)
        for absent in ("binary-content", "outside-content", "blob.bin", "link.txt"):
            self.assertNotIn(absent, changes)

    @unittest.skipIf(os.geteuid() == 0, "root reads every mode")
    def test_n6_unreadable_file_is_skipped(self):
        self.write("locked.txt", "locked-content\n").chmod(0)
        self.write("plain.txt", "plain-content\n")
        out = self.run_hook("git add locked.txt plain.txt && git commit -m x")
        self.assert_passes_silently(out)
        self.assertIn("+plain-content", self.section("changes"))
        self.assertNotIn("locked", self.section("changes"))

    def test_n7_repository_without_head_sends_the_staged_diff(self):
        shutil.rmtree(self.repo / ".git")
        self.git("init", "-q")
        self.git("add", "docs/a.md")
        self.write("new.md", "untracked-line\n")
        self.assert_passes_silently(self.run_hook("git add new.md && git commit -m x"))
        self.assertIn("\n+intro\n", self.section("changes"))
        self.assertIn("+untracked-line", self.section("changes"))

    def test_n7_outside_a_repository_only_the_command_is_sent(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        (plain / "note.md").write_text("note-content\n")
        command = "git add note.md && git commit -m x"
        out = self.run_hook(
            payload={"tool_input": {"command": command}, "cwd": str(plain)}
        )
        self.assert_passes_silently(out)
        self.assertEqual(
            (self.section("command"), self.section("changes")), (command, "")
        )

    def test_n8_changes_are_cut_at_the_limit(self):
        self.write("docs/a.md", "x" * DIFF_LIMIT + "\ntail-of-diff\n")
        self.write("big.txt", "y" * (DIFF_LIMIT * 2))
        out = self.run_hook("git add big.txt && git commit -m x")
        self.assertIn("差分が長く", self.assert_unchecked(out))
        self.assertEqual(len(self.section("changes")), DIFF_LIMIT)
        self.assertNotIn("tail-of-diff", self.section("changes"))


class UncheckedTest(HookCase):
    def test_n9_claude_failure(self):
        context = self.assert_unchecked(
            self.run_hook(FAKE_RC="3", FAKE_STDOUT=reply("OK"))
        )
        self.assertIn("claude", context)
        self.assertIn("3", context)

    def test_n9_claude_timeout(self):
        out = self.run_hook(FAKE_SLEEP="10", FAKE_TIMEOUT="0.5")
        self.assertIn("時間切れ", self.assert_unchecked(out))

    def test_n9_odd_replies(self):
        for body in (
            "not json",
            "",
            "[]",
            "{}",
            json.dumps({"result": None}),
            reply(""),
            reply("たぶん大丈夫です"),
            reply("OKかもしれません\nNG"),
        ):
            with self.subTest(body=body):
                self.assert_unchecked(self.run_hook(FAKE_STDOUT=body))

    def test_n9_claude_missing(self):
        only_git = self.tmp / "only-git"
        only_git.mkdir()
        (only_git / "git").symlink_to(str(shutil.which("git")))
        context = self.assert_unchecked(self.run_hook(PATH=str(only_git)))
        self.assertIn("claude", context)
        self.assertFalse(self.log.exists())

    def test_n9_git_failure_is_not_silent(self):
        (self.repo / ".git" / "index").write_bytes(b"garbage")
        self.assertIn("git", self.assert_unchecked(self.run_hook()))
        self.assertFalse(self.log.exists())

    def test_n9_unreadable_history_is_not_silent(self):
        tree = subprocess.run(
            ["git", "-C", str(self.repo), "rev-parse", "HEAD^{tree}"],
            env=self.env,
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        ).stdout.strip()
        (self.repo / ".git" / "objects" / tree[:2] / tree[2:]).unlink()
        self.assertIn("git", self.assert_unchecked(self.run_hook()))
        self.assertFalse(self.log.exists())


class CodexTest(HookCase):
    def payload(self, tool: str, tool_input: dict) -> dict:
        return {"tool_name": tool, "tool_input": tool_input, "cwd": str(self.tmp)}

    def test_n11_cmd_and_workdir(self):
        self.write("docs/a.md", "intro\ncodex-line\n")
        tool_input = {"cmd": COMMIT, "workdir": str(self.repo)}
        out = self.run_hook(
            payload=self.payload("exec_command", tool_input),
            FAKE_STDOUT=reply("NG: message"),
        )
        self.assertEqual(out.returncode, 2, out.stderr)
        self.assertEqual(self.section("command"), COMMIT)
        self.assertIn("+codex-line", self.section("changes"))

    def test_n11_relative_workdir(self):
        self.write("docs/a.md", "intro\ncodex-line\n")
        tool_input = {"command": COMMIT, "workdir": "repo"}
        self.run_hook(payload=self.payload("shell_command", tool_input))
        self.assertIn("+codex-line", self.section("changes"))

    def test_n11_command_lists(self):
        for argv, sent in (
            (["bash", "-lc", "git commit -m 'msg'"], "bash -lc git commit -m 'msg'"),
            (["git", "commit", "-m", "msg"], "git commit -m msg"),
        ):
            for key in ("command", "cmd"):
                with self.subTest(key=key, argv=argv):
                    self.log.unlink(missing_ok=True)
                    self.run_hook(payload=self.payload("shell_command", {key: argv}))
                    self.assertEqual(self.section("command"), sent)


class RegistrationTest(unittest.TestCase):
    def test_n12_claude_runs_it_after_the_format_check(self):
        groups = json.loads((FILES / "claude_managed-extensions.json").read_text())[
            "hooks"
        ]
        (bash,) = [g for g in groups["PreToolUse"] if g.get("matcher") == "Bash"]
        commands = [h["command"] for h in bash["hooks"]]
        after = commands.index("/etc/claude-code/hooks/check_commit_format.py") + 1
        self.assertEqual(
            bash["hooks"][after],
            {
                "type": "command",
                "command": "/etc/claude-code/hooks/commit_name_check.py",
                "timeout": 60,
            },
        )
        self.assertTrue(os.access(HOOK, os.X_OK))

    def test_n12_codex_runs_it_on_shell_calls(self):
        config = tomllib.loads((FILES / "codex_config.toml").read_text())
        hooks = [
            hook
            for group in config["hooks"]["PreToolUse"]
            if group["matcher"] == "^(Bash|exec_command|shell_command)$"
            for hook in group["hooks"]
        ]
        self.assertIn(
            {
                "type": "command",
                "command": "python3 /etc/claude-code/hooks/commit_name_check.py",
                "timeout": 60,
            },
            hooks,
        )


if __name__ == "__main__":
    unittest.main()
