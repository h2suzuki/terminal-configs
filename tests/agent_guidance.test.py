"""Keep shared instructions identical and client-specific differences explicit."""

import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "files" / "claude_managed-hooks")
)
from deny_names_in_commit import nickname_matcher

ROOT = Path(__file__).resolve().parents[1]
FILES = ROOT / "files"


class AgentGuidanceTest(unittest.TestCase):
    def test_shared_guidance_and_personal_scope(self):
        codex = (FILES / "codex_user-AGENTS.md").read_text()
        managed = (FILES / "claude_managed-CLAUDE.md").read_text()
        personal = (FILES / "claude_user-CLAUDE.md").read_text()
        personal_heading = "## user の名称\n"
        claude_heading = "## Claude Code 固有の最終行書式\n"
        codex_shared, codex_personal = codex.split(personal_heading)
        claude_shared, claude_only = managed.split(claude_heading)

        self.assertEqual(codex_shared, claude_shared)
        self.assertEqual(personal_heading + codex_personal, personal)
        self.assertIn("commit の実行・保留・タイミング・粒度", claude_shared)
        self.assertIn("ホームディレクトリの絶対パスをハードコードしない", codex_shared)
        self.assertNotIn("commit", personal)
        self.assertNotIn(personal_heading, managed)
        self.assertIn("Stop hook", claude_only)
        self.assertIn("communication-lint", claude_only)
        self.assertIn("[結論]", claude_only)
        self.assertIn("[質問]", claude_only)

    @staticmethod
    def tracked(*args: str) -> list[str]:
        proc = subprocess.run(
            ["git", *args], cwd=ROOT, capture_output=True, check=True, text=True
        )
        return proc.stdout.split("\0")[:-1]

    def test_only_the_personal_guidance_may_hold_the_nickname(self):
        """The two files that say how to address the user are the only ones a commit may record the nickname in."""
        files = self.tracked("ls-files", "-z")
        fields = self.tracked("check-attr", "-z", "allow-nickname", "--", *files)
        allowed = {
            fields[i] for i in range(0, len(fields), 3) if fields[i + 2] == "set"
        }
        self.assertEqual(
            allowed, {"files/claude_user-CLAUDE.md", "files/codex_user-AGENTS.md"}
        )
        matcher = nickname_matcher(str(ROOT))
        if matcher is None:
            self.skipTest("git config user.nickname is not set on this host")
        found = [
            name
            for name in files
            if name not in allowed
            and (ROOT / name).is_file()
            and matcher.search((ROOT / name).read_bytes().decode("utf-8", "ignore"))
        ]
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
