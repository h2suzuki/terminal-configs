#!/usr/bin/env python3
"""Black-box tests for design_consult_gate.py: a fake `claude` on PATH and made-up transcripts.

The rows copy the shapes of real transcript records; their text is invented.

Contract (each claim maps to the tests carrying its id):
  D1  inside a hook child nothing happens
  D2  without the consultant definition nothing happens
  D3  without a typed message nothing happens; one queued while the assistant worked counts
  D4  a consultant or Fable launch since the latest typed message passes; a fork, a sidechain row and
      earlier launches do not
  D5  this check's own send-back since the latest typed message passes, however the record marks it
  D6  NG wakes the session (exit 2) with the subject and both ways out on stderr
  D7  when the check cannot be done the session stays asleep and a systemMessage says why
  D8  the material holds typed messages, consultations, send-backs and the final reply, nothing else
  D9  `claude` runs as Haiku at low effort, without tools, with JSON output, from `/`, for 30 seconds
  D10 the material is capped: 2000 chars per entry, 8000 of timeline (newest), 8000 + 4000 of reply
  D11 no regular expression judges the reply: any wording reaches Haiku
  D12 a transcript line that is not JSON is skipped
  D13 NG is dropped when a message, a consultation or a send-back arrived while Haiku judged
  D14 it is registered to run in the background, so no reply waits for it
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

FILES = Path(__file__).resolve().parents[2] / "files"
HOOK = FILES / "claude_managed-hooks" / "design_consult_gate.py"
CONSULTANT = "/etc/claude-code/.claude/agents/consultant.md"
SEND_BACK = "design-gate: この返答は設計・方針の提案「"
REPLY = "キャッシュは常駐プロセスに持たせる案を推奨します。この設計で合意か。"

FAKE_CLAUDE = f"""#!{sys.executable}
import json, os, sys, time
with open(os.environ["FAKE_LOG"], "w") as f:
    json.dump({{"argv": sys.argv[1:], "stdin": sys.stdin.read(), "cwd": os.getcwd(),
               "child": os.environ.get("CLAUDE_HOOK_CHILD")}}, f)
time.sleep(float(os.environ.get("FAKE_SLEEP", "0")))
if "FAKE_ARRIVES" in os.environ:
    with open(os.environ["FAKE_TRANSCRIPT"], "a") as f:
        f.write(os.environ["FAKE_ARRIVES"] + "\\n")
sys.stderr.write("boom\\nsecond line\\n")
sys.stdout.write(os.environ["FAKE_STDOUT"])
sys.exit(int(os.environ.get("FAKE_RC", "0")))
"""

# loaded through PYTHONPATH: stands in for the deployed consultant definition and records the time limit
PROBE = f"""\
import os, subprocess
_isfile = os.path.isfile
def isfile(path):
    return _isfile(os.environ["FAKE_CONSULTANT"] if path == {CONSULTANT!r} else path)
os.path.isfile = isfile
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


def row(kind: str, **fields) -> dict:
    return {"type": kind, "isSidechain": False, "userType": "external", **fields}


def human(content, **fields) -> dict:
    return row(
        "user",
        origin={"kind": "human"},
        promptSource="typed",
        message={"role": "user", "content": content},
        **fields,
    )


def queued(prompt, kind: str = "human", **origin) -> dict:
    """A message typed while the assistant was working."""
    attachment = {
        "type": "queued_command",
        "prompt": prompt,
        "commandMode": "prompt",
        "origin": {"kind": kind, **origin},
    }
    if kind == "human":
        attachment["humanTurn"] = True
    return row("attachment", attachment=attachment)


def block(kind: str, content: list, **fields) -> dict:
    message = {"id": "msg_x", "role": "assistant", "content": content}
    return row("assistant", message={**message, "stop_reason": kind}, **fields)


def said(text: str) -> dict:
    return block("end_turn", [{"type": "text", "text": text}])


def launch(description: str = "Draft a design", *, side: bool = False, **inp) -> dict:
    use = {
        "type": "tool_use",
        "id": "toolu_x",
        "name": "Agent",
        "input": {"description": description, "prompt": "brief-body", **inp},
    }
    return {**block("tool_use", [use]), "isSidechain": side}


def tool_use(name: str, **inp) -> dict:
    use = {"type": "tool_use", "id": "toolu_x", "name": name, "input": inp}
    return block("tool_use", [use])


def consult(description: str = "Draft a design") -> dict:
    return launch(description, subagent_type="consultant")


def result(text: str) -> dict:
    content = [{"type": "tool_result", "tool_use_id": "toolu_x", "content": text}]
    return row("user", toolUseResult=text, message={"role": "user", "content": content})


def notice(text: str) -> dict:
    """What a background task or a waking hook leaves."""
    return row(
        "user",
        origin={"kind": "task-notification", "producer": "session-task"},
        promptSource="system",
        message={"role": "user", "content": text},
    )


def feedback(text: str) -> dict:
    """What a Stop hook that wakes the session leaves."""
    return notice(
        "<task-notification>\n<summary>Stop hook feedback</summary>\n</task-notification>\n"
        f'<system-reminder>\nStop hook blocking error from command "Stop": {text}\n</system-reminder>'
    )


def sent_back(subject: str = "常駐プロセスのキャッシュ") -> dict:
    return feedback(f"{SEND_BACK}{subject}」に見えますが、記録にありません。")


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
        (self.tmp / "sitecustomize.py").write_text(PROBE)
        consultant = self.tmp / "consultant.md"
        consultant.write_text("---\nname: consultant\n---\n")
        self.log = self.tmp / "claude.json"
        self.transcript = self.tmp / "session.jsonl"
        self.env = {
            **{k: v for k, v in os.environ.items() if k != "CLAUDE_HOOK_CHILD"},
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "PYTHONPATH": str(self.tmp),
            "FAKE_CONSULTANT": str(consultant),
            "FAKE_LOG": str(self.log),
            "FAKE_TRANSCRIPT": str(self.transcript),
            "FAKE_STDOUT": reply("OK"),
        }

    def write(self, rows: list, tail: str = "") -> None:
        lines = [json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in rows]
        self.transcript.write_text("".join(f"{line}\n" for line in lines) + tail)

    def run_hook(
        self,
        rows: list | None = None,
        *,
        text: str = REPLY,
        active: bool = False,
        body: str | None = None,
        **env: str,
    ):
        self.log.unlink(missing_ok=True)
        self.write([human("設定の読み込みを速くして")] if rows is None else rows)
        payload = {
            "session_id": "s",
            "transcript_path": str(self.transcript),
            "hook_event_name": "Stop",
            "stop_hook_active": active,
            "last_assistant_message": text,
        }
        return subprocess.run(
            [sys.executable, str(HOOK)],
            input=json.dumps(payload) if body is None else body,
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

    def timeline(self) -> str:
        return self.section("timeline")

    def assert_silent(self, out) -> None:
        self.assertEqual((out.returncode, out.stdout, out.stderr), (0, "", ""))
        self.assertFalse(self.log.exists(), "claude was asked")

    def assert_asked(self, out) -> None:
        self.assertEqual((out.returncode, out.stdout, out.stderr), (0, "", ""))
        self.call()


class PassTest(HookCase):
    def test_d1_hook_child_does_nothing(self):
        self.assert_silent(self.run_hook(CLAUDE_HOOK_CHILD="1"))
        self.assert_asked(self.run_hook())

    def test_d2_missing_consultant_definition(self):
        self.assert_silent(self.run_hook(FAKE_CONSULTANT=str(self.tmp / "none.md")))
        self.assert_asked(self.run_hook())

    def test_d3_no_typed_message(self):
        peer = row(
            "user",
            isMeta=True,
            origin={"kind": "peer"},
            message={"role": "user", "content": "from another session"},
        )
        summary = row(
            "user",
            isCompactSummary=True,
            message={"role": "user", "content": "summary of the session"},
        )
        for name, rows in (
            ("empty", []),
            ("assistant only", [said("hello")]),
            ("peer", [peer]),
            ("notification", [notice("task done")]),
            ("queued notification", [queued("task done", "task-notification")]),
            # a session's own name can be the word the line filter looks for
            (
                "peer named human",
                [{**peer, "origin": {"kind": "peer", "name": "human"}}],
            ),
            ("queued peer named human", [queued("x", "peer", name="human")]),
            ("compaction", [summary]),
            ("sidechain", [human("x", isSidechain=True)]),
        ):
            with self.subTest(name=name):
                self.assert_silent(self.run_hook(rows))

    def test_d3_message_queued_during_a_turn_counts(self):
        self.assert_asked(self.run_hook([queued("設定の読み込みを速くして")]))
        self.assertEqual(self.timeline(), "user: 設定の読み込みを速くして")

    def test_d4_consultation_since_the_latest_message_passes(self):
        for name, agent in (
            ("consultant", consult()),
            ("plugin consultant", launch(subagent_type="probe:consultant")),
            ("fable model", launch(subagent_type="Plan", model="fable")),
            ("fable without type", launch(model="fable")),
        ):
            with self.subTest(name=name):
                self.assert_silent(self.run_hook([human("直して"), agent]))

    def test_d4_other_launches_do_not_count(self):
        for name, agent in (
            ("implementer", launch(subagent_type="implementer")),
            ("opus", launch(subagent_type="general-purpose", model="opus")),
            ("fork ignores the model", launch(subagent_type="fork", model="fable")),
            ("look-alike", launch(subagent_type="my-consultant")),
            ("sidechain", launch(side=True, subagent_type="consultant")),
            ("another tool", tool_use("Workflow", model="fable", label="Agent")),
        ):
            with self.subTest(name=name):
                self.assert_asked(self.run_hook([human("直して"), agent]))
                self.assertEqual(self.timeline(), "user: 直して")

    def test_d4_consultation_before_the_latest_message_is_listed(self):
        for name, last in (("typed", human("次の件")), ("queued", queued("次の件"))):
            with self.subTest(name=name):
                rows = [human("直して"), consult("Cache design"), last]
                self.assert_asked(self.run_hook(rows))
                self.assertEqual(
                    self.timeline(),
                    "user: 直して\nconsultation: Cache design\nuser: 次の件",
                )

    def test_d5_own_send_back_passes(self):
        rows = [human("直して"), said(REPLY), sent_back(), said("理由")]
        self.assert_silent(self.run_hook(rows))
        # a later turn, started by a finished background task
        self.assert_silent(self.run_hook([*rows, notice("task done")]))

    def test_d5_own_send_back_passes_however_it_is_marked(self):
        """A mark that a new version renames must not turn one send-back into an endless loop."""
        bare = {k: v for k, v in sent_back().items() if k != "origin"}
        words = sent_back()["message"]["content"]
        for name, record in (
            (
                "blocking hook",
                {**bare, "hookFeedback": {"event": "Stop"}, "isMeta": True},
            ),
            ("unknown origin", {**bare, "origin": {"kind": "something-new"}}),
            ("no mark", bare),
            ("delivered during a turn", queued(words, "task-notification")),
        ):
            with self.subTest(name=name):
                self.assert_silent(self.run_hook([human("直して"), record]))

    def test_d5_reply_another_stop_hook_asked_for_is_judged(self):
        """When another Stop hook blocks, this one is not started for that reply."""
        rows = [human("直して"), feedback("another-check: 先に更新する")]
        self.assert_asked(self.run_hook(rows, active=True))
        self.assertEqual(self.timeline(), "user: 直して")

    def test_d5_send_back_before_the_latest_message_is_listed(self):
        rows = [human("直して"), sent_back("常駐化"), human("次の件")]
        self.assert_asked(self.run_hook(rows))
        self.assertEqual(
            self.timeline(), "user: 直して\nsent back: 常駐化\nuser: 次の件"
        )

    def test_d5_quoted_send_back_does_not_count(self):
        quote = f"{SEND_BACK}案」に見えますが"
        side = {**sent_back(), "isSidechain": True}
        for name, extra in (
            ("typed", human(quote)),
            ("tool result", result(quote)),
            ("assistant", said(quote)),
            ("sidechain", side),
        ):
            with self.subTest(name=name):
                self.assert_asked(self.run_hook([human("直して"), extra]))
                self.assertNotIn("sent back:", self.timeline())


class VerdictTest(HookCase):
    def test_d6_ng_wakes_with_the_subject_and_both_ways_out(self):
        out = self.run_hook(FAKE_STDOUT=reply("NG: 常駐プロセスのキャッシュ\nmore\n"))
        self.assertEqual((out.returncode, out.stdout), (2, ""), out.stderr)
        self.assertTrue(
            out.stderr.startswith(f"{SEND_BACK}常駐プロセスのキャッシュ」に見えますが"),
            out.stderr,
        )
        for part in (
            "(1) 相談が要る場合: `design-and-advice` skill を読み",
            '`subagent_type: "consultant"` で起動する',
            "(2) 相談が要らない場合: 理由を 1 行書いて終える",
            "ユーザーの発言 1 回につき 1 度だけで、次の返答は止めません",
            "この検査は返答もファイルも変更していません",
        ):
            self.assertIn(part, out.stderr)
        self.assertNotIn("more", out.stderr)

    def test_d6_subject_is_cut_at_80_characters(self):
        for verdict, subject in (
            ("NG: " + "件" * 100, "件" * 80),
            ("NG：全角の区切り", "全角の区切り"),
            ("NG", ""),
        ):
            with self.subTest(verdict=verdict[:10]):
                out = self.run_hook(FAKE_STDOUT=reply(verdict))
                self.assertEqual(out.returncode, 2, out.stderr)
                self.assertIn(f"{SEND_BACK}{subject}」に見えますが", out.stderr)

    def test_d6_blank_space_around_the_verdict_is_ignored(self):
        self.assert_asked(self.run_hook(FAKE_STDOUT=reply("\n OK \n")))
        out = self.run_hook(FAKE_STDOUT=reply("\nNG: 常駐化\n"))
        self.assertIn(f"{SEND_BACK}常駐化」", out.stderr)

    def test_d5_d6_own_send_back_is_recognised_when_fed_back(self):
        first = self.run_hook(FAKE_STDOUT=reply("NG: 常駐化の設計"))
        self.assertEqual(first.returncode, 2, first.stderr)
        rows = [human("直して"), said(REPLY), feedback(first.stderr.strip())]
        ng = reply("NG: 常駐化の設計")
        self.assert_silent(self.run_hook(rows, FAKE_STDOUT=ng))
        self.assert_asked(self.run_hook([*rows, human("次の件")]))
        self.assertIn("\nsent back: 常駐化の設計\n", self.timeline())

    def test_d13_ng_is_dropped_when_the_matter_moved_on(self):
        for name, late, code in (
            ("typed", human("その案で進めて"), 0),
            ("queued", queued("その案で進めて"), 0),
            ("consultation", consult(), 0),
            ("send-back", sent_back(), 0),
            ("assistant text", said("続き"), 2),
            ("another task", notice("task done"), 2),
        ):
            with self.subTest(name=name):
                arrives = json.dumps(late, ensure_ascii=False, separators=(",", ":"))
                out = self.run_hook(
                    FAKE_STDOUT=reply("NG: 常駐化"), FAKE_ARRIVES=arrives
                )
                self.call()
                self.assertEqual((out.returncode, out.stdout), (code, ""), out.stderr)
                self.assertEqual(bool(out.stderr), code == 2)


class MaterialTest(HookCase):
    def test_d8_only_typed_messages_consultations_send_backs_and_the_reply(self):
        rows = [
            human([{"type": "text", "text": "最初の依頼"}, {"type": "image"}]),
            said("past-reply"),
            launch("scout-title", subagent_type="scout"),
            result("tool-output"),
            consult("Cache design"),
            sent_back("常駐化"),
            queued("途中の指示\n二行目"),
            feedback("task-plan-first: other-hook"),
        ]
        self.assert_asked(self.run_hook(rows, text="final-reply\nline two"))
        self.assertEqual(
            self.call()["stdin"],
            "<timeline>\n"
            "user: 最初の依頼\n"
            "consultation: Cache design\n"
            "sent back: 常駐化\n"
            "user: 途中の指示\n二行目\n"
            "</timeline>\n"
            "<final_message>\n"
            "final-reply\nline two\n"
            "</final_message>",
        )

    def test_d10_each_entry_is_cut_at_2000_characters(self):
        self.assert_asked(self.run_hook([human("a" * 2500)]))
        self.assertEqual(self.timeline(), "user: " + "a" * 2000)

    def test_d10_the_newest_entries_within_8000_characters(self):
        sizes = (2000, 2000, 2000, 1973)  # with labels and newlines exactly 8000
        rows = [human(str(n) * size) for n, size in enumerate(sizes)]
        self.assert_asked(self.run_hook(rows))
        self.assertEqual(len(self.timeline()), 8000)
        self.assertTrue(self.timeline().startswith("user: 000"))
        rows[-1] = human("3" * 1974)
        self.assert_asked(self.run_hook(rows))
        self.assertTrue(self.timeline().startswith("user: 111"))
        self.assertTrue(self.timeline().endswith("user: " + "3" * 1974))

    def test_d10_nothing_older_than_the_first_entry_that_does_not_fit(self):
        rows = [human("old"), *(human(str(n) * 2000) for n in range(4))]
        self.assert_asked(self.run_hook(rows))
        self.assertNotIn("old", self.timeline())

    def test_d10_long_reply_keeps_head_and_tail(self):
        whole = "h" * 8000 + "t" * 4000
        self.assert_asked(self.run_hook(text=whole))
        self.assertEqual(self.section("final_message"), whole)
        self.assert_asked(self.run_hook(text="h" * 8000 + "m" + "t" * 4000))
        self.assertEqual(
            self.section("final_message"), "h" * 8000 + "\n…\n" + "t" * 4000
        )

    def test_d11_any_wording_reaches_haiku(self):
        for text in ("ありがとう", "done", "🧭 [質問] push してよいですか?"):
            with self.subTest(text=text):
                self.assert_asked(self.run_hook(text=text))
                self.assertEqual(self.section("final_message"), text)

    def test_d11_the_code_imports_no_regular_expressions(self):
        for path in (HOOK, HOOK.parent / "haiku_judge.py"):
            names = [
                alias.name
                for node in ast.walk(ast.parse(path.read_text()))
                if isinstance(node, (ast.Import, ast.ImportFrom))
                for alias in node.names
            ]
            self.assertNotIn("re", names, path.name)

    def test_d12_broken_line_is_skipped(self):
        self.log.unlink(missing_ok=True)
        self.write([human("直して")], tail='{"type":"user","origin":{"kind":"human"')
        payload = {"transcript_path": str(self.transcript)}
        out = subprocess.run(
            [sys.executable, str(HOOK)],
            input=json.dumps({**payload, "last_assistant_message": REPLY}),
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        self.assert_asked(out)
        self.assertEqual(self.timeline(), "user: 直して")


class ClaudeCallTest(HookCase):
    def test_d9_claude_is_a_cheap_toolless_child(self):
        self.assert_asked(self.run_hook())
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
        system = argv[argv.index("--system-prompt") + 1]
        self.assertIn("Answer NG only when all three hold", system)
        self.assertIn("Reply with one line", system)
        self.assertEqual((call["cwd"], call["child"]), ("/", "1"))
        self.assertEqual(Path(f"{self.log}.timeout").read_text(), "30")


class UncheckedTest(HookCase):
    def assert_unchecked(self, out) -> str:
        """D7: nothing wakes the session, and the reason is on record."""
        self.assertEqual((out.returncode, out.stderr), (0, ""))
        output = json.loads(out.stdout)
        self.assertEqual(list(output), ["systemMessage"])
        message = output["systemMessage"]
        self.assertTrue(
            message.startswith("design-gate: 設計の相談の検査ができなかった ("),
            message,
        )
        self.assertTrue(message.endswith("返答はそのまま通した。"), message)
        self.assertNotIn("\n", message)
        for secret in ("Reply with one line", "設定の読み込み", "常駐プロセス"):
            self.assertNotIn(secret, message)
        return message

    def test_d7_claude_failure(self):
        self.assertEqual(
            self.assert_unchecked(self.run_hook(FAKE_RC="3")),
            "design-gate: 設計の相談の検査ができなかった (claude が終了コード 3 で失敗)。返答はそのまま通した。",
        )

    def test_d7_claude_timeout(self):
        out = self.run_hook(FAKE_SLEEP="10", FAKE_TIMEOUT="0.5")
        self.assertIn("(claude が時間切れ)", self.assert_unchecked(out))

    def test_d7_odd_replies(self):
        for body in (
            "not json",
            "",
            "[]",
            "{}",
            json.dumps({"result": None}),
            reply(""),
            reply("たぶん大丈夫です"),
            reply("OKかもしれません"),
        ):
            with self.subTest(body=body):
                self.assert_unchecked(self.run_hook(FAKE_STDOUT=body))

    def test_d7_claude_missing(self):
        empty = self.tmp / "empty"
        empty.mkdir()
        message = self.assert_unchecked(self.run_hook(PATH=str(empty)))
        self.assertIn("claude", message)

    def test_d7_unreadable_transcript(self):
        payload = {"transcript_path": str(self.tmp / "gone.jsonl")}
        out = self.run_hook(
            body=json.dumps({**payload, "last_assistant_message": REPLY})
        )
        self.assertIn("FileNotFoundError", self.assert_unchecked(out))
        self.assertFalse(self.log.exists())

    def test_d7_unusable_payload_passes_silently(self):
        for body in (
            "{not json",
            "[]",
            "{}",
            json.dumps({"transcript_path": "x"}),
            json.dumps({"last_assistant_message": "x"}),
            json.dumps({"transcript_path": "x", "last_assistant_message": None}),
        ):
            with self.subTest(body=body):
                self.assert_silent(self.run_hook(body=body))

    def test_d6_empty_reply_is_not_judged(self):
        self.assert_silent(self.run_hook(text=" \n"))


class RegistrationTest(unittest.TestCase):
    def test_d14_registered_once_and_in_the_background(self):
        groups = json.loads((FILES / "claude_managed-extensions.json").read_text())
        found = [
            (event, hook)
            for event, entries in groups["hooks"].items()
            for entry in entries
            for hook in entry["hooks"]
            if hook["command"].endswith("/design_consult_gate.py")
        ]
        self.assertEqual([event for event, _ in found], ["Stop"])
        self.assertIs(found[0][1]["asyncRewake"], True)
        # the time limit holds for a waking hook too: it has to outlast Haiku's 30 seconds
        self.assertGreater(found[0][1]["timeout"], 30)

    def test_d14_not_among_the_hooks_a_reply_waits_for(self):
        listed = (FILES / "claude_managed-hooks" / "stop.hooks").read_text()
        self.assertNotIn("design_consult_gate", listed)


class FileModeTest(unittest.TestCase):
    def test_the_hook_can_be_run_directly(self):
        self.assertTrue(os.access(HOOK, os.X_OK))


if __name__ == "__main__":
    unittest.main()
