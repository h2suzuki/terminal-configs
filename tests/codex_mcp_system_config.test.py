"""Codex takes every MCP server from the system config; setup leaves the user config to Codex."""

import os
import re
import stat
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRUNER = ROOT / "files/codex_prune_user_mcp"
LAUNCHER = ROOT / "files/chrome_devtools_mcp"
INSTALLERS = ("files/install_claude_extensions", "files/install_typesafe_extensions")
BASIS = """
根拠: ユーザーが了承した提案 2026-10-18 了承「これが機能するなら、やってもよい。」/ 提案「導入スクリプトから、login ユーザーに対する codex mcp add と remove を無くします。chrome-devtools も system 設定に移します（root だけが要る --no-sandbox は、root のユーザー設定に残します）。そのうえで、今あるユーザー設定の写しを 1 回だけ消します。これでユーザー設定に残るのは、Codex 自身の状態だけになります。」
根拠: 外部の契約 openai/codex rust-v0.163.0 codex-rs/cli/src/mcp_cmd.rs run_add / run_remove 「let mut servers = load_global_mcp_servers」…「.replace_mcp_servers(&servers)」(load_global_mcp_servers は system 層を含む effective_config を読む)
"""


class SystemConfigTest(unittest.TestCase):
    __doc__ = "分類: 結合インタフェース" + BASIS

    def test_system_config_defines_every_codex_mcp_server(self):
        servers = tomllib.loads((ROOT / "files/codex_config.toml").read_text())[
            "mcp_servers"
        ]
        self.assertLessEqual(
            {"chrome-devtools", "codegraph", "cloud-run", "jev", "mytask"}, set(servers)
        )
        self.assertEqual(servers["chrome-devtools"]["command"], "chrome_devtools_mcp")

    def test_setup_never_runs_codex_mcp_add_or_remove(self):
        for installer in INSTALLERS:
            with self.subTest(installer=installer):
                commands = [
                    line
                    for line in (ROOT / installer).read_text().splitlines()
                    if not line.lstrip().startswith("#")
                ]
                self.assertFalse(
                    [
                        line
                        for line in commands
                        if re.search(r"\bcodex mcp (add|remove)\b", line)
                    ]
                )

    def test_setup_prunes_the_user_copies_and_deploys_both_tools(self):
        setup = (ROOT / "files/setup_user_environment").read_text()
        self.assertLess(
            setup.index("run install_typesafe_extensions"),
            setup.index("run codex_prune_user_mcp\n"),
        )
        for base in ("debian12.sh", "ubuntu2404-wsl.sh"):
            text = (ROOT / base).read_text()
            for tool in ("codex_prune_user_mcp", "chrome_devtools_mcp"):
                with self.subTest(base=base, tool=tool):
                    self.assertRegex(text, rf"\ncopy {tool} +/usr/local/bin/{tool}\n")
                    self.assertTrue(os.access(ROOT / "files" / tool, os.X_OK))


class PrunerTest(unittest.TestCase):
    __doc__ = "分類: 結合インタフェース" + BASIS

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.system = self.root / "system.toml"
        self.system.write_text(
            '[mcp_servers.mytask]\ncommand = "/usr/local/bin/mytask"\n\n'
            '[mcp_servers.codegraph]\ncommand = "codegraph"\n'
        )
        self.user = self.root / "codex/config.toml"
        self.user.parent.mkdir()

    def prune(self):
        return subprocess.run(
            [str(PRUNER), "--system", str(self.system), "--user", str(self.user)],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_drops_only_the_copies_of_system_servers(self):
        kept = (
            '[plugins."agent-coord@terminal-configs"]\nenabled = true\n\n'
            '[mcp_servers.mine]\ncommand = "mine"\n\n'
        )
        self.user.write_text(
            kept
            + '[mcp_servers.mytask]\ncommand = "/usr/local/bin/mytask"\n\n'
            + '[mcp_servers.mytask.env]\nCODEX_MCP_PROTOCOL_VERSION = "2026-07-28"\n\n'
            + '[mcp_servers.codegraph]\ncommand = "codegraph"\n'
        )
        self.user.chmod(0o600)
        result = self.prune()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.user.read_text(), kept)
        self.assertEqual(stat.S_IMODE(self.user.stat().st_mode), 0o600)
        before = self.user.stat().st_mtime_ns
        self.assertEqual(self.prune().returncode, 0)
        self.assertEqual(self.user.stat().st_mtime_ns, before)

    def test_missing_user_config_stays_missing(self):
        result = self.prune()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.user.exists())


class LauncherTest(unittest.TestCase):
    """分類: 結合インタフェース
    根拠: ユーザーが了承した提案 2026-10-18 了承「これが機能するなら、やってもよい。」/ 提案「chrome-devtools も system 設定に移します」
    根拠: 外部の契約 Chromium の起動時の拒否 「Running as root without --no-sandbox is not supported. See https://crbug.com/638180.」
    """

    def run_as(self, uid):
        with tempfile.TemporaryDirectory() as temp:
            stubs = Path(temp)
            (stubs / "id").write_text(f"#!/bin/sh\necho {uid}\n")
            (stubs / "npx").write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
            for stub in stubs.iterdir():
                stub.chmod(0o755)
            result = subprocess.run(
                [str(LAUNCHER)],
                env={**os.environ, "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}"},
                capture_output=True,
                text=True,
                check=True,
            )
        return result.stdout.splitlines()

    def test_only_root_runs_chrome_without_its_sandbox(self):
        self.assertNotIn("--chrome-arg=--no-sandbox", self.run_as(1000))
        self.assertIn("--chrome-arg=--no-sandbox", self.run_as(0))
        self.assertIn("chrome-devtools-mcp@latest", self.run_as(1000))


if __name__ == "__main__":
    unittest.main()
