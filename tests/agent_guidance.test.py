"""Keep shared instructions identical and client-specific differences explicit."""

import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = ROOT / "files"
PERSONAL_SECTION = re.compile(r"^## user の名称\n.*?(?=^## |\Z)", re.M | re.S)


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

    def test_the_personal_name_stays_in_its_own_section(self):
        """The section that defines how to address the user is the only committed text that may name them."""
        section = PERSONAL_SECTION.search((FILES / "claude_user-CLAUDE.md").read_text())
        assert section
        names = set(re.findall(r"(?:[A-Z]\.){2,}", section.group(0)))
        self.assertTrue(names)
        pattern = re.compile(
            "|".join(rf"(?<![A-Za-z]){re.escape(n[:-1])}(?![A-Za-z])" for n in names)
        )
        tracked = subprocess.run(
            ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True
        ).stdout.decode()
        found = []
        for name in filter(None, tracked.split("\0")):
            path = ROOT / name
            if path.is_file():
                text = path.read_bytes().decode("utf-8", "ignore")
                if pattern.search(PERSONAL_SECTION.sub("", text)):
                    found.append(name)
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
