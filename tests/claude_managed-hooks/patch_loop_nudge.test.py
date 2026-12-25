#!/usr/bin/env python3
"""Tests for patch_loop_nudge.py: which histories make it speak, and that it never blocks an edit.

  C1  two repairing commits in a row that each add ten lines or more -> one additionalContext that names the file,
      both commits and the design-before-patching skill
  C2  it stays silent when one of the last two repairs is small or removes lines, when there is only one, when the
      commits are not repairs, when they are older than the window, and for a file that is not in a repository
  C3  it speaks once per session and file, and again in another session
  C4  exit 0 and no decision in every case, a broken payload included
"""

import json
import os
import subprocess
import tempfile
import unittest

HOOK = os.path.join(os.path.dirname(__file__), "..", "..", "files", "claude_managed-hooks", "patch_loop_nudge.py")


class PatchLoopNudge(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = os.path.join(self.tmp.name, "repo")
        os.mkdir(self.repo)
        self.file = os.path.join(self.repo, "gate.py")
        self.lines = 5
        self.git("init", "-q")
        self.commit("gate: Add the gate", 0)

    def git(self, *args: str, date: str | None = None) -> None:
        env = os.environ | {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
        if date:
            env |= {"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
        who = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run(["git", *who, *args], cwd=self.repo, env=env, check=True, capture_output=True)

    def commit(self, subject: str, growth: int, date: str | None = None) -> None:
        self.lines += growth
        with open(self.file, "w") as f:
            f.writelines(f"line {i} {subject if i == 0 else ''}\n" for i in range(self.lines))
        self.git("add", "gate.py")
        self.git("commit", "-qm", subject, date=date)

    def run_hook(self, session: str = "s1", file: str | None = None, raw: str | None = None) -> str:
        payload = {"tool_name": "Edit", "session_id": session, "tool_input": {"file_path": file or self.file}}
        out = subprocess.run(
            ["python3", HOOK],
            input=raw if raw is not None else json.dumps(payload),
            env=os.environ | {"TMPDIR": self.tmp.name},
            capture_output=True,
            text=True,
        )
        self.assertEqual((out.returncode, out.stderr), (0, ""))
        if not out.stdout:
            return ""
        said = json.loads(out.stdout)["hookSpecificOutput"]
        self.assertNotIn("permissionDecision", said)
        return said["additionalContext"]

    def test_c1_two_growing_repairs(self) -> None:
        self.commit("gate: Fix the first hole", 12)
        self.commit("gate: Handle the second hole", 20)
        said = self.run_hook()
        for part in ("gate.py", "Fix the first hole (+12)", "Handle the second hole (+20)", "design-before-patching"):
            self.assertIn(part, said)

    def test_c2_silent(self) -> None:
        histories = {
            "one repair": [("gate: Fix a", 30)],
            "small": [("gate: Fix a", 30), ("gate: Fix b", 3)],
            "removes": [("gate: Fix a", 30), ("gate: Fix b", -10)],
            "not repairs": [("gate: Add a", 30), ("gate: Rename b", 30)],
        }
        for name, commits in histories.items():
            with self.subTest(name):
                self.setUp()
                for subject, growth in commits:
                    self.commit(subject, growth)
                self.assertEqual(self.run_hook(), "")

    def test_c2_old_or_outside(self) -> None:
        self.commit("gate: Fix a", 30, date="2020-01-01T00:00:00Z")
        self.commit("gate: Fix b", 30, date="2020-01-02T00:00:00Z")
        self.assertEqual(self.run_hook(), "")
        outside = os.path.join(self.tmp.name, "note.txt")
        with open(outside, "w") as f:
            f.write("x")
        self.assertEqual(self.run_hook(file=outside), "")

    def test_c3_once_per_session(self) -> None:
        self.commit("gate: Fix a", 30)
        self.commit("gate: Fix b", 30)
        self.assertTrue(self.run_hook("s1"))
        self.assertEqual(self.run_hook("s1"), "")
        self.assertTrue(self.run_hook("s2"))

    def test_c4_never_blocks(self) -> None:
        for raw in ("", "{", "[]", '{"tool_name": "Edit"}'):
            self.assertEqual(self.run_hook(raw=raw), "")


if __name__ == "__main__":
    unittest.main()
