#!/usr/bin/env python3
"""Black-box tests for check_commit_author.py and the installer line that retires its old entry.

Contract (each claim maps to one or more tests):
  A1  the expected author email is `git config --global user.email`, never a hook argument; an
      argument left by an old registration is ignored
  A2  env / `-c` / repo-local values that differ from the expected email are denied (exit 2)
  A3  with no global email, the repo's own effective email is the expected one
  A4  with neither a global nor a repo email the commit is denied
  A5  anything that is not a `git commit` passes
  A6  the installer removes the old argument-carrying PreToolUse entry, keeps every other one, and
      succeeds when there is nothing to remove
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

FILES = Path(__file__).resolve().parents[2] / "files"
HOOK = FILES / "claude_user-hooks" / "check_commit_author.py"
GLOBAL = "someone@example.com"
OTHER = "other@example.com"
NEW_COMMAND = "~/.claude/hooks/check_commit_author.py"
OLD_COMMAND = NEW_COMMAND + " " + OTHER
COMMIT = "git commit -m 'docs: Update' -- a.md"


class Host(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "home"
        self.repo = Path(tmp.name) / "repo"
        self.home.mkdir()
        self.env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith("GIT_") and k != "XDG_CONFIG_HOME"
        }
        self.env |= {"HOME": str(self.home), "GIT_CONFIG_NOSYSTEM": "1"}
        self.git("init", "-q", str(self.repo), cwd=self.home)

    def git(self, *args: str, cwd: Path | None = None) -> None:
        subprocess.run(
            ["git", *args],
            cwd=cwd or self.repo,
            env=self.env,
            capture_output=True,
            check=True,
        )


class AuthorTest(Host):
    def set_global(self, email: str = GLOBAL) -> None:
        self.git("config", "--global", "user.email", email)

    def set_local(self, email: str) -> None:
        self.git("config", "user.email", email)

    def hook(self, command: str = COMMIT, *argv: str) -> subprocess.CompletedProcess:
        payload = {
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "cwd": str(self.repo),
        }
        return subprocess.run(
            [sys.executable, str(HOOK), *argv],
            input=json.dumps(payload),
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )

    def assertAllowed(self, proc: subprocess.CompletedProcess) -> None:
        self.assertEqual((proc.returncode, proc.stderr), (0, ""))

    def assertDenied(self, proc: subprocess.CompletedProcess, *words: str) -> None:
        self.assertEqual(proc.returncode, 2, proc.stderr)
        for word in words:
            self.assertIn(word, proc.stderr)

    def test_a1_repo_following_the_global_email_passes(self):
        self.set_global()
        self.assertAllowed(self.hook())

    def test_a1_stale_argument_is_ignored(self):
        self.set_global()
        self.assertAllowed(self.hook(COMMIT, OTHER))
        self.set_local(OTHER)
        self.assertDenied(self.hook(COMMIT, OTHER), OTHER, GLOBAL)

    def test_a1_global_email_from_an_included_file_counts(self):
        included = self.home / "identity"
        included.write_text(f"[user]\n\temail = {GLOBAL}\n")
        self.git("config", "--global", "include.path", str(included))
        self.set_local(OTHER)
        self.assertDenied(self.hook(), OTHER, GLOBAL)

    def test_a1_a_conditional_global_email_counts(self):
        """`hasconfig:` conditions hold only inside the repo, where git resolves the host's identity."""
        work = self.home / "work"
        work.write_text(f"[user]\n\temail = {OTHER}\n")
        self.set_global()
        condition = "includeIf.hasconfig:remote.*.url:https://work.example/**.path"
        self.git("config", "--global", condition, str(work))
        self.assertAllowed(self.hook())
        self.git("remote", "add", "origin", "https://work.example/a.git")
        self.assertAllowed(self.hook())
        self.assertDenied(self.hook(f"GIT_AUTHOR_EMAIL={GLOBAL} {COMMIT}"), OTHER)

    def test_a2_repo_local_mismatch_is_denied(self):
        self.set_global()
        self.set_local(OTHER)
        self.assertDenied(self.hook(), OTHER, GLOBAL, "--unset user.email")

    def test_a2_env_override(self):
        self.set_global()
        for name in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
            with self.subTest(name=name):
                self.assertDenied(self.hook(f"{name}={OTHER} {COMMIT}"), OTHER)
                self.assertAllowed(self.hook(f"{name}={GLOBAL} {COMMIT}"))

    def test_a2_inline_config_override(self):
        self.set_global()
        command = "git -c user.email=%s commit -m 'docs: Update' -- a.md"
        self.assertDenied(self.hook(command % OTHER), OTHER)
        self.assertAllowed(self.hook(command % GLOBAL))

    def test_a3_repo_email_alone_passes(self):
        self.set_local(OTHER)
        self.assertAllowed(self.hook())

    def test_a3_override_differing_from_the_repo_email_is_denied(self):
        self.set_local(OTHER)
        self.assertDenied(self.hook(f"GIT_AUTHOR_EMAIL={GLOBAL} {COMMIT}"), GLOBAL)

    def test_a4_no_email_anywhere_is_denied(self):
        self.assertDenied(self.hook(), "unset", "git config --global user.email")
        self.assertDenied(self.hook(f"GIT_AUTHOR_EMAIL={OTHER} {COMMIT}"))

    def test_a5_other_commands_pass(self):
        for command in ("git status", "echo 'git commit'", "ls"):
            with self.subTest(command=command):
                self.assertAllowed(self.hook(command))


class InstallerTest(Host):
    def installer_line(self) -> str:
        text = (FILES / "install_claude_extensions").read_text()
        (line,) = [
            line
            for line in text.splitlines()
            if "check_commit_author.py " in line and "uninstall" in line
        ]
        return line

    def run_line(self, settings: dict) -> dict:
        path = self.home / ".claude" / "settings.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(settings))
        env = self.env | {"PATH": f"{FILES}{os.pathsep}{self.env['PATH']}"}
        proc = subprocess.run(
            ["bash", "-c", 'run() { eval "$@" || exit $?; }\n' + self.installer_line()],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return json.loads(path.read_text())

    @staticmethod
    def group(command: str, matcher: str = "Bash") -> dict:
        return {"matcher": matcher, "hooks": [{"type": "command", "command": command}]}

    def test_a6_old_entry_is_removed_and_others_survive(self):
        keep = [self.group(NEW_COMMAND), self.group("~/.claude/hooks/x.py a", "Edit")]
        settings = {
            "model": "m",
            "hooks": {"PreToolUse": [self.group(OLD_COMMAND), *keep]},
        }
        self.assertEqual(
            self.run_line(settings), {"model": "m", "hooks": {"PreToolUse": keep}}
        )

    def test_a6_a_group_shared_with_another_hook_is_left_alone(self):
        """uninstall drops whole groups, and the hook ignores the old argument anyway."""
        shared = self.group(OLD_COMMAND)
        shared["hooks"].append({"type": "command", "command": "~/mine.sh"})
        settings = {"hooks": {"PreToolUse": [shared]}}
        self.assertEqual(self.run_line(settings), settings)

    def test_a6_nothing_to_remove_changes_nothing(self):
        for settings in (
            {"hooks": {"PreToolUse": [self.group(NEW_COMMAND)]}},
            {"hooks": {"Stop": [{"hooks": [{"type": "prompt", "prompt": "p"}]}]}},
            {"model": "m"},
        ):
            with self.subTest(settings=settings):
                self.assertEqual(self.run_line(settings), settings)


if __name__ == "__main__":
    unittest.main()
