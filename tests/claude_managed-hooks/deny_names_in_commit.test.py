#!/usr/bin/env python3
"""Black-box tests for deny_names_in_commit.py. Every name and address here is made up.

Contract (each claim maps to one or more tests):
  H1  nicknames are the values of git's `user.nickname`, in any form; with none set there is no
      nickname check, and no guidance file is read
  H2  a nickname matches with or without its last period, but not inside a longer ASCII word
  M1  the commit message is denied for a nickname, or for the target repo's git user.name /
      user.email
  M2  the identity git records itself (env, `-c user.*`, `--author`, trailer lines) and the `-C`
      path are not message text
  F1  committed files are denied for a nickname, reported as file:line, except files with the
      `allow-nickname` attribute
  F2  with pathspecs after `--`, only those are checked
  F3  deleted, binary and symlinked files are skipped; a repo without HEAD checks what is staged
  M3  a message file given with `-F` / `--file` is message text
  C1  Codex payload shapes are checked the same way
  C2  both clients register the hook for shell calls
  O1  anything that is not a `git commit`, or an unreadable payload, passes
  O2  a denial is exit 2, says how to rewrite, and changes no file or index
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

HOOK = (
    Path(__file__).resolve().parents[2]
    / "files"
    / "claude_managed-hooks"
    / "deny_names_in_commit.py"
)
NICK = "A.B."
NAME = "Jane Placeholder"
EMAIL = "someone@example.com"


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
        self.identify(NICK)
        self.git("init", "-q", str(self.repo), cwd=self.home)
        self.write("base.md", "base\n")
        self.commit_all()

    def identify(self, *nicknames: str) -> None:
        """Set the host's git identity, with these nicknames."""
        lines = [f"name = {NAME}", f"email = {EMAIL}"]
        lines += [f'nickname = "{n}"' for n in nicknames]
        (self.home / ".gitconfig").write_text("[user]\n\t" + "\n\t".join(lines) + "\n")

    def git(self, *args: str, cwd: Path | None = None) -> str:
        return subprocess.run(
            ["git", *args],
            cwd=cwd or self.repo,
            env=self.env,
            capture_output=True,
            text=True,
            check=True,
        ).stdout

    def write(self, rel: str, text: str | bytes, add: bool = True) -> None:
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode() if isinstance(text, str) else text)
        if add:
            self.git("add", "--", rel)

    def commit_all(self) -> None:
        self.git("commit", "-q", "-m", "base")

    def run_payload(self, payload: object) -> subprocess.CompletedProcess:
        body = payload if isinstance(payload, str) else json.dumps(payload)
        return subprocess.run(
            [sys.executable, str(HOOK)],
            input=body,
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )

    def hook(
        self, command: str, cwd: Path | None = None
    ) -> subprocess.CompletedProcess:
        return self.run_payload(
            {
                "tool_name": "Bash",
                "tool_input": {"command": command},
                "cwd": str(cwd or self.repo),
            }
        )

    def message(self, text: str) -> subprocess.CompletedProcess:
        return self.hook(f"git commit -m {shlex.quote(text)} -- base.md")

    def assertAllowed(self, proc: subprocess.CompletedProcess) -> None:
        self.assertEqual((proc.returncode, proc.stderr), (0, ""))

    def assertDenied(self, proc: subprocess.CompletedProcess, *words: str) -> None:
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertTrue(
            proc.stderr.startswith("deny-names-in-commit:"), proc.stderr[:80]
        )
        for word in words:
            self.assertIn(word, proc.stderr)


class DefinitionTest(Host):
    def test_h1_every_configured_nickname_counts_in_any_form(self):
        self.identify("ほげさん", "zed", "E.F.")
        for text in ("ほげさんの判断", "by zed", "E.F. said"):
            with self.subTest(text=text):
                self.assertDenied(self.message(f"docs: Note {text}"))
        self.assertAllowed(self.message("docs: Note zedonk"))

    def test_h1_a_repo_can_set_its_own_nickname(self):
        self.git("config", "user.nickname", "local-nick")
        self.assertDenied(self.message("docs: Ask local-nick"), "local-nick")

    def test_h1_guidance_text_is_not_a_source(self):
        (self.home / ".claude").mkdir()
        (self.home / ".claude" / "CLAUDE.md").write_text("## user の名称\nE.F.\n")
        self.assertAllowed(self.message("docs: Ask E.F."))

    def test_h1_none_configured_means_no_nickname_check(self):
        self.write("base.md", f"{NICK}\n", add=False)
        self.identify()
        self.assertAllowed(self.message(f"docs: Ask {NICK}"))
        self.assertDenied(self.message(f"docs: Ask {NAME}"), NAME)

    def test_h2_matches(self):
        for text in (NICK, "A.B", "A.B.の判断", "by A.B..", "(A.B)", "確認はA.B"):
            with self.subTest(text=text):
                self.assertDenied(self.message(f"docs: Note {text}"), "A.B")

    def test_h2_longer_words_do_not_match(self):
        for text in ("XA.B.", "A.Bc", "A.B.C.", "A.B.com", "a.b.", "AB"):
            with self.subTest(text=text):
                self.assertAllowed(self.message(f"docs: Note {text}"))


class MessageTest(Host):
    def test_m1_name_and_email(self):
        for word in (NAME, EMAIL):
            with self.subTest(word=word):
                self.assertDenied(self.message(f"docs: Thank {word}"), word, "本文")

    def test_m1_heredoc_message(self):
        command = (
            "git commit -m \"$(cat <<'EOF'\ndocs: Update\n\nIt's for A.B.\nEOF\n)\""
            " -- base.md"
        )
        self.assertDenied(self.hook(command), NICK)

    def test_m1_repo_local_identity_of_the_target_repo(self):
        self.git("config", "user.name", "Local Person")
        command = f"git -C {self.repo} commit -m 'docs: Local Person' -- base.md"
        self.assertDenied(self.hook(command, cwd=self.home), "Local Person")

    def test_m1_unset_identity_denies_nothing(self):
        for config in ("", "[user]\n\tname = \n\temail = \n"):
            with self.subTest(config=config):
                (self.home / ".gitconfig").write_text(config)
                self.assertAllowed(self.message("docs: Update"))

    def test_m2_identity_settings_are_not_message_text(self):
        author = f"{NAME} <{EMAIL}>"
        for command in (
            f"GIT_AUTHOR_NAME='{NAME}' GIT_COMMITTER_EMAIL={EMAIL} git commit -m 'a: B'",
            f'git -c user.name="{NAME}" -c user.email={EMAIL} commit -m "a: B"',
            f"git -c 'user.name={NAME}' commit -m 'a: B'",
            f"git commit --author='{author}' -m 'a: B'",
            f'git commit --author "{author}" -m "a: B"',
        ):
            with self.subTest(command=command):
                self.assertAllowed(self.hook(command + " -- base.md"))

    def test_m2_trailer_lines_are_not_message_text(self):
        trailers = f"Co-authored-by: {NAME} <{EMAIL}>\nSigned-off-by: {NAME} <{EMAIL}>"
        for command in (
            f"git commit -m 'a: B' -m '{trailers}' -- base.md",
            f"git commit -m \"$(cat <<'EOF'\na: B\n\n{trailers}\nEOF\n)\" -- base.md",
            f"git commit -m 'a: B' -m 'Signed-off-by: {NAME}' -- base.md",
        ):
            with self.subTest(command=command):
                self.assertAllowed(self.hook(command))

    def test_m2_text_around_a_trailer_is_still_checked(self):
        message = f"a: B\n\nSigned-off-by: x <y>\nfor {NICK}"
        self.assertDenied(self.message(message), NICK)

    def test_m2_the_repo_path_is_not_message_text(self):
        (self.home / ".gitconfig").write_text("[user]\n\tname = repo\n")
        command = f"git -C {self.repo} commit -m 'a: B' -- base.md"
        self.assertAllowed(self.hook(command))

    def test_m3_a_message_file_is_checked(self):
        (self.repo / "msg.txt").write_text(f"a: B\n\nfor {NICK}\n")
        for option in ("-F msg.txt", "-Fmsg.txt", "--file msg.txt", "--file=msg.txt"):
            with self.subTest(option=option):
                self.assertDenied(self.hook(f"git commit {option} -- base.md"), NICK)
        command = f"git -C {self.repo} commit -F msg.txt -- base.md"
        self.assertDenied(self.hook(command, cwd=self.home), NICK)

    def test_m3_a_clean_or_missing_message_file_passes(self):
        (self.repo / "msg.txt").write_text(f"a: B\n\nSigned-off-by: {NAME} <{EMAIL}>\n")
        for name in ("msg.txt", "missing.txt"):
            with self.subTest(name=name):
                self.assertAllowed(self.hook(f"git commit -F {name} -- base.md"))


class FileTest(Host):
    COMMIT = "git commit -m 'a: B' -- "

    def test_f1_nickname_is_reported_with_its_line(self):
        self.write("docs/a.md", f"one\ntwo\nby {NICK}\n")
        self.assertDenied(self.hook(self.COMMIT + "docs/a.md"), "docs/a.md:3")

    def test_f1_unstaged_change_and_non_ascii_path(self):
        self.write("資料.md", "ok\n")
        self.commit_all()
        self.write("資料.md", f"{NICK}\n", add=False)
        self.assertDenied(self.hook(self.COMMIT + "資料.md"), "資料.md:1")

    def test_f1_the_attribute_exempts_only_its_files(self):
        self.write(".gitattributes", "docs/私.md allow-nickname\n")
        self.write("docs/私.md", f"{NICK}\n")
        self.write("other.md", f"{NICK}\n")
        self.assertAllowed(self.hook(self.COMMIT + "docs/私.md"))
        proc = self.hook(self.COMMIT + "docs/私.md other.md")
        self.assertDenied(proc, "other.md:1")
        self.assertNotIn("私.md", proc.stderr)

    def test_f1_name_and_email_in_files_are_not_checked(self):
        self.write("a.md", f"{NAME} {EMAIL}\n")
        self.assertAllowed(self.hook(self.COMMIT + "a.md"))

    def test_f1_without_pathspec_every_change_is_checked(self):
        self.write("a.md", f"{NICK}\n")
        for command in (
            "git commit --amend --no-edit",
            "git commit --amend --no-edit > /dev/null 2>&1",
            "git commit -a -m 'a: B'",
        ):
            with self.subTest(command=command):
                self.assertDenied(self.hook(command), "a.md:1")

    def test_f2_other_uncommitted_changes_are_ignored(self):
        self.write("theirs.md", f"{NICK}\n")
        self.write("mine.md", "ok\n")
        for command in (
            self.COMMIT + "mine.md",
            self.COMMIT + "mine.md 2>&1",
            self.COMMIT + "mine.md > /dev/null",
        ):
            with self.subTest(command=command):
                self.assertAllowed(self.hook(command))
        for tail in ("mine.md theirs.md", "theirs.md > /dev/null"):
            with self.subTest(tail=tail):
                self.assertDenied(self.hook(self.COMMIT + tail), "theirs.md:1")

    def test_f2_pathspecs_resolve_from_the_cwd_and_dash_c(self):
        self.write("sub/a.md", f"{NICK}\n")
        self.write("sub/b.md", "ok\n")
        sub = self.repo / "sub"
        self.assertDenied(self.hook(self.COMMIT + "a.md", cwd=sub), "sub/a.md:1")
        self.assertAllowed(self.hook(self.COMMIT + "b.md", cwd=sub))
        command = f"git -C {sub} commit -m 'a: B' -- a.md"
        self.assertDenied(self.hook(command, cwd=self.home), "sub/a.md:1")

    def test_f2_home_relative_repo_and_pathspec(self):
        self.write("a.md", f"{NICK}\n")
        link = self.home / "link"
        link.symlink_to(self.repo)
        for command in (
            "git -C ~/link commit -m 'a: B' -- a.md",
            "git -C $HOME/link commit -m 'a: B' -- ~/link/a.md",
        ):
            with self.subTest(command=command):
                self.assertDenied(self.hook(command, cwd=self.home), "a.md:1")

    def test_f3_deleted_binary_and_symlink_are_skipped(self):
        self.write("gone.md", f"{NICK}\n")
        self.commit_all()
        self.git("rm", "-q", "gone.md")
        self.write("blob.bin", b"\0" + NICK.encode())
        (self.home / "outside.md").write_text(f"{NICK}\n")
        (self.repo / "link").symlink_to(self.home / "outside.md")
        self.git("add", "link")
        self.assertAllowed(self.hook(self.COMMIT + "gone.md blob.bin link"))

    def test_f3_repo_without_head_checks_what_is_staged(self):
        fresh = self.home / "fresh"
        self.git("init", "-q", str(fresh), cwd=self.home)
        (fresh / "a.md").write_text(f"{NICK}\n")
        self.git("add", "a.md", cwd=fresh)
        self.assertDenied(
            self.hook("git commit -m 'a: B' -- a.md", cwd=fresh), "a.md:1"
        )


class CodexTest(Host):
    def codex(self, tool: str, tool_input: dict) -> subprocess.CompletedProcess:
        return self.run_payload(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": tool,
                "tool_input": tool_input,
                "cwd": str(self.home),
            }
        )

    def test_c1_command_string_and_workdir(self):
        self.write("a.md", f"{NICK}\n")
        command = "git commit -m 'a: B' -- a.md"
        for tool, key in (
            ("exec_command", "cmd"),
            ("shell_command", "command"),
            ("functions.exec_command", "cmd"),
        ):
            with self.subTest(tool=tool):
                proc = self.codex(tool, {key: command, "workdir": str(self.repo)})
                self.assertDenied(proc, "a.md:1")

    def test_c1_command_list(self):
        for command in (
            ["bash", "-lc", f"git commit -m 'a: {NICK}' -- base.md"],
            ["git", "commit", "-m", f"a: {NICK}", "--", "base.md"],
            ["git", "-c", "a.b=c", "commit", "-m", f"a: {NICK}", "--", "base.md"],
        ):
            with self.subTest(command=command):
                proc = self.codex(
                    "Bash", {"command": command, "workdir": str(self.repo)}
                )
                self.assertDenied(proc, NICK)


class RegistrationTest(unittest.TestCase):
    def test_c2_both_clients_run_it_before_shell_calls(self):
        files = HOOK.parents[1]
        claude = json.loads((files / "claude_managed-extensions.json").read_text())
        codex = tomllib.loads((files / "codex_config.toml").read_text())
        for client, config in (("claude", claude), ("codex", codex)):
            with self.subTest(client=client):
                matchers = [
                    group["matcher"]
                    for group in config["hooks"]["PreToolUse"]
                    for hook in group["hooks"]
                    if hook["command"].endswith("/hooks/deny_names_in_commit.py")
                ]
                self.assertEqual(len(matchers), 1)
                self.assertRegex("Bash", matchers[0])


class ScopeTest(Host):
    def test_o1_other_commands_pass(self):
        self.write("a.md", f"{NICK}\n")
        for command in (
            f"git log --grep {NICK}",
            f"echo 'git commit -m {NICK}'",
            f"git commit-graph write {NICK}",
            "git status",
        ):
            with self.subTest(command=command):
                self.assertAllowed(self.hook(command))

    def test_o1_unusable_payloads_pass(self):
        commit = f"git commit -m {NICK}"
        for payload in (
            "not json",
            "[]",
            {"tool_name": "Write", "tool_input": {"command": commit}},
            {"tool_name": "Bash", "tool_input": None},
            {"tool_name": "Bash", "tool_input": {"command": 1}},
        ):
            with self.subTest(payload=payload):
                self.assertAllowed(self.run_payload(payload))

    def test_o1_outside_a_repo_the_message_is_still_checked(self):
        self.assertDenied(self.hook(f"git commit -m 'a: {NICK}'", cwd=self.home), NICK)

    def test_o2_denial_explains_and_changes_nothing(self):
        self.write("a.md", f"{NICK}\n")
        self.write("b.md", f"{NICK}\n", add=False)
        before = self.git("status", "--porcelain")
        proc = self.hook(f"git commit -m 'a: {NICK}' -- a.md")
        self.assertDenied(proc, "本文", "a.md:1", "ユーザー", "変更していません")
        self.assertEqual(self.git("status", "--porcelain"), before)
        self.assertEqual((self.repo / "a.md").read_text(), f"{NICK}\n")


if __name__ == "__main__":
    unittest.main()
