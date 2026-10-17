#!/usr/bin/env python3
"""Bind each session to the mytask ledger its calls name and read it back over MCP; readers fail open."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

DEFAULT_BIN = "/usr/local/bin/mytask"
TOOL_PREFIX = "mcp__mytask__"
CREATE_TOOL = TOOL_PREFIX + "create_ledger"
HANDLE_CHARS = "A-Za-z0-9_-"
HANDLE = re.compile(rf"ldg_[{HANDLE_CHARS}]{{22}}")
HANDLE_IN_TEXT = re.compile(
    rf"(?<![{HANDLE_CHARS}])ldg_[{HANDLE_CHARS}]{{22}}(?![{HANDLE_CHARS}])"
)
SESSION_ID = re.compile(rf"[{HANDLE_CHARS}]{{1,128}}")
CLIENTS = ("claude", "codex")
BINDING_MAX_AGE_SECONDS = 365 * 24 * 60 * 60
READ_TIMEOUT = 5
READ_META = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientInfo": {"name": "mytask-host", "version": "1"},
    "io.modelcontextprotocol/clientCapabilities": {},
}

CLOSED_STATUSES = frozenset({"completed", "cancelled", "skipped", "deleted"})
STATUS_EMOJI = {
    "pending": "◻️",
    "in_progress": "▶️",
    "delegated": "🤖",
    "blocked": "🚧",
}
DEFAULT_EMOJI = "◻️"
TASK_BODY_CHARS = 60
NUMERIC_ID = re.compile(r"[0-9]+(?:-[0-9]+)*")


def mytask_bin() -> str:
    return os.environ.get("MYTASK_BIN") or DEFAULT_BIN


def store_root() -> Path:
    if override := os.environ.get("MYTASK_HOST_HOME"):
        return Path(override)
    state = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state"
    return Path(state) / "mytask-host"


def _binding_path(payload: object, client: str) -> Path | None:
    session = payload.get("session_id") if isinstance(payload, dict) else None
    if (
        client not in CLIENTS
        or not isinstance(session, str)
        or not SESSION_ID.fullmatch(session)
    ):
        return None
    return store_root() / client / f"{session}.json"


def _ledger_to_bind(payload: dict, tool: str) -> str | None:
    tool_input = payload.get("tool_input")
    named = tool_input.get("ledger_id") if isinstance(tool_input, dict) else None
    if isinstance(named, str) and HANDLE.fullmatch(named):
        return named
    # Other tools' responses may list ledgers this conversation did not create.
    if tool != CREATE_TOOL:
        return None
    found = HANDLE_IN_TEXT.search(
        json.dumps(payload.get("tool_response"), ensure_ascii=False)
    )
    return found.group() if found else None


def _write_binding(path: Path, ledger_id: str) -> None:
    path.parent.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    body = {
        "ledger_id": ledger_id,
        "bound_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(body, stream)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _prune(now: float) -> None:
    for path in store_root().glob("*/*.json"):
        try:
            if now - path.stat().st_mtime > BINDING_MAX_AGE_SECONDS:
                path.unlink()
        except OSError:
            continue


def _record(payload: object, client: str) -> None:
    if not isinstance(payload, dict) or payload.get("agent_id"):
        return
    tool = payload.get("tool_name")
    path = _binding_path(payload, client)
    if not isinstance(tool, str) or not tool.startswith(TOOL_PREFIX) or path is None:
        return
    if ledger_id := _ledger_to_bind(payload, tool):
        _write_binding(path, ledger_id)
        _prune(time.time())


def record(payload: object, client: str) -> None:
    """Bind the session to the ledger a mytask call named; subagents and other tools are ignored."""
    try:
        _record(payload, client)
    except Exception:
        pass


def bound_ledger_id(payload: object, client: str) -> str | None:
    path = _binding_path(payload, client)
    try:
        body = json.loads(path.read_text(encoding="utf-8")) if path else None
    except (OSError, ValueError):
        return None
    named = body.get("ledger_id") if isinstance(body, dict) else None
    return named if isinstance(named, str) and HANDLE.fullmatch(named) else None


def _response(stdout: str) -> dict | None:
    for line in stdout.splitlines():
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if isinstance(message, dict) and message.get("id") == 1:
            return message
    return None


def _ledger_of(result: dict) -> dict | None:
    contents = result.get("contents")
    first = contents[0] if isinstance(contents, list) and contents else {}
    try:
        ledger = json.loads(first["text"])
    except (TypeError, KeyError, ValueError):
        return None
    return (
        ledger
        if isinstance(ledger, dict) and isinstance(ledger.get("items"), list)
        else None
    )


def read_ledger(ledger_id: str) -> tuple[str, dict | None]:
    """Read a ledger through the service; state is live, unknown, expired or unavailable."""
    if not HANDLE.fullmatch(ledger_id):
        return "unavailable", None
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "resources/read",
        "params": {"uri": f"mytask://ledger/{ledger_id}", "_meta": READ_META},
    }
    try:
        done = subprocess.run(
            [mytask_bin()],
            input=json.dumps(request) + "\n",
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=READ_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "unavailable", None
    response = _response(done.stdout) or {}
    if isinstance(result := response.get("result"), dict):
        ledger = _ledger_of(result)
        return ("live", ledger) if ledger else ("unavailable", None)
    error = response.get("error")
    data = error.get("data") if isinstance(error, dict) else None
    reason = data.get("reason") if isinstance(data, dict) else None
    return (reason, None) if reason in ("unknown", "expired") else ("unavailable", None)


def conversation_ledger(
    payload: object, client: str
) -> tuple[str | None, str, dict | None]:
    """The session's bound ledger id, its state (or "unbound"), and the ledger when live."""
    ledger_id = bound_ledger_id(payload, client)
    if ledger_id is None:
        return None, "unbound", None
    state, ledger = read_ledger(ledger_id)
    return ledger_id, state, ledger


def session_items(payload: object, client: str) -> list[dict]:
    """Items of the session's live ledger; [] when unbound, gone or unreadable."""
    try:
        _, state, ledger = conversation_ledger(payload, client)
    except Exception:
        return []
    items = ledger.get("items") if state == "live" and ledger else None
    return (
        [item for item in items if isinstance(item, dict)]
        if isinstance(items, list)
        else []
    )


def clip(text: str, limit: int = TASK_BODY_CHARS) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + "…"


def open_tasks(tasks: list[dict]) -> list[dict]:
    return [
        task
        for task in tasks
        if str(task.get("status", "")).lower() not in CLOSED_STATUSES
    ]


def ancestry(task: dict, by_id: dict[str, dict]) -> list[str]:
    """root から自身までの id。 数字 id は `-` 区切り、他は台帳の parent 欄をたどる。"""
    task_id = str(task.get("id", ""))
    if NUMERIC_ID.fullmatch(task_id):
        parts = task_id.split("-")
        return ["-".join(parts[: depth + 1]) for depth in range(len(parts))]
    chain = [task_id]
    parent = task.get("parent")
    while isinstance(parent, str) and parent in by_id and parent not in chain:
        chain.append(parent)
        parent = by_id[parent].get("parent")
    chain.reverse()
    return chain


def tree_key(chain: list[str]) -> tuple:
    leaf = chain[-1] if chain else ""
    if NUMERIC_ID.fullmatch(leaf):
        return (0, tuple(int(part) for part in leaf.split("-")), ())
    return (1, (), tuple(chain))


def task_body(task: dict) -> str:
    content = task.get("content")
    return (
        clip(content) if isinstance(content, str) and content.strip() else "(本文なし)"
    )


def task_tree(tasks: list[dict]) -> list[str]:
    """get_ledger と同じ id / 状態 / 本文を、子は 2 字下げで親の下に並べる。"""
    by_id = {str(task.get("id", "")): task for task in tasks}
    rows = []
    for task in tasks:
        chain = ancestry(task, by_id)
        rows.append((tree_key(chain), len(chain) - 1, task))
    rows.sort(key=lambda row: row[0])
    lines = []
    for _key, depth, task in rows:
        status = str(task.get("status", "")).lower()
        emoji = STATUS_EMOJI.get(status, DEFAULT_EMOJI)
        body = task_body(task)
        owner = task.get("owner")
        if status == "delegated" and isinstance(owner, str) and owner:
            body += f" [{owner}]"
        lines.append(f"{'  ' * depth}{task.get('id', '?')} {emoji} {body}")
    return lines


def main() -> int:
    if os.environ.get("CLAUDE_HOOK_CHILD"):
        return 0  # a one-off session spawned by another hook runs no session hooks
    argv = sys.argv[1:]
    if argv[:1] == ["record"]:
        try:
            record(
                json.loads(sys.stdin.read() or "{}"),
                "codex" if "--codex" in argv else "claude",
            )
        except Exception:
            pass
    return 0


LEDGER_ID = "ldg_" + "A" * 22
OTHER_ID = "ldg_" + "B" * 22
SESSION = "11111111-2222-3333-4444-555555555555"
LEDGER = {
    "ledger_id": LEDGER_ID,
    "title": "調査",
    "created_at": "2026-10-17T00:00:00Z",
    "updated_at": "2026-10-17T00:00:00Z",
    "items": [
        {"id": "1", "content": "a", "status": "pending"},
        {"id": "2", "content": "b", "status": "completed"},
    ],
}

# Answers the one resources/read line a hook sends; behaviour is chosen per ledger by a file.
FAKE_SERVER = """#!{python}
import json, os, sys, time
request = json.loads(sys.stdin.readline())
params = request.get("params", {{}})
meta = params.get("_meta", {{}})
uri = params.get("uri", "")
ledger_id = uri.rsplit("/", 1)[-1]
spec_path = os.path.join(os.environ["FAKE_MYTASK_DIR"], ledger_id)
spec = json.load(open(spec_path)) if os.path.exists(spec_path) else {{"kind": "unknown"}}
kind = spec["kind"]


def reply(body, ident=None):
    print(json.dumps({{"jsonrpc": "2.0", "id": request["id"] if ident is None else ident, **body}}))


def error(reason):
    data = {{"uri": uri}} if reason is None else {{"uri": uri, "reason": reason}}
    reply({{"error": {{"code": -32602, "message": "Resource not found", "data": data}}}})


valid = (
    request.get("method") == "resources/read"
    and uri.startswith("mytask://ledger/")
    and meta.get("io.modelcontextprotocol/protocolVersion") == "2026-07-28"
    and "io.modelcontextprotocol/clientCapabilities" in meta
)
if not valid:
    error(None)
elif kind == "live":
    print(json.dumps({{"jsonrpc": "2.0", "method": "notifications/message", "params": {{}}}}))
    text = json.dumps(spec["ledger"])
    contents = [{{"uri": uri, "mimeType": "application/json", "text": text}}]
    reply({{"result": {{"resultType": "complete", "contents": contents}}}})
elif kind in ("unknown", "expired"):
    error(kind)
elif kind == "no_reason":
    error(None)
elif kind == "garbage":
    print("this is not json")
elif kind == "wrong_id":
    reply({{"result": {{"resultType": "complete", "contents": []}}}}, ident=2)
elif kind == "bad_text":
    contents = [{{"uri": uri, "mimeType": "application/json", "text": "not json"}}]
    reply({{"result": {{"resultType": "complete", "contents": contents}}}})
elif kind == "sleep":
    time.sleep(30)
"""


def hook_payload(
    tool: str, tool_input: object = None, response: object = None, **extra
) -> dict:
    return {
        "session_id": SESSION,
        "hook_event_name": "PostToolUse",
        "tool_name": TOOL_PREFIX + tool,
        "tool_input": {} if tool_input is None else tool_input,
        "tool_response": response,
        **extra,
    }


class HostCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = self.tmp / "host"
        self.fake_dir = self.tmp / "ledgers"
        self.fake_dir.mkdir()
        self.server = self.tmp / "fake_mytask"
        self.server.write_text(
            FAKE_SERVER.format(python=sys.executable), encoding="utf-8"
        )
        self.server.chmod(0o755)
        self.enterContext(
            mock.patch.dict(
                os.environ,
                {
                    "MYTASK_HOST_HOME": str(self.store),
                    "MYTASK_BIN": str(self.server),
                    "FAKE_MYTASK_DIR": str(self.fake_dir),
                },
            )
        )

    def serve(self, ledger_id: str, kind: str, **extra) -> None:
        (self.fake_dir / ledger_id).write_text(
            json.dumps({"kind": kind, **extra}), encoding="utf-8"
        )

    def binding_files(self) -> list[str]:
        return sorted(
            str(p.relative_to(self.store)) for p in self.store.rglob("*") if p.is_file()
        )


class RecordTest(HostCase):
    def test_tool_input_ledger_id_binds_the_session(self):
        for tool in ("add_item", "update_item", "get_ledger"):
            with self.subTest(tool=tool):
                record(hook_payload(tool, {"ledger_id": OTHER_ID}), "claude")
                self.assertEqual(
                    bound_ledger_id({"session_id": SESSION}, "claude"), OTHER_ID
                )
                record(hook_payload(tool, {"ledger_id": LEDGER_ID}), "claude")
                self.assertEqual(
                    bound_ledger_id({"session_id": SESSION}, "claude"), LEDGER_ID
                )

    def test_create_ledger_binds_from_each_response_shape(self):
        structured = {
            "ledger_id": LEDGER_ID,
            "title": "t",
            "expires_after_idle_days": 90,
        }
        shapes = {
            "claude content blocks": (
                "claude",
                [{"type": "text", "text": f"Created ledger {LEDGER_ID} (t)"}],
            ),
            "claude JSON string": ("claude", json.dumps(structured)),
            "codex structuredContent": (
                "codex",
                {
                    "content": [{"type": "text", "text": "created"}],
                    "structuredContent": structured,
                },
            ),
        }
        for name, (client, response) in shapes.items():
            with self.subTest(shape=name):
                record(hook_payload("create_ledger", {"title": "t"}, response), client)
                self.assertEqual(
                    bound_ledger_id({"session_id": SESSION}, client), LEDGER_ID
                )

    def test_a_later_create_ledger_replaces_the_binding(self):
        record(
            hook_payload("create_ledger", {"title": "a"}, f"id {LEDGER_ID}"), "claude"
        )
        record(
            hook_payload("create_ledger", {"title": "b"}, f"id {OTHER_ID}"), "claude"
        )
        self.assertEqual(bound_ledger_id({"session_id": SESSION}, "claude"), OTHER_ID)

    def test_clients_keep_separate_bindings(self):
        record(hook_payload("get_ledger", {"ledger_id": LEDGER_ID}), "claude")
        record(hook_payload("get_ledger", {"ledger_id": OTHER_ID}), "codex")
        self.assertEqual(bound_ledger_id({"session_id": SESSION}, "claude"), LEDGER_ID)
        self.assertEqual(bound_ledger_id({"session_id": SESSION}, "codex"), OTHER_ID)

    def test_list_ledgers_never_adopts_a_listed_ledger(self):
        listing = {
            "structuredContent": {
                "ledgers": [{"ledger_id": OTHER_ID}, {"ledger_id": LEDGER_ID}]
            }
        }
        record(hook_payload("list_ledgers", {}, listing), "codex")
        self.assertIsNone(bound_ledger_id({"session_id": SESSION}, "codex"))
        self.assertEqual(self.binding_files(), [])

    def test_only_create_ledger_reads_the_response(self):
        record(
            hook_payload("add_item", {"content": "x"}, f"ledger {LEDGER_ID}"), "claude"
        )
        record(
            hook_payload("add_item", {"ledger_id": "ldg_short"}, f"ledger {LEDGER_ID}"),
            "claude",
        )
        self.assertEqual(self.binding_files(), [])

    def test_a_handle_inside_a_longer_token_is_not_a_handle(self):
        record(hook_payload("create_ledger", {}, f"id {LEDGER_ID}Z"), "claude")
        record(hook_payload("create_ledger", {}, f"id x{LEDGER_ID}"), "claude")
        self.assertEqual(self.binding_files(), [])
        record(hook_payload("create_ledger", {}, f"台帳{LEDGER_ID}を作成"), "claude")
        self.assertEqual(bound_ledger_id({"session_id": SESSION}, "claude"), LEDGER_ID)

    def test_subagent_calls_are_ignored(self):
        record(
            hook_payload("get_ledger", {"ledger_id": LEDGER_ID}, agent_id="a1"),
            "claude",
        )
        self.assertEqual(self.binding_files(), [])
        record(
            hook_payload("get_ledger", {"ledger_id": LEDGER_ID}, agent_id=None),
            "claude",
        )
        self.assertEqual(self.binding_files(), [f"claude/{SESSION}.json"])

    def test_invalid_session_ids_are_ignored(self):
        for session in (None, 5, "", "../escape", "a/b", "a.b", "x" * 129, "séssion"):
            with self.subTest(session=session):
                record(
                    {
                        **hook_payload("get_ledger", {"ledger_id": LEDGER_ID}),
                        "session_id": session,
                    },
                    "claude",
                )
                self.assertEqual(self.binding_files(), [])
        record(
            {
                **hook_payload("get_ledger", {"ledger_id": LEDGER_ID}),
                "session_id": "x" * 128,
            },
            "claude",
        )
        self.assertEqual(len(self.binding_files()), 1)

    def test_other_tools_are_ignored(self):
        for name in (
            "mcp__other__get_ledger",
            "Bash",
            "mcp__mytask",
            "get_ledger",
            None,
            3,
        ):
            with self.subTest(tool=name):
                record(
                    {
                        **hook_payload("get_ledger", {"ledger_id": LEDGER_ID}),
                        "tool_name": name,
                    },
                    "claude",
                )
                self.assertEqual(self.binding_files(), [])

    def test_binding_file_layout_and_permissions(self):
        record(hook_payload("get_ledger", {"ledger_id": LEDGER_ID}), "claude")
        path = self.store / "claude" / f"{SESSION}.json"
        body = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(set(body), {"ledger_id", "bound_at"})
        self.assertEqual(body["ledger_id"], LEDGER_ID)
        self.assertTrue(datetime.fromisoformat(body["bound_at"]).tzinfo)
        self.assertEqual(self.store.stat().st_mode & 0o777, 0o700)
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.binding_files(), [f"claude/{SESSION}.json"])

    def test_store_root_follows_the_environment(self):
        home = self.tmp / "home"
        env = {"HOME": str(home), "XDG_STATE_HOME": str(self.tmp / "xdg")}
        with mock.patch.dict(os.environ, env):
            self.assertEqual(store_root(), self.store)
            del os.environ["MYTASK_HOST_HOME"]
            self.assertEqual(store_root(), self.tmp / "xdg" / "mytask-host")
            del os.environ["XDG_STATE_HOME"]
            self.assertEqual(store_root(), home / ".local" / "state" / "mytask-host")

    def test_unreadable_bindings_read_as_unbound(self):
        path = self.store / "claude" / f"{SESSION}.json"
        path.parent.mkdir(parents=True)
        for text in (
            "{not json",
            "[]",
            '{"ledger_id": 5}',
            '{"ledger_id": "ldg_short"}',
            "{}",
        ):
            with self.subTest(text=text):
                path.write_text(text, encoding="utf-8")
                self.assertIsNone(bound_ledger_id({"session_id": SESSION}, "claude"))
        self.assertIsNone(bound_ledger_id({"session_id": "missing"}, "claude"))
        self.assertIsNone(bound_ledger_id({}, "claude"))
        self.assertIsNone(bound_ledger_id("not a dict", "claude"))

    def test_record_never_raises(self):
        for payload in (None, [], "x", hook_payload("create_ledger", {}, {1, 2})):
            with self.subTest(payload=payload):
                record(payload, "claude")
        with mock.patch.object(Path, "mkdir", side_effect=PermissionError):
            record(hook_payload("get_ledger", {"ledger_id": LEDGER_ID}), "claude")

    def test_old_bindings_are_pruned_on_record(self):
        record(
            hook_payload("get_ledger", {"ledger_id": LEDGER_ID}, session_id="old"),
            "claude",
        )
        record(
            hook_payload("get_ledger", {"ledger_id": LEDGER_ID}, session_id="edge"),
            "codex",
        )
        (self.store / "claude" / "note.txt").write_text("keep", encoding="utf-8")
        day = 24 * 60 * 60
        for client, name, age in (
            ("claude", "old", 366 * day),
            ("codex", "edge", 364 * day),
        ):
            stamp = time.time() - age
            os.utime(self.store / client / f"{name}.json", (stamp, stamp))
        record(hook_payload("get_ledger", {"ledger_id": LEDGER_ID}), "claude")
        self.assertEqual(
            self.binding_files(),
            [f"claude/{SESSION}.json", "claude/note.txt", "codex/edge.json"],
        )


class ReadLedgerTest(HostCase):
    def test_live_ledger_is_returned(self):
        self.serve(LEDGER_ID, "live", ledger=LEDGER)
        self.assertEqual(read_ledger(LEDGER_ID), ("live", LEDGER))

    def test_unknown_and_expired_come_from_the_error_reason(self):
        self.assertEqual(read_ledger(LEDGER_ID), ("unknown", None))
        self.serve(OTHER_ID, "expired")
        self.assertEqual(read_ledger(OTHER_ID), ("expired", None))

    def test_unusable_answers_are_unavailable(self):
        for kind in ("garbage", "wrong_id", "bad_text", "no_reason"):
            with self.subTest(kind=kind):
                self.serve(LEDGER_ID, kind)
                self.assertEqual(read_ledger(LEDGER_ID), ("unavailable", None))

    def test_a_server_that_outlasts_the_timeout_is_unavailable(self):
        self.serve(LEDGER_ID, "sleep")
        with mock.patch.object(sys.modules[__name__], "READ_TIMEOUT", 0.5):
            started = time.monotonic()
            self.assertEqual(read_ledger(LEDGER_ID), ("unavailable", None))
        self.assertLess(time.monotonic() - started, 5)

    def test_missing_or_unrunnable_binary_is_unavailable(self):
        (self.tmp / "plain").write_text("not executable", encoding="utf-8")
        for binary in (self.tmp / "absent", self.tmp / "plain", self.tmp):
            with (
                self.subTest(binary=binary),
                mock.patch.dict(os.environ, {"MYTASK_BIN": str(binary)}),
            ):
                self.assertEqual(read_ledger(LEDGER_ID), ("unavailable", None))

    def test_invalid_handles_never_reach_the_server(self):
        self.serve(LEDGER_ID, "live", ledger=LEDGER)
        for handle in ("", "ldg_short", LEDGER_ID + "x", "../" + LEDGER_ID):
            with self.subTest(handle=handle):
                self.assertEqual(read_ledger(handle), ("unavailable", None))

    def test_the_binary_defaults_to_the_installed_path(self):
        del os.environ["MYTASK_BIN"]
        self.assertEqual(mytask_bin(), DEFAULT_BIN)
        self.assertTrue(os.path.isabs(DEFAULT_BIN))


class ConversationTest(HostCase):
    PAYLOAD = {"session_id": SESSION}

    def bind(self, client: str = "claude") -> None:
        record(hook_payload("get_ledger", {"ledger_id": LEDGER_ID}), client)

    def test_unbound_session(self):
        self.assertEqual(
            conversation_ledger(self.PAYLOAD, "claude"), (None, "unbound", None)
        )
        self.assertEqual(session_items(self.PAYLOAD, "claude"), [])

    def test_bound_session_reports_the_ledger_state(self):
        self.bind()
        self.serve(LEDGER_ID, "live", ledger=LEDGER)
        self.assertEqual(
            conversation_ledger(self.PAYLOAD, "claude"), (LEDGER_ID, "live", LEDGER)
        )
        self.assertEqual(session_items(self.PAYLOAD, "claude"), LEDGER["items"])
        for kind, state in (
            ("unknown", "unknown"),
            ("expired", "expired"),
            ("garbage", "unavailable"),
        ):
            with self.subTest(kind=kind):
                self.serve(LEDGER_ID, kind)
                self.assertEqual(
                    conversation_ledger(self.PAYLOAD, "claude"),
                    (LEDGER_ID, state, None),
                )
                self.assertEqual(session_items(self.PAYLOAD, "claude"), [])

    def test_the_other_clients_binding_is_not_used(self):
        self.bind("codex")
        self.serve(LEDGER_ID, "live", ledger=LEDGER)
        self.assertEqual(conversation_ledger(self.PAYLOAD, "claude")[1], "unbound")

    def test_items_keep_dicts_only_and_fail_open(self):
        self.bind()
        ledger = {
            **LEDGER,
            "items": [{"id": "1", "content": "a", "status": "pending"}, "junk", 3],
        }
        self.serve(LEDGER_ID, "live", ledger=ledger)
        self.assertEqual(session_items(self.PAYLOAD, "claude"), [ledger["items"][0]])
        with mock.patch.object(
            sys.modules[__name__], "conversation_ledger", side_effect=RuntimeError
        ):
            self.assertEqual(session_items(self.PAYLOAD, "claude"), [])


class TreeTest(unittest.TestCase):
    def task(self, task_id: str, status: str = "pending", **extra) -> dict:
        return {"id": task_id, "content": "覚え書き", "status": status, **extra}

    def test_open_tasks_drop_closed_statuses(self):
        tasks = [
            self.task(str(n), s)
            for n, s in enumerate(
                ("pending", "completed", "blocked", "cancelled", "skipped")
            )
        ]
        self.assertEqual([t["id"] for t in open_tasks(tasks)], ["0", "2"])

    def test_children_are_indented_under_their_parent(self):
        ids = ("4-10", "4-1-10", "5", "4-1-2", "4-1", "4", "4-2")
        self.assertEqual(
            task_tree([self.task(i) for i in ids]),
            [
                "4 ◻️ 覚え書き",
                "  4-1 ◻️ 覚え書き",
                "    4-1-2 ◻️ 覚え書き",
                "    4-1-10 ◻️ 覚え書き",
                "  4-2 ◻️ 覚え書き",
                "  4-10 ◻️ 覚え書き",
                "5 ◻️ 覚え書き",
            ],
        )

    def test_parent_field_builds_the_tree_for_non_numeric_ids(self):
        tasks = [
            self.task("child", parent="root"),
            self.task("root"),
            self.task("grandchild", parent="child"),
        ]
        self.assertEqual(
            task_tree(tasks),
            ["root ◻️ 覚え書き", "  child ◻️ 覚え書き", "    grandchild ◻️ 覚え書き"],
        )

    def test_status_emoji_and_delegated_owner(self):
        tasks = [
            self.task("1", "in_progress"),
            self.task("2", "delegated", owner="agent-a"),
            self.task("3", "delegated"),
            self.task("4", "blocked"),
            self.task("5", "odd"),
        ]
        self.assertEqual(
            task_tree(tasks),
            [
                "1 ▶️ 覚え書き",
                "2 🤖 覚え書き [agent-a]",
                "3 🤖 覚え書き",
                "4 🚧 覚え書き",
                "5 ◻️ 覚え書き",
            ],
        )

    def test_body_comes_from_content_and_is_cut_to_one_line(self):
        self.assertEqual(
            task_body({"content": "詳細" * 80}), "詳細" * (TASK_BODY_CHARS // 2) + "…"
        )
        self.assertEqual(task_body({"content": "a\n  b"}), "a b")
        for task in (
            {},
            {"content": " "},
            {"content": 3},
            {"subject": "旧形式", "activeForm": "旧", "name": "旧"},
        ):
            self.assertEqual(task_body(task), "(本文なし)")


class CliTest(HostCase):
    def run_cli(
        self, *argv: str, stdin: str, **env: str
    ) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, __file__, *argv],
            input=stdin,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
            env={**os.environ, **env},
        )

    def test_record_binds_silently_for_each_client(self):
        stdin = json.dumps(hook_payload("get_ledger", {"ledger_id": LEDGER_ID}))
        for argv, folder in ((("record",), "claude"), (("record", "--codex"), "codex")):
            with self.subTest(argv=argv):
                done = self.run_cli(*argv, stdin=stdin)
                self.assertEqual(
                    (done.returncode, done.stdout, done.stderr), (0, "", "")
                )
                self.assertIn(f"{folder}/{SESSION}.json", self.binding_files())

    def test_bad_input_still_exits_zero_without_writing(self):
        for argv, stdin in (
            (("record",), "{not json"),
            (("record",), ""),
            (("bogus",), "{}"),
            ((), "{}"),
        ):
            with self.subTest(argv=argv, stdin=stdin):
                done = self.run_cli(*argv, stdin=stdin)
                self.assertEqual((done.returncode, done.stdout), (0, ""))
        self.assertEqual(self.binding_files(), [])

    def test_a_hook_child_records_nothing(self):
        stdin = json.dumps(hook_payload("get_ledger", {"ledger_id": LEDGER_ID}))
        done = self.run_cli("record", stdin=stdin, CLAUDE_HOOK_CHILD="1")
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))
        self.assertEqual(self.binding_files(), [])


if __name__ == "__main__":
    sys.exit(main())
