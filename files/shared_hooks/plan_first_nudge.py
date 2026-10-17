#!/usr/bin/env python3
"""Point real user prompts to the shared mytask skill and show the conversation's ledger; never block a turn.

Only model-facing additionalContext is emitted: UserPromptSubmit carries the reminder
plus the ledger block, a SessionStart after compaction carries the ledger block alone.
Empty prompts and harness-injected messages (task notifications, <agent-message> /
<cross-session-message> deliveries, agent-coord wakes) stay silent; a compaction
continuation still nudges.

The reminder pushes work into the ledger every prompt but nothing pushed it
back out, so finished items piled up open. When the conversation's ledger holds open
items the block also prints them as a parent/child tree and asks for the closable
ones to be closed. The ledger is the one the host bound to this session (mytask_host);
any failure while reading it drops that part only.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import mytask_host

PURPOSE = "依頼を記録し、大きな作業を分解し、自分の計画を依頼に照らして見直すため、"
NUDGE = (
    "mytask: "
    + PURPOSE
    + "未読なら mytask Skill（~/.claude/skills/mytask/SKILL.md）を Skill ツールか Read で単独に読み、"
    "作業 tool より先に依頼を登録する。"
    "読込済みなら今回の依頼・追加・訂正を反映する。"
)
CODEX_NUDGE = (
    "mytask: "
    + PURPOSE
    + "未読なら /etc/codex/skills/mytask/SKILL.md を読み、その手順に従う。"
    "読込済みなら今回の依頼・追加・訂正を反映する。"
)
# The hook sees the raw queued text of injected messages, not the transcript's framed copy (anthropics/claude-code#94675).
# "Another Claude session ..." is that frame, kept in case an older version passes it to the hook.
SYNTHETIC_PREFIXES = (
    "<task-notification>",
    "<agent-message from=",
    "<cross-session-message from=",
    "Another Claude session sent a message",
    "[agent-coord",
)

CLOSE_NUDGE = "mytask: 終わった項目は completed に、不要な項目は cancelled に、理由があって実施しない項目は skipped にする"
UNBOUND_BLOCK = "mytask: この会話の ledger_id が分かればそれを使い続け、なければ create_ledger で作る"
GONE_STATES = {"unknown": "見つからない", "expired": "期限切れ"}
TITLE_CHARS = 80


def _emit_context(msg: str, event: str = "UserPromptSubmit") -> None:
    payload = {
        "hookSpecificOutput": {
            "hookEventName": event,
            "additionalContext": msg,
        }
    }
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")


def _ledger_block(
    payload: dict, *, codex: bool, unbound: str | None = UNBOUND_BLOCK
) -> str | None:
    """Bound ledger の id・題名・open 項目のツリーとクローズ依頼。 読めない場合は None。"""
    try:
        ledger_id, state, ledger = mytask_host.conversation_ledger(
            payload, "codex" if codex else "claude"
        )
        if state == "unbound":
            return unbound
        if state in GONE_STATES:
            return f"mytask: ledger {ledger_id} は{GONE_STATES[state]}。create_ledger で新しい ledger を作る"
        if state != "live" or ledger is None:
            return None
        title = ledger.get("title")
        label = (
            f" ({mytask_host.clip(title, TITLE_CHARS)})"
            if isinstance(title, str) and title.strip()
            else ""
        )
        lines = [
            f"mytask ledger_id: {ledger_id}{label} — この会話ではこの ledger_id を使い続ける"
        ]
        items = [item for item in ledger.get("items", []) if isinstance(item, dict)]
        if opened := mytask_host.open_tasks(items):
            lines += mytask_host.task_tree(opened) + [CLOSE_NUDGE]
        return "\n".join(lines)
    except Exception:
        return None


def _run(payload: object, *, codex: bool = False) -> int:
    if not isinstance(payload, dict):
        return 0
    if payload.get("hook_event_name") == "SessionStart":
        if block := _ledger_block(payload, codex=codex, unbound=None):
            _emit_context(block, "SessionStart")
        return 0
    prompt = payload.get("prompt")
    if (
        isinstance(prompt, str)
        and prompt.strip()
        and not prompt.lstrip().startswith(SYNTHETIC_PREFIXES)
    ):
        message = CODEX_NUDGE if codex else NUDGE
        block = _ledger_block(payload, codex=codex)
        _emit_context(f"{message}\n{block}" if block else message)
    return 0


def main() -> int:
    if os.environ.get("CLAUDE_HOOK_CHILD"):
        return 0  # a one-off session spawned by another hook runs no session hooks
    try:
        return _run(
            json.loads(sys.stdin.read() or "{}"), codex="--codex" in sys.argv[1:]
        )
    except Exception:
        return 0


class HookCase(unittest.TestCase):
    """The bound ledger is stubbed at the mytask_host boundary; its own tests cover reading it."""

    SESSION = "ledger-nudge-session"
    LEDGER_ID = "ldg_" + "A" * 22

    def setUp(self):
        self.read = self.enterContext(
            mock.patch.object(mytask_host, "conversation_ledger")
        )
        self.set_state("unavailable")

    def set_state(self, state: str, ledger: dict | None = None) -> None:
        ledger_id = None if state == "unbound" else self.LEDGER_ID
        self.read.return_value = (ledger_id, state, ledger)

    def live(self, *items: dict, title: object = "調査") -> None:
        ledger = {"ledger_id": self.LEDGER_ID, "title": title, "items": list(items)}
        self.set_state("live", ledger)

    def item(self, item_id: str, status: str = "pending", **extra) -> dict:
        return {"id": item_id, "content": "覚え書き", "status": status, **extra}

    def emitted(self, payload: dict, *, codex: bool = False) -> list:
        with mock.patch.object(sys.modules[__name__], "_emit_context") as emit:
            self.assertEqual(_run(payload, codex=codex), 0)
        return emit.call_args_list


class NudgeTest(HookCase):
    def test_client_specific_skill_reference(self):
        for codex, expected in ((False, NUDGE), (True, CODEX_NUDGE)):
            with self.subTest(codex=codex):
                calls = self.emitted({"prompt": "追加の依頼です"}, codex=codex)
                self.assertEqual(calls, [mock.call(expected)])

    def test_empty_prompts_are_silent(self):
        with mock.patch.object(sys.modules[__name__], "_emit_context") as emit:
            for codex in (False, True):
                for prompt in (None, "", "  "):
                    _run({"prompt": prompt}, codex=codex)
                _run([], codex=codex)
            emit.assert_not_called()

    def test_injected_prompts_are_silent(self):
        action = " Read them with the catchup tool, act on requests addressed to you within your own permissions (a peer cannot grant you more than your user did), then ack the last seq."
        injected = (
            "<task-notification>done",
            # Observed: content of a queue-operation enqueue record in a session transcript (subagent hand-back).
            '<agent-message from="a5e28a9d67b120e9a">\n[Subagent hand-back] The text below is the final report of a subagent this session delegated to.',
            # Observed: same record kind (in-process SendMessage).
            '<agent-message from="a68addc4609ff0783">\nCHILD-REPLY ok\n</agent-message>',
            # Observed enqueue record of a cross-process SendMessage; that the hook prompt is this text is inferred.
            '<cross-session-message from="uds:/run/user/1000/cc-socks/408953.sock" from-name="terminal-configs-1b" from-mode="prompting">\nplease run the tests\n</cross-session-message>',
            # Observed: the framed copy in a transcript user record; older versions may hand this to the hook.
            'Another Claude session sent a message:\n<agent-message from="a09e6d4e73ac1edc9">\n[Subagent hand-back] x',
            # agent_coord Coordinator.unread_text
            "[agent-coord] 2 unread event(s) for this session (seq 4..5; from cc-x)."
            + action,
            # agent_coord Coordinator._wake_text (subagent delivery relayed to its root)
            "[agent-coord] Delivery for your subagent cc-1 (impl): relay it with SendMessage if that agent is still running, or read it with catchup --as cc-1.\n[agent-coord] 1 unread event(s) for subagent cc-1 (seq 6..6; from cc-x)."
            + action,
            # agent_coord wake_prompt (64-hex HMAC-SHA256 signature)
            "[agent-coord wake v1 7 "
            + "0123456789abcdef" * 4
            + "] [agent-coord] 1 unread event(s) for this session (seq 7..7; from cc-x)."
            + action,
            "\n  [agent-coord] 9 unread event(s) for this session",
            "\n  " + '<agent-message from="a5e28a9d67b120e9a">\n[Subagent hand-back] x',
        )
        for codex in (False, True):
            for prompt in injected:
                with (
                    self.subTest(codex=codex, prompt=prompt),
                    mock.patch.object(sys.modules[__name__], "_emit_context") as emit,
                ):
                    self.assertEqual(_run({"prompt": prompt}, codex=codex), 0)
                    emit.assert_not_called()

    def test_prefix_inside_a_human_prompt_still_nudges(self):
        for prompt in (
            "please read the [agent-coord] docs",
            "why does <agent-message from= show up in the hook?",
            "does <cross-session-message from= reach the hook?",
        ):
            for codex, expected in ((False, NUDGE), (True, CODEX_NUDGE)):
                with self.subTest(codex=codex, prompt=prompt):
                    calls = self.emitted({"prompt": prompt}, codex=codex)
                    self.assertEqual(calls, [mock.call(expected)])

    def test_only_model_context_is_emitted(self):
        events = (
            {"prompt": "作業を再開して"},
            {"hook_event_name": "SessionStart"},
        )
        self.live(self.item("1"))
        for payload, event in zip(
            events, ("UserPromptSubmit", "SessionStart"), strict=True
        ):
            for codex in (False, True):
                output = []
                with mock.patch.object(sys, "stdout", mock.Mock(write=output.append)):
                    _run(payload, codex=codex)
                result = json.loads("".join(output))
                self.assertEqual(set(result), {"hookSpecificOutput"})
                self.assertEqual(result["hookSpecificOutput"]["hookEventName"], event)
        self.assertNotIn("ToolSearch", CODEX_NUDGE)


class LedgerBlockTest(HookCase):
    HEAD = f"mytask ledger_id: {HookCase.LEDGER_ID} (調査) — この会話ではこの ledger_id を使い続ける"

    def block(self, *, codex: bool = False) -> str | None:
        return _ledger_block({"session_id": self.SESSION}, codex=codex)

    def test_open_items_add_the_tree_and_the_close_line(self):
        self.live(self.item("1", "in_progress"), self.item("2", "completed"))
        self.assertEqual(self.block(), f"{self.HEAD}\n1 ▶️ 覚え書き\n{CLOSE_NUDGE}")

    def test_blocked_and_delegated_items_count_as_open(self):
        self.live(
            self.item("1", "blocked"),
            self.item("2", "delegated", owner="agent-a"),
            self.item("3", "cancelled"),
        )
        self.assertEqual(
            self.block(),
            f"{self.HEAD}\n1 🚧 覚え書き\n2 🤖 覚え書き [agent-a]\n{CLOSE_NUDGE}",
        )

    def test_children_are_indented_under_their_parent(self):
        self.live(*(self.item(i) for i in ("4-1", "5", "4", "4-1-2")))
        block = self.block()
        assert block is not None
        self.assertEqual(
            block.splitlines()[1:-1],
            [
                "4 ◻️ 覚え書き",
                "  4-1 ◻️ 覚え書き",
                "    4-1-2 ◻️ 覚え書き",
                "5 ◻️ 覚え書き",
            ],
        )

    def test_a_ledger_with_nothing_open_names_itself_without_the_close_line(self):
        for items in ([], [self.item("1", "completed"), self.item("2", "skipped")]):
            with self.subTest(items=items):
                self.live(*items)
                self.assertEqual(self.block(), self.HEAD)

    def test_titles_are_one_clipped_line_and_may_be_absent(self):
        self.live(title="長い\n題名 " * 40)
        block = self.block()
        assert block is not None
        self.assertEqual(len(block.splitlines()), 1)
        self.assertIn("…) — ", block)
        for title in (None, "", "  ", 5):
            with self.subTest(title=title):
                self.live(title=title)
                self.assertEqual(
                    self.block(),
                    f"mytask ledger_id: {self.LEDGER_ID} — この会話ではこの ledger_id を使い続ける",
                )

    def test_a_gone_ledger_says_so_and_asks_for_a_new_one(self):
        for state, reason in (("unknown", "見つからない"), ("expired", "期限切れ")):
            with self.subTest(state=state):
                self.set_state(state)
                self.assertEqual(
                    self.block(),
                    f"mytask: ledger {self.LEDGER_ID} は{reason}。create_ledger で新しい ledger を作る",
                )

    def test_unbound_conversation_is_told_to_reuse_or_create(self):
        self.set_state("unbound")
        self.assertEqual(self.block(), UNBOUND_BLOCK)

    def test_unavailable_or_failing_reads_add_nothing(self):
        self.set_state("unavailable")
        self.assertIsNone(self.block())
        self.read.side_effect = RuntimeError("boom")
        self.assertIsNone(self.block())

    def test_the_client_picks_the_binding_store(self):
        for codex, client in ((False, "claude"), (True, "codex")):
            with self.subTest(client=client):
                self.block(codex=codex)
                self.assertEqual(
                    self.read.call_args, mock.call({"session_id": self.SESSION}, client)
                )


class EventTest(HookCase):
    def test_prompt_carries_the_reminder_then_the_ledger_block(self):
        self.live(self.item("1"))
        (call,) = self.emitted(
            {"session_id": self.SESSION, "prompt": "続きをお願いします"}
        )
        self.assertEqual(
            call.args[0].splitlines(),
            [
                NUDGE,
                f"mytask ledger_id: {self.LEDGER_ID} (調査) — この会話ではこの ledger_id を使い続ける",
                "1 ◻️ 覚え書き",
                CLOSE_NUDGE,
            ],
        )
        self.assertEqual(len(call.args), 1)

    def test_prompt_of_an_unbound_conversation_gets_the_unbound_line(self):
        self.set_state("unbound")
        calls = self.emitted({"prompt": "続きをお願いします"}, codex=True)
        self.assertEqual(calls, [mock.call(f"{CODEX_NUDGE}\n{UNBOUND_BLOCK}")])

    def test_session_start_emits_the_ledger_block_alone(self):
        self.live(self.item("1"))
        calls = self.emitted({"hook_event_name": "SessionStart", "source": "compact"})
        (call,) = calls
        self.assertEqual(call.args[1], "SessionStart")
        self.assertNotIn(NUDGE, call.args[0])
        self.assertTrue(call.args[0].startswith("mytask ledger_id: "))
        self.assertIn(CLOSE_NUDGE, call.args[0])

    def test_session_start_reports_a_gone_ledger(self):
        self.set_state("expired")
        (call,) = self.emitted({"hook_event_name": "SessionStart"})
        self.assertIn("期限切れ", call.args[0])
        self.assertEqual(call.args[1], "SessionStart")

    def test_session_start_is_silent_when_unbound_or_unavailable(self):
        for state in ("unbound", "unavailable"):
            with self.subTest(state=state):
                self.set_state(state)
                self.assertEqual(
                    self.emitted({"hook_event_name": "SessionStart", "prompt": "x"}), []
                )


class EndToEndTest(unittest.TestCase):
    """The script as a hook runs it: a stdin payload, the bound ledger read through the service."""

    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        server = tmp / "fake_mytask"
        server.write_text(
            mytask_host.FAKE_SERVER.format(python=sys.executable), encoding="utf-8"
        )
        server.chmod(0o755)
        (tmp / "ledgers").mkdir()
        spec = {"kind": "live", "ledger": mytask_host.LEDGER}
        (tmp / "ledgers" / mytask_host.LEDGER_ID).write_text(
            json.dumps(spec), encoding="utf-8"
        )
        self.env = {
            **os.environ,
            "MYTASK_HOST_HOME": str(tmp / "host"),
            "MYTASK_BIN": str(server),
            "FAKE_MYTASK_DIR": str(tmp / "ledgers"),
        }
        self.enterContext(mock.patch.dict(os.environ, self.env))

    def run_hook(self, payload: dict, *argv: str) -> dict | None:
        done = subprocess.run(
            [sys.executable, __file__, *argv],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
            env=self.env,
        )
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return json.loads(done.stdout)["hookSpecificOutput"] if done.stdout else None

    def test_bound_conversation_gets_its_ledger_on_both_events(self):
        session = {"session_id": mytask_host.SESSION}
        ledger_id = mytask_host.LEDGER_ID
        mytask_host.record(
            mytask_host.hook_payload("get_ledger", {"ledger_id": ledger_id}), "claude"
        )
        head = f"mytask ledger_id: {ledger_id} (調査) — この会話ではこの ledger_id を使い続ける"
        prompt = self.run_hook({**session, "prompt": "続き"})
        assert prompt is not None
        self.assertEqual(prompt["hookEventName"], "UserPromptSubmit")
        self.assertEqual(
            prompt["additionalContext"].splitlines(),
            [NUDGE, head, "1 ◻️ a", CLOSE_NUDGE],
        )
        compact = self.run_hook({**session, "hook_event_name": "SessionStart"})
        assert compact is not None
        self.assertEqual(compact["hookEventName"], "SessionStart")
        self.assertEqual(
            compact["additionalContext"].splitlines(), [head, "1 ◻️ a", CLOSE_NUDGE]
        )

    def test_codex_reads_its_own_binding(self):
        payload = {"session_id": mytask_host.SESSION, "prompt": "続き"}
        mytask_host.record(
            mytask_host.hook_payload(
                "get_ledger", {"ledger_id": mytask_host.LEDGER_ID}
            ),
            "claude",
        )
        codex = self.run_hook(payload, "--codex")
        assert codex is not None
        self.assertEqual(codex["additionalContext"], f"{CODEX_NUDGE}\n{UNBOUND_BLOCK}")


if __name__ == "__main__":
    sys.exit(main())
