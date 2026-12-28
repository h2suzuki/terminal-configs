#!/usr/bin/env python3
"""Requirement-driven tests for agent_coord, written before the implementation.

Each test names the requirement it pins by its ID in the claim map below, which is
the requirement list for agent_coord. Unit tests drive the in-process Coordinator with
an injected clock; scenario tests run the daemon, the transport, the hook and MCP
adapters, and fake wake channels through the multi-session workflows.

Claim map (ID -> requirement):
  C42-1  4.2 memory is the current state; changes persist before the reply; restart rebuilds
  C42-2  4.2 retry with the same request id neither posts nor acquires twice
  C42-3  4.2 a second daemon on the same home fails clearly (non-zero) and keeps one ledger
  C43-1  4.3 connection != session: a dropped connection leaves ownership and cursor alone
  C43-2  4.3 one session, several connections, one cursor that never moves backwards
  F1-1   F1 stable coordinator sid mapped from the native id; pid is never the owner id
  F1-2   F1 read-only use (status / history) creates no session
  F2-1   F2 delivery is per recipient: direct and broadcast are acked independently
  F2-2   F2 catchup pages; unreturned events are not acked; peek/status/watch do not consume
  F2-3   F2 a newcomer gets current state and the last hour of its scopes, not the whole history
  F2-4   F2 a rejoin resumes from its cursor within retention, flagged backfill, no repeats
  F2-5   F2 expiry (24h) never loses ownership / open requests, and reports the gap to the reader
  F2-6   F2 ack is not resolution: requests close only by resolve / cancel
  F2-7   2.1 a display name resolves among present sessions (connected or seen within PRESENCE_TTL)
  F2-8   2.1 all / project / repo reach present sessions only; peers list the same set
  F3-1   F3 unread is announced once per unread range; heartbeats do not wake anyone. For Claude Code
         each new event extends the range: it wakes even while an earlier one is not acked yet
  F3-2   F3 no self-notification: own broadcast, own resolve, own release never come back
  F3-3   F3 subscribers and wake pushes happen after commit, outside the lock; rollback pushes nothing
  F3-4   F3 notification state per delivery: pending / pushed / unavailable / pull, and ack removes it
  F3-5   F3 Claude Code sessions are woken through the inbox socket their hooks report
         (CLAUDE_CODE_MESSAGING_SOCKET); no undocumented registry is read and no auth line is sent
  F3-6   F3 Codex sessions are woken with `codex queue --thread <id>`; Antigravity is pull-only
  F3-7   F3 a Claude Code root session is present while its inbox is live, however long it is
         silent; a wake that finds the socket gone drops the inbox; a subagent never holds its
         parent's inbox (subagents, Codex and Antigravity: silence TTL only)
  F4-1   F4 acquire is atomic and exclusive; the conflict answer names owner, purpose, time
  F4-2   F4 release verifies owner and generation; a stale release never frees a newer grant
  F4-3   F4 leave marks held resources unconfirmed, never free; force needs a user action + reason
  F4-4   F4 a forced-out owner cannot re-take the resource until it has read the force notice
  F4-5   F4 resources hand over by transfer -> accept, in one step at accept
  F4-6   F4 a use declaration is recorded without taking the exclusive grant
  F6-1   F6 status shows self-report and observation separately, waiters, capabilities, service
  F5-1   F5 one working tree belongs to one agent process: the first that runs a command or changes
         a file standing in it; a command or an edit of another process there is refused, in every
         permission mode, while reading tools are not even asked about
  F5-2   F5 nothing is claimed, handed over or given back: the tree is free when the process has
         ended (also without SessionEnd) or stands in another tree; a reused pid is not the owner
  F5-3   F5 the process counts, not the session id: /clear, subagents, a nested `claude -p` and a
         task given to Codex belong to it; a subagent in a tree of its own does not move the root
  F5-4   F5 a command counts where it starts, an edit where the file is; an edit elsewhere is refused
         only in somebody else's tree and takes nothing
  F5-5   F5 linked worktrees are trees of their own, a submodule is part of the tree around it,
         outside a repository nothing is checked
  F5-6   F5 the owner survives a restart of the daemon; an unreachable daemon refuses nothing and
         tells the user
  F5-7   F5 a session that starts in somebody else's tree is told at once
  F5-8   F5 a lost connection is made again and the check still counts; without an answer the
         gate gives up before its host does, and the user is told
  F7-1   F7 a caller acts only as the session it registered on this connection (or by token)
  F7-2   4.3 the coordinator-issued token alone names and attaches its session; nothing else does
  F7-3   F7 unreachable daemon is diagnosed; no second ledger
  F8-1   F8 hooks: Claude Code and Codex payloads / outputs; Antigravity payloads / outputs
  F8-2   F8 doctor separates CLI/MCP, host/sandbox and notification capability
  F8-3   F8 SessionEnd leaves the ledger, so a finished session stops being a name or a recipient
  MCP-1  every tool call names its session by the member token it carries; a bad call never kills
         the adapter, and reserved arguments are stripped
  MCP-2  one adapter process serves each session by its own member; the spawn env, _meta and the
         client name never pick a session
  MCP-3  only MCP 2026-07-28 is served: per-request _meta, server/discover, resultType, cache hints;
         initialize is refused with the supported version
  MCP-4  start hooks inject each session's own member; resume and compaction repeat it, and
         Antigravity repeats it on every invocation
  MCP-5  the adapter holds no daemon connection between calls: a restarted daemon serves the next
         call, and an unreachable one fails only the tool call
"""

from __future__ import annotations

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]

SPEC = importlib.util.spec_from_loader(
    "coord",
    importlib.machinery.SourceFileLoader(
        "coord", str(REPO_ROOT / "files" / "agent_coord")
    ),
)
assert SPEC and SPEC.loader
coord = importlib.util.module_from_spec(SPEC)
sys.modules["coord"] = coord  # dataclasses resolve annotations through sys.modules
SPEC.loader.exec_module(coord)


def git(*args: str, cwd: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def make_repo(root: Path, name: str, remote: str | None = None) -> Path:
    repo = root / name
    repo.mkdir(parents=True)
    git("init", "-q", "-b", "main", cwd=str(repo))
    (repo / "README").write_text("x\n")
    git("add", "README", cwd=str(repo))
    git("commit", "-q", "-m", "init", cwd=str(repo))
    if remote:
        git("remote", "add", "origin", remote, cwd=str(repo))
    return repo


class Clock:
    def __init__(self, start: float = 1_800_000_000.0):
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class InboxServer:
    """Fake Claude Code inbox socket: records every JSON line a poster sends."""

    def __init__(self, path: Path):
        self.path = path
        self.lines: list[dict] = []
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(str(path))
        self.sock.listen(8)
        self.thread = threading.Thread(target=self.loop, daemon=True)
        self.thread.start()

    def loop(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn, conn.makefile("r", encoding="utf-8") as stream:
                for line in stream:
                    self.lines.append(json.loads(line))

    def close(self) -> None:
        # A thread still blocked in accept() would take the next test's socket once the fd is reused.
        with contextlib.suppress(OSError):
            self.sock.shutdown(socket.SHUT_RDWR)
        self.sock.close()
        self.thread.join(5)


def wait_for(predicate: Any, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return bool(predicate())


HOST_SESSION_ENV = ("CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN")


class Fixture(unittest.TestCase):
    """Temp home, three repos (main + linked worktree, a clone, a same-named other repo)."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="coord-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = self.tmp / "home"
        self.clock = Clock()
        self.repo = make_repo(self.tmp, "repo", "https://github.com/example/repo.git")
        self.clone = make_repo(self.tmp, "clone", "git@github.com:example/repo.git")
        self.other = make_repo(self.tmp / "elsewhere", "repo")
        self.wt = self.tmp / "wt" / "repo" / "feature"
        git("worktree", "add", "-q", str(self.wt), "-b", "feature", cwd=str(self.repo))
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.codex_log = self.tmp / "codex.log"
        shim = self.bin / "codex"
        shim.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{self.codex_log}"\n')
        shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
        self.env = {
            "AGENT_COORD_HOME": str(self.home),
            "PATH": f"{self.bin}:{os.environ.get('PATH', '')}",
        }
        self.saved = {k: os.environ.get(k) for k in (*self.env, *HOST_SESSION_ENV)}
        os.environ.update(self.env)
        # A test hook must never wake the session running the tests.
        for key in HOST_SESSION_ENV:
            os.environ.pop(key, None)
        self.addCleanup(self.restore_env)

    def restore_env(self) -> None:
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def claude_inbox(self, native: str) -> InboxServer:
        """A bound inbox socket, as Claude Code exports it to hooks in CLAUDE_CODE_MESSAGING_SOCKET."""
        server = InboxServer(self.tmp / f"{native[:6]}.sock")
        self.addCleanup(server.close)
        return server


class Direct(Fixture):
    """Unit level: the Coordinator in-process, clock injected, one connection id per call."""

    def setUp(self) -> None:
        super().setUp()
        self.co = coord.Coordinator(self.home, clock=self.clock)
        self.addCleanup(lambda: self.co.close())

    def call(self, conn: str, method: str, **params: Any) -> Any:
        return self.co.call(conn, method, params)

    def join(self, sid: str, cwd: Path, client: str = "test", **extra: Any) -> dict:
        return self.call(
            sid, "join", sid=sid, client=client, cwd=str(cwd), native_id=sid, **extra
        )

    def texts(self, sid: str) -> list[str]:
        events = self.call(sid, "catchup", sid=sid)["events"]
        return [e["body"].get("text") or e["kind"] for e in events]


# ------------------------------------------------------------------ 4.x and F1


class LedgerTest(Direct):
    def test_schema_migration_adds_parent_relation_without_losing_old_rows(self):
        legacy = self.tmp / "legacy-ledger.sqlite3"
        db = coord.sqlite3.connect(legacy)
        old_schema = coord.SCHEMA.replace(
            "  model TEXT, parent_sid TEXT,\n"
            "  turn_active INTEGER NOT NULL DEFAULT 0, turn_id TEXT,\n"
            "  token TEXT, joined_at REAL, updated_at REAL,",
            "  model TEXT, token TEXT, joined_at REAL, updated_at REAL,",
        ).replace(
            "  nudged INTEGER NOT NULL DEFAULT 0, queued_through INTEGER NOT NULL DEFAULT 0,\n"
            "  stop_blocked_through INTEGER NOT NULL DEFAULT 0,\n"
            "  gap_through INTEGER, gap_reason TEXT, inbox TEXT);",
            "  nudged INTEGER NOT NULL DEFAULT 0, gap_through INTEGER, gap_reason TEXT);",
        )
        self.assertNotIn("inbox", old_schema)
        db.executescript(old_schema)
        db.execute("PRAGMA user_version=1")
        db.execute("INSERT INTO sessions(sid) VALUES('old-session')")
        db.commit()
        db.close()

        journal = coord.Journal(legacy)
        self.addCleanup(journal.close)
        self.assertEqual(
            journal.db.execute("PRAGMA user_version").fetchone()[0],
            coord.DB_SCHEMA_VERSION,
        )
        self.assertEqual(journal.db.execute("PRAGMA auto_vacuum").fetchone()[0], 2)
        columns = {row[1] for row in journal.db.execute("PRAGMA table_info(sessions)")}
        self.assertIn("parent_sid", columns)
        self.assertIn("turn_active", columns)
        self.assertIn("turn_id", columns)
        self.assertIn("queued_through", columns)
        self.assertIn("stop_blocked_through", columns)
        self.assertIn("inbox", columns)
        row = journal.db.execute(
            "SELECT sid, parent_sid, turn_active, turn_id, queued_through, stop_blocked_through,"
            " inbox FROM sessions WHERE sid='old-session'"
        ).fetchone()
        self.assertEqual(tuple(row), ("old-session", None, 0, None, 0, 0, None))

    def test_retired_worktree_storage_is_dropped_without_losing_messages(self):
        legacy = self.tmp / "old-worktrees.sqlite3"
        db = coord.sqlite3.connect(legacy)
        db.executescript(coord.SCHEMA)
        db.execute("ALTER TABLE sessions ADD COLUMN edit_worktree TEXT")
        db.execute("CREATE TABLE worktrees(path TEXT PRIMARY KEY, owner TEXT)")
        db.execute(
            "INSERT INTO sessions(sid, edit_worktree) VALUES('old-session', '/old/path')"
        )
        db.execute(
            "INSERT INTO worktrees(path, owner) VALUES('/old/path', 'old-session')"
        )
        db.execute(
            "INSERT INTO events(seq, kind, actor, scope_kind, scope_key, body) "
            "VALUES(1, 'message', 'peer', 'session', 'old-session', '{\"text\":\"pending\"}')"
        )
        db.execute(
            "INSERT INTO deliveries(sid, seq, state) VALUES('old-session', 1, 'pending')"
        )
        db.execute("INSERT INTO meta(key, value) VALUES('last_seq', 1)")
        db.execute("PRAGMA user_version=5")
        db.commit()
        db.close()

        journal = coord.Journal(legacy)
        self.addCleanup(journal.close)
        tables = {
            row[0]
            for row in journal.db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        self.assertNotIn("worktrees", tables)
        columns = {row[1] for row in journal.db.execute("PRAGMA table_info(sessions)")}
        self.assertNotIn("edit_worktree", columns)
        loaded = journal.load()
        self.assertEqual(loaded["events"][0]["body"]["text"], "pending")
        self.assertEqual(loaded["deliveries"][0]["state"], "pending")
        self.assertEqual(loaded["last_seq"], 1)
        journal.begin()
        journal.commit(
            [
                (
                    "events",
                    {
                        "seq": 2,
                        "ts": 2.0,
                        "kind": "message",
                        "actor": "peer",
                        "scope_kind": "session",
                        "scope_key": "old-session",
                        "body": {"text": "new"},
                    },
                ),
                (
                    "deliveries",
                    {"sid": "old-session", "seq": 2, "backfill": 0, "state": "pending"},
                ),
            ],
            [],
            2,
        )
        self.assertEqual(len(journal.load()["deliveries"]), 2)

    def test_unknown_newer_schema_is_refused_before_tables_are_changed(self):
        future = self.tmp / "future-ledger.sqlite3"
        db = coord.sqlite3.connect(future)
        db.execute(f"PRAGMA user_version={coord.DB_SCHEMA_VERSION + 1}")
        db.close()
        with self.assertRaisesRegex(RuntimeError, "newer than supported"):
            coord.Journal(future)
        db = coord.sqlite3.connect(future)
        self.addCleanup(db.close)
        tables = db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
        self.assertEqual(tables, [])

    def test_parent_relation_is_immutable_and_self_parent_is_rejected(self):
        self.join("parent-a", self.repo, client="codex")
        self.join("parent-b", self.repo, client="codex")
        child = self.join("child", self.repo, client="codex", parent_sid="parent-a")[
            "session"
        ]
        self.assertEqual(child["parent_sid"], "parent-a")
        with self.assertRaisesRegex(coord.CoordError, "already owned by parent-a"):
            self.call(
                "other",
                "join",
                sid="child",
                client="codex",
                native_id="child",
                cwd=str(self.repo),
                parent_sid="parent-b",
            )
        with self.assertRaisesRegex(coord.CoordError, "cannot be its own parent"):
            self.call(
                "self-child",
                "join",
                sid="self-child",
                client="codex",
                native_id="self-child",
                cwd=str(self.repo),
                parent_sid="self-child",
            )

    def test_reparent_moves_a_subagent_down_the_chain_it_joined_under(self):
        """A client can name the spawning agent only after the subagent has joined, so
        the session may move from the root to a live descendant of it, idempotently."""
        self.join("root", self.repo, client="codex")
        self.join("child", self.repo, client="codex", parent_sid="root")
        self.join("grand", self.repo, client="codex", parent_sid="root")
        moved = self.call("grand", "reparent", sid="grand", parent_sid="child")
        self.assertEqual(moved["session"]["parent_sid"], "child")
        again = self.call("grand", "reparent", sid="grand", parent_sid="child")
        self.assertEqual(again["session"]["parent_sid"], "child")

    def test_reparent_refuses_anything_but_a_live_descendant_asked_by_the_session(self):
        """Re-parenting corrects a chain; it must not let a stranger, a cycle, a departed
        agent or another connection take a session over."""
        self.join("root", self.repo, client="codex")
        self.join("child", self.repo, client="codex", parent_sid="root")
        self.join("grand", self.repo, client="codex", parent_sid="root")
        self.join("outsider", self.repo, client="codex")
        for parent, message in (
            ("outsider", "not a live descendant"),
            ("grand", "not a live descendant"),
            ("nobody", "no live session"),
        ):
            with self.assertRaises(coord.CoordError) as caught:
                self.call("grand", "reparent", sid="grand", parent_sid=parent)
            self.assertEqual(caught.exception.code, -32001)
            self.assertIn(message, str(caught.exception))
        with self.assertRaisesRegex(coord.CoordError, "not a live descendant"):
            self.call("root", "reparent", sid="root", parent_sid="child")
        self.call("child", "leave", sid="child")
        with self.assertRaisesRegex(coord.CoordError, "no live session child"):
            self.call("grand", "reparent", sid="grand", parent_sid="child")
        with self.assertRaisesRegex(coord.CoordError, "not registered as grand"):
            self.call("outsider", "reparent", sid="grand", parent_sid="child")

    def test_expiry_bounds_abandoned_rows_but_preserves_live_state(self):
        self.assertEqual(
            self.co.journal.db.execute("PRAGMA auto_vacuum").fetchone()[0], 2
        )
        self.join("owner", self.repo)
        self.call("owner", "acquire", sid="owner", key="held")
        self.join("requester", self.repo)
        request = self.call(
            "requester", "request", sid="requester", to="owner", subject="open"
        )
        self.co.disconnect("requester")

        self.join("temporary", self.repo)
        released = self.call("temporary", "acquire", sid="temporary", key="scratch")
        self.call(
            "temporary",
            "release",
            sid="temporary",
            key="scratch",
            generation=released["generation"],
        )
        self.call("temporary", "declare", sid="temporary", key="observation")
        self.call("temporary", "send", sid="temporary", to="self", text="old")
        self.call("temporary", "leave", sid="temporary")
        self.co.disconnect("temporary")

        self.join("resolved", self.repo)
        done = self.call(
            "resolved", "request", sid="resolved", to="owner", subject="done"
        )
        self.call("owner", "resolve", sid="owner", req_id=done["req_id"])
        self.call("resolved", "leave", sid="resolved")
        self.co.disconnect("resolved")

        self.clock.advance(coord.EVENT_TTL + 1)
        self.call("", "status")
        self.assertNotIn("temporary", self.co.ledger.sessions)
        self.assertNotIn("resolved", self.co.ledger.sessions)
        self.assertNotIn("scratch", self.co.ledger.resources)
        self.assertNotIn("observation", self.co.ledger.resources)
        self.assertNotIn(done["req_id"], self.co.ledger.requests)
        self.assertEqual(self.co.ledger.resources["held"]["owner"], "owner")
        self.assertEqual(self.co.ledger.requests[request["req_id"]]["state"], "open")
        self.assertIn("requester", self.co.ledger.sessions)

    def test_open_request_without_a_present_recipient_is_pruned_with_delivery(self):
        self.join("sender", self.repo)
        self.join("target", self.repo)
        request = self.call(
            "sender", "request", sid="sender", to="target", subject="orphan"
        )
        self.assertIn(request["req_id"], self.co.ledger.requests)
        self.assertIn(request["seq"], self.co.ledger.deliveries["target"])

        self.call("target", "leave", sid="target")
        self.co.disconnect("target")
        self.call("", "status")

        self.assertNotIn(request["req_id"], self.co.ledger.requests)
        self.assertNotIn(request["seq"], self.co.ledger.deliveries["target"])

        broadcast = self.call(
            "sender", "request", sid="sender", to="all", subject="nobody"
        )
        self.call("", "status")
        self.assertNotIn(broadcast["req_id"], self.co.ledger.requests)

    def test_c42_1_memory_serves_reads_and_sqlite_persists_before_reply(self):
        self.join("a", self.repo)
        statements: list[str] = []
        self.co.journal.db.set_trace_callback(statements.append)
        self.call("a", "whoami", sid="a")
        self.call("", "status")
        self.co.journal.db.set_trace_callback(None)
        selects = [s for s in statements if s.lstrip().upper().startswith("SELECT")]
        self.assertEqual(selects, [])
        seq = self.call("a", "send", sid="a", to="all", text="hi")["seq"]
        row = self.co.journal.db.execute(
            "SELECT seq FROM events WHERE seq=?", (seq,)
        ).fetchone()
        self.assertEqual(row[0], seq)

    def test_c42_1_restart_rebuilds_ownership_cursor_inbox_and_requests(self):
        """V4: nothing is auto-released and the unread survive a restart."""
        self.join("a", self.repo)
        self.join("b", self.wt)
        grant = self.call("a", "acquire", sid="a", key="rig-1")
        first = self.call("a", "send", sid="a", to="repo", text="one")["seq"]
        self.call("b", "ack", sid="b", through=first)
        self.call("a", "send", sid="a", to="repo", text="two")
        req = self.call("a", "request", sid="a", to="b", subject="please")
        self.co.close()
        self.co = coord.Coordinator(self.home, clock=self.clock)
        self.join("a", self.repo)
        self.join("b", self.wt)
        status = self.call("", "status")
        self.assertEqual(
            [(r["key"], r["owner"], r["generation"]) for r in status["resources"]],
            [("rig-1", "a", grant["generation"])],
        )
        self.assertEqual([t for t in self.texts("b") if t != "request_open"], ["two"])
        self.assertEqual(
            [r["req_id"] for r in self.call("b", "requests", sid="b")["requests"]],
            [req["req_id"]],
        )

    def test_c42_1_restart_preserves_the_exact_running_codex_turn(self):
        self.join("receiver", self.repo, client="codex")
        self.call(
            "receiver",
            "activity",
            sid="receiver",
            active=True,
            turn_id="turn-current",
        )
        self.co.close()
        self.co = coord.Coordinator(self.home, clock=self.clock)
        self.call("receiver", "attach", sid="receiver", native_id="receiver")
        self.assertTrue(
            self.call("receiver", "whoami", sid="receiver")["session"]["turn_active"]
        )
        self.assertEqual(self.co.ledger.sessions["receiver"]["turn_id"], "turn-current")
        self.call("receiver", "activity", sid="receiver", active=True)
        self.assertEqual(self.co.ledger.sessions["receiver"]["turn_id"], "turn-current")
        stale = self.call(
            "receiver",
            "activity",
            sid="receiver",
            active=False,
            turn_id="turn-old",
        )
        self.assertTrue(stale["turn_active"])

    def test_stop_continuation_limit_survives_daemon_restart(self):
        self.join("sender", self.repo)
        self.join("receiver", self.repo, client="claude-code")
        self.call("sender", "send", sid="sender", to="receiver", text="first")
        self.assertIn(
            "1 unread",
            self.call("receiver", "stop_nudge", sid="receiver")["text"],
        )

    def test_expired_unacked_batch_does_not_suppress_new_stop_nudge(self):
        self.join("sender", self.repo)
        self.join("receiver", self.repo, client="claude-code")
        self.call("sender", "send", sid="sender", to="receiver", text="first")
        self.assertIn(
            "1 unread", self.call("receiver", "stop_nudge", sid="receiver")["text"]
        )
        self.clock.advance(coord.EVENT_TTL + 1)
        self.call("sender", "send", sid="sender", to="receiver", text="second")
        self.assertIn(
            "1 unread", self.call("receiver", "stop_nudge", sid="receiver")["text"]
        )
        self.co.close()
        self.co = coord.Coordinator(self.home, clock=self.clock)
        self.call("receiver", "attach", sid="receiver", native_id="receiver")
        self.assertIsNone(self.call("receiver", "stop_nudge", sid="receiver")["text"])
        self.call("sender", "attach", sid="sender", native_id="sender")
        self.call("sender", "send", sid="sender", to="receiver", text="second")
        self.assertIsNone(self.call("receiver", "stop_nudge", sid="receiver")["text"])
        self.call("receiver", "ack", sid="receiver", through=self.co.ledger.last_seq)
        self.call("sender", "send", sid="sender", to="receiver", text="third")
        self.assertIn(
            "1 unread",
            self.call("receiver", "stop_nudge", sid="receiver")["text"],
        )

    def test_c42_2_retry_is_scoped_to_session_and_method(self):
        """V3: a lost reply is retried with the same id; the id must not leak across methods or sessions."""
        self.join("a", self.repo)
        self.join("b", self.wt)
        first = self.call("a", "send", sid="a", to="repo", text="x", request_id="K")
        again = self.call("a", "send", sid="a", to="repo", text="x", request_id="K")
        self.assertEqual(first, again)
        self.assertEqual(self.texts("b"), ["x"])
        grant = self.call("a", "acquire", sid="a", key="rig", request_id="K")
        self.assertEqual(self.call("", "status")["resources"][0]["owner"], "a")
        self.assertEqual(
            self.call("a", "acquire", sid="a", key="rig", request_id="K"), grant
        )
        with self.assertRaises(coord.CoordError):
            self.call("b", "acquire", sid="b", key="rig", request_id="K")
        gen = grant["generation"]
        released = self.call(
            "a", "release", sid="a", key="rig", generation=gen, request_id="R"
        )
        self.assertEqual(
            self.call(
                "a", "release", sid="a", key="rig", generation=gen, request_id="R"
            ),
            released,
        )

    def test_c42_2_a_stale_acquire_replay_does_not_grant_after_release(self):
        self.join("a", self.repo)
        self.join("b", self.wt)
        grant = self.call("a", "acquire", sid="a", key="rig", request_id="K")
        self.call("a", "release", sid="a", key="rig", generation=grant["generation"])
        self.call("b", "acquire", sid="b", key="rig")
        with self.assertRaises(coord.CoordError):
            self.call("a", "acquire", sid="a", key="rig", request_id="K")

    def test_c43_1_a_dropped_connection_keeps_ownership_and_cursor(self):
        self.join("a", self.repo)
        self.call("a", "acquire", sid="a", key="rig")
        self.co.disconnect("a")
        status = self.call("", "status")
        self.assertEqual(status["resources"][0]["owner"], "a")
        self.assertIsNone(status["sessions"][0]["left_at"])

    def test_c43_2_two_connections_share_one_monotonic_cursor(self):
        self.join("a", self.repo)
        self.join("b", self.wt)
        seqs = [
            self.call("a", "send", sid="a", to="repo", text=f"m{i}")["seq"]
            for i in range(3)
        ]
        self.call("b2", "attach", sid="b", native_id="b")
        self.call("b2", "ack", sid="b", through=seqs[2])
        self.assertEqual(
            self.call("b", "ack", sid="b", through=seqs[0])["cursor"], seqs[2]
        )
        self.assertEqual(self.call("b", "peek", sid="b")["unread"], 0)

    def test_f1_1_sid_is_derived_from_the_native_id_not_the_pid(self):
        joined = self.call(
            "x", "join", client="claude-code", native_id="N1", cwd=str(self.repo)
        )
        self.assertEqual(joined["session"]["sid"], "cc-N1")
        self.assertEqual(coord.session_id_for("codex", "T9"), "codex-T9")
        self.assertEqual(coord.session_id_for("antigravity", "conv"), "agy-conv")

    def test_f1_2_read_only_calls_create_no_session(self):
        self.join("a", self.repo)
        self.call("", "status")
        self.call("", "history", all=True)
        self.call("", "sessions")
        self.assertEqual(len(self.call("", "status")["sessions"]), 1)


# ------------------------------------------------------------------ F2 delivery


class DeliveryTest(Direct):
    def test_f2_1_direct_and_broadcast_are_acked_independently(self):
        self.join("a", self.repo)
        self.join("b", self.wt)
        self.join("c", self.clone)
        self.join("d", self.other)
        self.call("a", "send", sid="a", to="repo", text="repo only")
        self.call("a", "send", sid="a", to="project", text="project wide")
        self.call("a", "send", sid="a", to="all", text="everyone")
        direct = self.call("a", "send", sid="a", to="c", text="direct")["seq"]
        self.call("c", "ack", sid="c", through=direct)
        self.assertEqual(self.texts("b"), ["repo only", "project wide", "everyone"])
        self.assertEqual(self.texts("c"), [])
        self.assertEqual(self.texts("d"), ["everyone"])
        self.assertEqual(self.texts("a"), [])
        self.call("a", "send", sid="a", to="self", text="note to self")
        self.assertEqual(self.texts("a"), ["note to self"])

    def test_f2_7_display_name_resolves_among_present_sessions_only(self):
        """F2-7: a same-named session that is gone (no connection, silent) is not a candidate."""
        self.join("a", self.repo, name="cc@repo")
        self.join("b", self.wt, name="cc@repo")
        with self.assertRaises(coord.CoordError):
            self.call("a", "send", sid="a", to="cc@repo", text="who?")
        self.co.disconnect("b")
        self.clock.advance(coord.PRESENCE_TTL + 1)
        self.join("c", self.clone, name="sender")
        self.call("c", "send", sid="c", to="cc@repo", text="to the live one")
        self.assertEqual(self.texts("a"), ["to the live one"])
        self.join("d", self.other, name="cc@repo")
        with self.assertRaises(coord.CoordError) as caught:
            self.call("c", "send", sid="c", to="cc@repo", text="ambiguous")
        self.assertNotIn("b", str(caught.exception).split(": ")[-1].split(", "))
        self.call("c", "send", sid="c", to="b", text="sid still addresses it")
        self.call("b", "attach", sid="b", native_id="b")
        self.assertEqual(self.texts("b"), ["sid still addresses it"])

    def test_f2_7_direct_send_rejects_left_session_id(self):
        self.join("sender", self.repo)
        self.join("receiver", self.wt)
        self.call("receiver", "leave", sid="receiver")
        with self.assertRaisesRegex(coord.CoordError, "no session named"):
            self.call("sender", "send", sid="sender", to="receiver", text="stale")

    def test_f2_8_broadcasts_and_peers_cover_present_sessions_only(self):
        """F2-8: `all` means connected (or recently seen) sessions, not everyone who ever joined."""
        self.join("a", self.repo)
        self.join("b", self.wt)
        self.join("c", self.clone)
        self.co.disconnect("b")
        self.co.disconnect("c")
        self.clock.advance(coord.PRESENCE_TTL - 1)
        self.call("c", "attach", sid="c", native_id="c")
        self.co.disconnect("c")
        self.clock.advance(2)
        self.call("a", "send", sid="a", to="all", text="everyone here")
        self.call("c", "attach", sid="c", native_id="c")
        self.assertEqual(self.texts("c"), ["everyone here"])
        peers = self.join("d", self.other)["peers_same_project"]
        self.assertEqual(sorted(p["sid"] for p in peers), [])
        peers = self.join("e", self.clone)["peers_same_project"]
        self.assertEqual(sorted(p["sid"] for p in peers), ["a", "c"])
        self.call("b", "attach", sid="b", native_id="b")
        self.assertEqual(self.texts("b"), [])

    def test_f2_2_paging_never_acks_unreturned_events_and_viewers_do_not_consume(self):
        """V6 + V7."""
        self.join("a", self.repo)
        self.join("b", self.wt)
        for i in range(5):
            self.call("a", "send", sid="a", to="repo", text=f"m{i}")
        self.assertEqual(self.call("b", "peek", sid="b")["unread"], 5)
        self.call("", "status")
        page = self.call("b", "catchup", sid="b", limit=2)
        self.assertTrue(page["more"])
        self.assertEqual([e["body"]["text"] for e in page["events"]], ["m0", "m1"])
        self.assertEqual(self.call("b", "peek", sid="b")["unread"], 5)
        rest = self.call(
            "b", "catchup", sid="b", limit=10, ack_through=page["last_seq"]
        )
        self.assertEqual(
            [e["body"]["text"] for e in rest["events"]], ["m2", "m3", "m4"]
        )
        self.assertFalse(rest["more"])
        self.call("b", "ack", sid="b", through=rest["last_seq"])
        self.call("b", "ack", sid="b", through=1)
        self.assertEqual(self.call("b", "peek", sid="b")["unread"], 0)

    def test_f2_3_newcomer_sees_state_and_the_last_hour_only(self):
        self.join("a", self.repo)
        self.join("b", self.wt)
        self.call("a", "send", sid="a", to="project", text="old news")
        self.clock.advance(coord.JOIN_BACKFILL + 1)
        self.call("a", "send", sid="a", to="project", text="fresh")
        self.call("a", "send", sid="a", to="b", text="private")
        self.call("a", "acquire", sid="a", key="rig")
        self.call("a", "request", sid="a", to="project", subject="open one")
        joined = self.join("c", self.clone)
        got = [
            (e["body"].get("text") or e["kind"], e.get("backfill"))
            for e in self.call("c", "catchup", sid="c")["events"]
        ]
        self.assertEqual(got, [("fresh", True), ("request_open", True)])
        self.assertEqual([r["key"] for r in joined["resources_held"]], ["rig"])
        self.assertEqual(len(joined["open_requests"]), 1)

    def test_f2_4_rejoin_resumes_from_its_cursor_without_repeats(self):
        self.join("a", self.repo)
        self.join("b", self.wt)
        seen = self.call("b", "send", sid="b", to="repo", text="seen")["seq"]
        self.call("a", "ack", sid="a", through=seen)
        self.call("b", "send", sid="b", to="repo", text="pending")
        self.call("a", "leave", sid="a")
        self.clock.advance(2 * coord.JOIN_BACKFILL)
        self.call("b", "send", sid="b", to="repo", text="while away")
        rejoined = self.join("a", self.repo)
        self.assertEqual(rejoined["unread"], 2)
        events = self.call("a", "catchup", sid="a")["events"]
        self.assertEqual(
            [(e["body"]["text"], bool(e.get("backfill"))) for e in events],
            [("pending", False), ("while away", True)],
        )
        self.assertEqual(self.join("a", self.repo)["unread"], 2)
        history = self.call("", "history", all=True)["events"]
        self.assertEqual(
            [e["kind"] for e in history if e["actor"] == "a"], ["join", "leave", "join"]
        )

    def test_f2_5_expiry_keeps_ownership_and_requests_and_reports_the_gap(self):
        self.join("a", self.repo)
        self.join("b", self.wt)
        self.call("a", "acquire", sid="a", key="rig")
        req = self.call("a", "request", sid="a", to="b", subject="stays open")
        self.call("a", "send", sid="a", to="b", text="lost to time")
        last = self.co.ledger.last_seq
        self.clock.advance(coord.EVENT_TTL + 1)
        peek = self.call("b", "peek", sid="b")
        self.assertEqual(peek["unread"], 0)
        self.assertEqual(peek["gap"], {"through": last, "reason": "expired"})
        status = self.call("", "status")
        self.assertEqual(status["resources"][0]["owner"], "a")
        self.assertEqual(status["requests"][0]["req_id"], req["req_id"])
        self.assertEqual(
            self.call("a", "send", sid="a", to="b", text="new")["seq"], last + 1
        )
        self.assertIsNone(self.call("b", "peek", sid="b")["gap"])
        second = self.call("a", "request", sid="a", to="b", subject="second")
        self.assertNotEqual(second["req_id"], req["req_id"])

    def test_f2_6_ack_never_resolves_a_request(self):
        self.join("a", self.repo)
        self.join("b", self.wt)
        req = self.call("a", "request", sid="a", to="b", subject="rig?")
        events = self.call("b", "catchup", sid="b")["events"]
        self.call("b", "ack", sid="b", through=events[-1]["seq"])
        self.assertEqual(
            self.call("b", "requests", sid="b")["requests"][0]["state"], "open"
        )
        self.call("b", "resolve", sid="b", req_id=req["req_id"], result="done")
        self.assertEqual(self.call("b", "requests", sid="b")["requests"], [])
        with self.assertRaises(coord.CoordError):
            self.call("a", "cancel", sid="a", req_id=req["req_id"])


# ------------------------------------------------------------------ F3 notification


class NotificationTest(Direct):
    def test_failed_codex_queue_reports_stderr_without_hiding_failure(self):
        adapter = coord.CodexAdapter()
        with (
            patch.object(
                coord.subprocess,
                "run",
                return_value=subprocess.CompletedProcess(
                    [], 1, "", "database is readonly"
                ),
            ),
            patch("sys.stderr", new_callable=io.StringIO) as err,
        ):
            self.assertFalse(adapter.wake({"native_id": "test"}, "test"))
            self.assertIn("exit 1: database is readonly", err.getvalue())
            self.assertIn("database is readonly", adapter.last_wake_error)
        with patch.object(
            coord.subprocess,
            "run",
            return_value=subprocess.CompletedProcess([], 0, "", ""),
        ):
            self.assertTrue(adapter.wake({"native_id": "test"}, "test"))
            self.assertIsNone(adapter.last_wake_error)

    def test_self_and_historical_messages_do_not_schedule_model_work(self):
        self.co.wakes.put(False)
        self.co.waker.join(5)
        self.join("old", self.repo)
        self.call("old", "send", sid="old", to="repo", text="history")
        self.call("old", "leave", sid="old")
        self.join("only", self.repo, client="codex")
        self.call("only", "send", sid="only", to="self", text="own note")
        self.co._wake_pending()
        self.assertFalse(self.codex_log.exists())
        self.assertIsNone(self.call("only", "nudge", sid="only")["text"])
        result = self.call("only", "catchup", sid="only")
        self.assertEqual(
            [e["body"]["text"] for e in result["events"]], ["history", "own note"]
        )
        queued = self.co.wakes.qsize()
        self.call("only", "ack", sid="only", through=result["last_seq"])
        self.assertEqual(self.co.wakes.qsize(), queued)

    def test_running_codex_turn_is_never_queued_and_injected_unread_stays_unqueued(
        self,
    ):
        self.co.wakes.put(False)
        self.co.waker.join(5)
        self.join("sender", self.repo)
        self.join("receiver", self.repo, client="codex")
        self.call(
            "receiver",
            "activity",
            sid="receiver",
            active=True,
            turn_id="turn-1",
        )
        self.call("sender", "send", sid="sender", to="receiver", text="during turn")
        self.co._wake_pending()
        self.assertFalse(self.codex_log.exists())

        nudge = self.call("receiver", "nudge", sid="receiver")
        self.assertIn("1 unread", nudge["text"])
        self.call(
            "receiver",
            "activity",
            sid="receiver",
            active=False,
            turn_id="turn-1",
        )
        self.co._wake_pending()
        self.assertFalse(self.codex_log.exists())

    def test_turn_end_queues_only_unseen_unread_and_stale_stop_cannot_end_new_turn(
        self,
    ):
        self.co.wakes.put(False)
        self.co.waker.join(5)
        self.join("sender", self.repo)
        self.join("receiver", self.repo, client="codex")
        self.call(
            "receiver",
            "activity",
            sid="receiver",
            active=True,
            turn_id="turn-2",
        )
        self.call("sender", "send", sid="sender", to="receiver", text="late arrival")

        stale = self.call(
            "receiver",
            "activity",
            sid="receiver",
            active=False,
            turn_id="turn-1",
        )
        self.assertTrue(stale["turn_active"])
        self.co._wake_pending()
        self.assertFalse(self.codex_log.exists())

        ended = self.call(
            "receiver",
            "activity",
            sid="receiver",
            active=False,
            turn_id="turn-2",
        )
        self.assertFalse(ended["turn_active"])
        self.co._wake_pending()
        self.assertEqual(self.codex_log.read_text().count("--message "), 1)

    def test_stop_continuation_does_not_queue_the_same_unacked_unread(self):
        self.co.wakes.put(False)
        self.co.waker.join(5)
        self.join("sender", self.repo)
        self.join("receiver", self.repo, client="codex")
        self.call("receiver", "activity", sid="receiver", active=True, turn_id="turn-1")
        self.call("sender", "send", sid="sender", to="receiver", text="late")
        self.assertIn(
            "1 unread",
            self.call("receiver", "stop_nudge", sid="receiver", turn_id="turn-1")[
                "text"
            ],
        )
        self.call(
            "receiver", "activity", sid="receiver", active=False, turn_id="turn-1"
        )
        self.co._wake_pending()
        self.assertFalse(self.codex_log.exists())
        self.assertEqual(self.call("receiver", "peek", sid="receiver")["unread"], 1)
        self.assertIn(
            "1 unread", self.call("receiver", "nudge", sid="receiver")["text"]
        )

        self.call("sender", "send", sid="sender", to="receiver", text="new")
        self.co._wake_pending()
        self.assertEqual(self.codex_log.read_text().count("--message "), 1)

    def test_queue_reservation_survives_immediate_submit_and_releases_on_failure(self):
        self.co.wakes.put(False)
        self.co.waker.join(5)
        self.join("sender", self.repo)
        self.join("receiver", self.repo, client="codex")
        self.call("sender", "send", sid="sender", to="receiver", text="first")
        calls = []

        def immediate_submit(session, prompt):
            calls.append(prompt)
            result = self.call(
                "receiver",
                "nudge",
                sid="receiver",
                wake_prompt=prompt,
                activate_turn=True,
                turn_id="wake-turn",
            )
            self.assertIn("1 unread", result["text"])
            self.assertTrue(self.co.ledger.sessions["receiver"]["turn_active"])
            self.call(
                "receiver",
                "ack",
                sid="receiver",
                through=self.call("receiver", "peek", sid="receiver")["last_seq"],
            )
            return True

        with patch.object(
            coord.ADAPTERS["codex"], "wake", side_effect=immediate_submit
        ):
            self.co._wake_pending()
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.co.ledger.sessions["receiver"]["queued_through"], 0)
        self.call(
            "receiver", "activity", sid="receiver", active=False, turn_id="wake-turn"
        )

        self.call("sender", "send", sid="sender", to="receiver", text="second")
        with patch.object(coord.ADAPTERS["codex"], "wake", return_value=False):
            self.co._wake_pending()
        self.assertEqual(self.co.ledger.sessions["receiver"]["queued_through"], 0)
        self.call("sender", "send", sid="sender", to="receiver", text="third")
        with patch.object(coord.ADAPTERS["codex"], "wake", return_value=True) as wake:
            self.co._wake_pending()
        wake.assert_called_once()

    def test_queued_codex_wake_remains_reserved_after_daemon_restart(self):
        self.co.wakes.put(False)
        self.co.waker.join(5)
        self.join("sender", self.repo)
        self.join("receiver", self.repo, client="codex")
        self.call("sender", "send", sid="sender", to="receiver", text="first")
        self.co._wake_pending()
        prompt = self.codex_log.read_text().split("--message ", 1)[1].strip()
        queued_through = self.co.ledger.sessions["receiver"]["queued_through"]
        self.assertGreater(queued_through, 0)

        self.co.close()
        self.co = coord.Coordinator(self.home, clock=self.clock)
        self.co._wake_pending()
        self.assertEqual(self.codex_log.read_text().count("--message "), 1)
        self.assertEqual(
            self.co.ledger.sessions["receiver"]["queued_through"], queued_through
        )
        self.call("receiver", "attach", sid="receiver", native_id="receiver")
        admitted = self.call(
            "receiver",
            "nudge",
            sid="receiver",
            wake_prompt=prompt,
            activate_turn=True,
            turn_id="wake-turn",
        )
        self.assertIn("1 unread", admitted["text"])
        self.assertEqual(self.co.ledger.sessions["receiver"]["queued_through"], 0)

    def test_unfinished_queue_reservation_is_retried_after_daemon_restart(self):
        self.co.wakes.put(False)
        self.co.waker.join(5)
        self.join("sender", self.repo)
        self.join("receiver", self.repo, client="codex")
        self.call("sender", "send", sid="sender", to="receiver", text="recover me")
        plan = self.co.transact(lambda: self.co.ledger.plan_wake("receiver"))
        self.assertIsNotNone(plan)
        self.assertLess(self.co.ledger.sessions["receiver"]["queued_through"], 0)
        self.assertFalse(self.codex_log.exists())

        self.co.close()
        self.co = coord.Coordinator(self.home, clock=self.clock)
        self.assertTrue(
            wait_for(
                lambda: (
                    self.codex_log.exists()
                    and self.codex_log.read_text().count("--message ") == 1
                )
            )
        )
        self.assertGreater(self.co.ledger.sessions["receiver"]["queued_through"], 0)

    def test_wake_rechecks_each_recipient_after_a_slow_transport(self):
        self.co.wakes.put(False)
        self.co.waker.join(5)
        self.join("sender", self.repo)
        for sid in ("first", "acked", "left"):
            self.join(sid, self.repo, client="codex")
        seq = self.call("sender", "send", sid="sender", to="all", text="pending")["seq"]
        calls = []

        def wake(session, text):
            calls.append(session["sid"])
            if session["sid"] == "first":
                self.call("acked", "ack", sid="acked", through=seq)
                self.call("left", "leave", sid="left")
            return True

        with patch.object(coord.ADAPTERS["codex"], "wake", side_effect=wake):
            self.co._wake_pending()
        self.assertEqual(calls, ["first"])

    def test_state_change_still_wakes_after_its_actor_leaves(self):
        self.co.wakes.put(False)
        self.co.waker.join(5)
        self.join("owner", self.repo)
        self.join("waiter", self.repo, client="codex")
        grant = self.call("owner", "acquire", sid="owner", key="rig")
        with self.assertRaises(coord.CoordError):
            self.call("waiter", "acquire", sid="waiter", key="rig")
        self.call(
            "owner",
            "release",
            sid="owner",
            key="rig",
            generation=grant["generation"],
        )
        self.call("owner", "leave", sid="owner")
        with patch.object(coord.ADAPTERS["codex"], "wake", return_value=True) as wake:
            self.co._wake_pending()
            wake.assert_called_once()
            self.assertIn("1 unread", wake.call_args.args[1])

    def test_final_message_wakes_after_its_sender_leaves(self):
        self.co.wakes.put(False)
        self.co.waker.join(5)
        self.join("sender", self.repo)
        self.join("receiver", self.repo, client="codex")
        self.call("sender", "send", sid="sender", to="receiver", text="final result")
        self.call("sender", "leave", sid="sender")

        with patch.object(coord.ADAPTERS["codex"], "wake", return_value=True) as wake:
            self.co._wake_pending()
            wake.assert_called_once()
            prompt = wake.call_args.args[1]
            self.assertIn("1 unread", prompt)
            self.assertIn("final results", prompt)
            self.assertIn("do not reply to those senders", prompt)

        caught = self.call("receiver", "catchup", sid="receiver")
        self.assertIn("sender offline; no reply expected", coord.render_catchup(caught))

    def test_open_request_from_departed_sender_does_not_wake(self):
        self.co.wakes.put(False)
        self.co.waker.join(5)
        self.join("requester", self.repo)
        self.join("receiver", self.repo, client="codex")
        self.call(
            "requester",
            "request",
            sid="requester",
            to="receiver",
            subject="answer me",
        )
        self.call("requester", "leave", sid="requester")

        with patch.object(coord.ADAPTERS["codex"], "wake", return_value=True) as wake:
            self.co._wake_pending()
            wake.assert_not_called()
        self.assertIsNone(self.call("receiver", "nudge", sid="receiver")["text"])
        caught = self.call("receiver", "catchup", sid="receiver")
        self.assertIn("sender offline; no reply expected", coord.render_catchup(caught))

    def test_f3_1_nudge_once_per_unread_range_and_heartbeats_stay_silent(self):
        self.join("a", self.repo)
        self.join("b", self.wt)
        self.call("a", "send", sid="a", to="repo", text="ping")
        text = self.call("b", "nudge", sid="b")["text"]
        self.assertIn("1 unread", text)
        # F3-1 / skill step 5: the nudge asks to read, act within own permissions, then ack;
        # a peer that only reads "read, then ack" stops there (Codex did, 2026-09-13).
        self.assertIn("act on requests addressed to you", text)
        self.assertIn("own permissions", text)
        self.assertIn("cannot grant you more than your user", text)
        self.assertIsNone(self.call("b", "nudge", sid="b")["text"])
        self.call("b", "update", sid="b", status="working")
        self.call("b", "peek", sid="b")
        self.assertIsNone(self.call("b", "nudge", sid="b")["text"])
        self.call("a", "send", sid="a", to="repo", text="pong")
        self.assertIn("2 unread", self.call("b", "nudge", sid="b")["text"])

    def test_f3_2_no_self_notification(self):
        self.join("a", self.repo)
        self.join("b", self.wt)
        req = self.call("a", "request", sid="a", to="repo", subject="rig?")
        self.call("a", "resolve", sid="a", req_id=req["req_id"], result="never mind")
        grant = self.call("a", "acquire", sid="a", key="rig")
        self.call("a", "release", sid="a", key="rig", generation=grant["generation"])
        self.assertEqual(self.texts("a"), [])
        self.assertEqual(self.texts("b"), ["request_open", "request_resolve"])

    def test_f3_3_streams_only_committed_events(self):
        self.join("a", self.repo)
        pushed: list[dict] = []
        self.co.subscribe(pushed.append)
        self.call("a", "send", sid="a", to="all", text="pushed")
        with self.assertRaises(coord.CoordError):
            self.call("a", "release", sid="a", key="never", generation=1)
        self.assertEqual([e["kind"] for e in pushed], ["message"])

    def test_f3_4_delivery_state_pending_pushed_unavailable_pull(self):
        inbox = self.claude_inbox("N-b")
        self.join("a", self.repo)
        self.call(
            "b",
            "join",
            client="claude-code",
            native_id="N-b",
            cwd=str(self.wt),
            inbox=str(inbox.path),
        )
        self.call(
            "c", "join", client="antigravity", native_id="C-c", cwd=str(self.clone)
        )
        self.call(
            "d", "join", client="claude-code", native_id="ghost", cwd=str(self.clone)
        )
        self.call("a", "send", sid="a", to="project", text="wake up")
        self.assertTrue(wait_for(lambda: len(inbox.lines) >= 1))

        def state(conn: str, sid: str) -> str:
            return self.call(conn, "peek", sid=sid)["deliveries"][0]["state"]

        self.assertTrue(wait_for(lambda: state("b", "cc-N-b") == "pushed"))
        self.assertTrue(wait_for(lambda: state("d", "cc-ghost") == "unavailable"))
        self.assertEqual(state("c", "agy-C-c"), "pull")
        summary = {
            s["sid"]: s["deliveries"] for s in self.call("", "status")["sessions"]
        }
        self.assertEqual(summary["cc-N-b"], {"pushed": 1})
        self.assertEqual(summary["cc-ghost"], {"unavailable": 1})
        self.assertIn("1 unavailable", coord.render_status(self.call("", "status")))
        self.call("b", "ack", sid="cc-N-b", through=self.co.ledger.last_seq)
        self.assertEqual(self.call("b", "peek", sid="cc-N-b")["deliveries"], [])

    def test_f3_5_claude_code_is_woken_through_its_registered_inbox_socket(self):
        """F3-5: the messaging token proves only the session's own children, so none is sent."""
        inbox = self.claude_inbox("N-b")
        self.join("a", self.repo)
        self.call(
            "b",
            "join",
            client="claude-code",
            native_id="N-b",
            cwd=str(self.wt),
            inbox=str(inbox.path),
        )
        self.call("a", "send", sid="a", to="repo", text="hello b")
        self.assertTrue(wait_for(lambda: len(inbox.lines) >= 1))
        message = inbox.lines[0]
        self.assertEqual(message["type"], "user")
        self.assertEqual(message["message"]["role"], "user")
        self.assertIn("1 unread", message["message"]["content"])
        self.call("b", "update", sid="cc-N-b", status="working")
        self.co.wakes.put(True)
        time.sleep(0.3)
        self.assertEqual(len(inbox.lines), 1)  # no new event: no second wake
        self.call("b", "ack", sid="cc-N-b", through=self.co.ledger.last_seq)
        self.call("a", "send", sid="a", to="repo", text="new range")
        self.assertTrue(wait_for(lambda: len(inbox.lines) >= 2, timeout=10))

    def test_f3_1_a_later_message_wakes_claude_code_before_the_first_is_acked(self):
        """F3-1: a receiver acks after it has acted, so "stop, do not do that" arrives while the
        first message is unacked; no hook reports it during the turn, only the wake does."""
        inbox = self.claude_inbox("N-b")
        self.join("a", self.repo)
        self.call(
            "b",
            "join",
            client="claude-code",
            native_id="N-b",
            cwd=str(self.wt),
            inbox=str(inbox.path),
        )
        self.call("a", "send", sid="a", to="cc-N-b", text="do it")
        self.assertTrue(wait_for(lambda: len(inbox.lines) >= 1))
        self.call("b", "catchup", sid="cc-N-b")
        self.call("a", "send", sid="a", to="cc-N-b", text="stop, do not do that")
        self.assertTrue(wait_for(lambda: len(inbox.lines) >= 2))
        self.assertIn("2 unread", inbox.lines[1]["message"]["content"])
        self.co.wakes.put(True)
        time.sleep(0.3)
        self.assertEqual(len(inbox.lines), 2)
        self.assertEqual(self.call("b", "peek", sid="cc-N-b")["unread"], 2)

    def test_f3_1_a_later_message_for_a_subagent_wakes_its_root_again(self):
        """F3-1: a subagent hears of unread only through its root, so the same rule holds there,
        and the root is not told again about a subagent that has nothing new."""
        self.co.wakes.put(False)
        self.co.waker.join(5)
        self.join("a", self.repo)
        first, second = self.join_subagents(2)
        with patch.object(
            coord.ADAPTERS["claude-code"], "wake", return_value=True
        ) as wake:
            self.call("a", "send", sid="a", to=first, text="do it")
            self.call("a", "send", sid="a", to=second, text="you too")
            self.co._wake_pending()
            self.call("a", "send", sid="a", to=first, text="stop")
            self.co._wake_pending()
        self.assertEqual(wake.call_count, 2)
        text = wake.call_args.args[1]
        self.assertIn(f"2 unread event(s) for subagent {first}", text)
        self.assertNotIn(second, text)

    def test_f3_5_only_the_sessions_own_hook_moves_its_inbox(self):
        """F3-5: a restarted client reports a new socket by native id; a token holder cannot redirect wakes."""
        old, new = self.claude_inbox("N-old"), self.claude_inbox("N-new")
        self.call(
            "b",
            "join",
            client="claude-code",
            native_id="N-b",
            cwd=str(self.wt),
            inbox=str(old.path),
        )
        token = self.call("b", "whoami", sid="cc-N-b")["session"]["token"]
        self.call("x", "attach", token=token, inbox=str(self.tmp / "elsewhere.sock"))
        self.call("h", "attach", sid="cc-N-b", native_id="N-b", inbox=str(new.path))
        self.join("a", self.repo)
        self.call("a", "send", sid="a", to="repo", text="moved")
        self.assertTrue(wait_for(lambda: len(new.lines) >= 1))
        self.assertEqual(old.lines, [])

    def test_f3_7_a_live_inbox_keeps_a_silent_claude_code_session_present(self):
        """F3-7: the inbox, not the silence TTL, says a Claude Code session is alive; a dead one is dropped."""
        live, dead = self.claude_inbox("N-live"), self.claude_inbox("N-dead")
        self.join("a", self.repo)
        for sid, cwd, name, inbox in (
            ("live", self.wt, "idle@wt", live),
            ("dead", self.clone, "gone@clone", dead),
        ):
            self.call(
                sid,
                "join",
                client="claude-code",
                native_id=f"N-{sid}",
                cwd=str(cwd),
                name=name,
                inbox=str(inbox.path),
            )
            self.co.disconnect(sid)
        dead.close()
        self.clock.advance(coord.PRESENCE_TTL + 1)
        self.call("a", "send", sid="a", to="project", text="anyone idle?")
        self.assertTrue(wait_for(lambda: len(live.lines) >= 1))

        def deliveries(sid: str) -> dict:
            sessions = self.call("", "status")["sessions"]
            return next(s["deliveries"] for s in sessions if s["sid"] == sid)

        self.assertTrue(wait_for(lambda: deliveries("cc-N-dead") == {"unavailable": 1}))
        self.call("a", "send", sid="a", to="idle@wt", text="by name")
        with self.assertRaisesRegex(coord.CoordError, "no session named"):
            self.call("a", "send", sid="a", to="gone@clone", text="nobody")

    def test_f3_7_a_parents_inbox_does_not_keep_a_subagent_present(self):
        """F3-7: the inbox proves the root session alive, not a subagent that went silent."""
        inbox = self.claude_inbox("N-root")
        self.join("a", self.repo)
        for conn, sid, native, parent in (
            ("root", None, "N-root", None),
            ("spawn", "cc-child", "agent-1", "cc-N-root"),
        ):
            self.call(
                conn,
                "join",
                sid=sid,
                client="claude-code",
                native_id=native,
                cwd=str(self.wt),
                parent_sid=parent,
                inbox=str(inbox.path),
            )
            self.co.disconnect(conn)
        self.clock.advance(coord.PRESENCE_TTL + 1)
        self.call("a", "send", sid="a", to="project", text="who is here?")
        sessions = {s["sid"]: s for s in self.call("", "status")["sessions"]}
        self.assertEqual(sum(sessions["cc-N-root"]["deliveries"].values()), 1)
        self.assertEqual(sessions["cc-child"]["deliveries"], {})

    def test_f3_subagent_delivery_wakes_the_parents_inbox_with_a_relay_note(self):
        """F3: a Claude Code subagent has no inbox of its own; a message to it wakes
        its parent's inbox instead, prefixed with a relay note, and stays keyed to the
        child's sid. If the parent has left, the delivery is unavailable."""
        inbox = self.claude_inbox("N-root")
        self.join("a", self.repo)
        self.call(
            "root",
            "join",
            client="claude-code",
            native_id="N-root",
            cwd=str(self.wt),
            inbox=str(inbox.path),
        )
        self.call(
            "spawn",
            "join",
            sid="cc-child",
            client="claude-code",
            native_id="agent-1",
            cwd=str(self.wt),
            parent_sid="cc-N-root",
        )
        self.call("a", "send", sid="a", to="cc-child", text="for the child")
        self.assertTrue(wait_for(lambda: len(inbox.lines) >= 1))
        message = inbox.lines[0]["message"]["content"]
        self.assertIn("Delivery for your subagent cc-child", message)
        self.assertIn("SendMessage", message)
        self.assertIn("catchup --as cc-child", message)
        self.assertIn("1 unread event", message)
        peeked = self.call("spawn", "peek", sid="cc-child")
        self.assertEqual(peeked["deliveries"][0]["state"], "pushed")
        self.call("spawn", "ack", sid="cc-child", through=peeked["last_seq"])

        self.call("root", "leave", sid="cc-N-root")
        self.call("a", "send", sid="a", to="cc-child", text="after parent left")
        self.assertTrue(
            wait_for(
                lambda: (
                    self.call("spawn", "peek", sid="cc-child")["deliveries"][-1][
                        "state"
                    ]
                    == "unavailable"
                )
            )
        )

    def test_f3_nested_subagent_delivery_relays_through_the_root_inbox(self):
        """F3: only the root session owns an inbox socket, so a delivery for a nested
        subagent relays through it, naming the subagent the unread belongs to."""
        inbox = self.claude_inbox("N-root")
        self.join("a", self.repo)
        self.call(
            "root",
            "join",
            client="claude-code",
            native_id="N-root",
            cwd=str(self.wt),
            inbox=str(inbox.path),
        )
        self.call(
            "spawn",
            "join",
            sid="cc-child",
            client="claude-code",
            native_id="agent-1",
            cwd=str(self.wt),
            parent_sid="cc-N-root",
        )
        self.call(
            "nested",
            "join",
            sid="cc-grandchild",
            client="claude-code",
            native_id="agent-2",
            cwd=str(self.wt),
            parent_sid="cc-child",
        )
        self.call("a", "send", sid="a", to="cc-grandchild", text="for the grandchild")
        self.assertTrue(wait_for(lambda: len(inbox.lines) >= 1))
        message = inbox.lines[0]["message"]["content"]
        self.assertIn("Delivery for your subagent cc-grandchild", message)
        self.assertIn("catchup --as cc-grandchild", message)
        self.assertIn("unread event(s) for subagent cc-grandchild", message)
        self.assertNotIn("for this session", message)
        self.assertEqual(
            self.call("nested", "peek", sid="cc-grandchild")["deliveries"][0]["state"],
            "pushed",
        )

    def test_f3_a_reparented_subagent_still_relays_through_the_root_inbox(self):
        """F3: a nested subagent joins under the root and only later moves under the agent
        that spawned it; the relay follows the chain as it stands, not as it was joined."""
        inbox = self.claude_inbox("N-root")
        self.join("a", self.repo)
        self.call(
            "root",
            "join",
            client="claude-code",
            native_id="N-root",
            cwd=str(self.wt),
            inbox=str(inbox.path),
        )
        self.call(
            "spawn",
            "join",
            sid="cc-child",
            client="claude-code",
            native_id="agent-1",
            cwd=str(self.wt),
            parent_sid="cc-N-root",
        )
        self.call(
            "nested",
            "join",
            sid="cc-grandchild",
            client="claude-code",
            native_id="agent-2",
            cwd=str(self.wt),
            parent_sid="cc-N-root",
        )
        self.call("nested", "reparent", sid="cc-grandchild", parent_sid="cc-child")
        self.call("a", "send", sid="a", to="cc-grandchild", text="for the grandchild")
        self.assertTrue(wait_for(lambda: len(inbox.lines) >= 1))
        message = inbox.lines[0]["message"]["content"]
        self.assertIn("Delivery for your subagent cc-grandchild", message)
        self.assertIn("catchup --as cc-grandchild", message)

    def join_subagents(self, count: int, inbox: InboxServer | None = None) -> list[str]:
        """A Claude Code root and `count` subagents, all in the worktree the tests broadcast to."""
        self.call(
            "root",
            "join",
            client="claude-code",
            native_id="N-root",
            cwd=str(self.wt),
            inbox=str(inbox.path) if inbox else None,
        )
        sids = [f"cc-child{i}" for i in range(count)]
        for i, sid in enumerate(sids):
            self.call(
                f"spawn{i}",
                "join",
                sid=sid,
                client="claude-code",
                native_id=f"agent-{i}",
                cwd=str(self.wt),
                parent_sid="cc-N-root",
            )
        return sids

    def delivery_states(self, *sids: str) -> list[str]:
        """Latest delivery state per sid, peeking as the connection each one joined on."""
        conns = {sid: f"spawn{sid.removeprefix('cc-child')}" for sid in sids}
        conns["cc-N-root"] = "root"
        return [
            self.call(conns[sid], "peek", sid=sid)["deliveries"][-1]["state"]
            for sid in sids
        ]

    def test_f3_a_broadcast_wakes_a_root_once_for_itself_and_all_its_subagents(self):
        """F3: one wake per recipient. A root with several subagents gets its own unread
        and one block per subagent in a single push, and every delivery is marked pushed."""
        self.co.wakes.put(False)
        self.co.waker.join(5)
        self.join("a", self.repo)
        children = self.join_subagents(3)
        self.call("a", "send", sid="a", to="repo", text="all hands")
        with patch.object(
            coord.ADAPTERS["claude-code"], "wake", return_value=True
        ) as wake:
            self.co._wake_pending()
        wake.assert_called_once()
        recipient, text = wake.call_args.args
        self.assertEqual(recipient["sid"], "cc-N-root")
        self.assertTrue(text.startswith("[agent-coord]"), text)
        self.assertIn("unread event(s) for this session", text)
        for sid in children:
            name = self.co.ledger.sessions[sid]["name"]
            self.assertIn(f"{sid} ({name})", text)
            self.assertIn(f"catchup --as {sid}", text)
            self.assertIn(f"unread event(s) for subagent {sid}", text)
        self.assertEqual(text.count("SendMessage"), 1)
        self.assertEqual(text.count("then ack the last seq"), 1)
        positions = [text.index(f"catchup --as {sid}") for sid in children]
        self.assertEqual(positions, sorted(positions))
        self.assertLess(text.index("for this session"), positions[0])
        self.assertEqual(self.delivery_states("cc-N-root", *children), ["pushed"] * 4)

    def test_f3_subagents_alone_are_woken_through_their_root_once(self):
        """F3: when the root has nothing unread of its own, its subagents' deliveries
        still share one push and none of them mentions the root's own unread."""
        self.co.wakes.put(False)
        self.co.waker.join(5)
        self.join("a", self.repo)
        children = self.join_subagents(3)
        self.call("a", "send", sid="a", to="repo", text="all hands")
        self.call("root", "ack", sid="cc-N-root", through=self.co.ledger.last_seq)
        with patch.object(
            coord.ADAPTERS["claude-code"], "wake", return_value=True
        ) as wake:
            self.co._wake_pending()
        wake.assert_called_once()
        recipient, text = wake.call_args.args
        self.assertEqual(recipient["sid"], "cc-N-root")
        self.assertNotIn("for this session", text)
        for sid in children:
            self.assertIn(f"catchup --as {sid}", text)
        self.assertEqual(self.delivery_states(*children), ["pushed"] * 3)

    def test_f3_a_lone_subagent_relay_keeps_its_single_delivery_text(self):
        """F3: one delivery still reads exactly as a single relay note, with no group framing."""
        self.co.wakes.put(False)
        self.co.waker.join(5)
        self.join("a", self.repo)
        (child,) = self.join_subagents(1)
        self.call("a", "send", sid="a", to=child, text="just you")
        with patch.object(
            coord.ADAPTERS["claude-code"], "wake", return_value=True
        ) as wake:
            self.co._wake_pending()
        wake.assert_called_once()
        name = self.co.ledger.sessions[child]["name"]
        rows = self.co.ledger.wake_rows(self.co.ledger.sessions[child])
        body = self.co.ledger.unread_text(self.co.ledger.sessions[child], rows)
        self.assertEqual(
            wake.call_args.args[1],
            f"[agent-coord] Delivery for your subagent {child} ({name}): relay it with"
            f" SendMessage if that agent is still running, or read it with catchup --as"
            f" {child}.\n" + body.replace("for this session", f"for subagent {child}"),
        )

    def test_f3_root_unread_leads_even_when_a_subagent_was_delivered_first(self):
        """F3: the root's own unread heads the combined push; subagents follow in delivery order."""
        self.co.wakes.put(False)
        self.co.waker.join(5)
        self.join("a", self.repo)
        children = self.join_subagents(2)
        self.call("a", "send", sid="a", to=children[1], text="early bird")
        self.call("a", "send", sid="a", to="repo", text="all hands")
        self.assertLess(
            list(self.co.ledger.deliveries).index(children[1]),
            list(self.co.ledger.deliveries).index("cc-N-root"),
        )
        with patch.object(
            coord.ADAPTERS["claude-code"], "wake", return_value=True
        ) as wake:
            self.co._wake_pending()
        wake.assert_called_once()
        text = wake.call_args.args[1]
        first_child, second_child = (text.index(f"catchup --as {s}") for s in children)
        self.assertLess(text.index("for this session"), min(first_child, second_child))
        self.assertLess(second_child, first_child)

    def test_f3_a_failed_group_wake_marks_every_delivery_unavailable_and_retries_later(
        self,
    ):
        """F3: one failed push fails every delivery it carried; the next event wakes the group again."""
        self.co.wakes.put(False)
        self.co.waker.join(5)
        self.join("a", self.repo)
        children = self.join_subagents(3)
        self.call("a", "send", sid="a", to="repo", text="first")
        with patch.object(
            coord.ADAPTERS["claude-code"], "wake", return_value=False
        ) as wake:
            self.co._wake_pending()
        wake.assert_called_once()
        self.assertEqual(
            self.delivery_states("cc-N-root", *children), ["unavailable"] * 4
        )

        self.call("a", "send", sid="a", to="repo", text="second")
        with patch.object(
            coord.ADAPTERS["claude-code"], "wake", return_value=True
        ) as wake:
            self.co._wake_pending()
        wake.assert_called_once()
        self.assertEqual(self.delivery_states("cc-N-root", *children), ["pushed"] * 4)

    def test_f3_subagents_of_a_departed_root_are_all_unavailable_without_a_push(self):
        """F3: with no live root to relay through, no push is attempted and each delivery is unavailable."""
        self.co.wakes.put(False)
        self.co.waker.join(5)
        self.join("a", self.repo)
        children = self.join_subagents(2)
        self.call("root", "leave", sid="cc-N-root")
        self.call("a", "send", sid="a", to="repo", text="nobody home")
        with patch.object(
            coord.ADAPTERS["claude-code"], "wake", return_value=True
        ) as wake:
            self.co._wake_pending()
        wake.assert_not_called()
        self.assertEqual(self.delivery_states(*children), ["unavailable"] * 2)

    def test_f3_a_root_inbox_socket_receives_one_message_for_the_whole_family(self):
        """F3: end to end through the inbox socket, one broadcast is one injected user message."""
        self.co.wakes.put(False)
        self.co.waker.join(5)
        inbox = self.claude_inbox("N-root")
        self.join("a", self.repo)
        children = self.join_subagents(3, inbox)
        self.call("a", "send", sid="a", to="repo", text="all hands")
        self.co._wake_pending()
        self.assertTrue(wait_for(lambda: len(inbox.lines) >= 1))
        time.sleep(0.3)  # a second message, if any, would land by now
        self.assertEqual(len(inbox.lines), 1)
        content = inbox.lines[0]["message"]["content"]
        for sid in children:
            self.assertIn(f"catchup --as {sid}", content)
        self.assertEqual(self.delivery_states("cc-N-root", *children), ["pushed"] * 4)

    def test_f3_a_codex_wake_stays_signed_and_separate_from_a_claude_root_group(self):
        """F3: only Claude Code relays merge; a Codex prompt keeps its own signed push."""
        self.co.wakes.put(False)
        self.co.waker.join(5)
        self.join("a", self.repo)
        children = self.join_subagents(2)
        self.call("cx", "join", client="codex", native_id="T-1", cwd=str(self.wt))
        self.call("a", "send", sid="a", to="repo", text="all hands")
        with (
            patch.object(
                coord.ADAPTERS["claude-code"], "wake", return_value=True
            ) as claude,
            patch.object(coord.ADAPTERS["codex"], "wake", return_value=True) as codex,
        ):
            self.co._wake_pending()
        claude.assert_called_once()
        codex.assert_called_once()
        signed = codex.call_args.args[1]
        self.assertTrue(signed.startswith("[agent-coord wake v1 "), signed)
        self.assertNotIn("subagent", signed)
        self.assertIn("catchup --as " + children[0], claude.call_args.args[1])

    def test_f3_6_codex_is_woken_with_codex_queue_and_antigravity_is_pull_only(self):
        self.join("a", self.repo)
        self.call("b", "join", client="codex", native_id="T-1", cwd=str(self.wt))
        self.call(
            "c", "join", client="antigravity", native_id="C-1", cwd=str(self.clone)
        )
        self.call("a", "send", sid="a", to="project", text="wake")
        self.assertTrue(wait_for(lambda: self.codex_log.exists()))
        line = self.codex_log.read_text().strip()
        self.assertTrue(line.startswith("queue --thread T-1 --message "), line)
        caps = {
            s["sid"]: s["capabilities"] for s in self.call("", "status")["sessions"]
        }
        self.assertEqual(caps["codex-T-1"], {"notify": "push"})
        self.assertEqual(caps["agy-C-1"], {"notify": "pull"})


# ------------------------------------------------------------------ F4 resources


class ResourceTest(Direct):
    def test_f4_1_acquire_is_exclusive_and_the_conflict_names_the_owner(self):
        """V2."""
        self.join("a", self.repo)
        self.join("b", self.wt)
        self.call("a", "acquire", sid="a", key="rig", purpose="soak")
        with self.assertRaises(coord.CoordError) as ctx:
            self.call("b", "acquire", sid="b", key="rig")
        self.assertEqual(ctx.exception.code, -32010)
        self.assertEqual(ctx.exception.data["owner"], "a")
        self.assertEqual(ctx.exception.data["purpose"], "soak")
        self.assertEqual(
            self.call("", "status")["waiters"], [{"key": "rig", "sid": "b"}]
        )

    def test_f4_2_release_needs_owner_and_generation(self):
        """V3."""
        self.join("a", self.repo)
        self.join("b", self.wt)
        first = self.call("a", "acquire", sid="a", key="rig")
        self.assertEqual(self.call("a", "acquire", sid="a", key="rig"), first)
        with self.assertRaises(coord.CoordError):
            self.call(
                "b", "release", sid="b", key="rig", generation=first["generation"]
            )
        with self.assertRaises(coord.CoordError):
            self.call("a", "release", sid="a", key="rig")
        self.call("a", "release", sid="a", key="rig", generation=first["generation"])
        second = self.call("b", "acquire", sid="b", key="rig")
        with self.assertRaises(coord.CoordError):
            self.call(
                "a", "release", sid="a", key="rig", generation=first["generation"]
            )
        self.assertEqual(
            self.call("", "status")["resources"][0]["generation"], second["generation"]
        )

    def test_f4_3_leave_marks_unconfirmed_and_force_needs_a_user_action(self):
        self.join("a", self.repo)
        self.join("b", self.wt)
        self.call("a", "acquire", sid="a", key="rig")
        self.call("a", "leave", sid="a")
        self.assertEqual(
            self.call("", "status")["resources"][0]["state"], "unconfirmed"
        )
        with self.assertRaises(coord.CoordError):
            self.call("b", "acquire", sid="b", key="rig")
        with self.assertRaises(coord.CoordError):
            self.call("b", "force_release", key="rig", reason="stale")
        with self.assertRaises(coord.CoordError):
            self.call("user", "force_release", key="rig", user_action=True)
        forced = self.call(
            "user", "force_release", key="rig", reason="owner gone", user_action=True
        )
        self.assertEqual(forced["previous_owner"], "a")
        event = self.call("", "history", all=True)["events"][-1]
        self.assertEqual(
            (event["actor"], event["body"]["reason"]), ("user", "owner gone")
        )
        self.call("b", "acquire", sid="b", key="rig")

    def test_f4_4_forced_out_owner_must_read_the_notice_before_retaking(self):
        self.join("a", self.repo)
        self.call("a", "acquire", sid="a", key="rig")
        self.call("user", "force_release", key="rig", reason="stop", user_action=True)
        with self.assertRaises(coord.CoordError):
            self.call("a", "acquire", sid="a", key="rig")
        notice = self.call("a", "catchup", sid="a")["events"][-1]
        self.assertEqual(notice["kind"], "force_release")
        self.call("a", "ack", sid="a", through=notice["seq"])
        self.call("a", "acquire", sid="a", key="rig")

    def test_f4_5_resource_transfer_then_accept_flips_the_owner_once(self):
        self.join("a", self.repo)
        self.join("b", self.wt)
        self.join("c", self.clone)
        grant = self.call("a", "acquire", sid="a", key="rig")
        self.call("a", "resource_transfer", sid="a", key="rig", to="b")
        self.assertEqual(self.call("", "status")["resources"][0]["owner"], "a")
        with self.assertRaises(coord.CoordError):
            self.call("c", "resource_accept", sid="c", key="rig")
        accepted = self.call("b", "resource_accept", sid="b", key="rig")
        self.assertEqual((accepted["owner"], accepted["previous_owner"]), ("b", "a"))
        self.assertGreater(accepted["generation"], grant["generation"])
        with self.assertRaises(coord.CoordError):
            self.call(
                "a", "release", sid="a", key="rig", generation=grant["generation"]
            )
        self.assertEqual(self.texts("b")[-1], "transfer_propose")
        self.assertEqual(self.texts("a")[-1], "transfer_accept")

    def test_f4_6_declaration_is_visible_but_never_blocks_acquire(self):
        self.join("a", self.repo)
        self.join("b", self.wt)
        self.call("a", "declare", sid="a", key="rig", purpose="reading logs")
        listing = self.call("", "resources")["resources"]
        self.assertEqual(
            listing[0]["declared_by"], [{"sid": "a", "purpose": "reading logs"}]
        )
        self.call("b", "acquire", sid="b", key="rig")


# ------------------------------------------------------------------ F6 / F7


class StatusAndBoundaryTest(Direct):
    def test_f6_1_status_separates_report_from_observation_and_lists_waiters(self):
        self.join("a", self.repo, client="claude-code")
        self.call("a", "update", sid="a", status="working", task="soak")
        self.clock.advance(40 * 60)
        self.call("a", "attach", sid="a", native_id="a")
        status = self.call("", "status")
        session = status["sessions"][0]
        self.assertEqual(session["status"], "working")
        self.assertEqual(session["updated_ago"], "40 min")
        self.assertEqual(session["seen_ago"], "0 sec")
        self.assertEqual(session["capabilities"], {"notify": "push"})
        self.assertEqual(status["service"]["home"], str(self.home))
        self.assertIn("retained", status["service"])
        text = coord.render_status(status)
        self.assertIn("seen", text)

    def test_f7_1_a_caller_acts_only_as_its_registered_session(self):
        self.join("a", self.repo)
        self.join("b", self.wt)
        grant = self.call("a", "acquire", sid="a", key="rig")
        with self.assertRaises(coord.CoordError) as ctx:
            self.call(
                "b", "release", sid="a", key="rig", generation=grant["generation"]
            )
        self.assertEqual(ctx.exception.code, -32001)
        with self.assertRaises(coord.CoordError):
            self.call("x", "leave", sid="a")
        token = self.call("a", "whoami", sid="a")["session"]["token"]
        self.call("x", "attach", sid="a", token=token)
        self.call("x", "release", sid="a", key="rig", generation=grant["generation"])
        with self.assertRaises(coord.CoordError):
            self.call("y", "attach", sid="a", native_id="wrong")

    def test_f7_2_the_issued_token_alone_attaches_its_session(self):
        """F7-2: the token join issues is the participation credential a stateless MCP call carries."""
        self.join("a", self.repo)
        self.join("b", self.wt)
        token = self.call("a", "whoami", sid="a")["session"]["token"]
        self.assertEqual(self.call("x", "attach", token=token)["session"]["sid"], "a")
        self.call("x", "update", sid="a", status="working")
        for bad in ("", "nope", None):
            with self.subTest(token=bad), self.assertRaises(coord.CoordError) as ctx:
                self.call("y", "attach", token=bad)
            self.assertEqual(ctx.exception.code, -32001)
        with self.assertRaises(coord.CoordError):
            self.call("x", "attach", sid="b", token=token)

    def test_f7_child_attaches_by_its_parents_native_id(self):
        """F7: a Claude Code subagent proves itself with the parent's native id
        (the process it inherited); an unrelated native id is rejected, token still works."""
        self.join("root", self.repo, client="claude-code")
        self.call(
            "root",
            "join",
            sid="cc-child",
            client="claude-code",
            native_id="agent-1",
            cwd=str(self.wt),
            parent_sid="root",
        )
        self.call("x", "attach", sid="cc-child", native_id="root")
        with self.assertRaises(coord.CoordError) as ctx:
            self.call("y", "attach", sid="cc-child", native_id="someone-else")
        self.assertEqual(ctx.exception.code, -32001)
        self.assertNotIn("\n", str(ctx.exception))
        token = self.call("x", "whoami", sid="cc-child")["session"]["token"]
        self.call("z", "attach", sid="cc-child", token=token)

    def test_f7_attach_by_parent_native_id_requires_a_present_parent(self):
        """F7: once the parent has left, its native id no longer authorizes attaching
        as the child; the child's own token still does."""
        self.join("root", self.repo, client="claude-code")
        self.call(
            "root",
            "join",
            sid="cc-child",
            client="claude-code",
            native_id="agent-1",
            cwd=str(self.wt),
            parent_sid="root",
        )
        token = self.call("root", "whoami", sid="cc-child")["session"]["token"]
        self.call("q", "attach", sid="root", native_id="root")
        self.call("q", "leave", sid="root")
        with self.assertRaises(coord.CoordError) as ctx:
            self.call("x", "attach", sid="cc-child", native_id="root")
        self.assertEqual(ctx.exception.code, -32001)
        self.call("y", "attach", sid="cc-child", token=token)

    def test_f7_3_lost_singleton_race_fails_clearly(self):
        """4.2 / V2: the second daemon exits non-zero and never opens a second ledger."""
        daemon = Daemon(self.home)
        self.addCleanup(daemon.stop)
        err = io.StringIO()
        self.assertEqual(coord.serve(self.home, err), 1)
        self.assertIn("another daemon", err.getvalue())


# ------------------------------------------------------------------ scenarios over the wire


class Daemon:
    """In-process daemon on a private home; stop() shuts it down and keeps the ledger."""

    def __init__(self, home: Path):
        self.home = home
        self.log = io.StringIO()
        self.start()

    def start(self) -> None:
        ready = threading.Event()
        self.thread = threading.Thread(
            target=coord.serve, args=(self.home, self.log, ready), daemon=True
        )
        self.thread.start()
        assert ready.wait(5), "daemon did not start"

    def client(self) -> Any:
        return coord.Client(self.home / "coord.sock", autostart=False)

    def stop(self) -> None:
        if not self.thread.is_alive():
            return
        client = self.client()
        client.call("shutdown")
        client.close()
        self.thread.join(5)


class ScenarioTest(Fixture):
    """Chapter 3 workflow and V1 / V5 / V10 / V12 / V13 over the real transport."""

    def setUp(self) -> None:
        super().setUp()
        self.daemon = Daemon(self.home)
        self.addCleanup(self.daemon.stop)

    def join(self, sid: str, cwd: Path, **extra: Any) -> tuple[Any, dict]:
        client = self.daemon.client()
        self.addCleanup(client.close)
        joined = client.call(
            "join", sid=sid, client="test", cwd=str(cwd), native_id=sid, **extra
        )
        return client, joined

    def test_chapter3_workflow_two_sessions_and_a_user(self):
        """Sessions in linked worktrees share repo scope; messages and resource grants work without claims."""
        a, ja = self.join("a", self.repo)
        b, jb = self.join("b", self.wt)
        c, jc = self.join("c", self.clone)
        d, jd = self.join("d", self.other)
        self.assertEqual(ja["session"]["common_dir"], jb["session"]["common_dir"])
        self.assertEqual(ja["session"]["project"], "github.com/example/repo")
        self.assertNotEqual(ja["session"]["common_dir"], jc["session"]["common_dir"])
        self.assertEqual(ja["session"]["project"], jc["session"]["project"])
        self.assertNotEqual(ja["session"]["project"], jd["session"]["project"])
        a.call("update", sid="a", task="soak test")
        grant = a.call("acquire", sid="a", key="machine-1", purpose="soak")
        with self.assertRaises(coord.CoordError):
            b.call("acquire", sid="b", key="machine-1")
        req = b.call(
            "request",
            sid="b",
            to="a",
            subject="machine-1 after you",
            resource="machine-1",
        )
        unread = a.call("catchup", sid="a")["events"]
        self.assertEqual(unread[-1]["body"]["req_id"], req["req_id"])
        a.call("release", sid="a", key="machine-1", generation=grant["generation"])
        self.assertIn(
            "release", [e["kind"] for e in b.call("catchup", sid="b")["events"]]
        )
        b.call("acquire", sid="b", key="machine-1")
        a.call("resolve", sid="a", req_id=req["req_id"], result="released")
        self.assertEqual(b.call("status")["resources"][0]["owner"], "b")

    def test_v5_catchup_recovers_when_the_wake_channel_fails(self):
        """V5: the wake push fails (no inbox registered); unread survives for catchup."""
        a, _ = self.join("a", self.repo)
        b = self.daemon.client()
        self.addCleanup(b.close)
        b.call("join", client="claude-code", native_id="ghost", cwd=str(self.wt))
        a.call("send", sid="a", to="repo", text="nobody home")
        a.call("acquire", sid="a", key="rig")
        events = b.call("catchup", sid="cc-ghost")["events"]
        self.assertEqual(events[-1]["body"]["text"], "nobody home")
        self.assertTrue(
            wait_for(
                lambda: (
                    b.call("peek", sid="cc-ghost")["deliveries"][-1]["state"]
                    == "unavailable"
                )
            )
        )

    def test_v10_unreachable_daemon_is_diagnosed_without_a_second_ledger(self):
        self.daemon.stop()
        with self.assertRaises(coord.CoordError) as ctx:
            coord.Client(self.home / "coord.sock", autostart=False)
        self.assertIn("not running", str(ctx.exception))
        self.assertFalse((self.home / "coord.sock").exists())

    def test_v13_restart_keeps_state_and_reports_version(self):
        a, _ = self.join("a", self.repo)
        a.call("acquire", sid="a", key="rig")
        a.close()
        self.daemon.stop()
        self.daemon.start()
        c = self.daemon.client()
        self.addCleanup(c.close)
        self.assertEqual(c.call("ping")["version"], coord.VERSION)
        self.assertEqual(c.call("status")["resources"][0]["owner"], "a")

    def test_watch_stream_delivers_every_event_in_order(self):
        a, _ = self.join("a", self.repo)
        watcher = self.daemon.client()
        self.addCleanup(watcher.close)
        watcher.call("subscribe")
        for i in range(3):
            a.call("send", sid="a", to="all", text=f"e{i}")
        seen = [
            json.loads(watcher.file.readline())["params"]["body"]["text"]
            for _ in range(3)
        ]
        self.assertEqual(seen, ["e0", "e1", "e2"])


# ------------------------------------------------------------------ adapters: hooks and MCP


class HookFixture(Fixture):
    """A daemon and the hook entry, as the clients call it."""

    def setUp(self) -> None:
        super().setUp()
        self.daemon = Daemon(self.home)
        self.addCleanup(self.daemon.stop)
        os.environ["AGENT_COORD_NO_AUTOSTART"] = "1"
        self.addCleanup(os.environ.pop, "AGENT_COORD_NO_AUTOSTART", None)

    def hook(self, client: str, event: str, payload: dict) -> dict | None:
        out = io.StringIO()
        env = (
            {"CODEX_THREAD_ID": str(payload.get("session_id") or "")}
            if client == "codex"
            else {}
        )
        with patch.dict(os.environ, env):
            rc = coord.hook_main(client, event, io.StringIO(json.dumps(payload)), out)
        self.assertEqual(rc, 0)
        return json.loads(out.getvalue()) if out.getvalue().strip() else None


class HookTest(HookFixture):
    def test_codex_and_claude_hook_manifests_match_the_registered_roles(self):
        hooks_dir = REPO_ROOT / "files/shared_plugins/agent-coord/hooks"
        codex = json.loads((hooks_dir / "codex.json").read_text())["hooks"]
        claude = json.loads((hooks_dir / "claude-code.json").read_text())["hooks"]
        self.assertEqual(
            set(codex),
            {
                "SessionStart",
                "SessionEnd",
                "SubagentStart",
                "SubagentStop",
                "Stop",
                "Interrupt",
                "UserPromptSubmit",
                "PreToolUse",
                "PostToolUse",
            },
        )
        self.assertEqual(
            set(claude),
            {
                "SessionStart",
                "SessionEnd",
                "SubagentStart",
                "SubagentStop",
                "Stop",
                "UserPromptSubmit",
                "PreToolUse",
            },
            "Claude Code hears of unread during a turn from the wake, not from a hook per tool",
        )
        for event in ("SessionEnd", "Interrupt"):
            self.assertLessEqual(codex[event][0]["hooks"][0]["timeout"], 3)
        gated = {"Bash", "Write", "Edit"}
        for hooks, own in ((codex, "apply_patch"), (claude, "NotebookEdit")):
            matcher = re.compile(hooks["PreToolUse"][0]["matcher"])
            for tool in (*gated, own):
                self.assertTrue(matcher.search(tool), tool)
            for tool in ("Read", "Grep", "Glob", "EnterWorktree", "BashOutput"):
                self.assertFalse(matcher.search(tool), tool)

    def hook_without_error(self, client: str, event: str, payload: dict) -> dict | None:
        """The hook, plus the proof it did not fall back to silence: a failed call prints."""
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            output = self.hook(client, event, payload)
        self.assertEqual(errors.getvalue(), "")
        return output

    def codex_hook_as(
        self, actual_thread: str, event: str, payload: dict
    ) -> dict | None:
        out = io.StringIO()
        with patch.dict(os.environ, {"CODEX_THREAD_ID": actual_thread}):
            rc = coord.hook_main("codex", event, io.StringIO(json.dumps(payload)), out)
        self.assertEqual(rc, 0)
        return json.loads(out.getvalue()) if out.getvalue().strip() else None

    def peer_posts(self, text: str) -> None:
        peer = self.daemon.client()
        self.addCleanup(peer.close)
        peer.call("join", sid="p", client="test", cwd=str(self.repo), native_id="p")
        peer.call("send", sid="p", to="repo", text=text)

    def test_codex_plugin_keeps_the_explicit_trusted_hook_path(self):
        plugin = REPO_ROOT / "files" / "shared_plugins" / "agent-coord"
        manifest = json.loads((plugin / ".codex-plugin" / "plugin.json").read_text())
        self.assertEqual(manifest["hooks"], "./hooks/codex.json")
        self.assertEqual(manifest["mcpServers"], "./mcp/codex.json")
        hooks = json.loads((plugin / "hooks" / "codex.json").read_text())["hooks"]
        self.assertIn("UserPromptSubmit", hooks)
        self.assertIn("Stop", hooks)
        self.assertIn("Interrupt", hooks)
        self.assertFalse((plugin / "hooks" / "hooks.json").exists())

    def test_plugin_marketplaces_and_antigravity_skill_resolve(self):
        source_root = REPO_ROOT / "files" / "shared_plugins"
        plugin = source_root / "agent-coord"
        repo_marketplace = json.loads(
            (REPO_ROOT / ".claude-plugin" / "marketplace.json").read_text()
        )
        self.assertEqual(
            (REPO_ROOT / repo_marketplace["plugins"][0]["source"]).resolve(),
            plugin,
        )
        local_claude = json.loads(
            (source_root / ".claude-plugin" / "marketplace.json").read_text()
        )
        self.assertEqual(
            (source_root / local_claude["plugins"][0]["source"]).resolve(),
            plugin,
        )
        local_codex = json.loads(
            (source_root / ".agents" / "plugins" / "marketplace.json").read_text()
        )
        self.assertEqual(
            (source_root / local_codex["plugins"][0]["source"]["path"]).resolve(),
            plugin,
        )
        shared_skill = (
            source_root / "agent-coord-antigravity" / "skills" / "agent-coord"
        )
        self.assertTrue(shared_skill.is_symlink())
        self.assertEqual(
            shared_skill.resolve(strict=True), plugin / "skills" / "agent-coord"
        )

    def test_nested_codex_hook_uses_payload_thread_over_inherited_parent_env(self):
        payload = {"session_id": "nested-thread", "cwd": str(self.wt)}
        started = self.codex_hook_as("outer-thread", "SessionStart", payload)
        self.assertIn(
            "joined as codex-nested-thread",
            started["hookSpecificOutput"]["additionalContext"],
        )
        me = self.daemon.client()
        self.addCleanup(me.close)
        nested = next(
            session
            for session in me.call("sessions")["sessions"]
            if session["sid"] == "codex-nested-thread"
        )
        self.assertIsNone(nested["parent_sid"])
        self.assertIsNone(
            self.codex_hook_as(
                "outer-thread",
                "UserPromptSubmit",
                {**payload, "turn_id": "nested-turn", "prompt": "work"},
            )
        )
        self.peer_posts("message for nested process")
        surfaced = self.codex_hook_as(
            "outer-thread",
            "PostToolUse",
            {**payload, "turn_id": "nested-turn", "tool_name": "Bash"},
        )
        self.assertIn("1 unread", surfaced["hookSpecificOutput"]["additionalContext"])
        stop = {**payload, "turn_id": "nested-turn"}
        self.assertEqual(
            self.codex_hook_as("outer-thread", "Stop", stop)["decision"], "block"
        )
        self.assertEqual(
            self.codex_hook_as("outer-thread", "Stop", stop), {"continue": True}
        )

    def test_session_start_rejoins_after_resume_from_session_end(self):
        payload = {"session_id": "resumed-thread", "cwd": str(self.repo)}
        self.codex_hook_as("resumed-thread", "SessionStart", payload)
        self.codex_hook_as("resumed-thread", "SessionEnd", payload)

        context = self.codex_hook_as("resumed-thread", "SessionStart", payload)

        self.assertIn(
            "joined as codex-resumed-thread",
            context["hookSpecificOutput"]["additionalContext"],
        )
        client = self.daemon.client()
        self.addCleanup(client.close)
        session = next(
            row
            for row in client.call("sessions")["sessions"]
            if row["sid"] == "codex-resumed-thread"
        )
        self.assertIsNone(session["left_at"])

    def test_codex_hook_missing_payload_id_does_not_block_parent_unread(self):
        parent = self.daemon.client()
        self.addCleanup(parent.close)
        parent.call(
            "join", client="codex", native_id="outer-thread", cwd=str(self.repo)
        )
        self.peer_posts("parent still has unread")
        self.assertEqual(
            self.codex_hook_as(
                "outer-thread", "Stop", {"cwd": str(self.repo), "turn_id": "unknown"}
            ),
            {"continue": True},
        )
        self.assertEqual(parent.call("peek", sid="codex-outer-thread")["unread"], 1)

    def test_empty_inbox_never_blocks_repeated_stop_hooks(self):
        codex = {"session_id": "quiet-codex", "cwd": str(self.wt)}
        claude = {"session_id": "quiet-claude", "cwd": str(self.wt)}
        antigravity = {
            "conversationId": "quiet-antigravity",
            "workspacePaths": [str(self.wt)],
            "fullyIdle": True,
            "terminationReason": "model_stop",
        }
        self.hook("codex", "SessionStart", codex)
        self.hook("claude-code", "SessionStart", claude)
        self.hook("antigravity", "PreInvocation", antigravity)
        for _ in range(10):
            self.assertEqual(self.hook("codex", "Stop", codex), {"continue": True})
            self.assertIsNone(self.hook("claude-code", "Stop", claude))
            self.assertEqual(
                self.hook("antigravity", "Stop", antigravity),
                {"decision": "stop"},
            )

    def test_codex_interrupt_only_clears_the_interrupted_turn(self):
        payload = {"session_id": "interrupted", "cwd": str(self.wt)}
        self.hook("codex", "SessionStart", payload)
        me = self.daemon.client()
        self.addCleanup(me.close)
        me.call("attach", sid="codex-interrupted", native_id="interrupted")
        self.hook(
            "codex",
            "UserPromptSubmit",
            {**payload, "turn_id": "turn-one", "prompt": "work"},
        )
        self.assertTrue(
            me.call("whoami", sid="codex-interrupted")["session"]["turn_active"]
        )
        self.peer_posts("pending when the user interrupts")
        time.sleep(0.1)
        self.assertFalse(self.codex_log.exists())
        surfaced = self.hook(
            "codex",
            "PostToolUse",
            {**payload, "turn_id": "turn-one", "tool_name": "Bash"},
        )
        self.assertIn("catchup", surfaced["hookSpecificOutput"]["additionalContext"])
        self.assertIsNone(
            self.hook("codex", "Interrupt", {**payload, "turn_id": "turn-one"})
        )
        self.assertFalse(
            me.call("whoami", sid="codex-interrupted")["session"]["turn_active"]
        )
        time.sleep(0.1)
        self.assertFalse(self.codex_log.exists())

        resumed = self.hook(
            "codex",
            "UserPromptSubmit",
            {**payload, "turn_id": "turn-two", "prompt": "new work"},
        )
        self.assertIn("catchup", resumed["hookSpecificOutput"]["additionalContext"])
        self.assertIsNone(
            self.hook("codex", "Interrupt", {**payload, "turn_id": "turn-one"})
        )
        self.assertTrue(
            me.call("whoami", sid="codex-interrupted")["session"]["turn_active"]
        )
        me.call(
            "ack",
            sid="codex-interrupted",
            through=me.call("peek", sid="codex-interrupted")["last_seq"],
        )
        self.assertEqual(
            self.hook("codex", "Stop", {**payload, "turn_id": "turn-two"}),
            {"continue": True},
        )
        self.peer_posts("new work after the interrupted turn")
        self.assertTrue(wait_for(self.codex_log.exists))
        with patch.object(
            coord, "Client", side_effect=coord.CoordError("offline")
        ) as client:
            self.assertIsNone(
                self.hook("codex", "Interrupt", {**payload, "turn_id": "turn-two"})
            )
        client.assert_called_once()
        self.assertFalse(client.call_args.kwargs["autostart"])

    def queued_wake(self):
        self.hook(
            "codex", "SessionStart", {"session_id": "wake-test", "cwd": str(self.wt)}
        )
        me = self.daemon.client()
        self.addCleanup(me.close)
        me.call("attach", sid="codex-wake-test", native_id="wake-test")
        # The fixture's codex executable captures the actual producer command;
        # no real session or model is started by these tests.
        self.peer_posts("please handle this")
        self.assertTrue(
            wait_for(
                lambda: (
                    self.codex_log.exists() and "wake v1" in self.codex_log.read_text()
                )
            )
        )
        self.assertTrue(
            wait_for(
                lambda: (
                    me.call("peek", sid="codex-wake-test")["deliveries"][0]["state"]
                    == "pushed"
                )
            )
        )
        prompt = self.codex_log.read_text().split("--message ", 1)[1].strip()
        seq = me.call("peek", sid="codex-wake-test")["last_seq"]
        return me, prompt, seq

    def submit_wake(self, prompt):
        return self.hook(
            "codex",
            "UserPromptSubmit",
            {"session_id": "wake-test", "cwd": str(self.wt), "prompt": prompt},
        )

    def assert_wake_is_silent(self, prompt):
        self.assertIsNone(self.submit_wake(prompt))

    def test_autonomous_wake_is_admitted_once_and_next_new_message_wakes_again(self):
        me, prompt, seq = self.queued_wake()
        self.assertIn(
            "1 unread",
            self.submit_wake(prompt)["hookSpecificOutput"]["additionalContext"],
        )
        self.assertTrue(
            me.call("whoami", sid="codex-wake-test")["session"]["turn_active"]
        )
        self.assert_wake_is_silent(prompt)
        me.call("ack", sid="codex-wake-test", through=seq)
        self.hook(
            "codex",
            "Stop",
            {"session_id": "wake-test", "cwd": str(self.wt)},
        )
        self.peer_posts("next task")
        self.assertTrue(
            wait_for(lambda: self.codex_log.read_text().count("--message ") == 2)
        )
        next_prompt = (
            self.codex_log.read_text().splitlines()[-1].split("--message ", 1)[1]
        )
        # The old queued prompt must not consume the newer notification.
        self.assert_wake_is_silent(prompt)
        self.assertIn(
            "1 unread",
            self.submit_wake(next_prompt)["hookSpecificOutput"]["additionalContext"],
        )
        self.assertEqual(
            me.call("whoami", sid="codex-wake-test")["session"]["capabilities"][
                "notify"
            ],
            "push",
        )

    def test_acked_queue_entry_carries_new_unread_without_another_queue_entry(self):
        me, prompt, seq = self.queued_wake()
        # The first Codex queue entry is still waiting when another turn reads
        # and acknowledges its event. New delivery must reuse that entry.
        me.call("ack", sid="codex-wake-test", through=seq)
        self.peer_posts("new work while the first wake is queued")
        self.assertTrue(
            wait_for(lambda: me.call("peek", sid="codex-wake-test")["unread"] == 1)
        )
        time.sleep(0.1)
        self.assertEqual(self.codex_log.read_text().count("--message "), 1)

        admitted = self.submit_wake(prompt)
        self.assertIn(
            "new work while the first wake is queued",
            coord.render_catchup(me.call("catchup", sid="codex-wake-test")),
        )
        self.assertIn("1 unread", admitted["hookSpecificOutput"]["additionalContext"])
        self.assert_wake_is_silent(prompt)

        me.call(
            "ack",
            sid="codex-wake-test",
            through=me.call("peek", sid="codex-wake-test")["last_seq"] or 0,
        )
        self.hook("codex", "Stop", {"session_id": "wake-test", "cwd": str(self.wt)})
        self.peer_posts("later work")
        self.assertTrue(
            wait_for(lambda: self.codex_log.read_text().count("--message ") == 2)
        )

    def test_duplicate_old_wake_during_active_turn_is_silent(self):
        me, prompt, _ = self.queued_wake()
        self.submit_wake(prompt)
        self.peer_posts("arrived after the queued wake started")
        self.assertTrue(
            wait_for(lambda: me.call("peek", sid="codex-wake-test")["unread"] == 2)
        )
        self.assert_wake_is_silent(prompt)
        self.assertEqual(self.codex_log.read_text().count("--message "), 1)

    def test_active_turn_uses_hook_context_without_leaving_a_queued_prompt(self):
        self.hook(
            "codex", "SessionStart", {"session_id": "active", "cwd": str(self.wt)}
        )
        me = self.daemon.client()
        self.addCleanup(me.close)
        me.call("attach", sid="codex-active", native_id="active")
        self.assertIsNone(
            self.hook(
                "codex",
                "UserPromptSubmit",
                {
                    "session_id": "active",
                    "cwd": str(self.wt),
                    "turn_id": "turn-active",
                    "prompt": "ordinary user work",
                },
            )
        )
        self.assertTrue(me.call("whoami", sid="codex-active")["session"]["turn_active"])

        self.peer_posts("arrived during the turn")
        self.assertTrue(
            wait_for(
                lambda: (
                    me.call("peek", sid="codex-active")["deliveries"][0]["state"]
                    == "pending"
                )
            )
        )
        self.assertFalse(self.codex_log.exists())
        surfaced = self.hook(
            "codex",
            "PostToolUse",
            {
                "session_id": "active",
                "cwd": str(self.wt),
                "turn_id": "turn-active",
                "tool_name": "Bash",
            },
        )
        self.assertIn("1 unread", surfaced["hookSpecificOutput"]["additionalContext"])
        stop_payload = {
            "session_id": "active",
            "cwd": str(self.wt),
            "turn_id": "turn-active",
        }
        self.assertEqual(self.hook("codex", "Stop", stop_payload)["decision"], "block")
        self.assertTrue(me.call("whoami", sid="codex-active")["session"]["turn_active"])
        me.call(
            "ack",
            sid="codex-active",
            through=me.call("peek", sid="codex-active")["last_seq"],
        )
        self.assertEqual(self.hook("codex", "Stop", stop_payload), {"continue": True})
        time.sleep(0.1)
        self.assertFalse(self.codex_log.exists())

    def test_stop_continues_for_an_event_that_arrived_after_the_last_turn_hook(self):
        self.hook("codex", "SessionStart", {"session_id": "late", "cwd": str(self.wt)})
        me = self.daemon.client()
        self.addCleanup(me.close)
        me.call("attach", sid="codex-late", native_id="late")
        self.hook(
            "codex",
            "UserPromptSubmit",
            {
                "session_id": "late",
                "cwd": str(self.wt),
                "turn_id": "turn-late",
                "prompt": "ordinary user work",
            },
        )
        self.peer_posts("arrived after the last tool")
        time.sleep(0.1)
        self.assertFalse(self.codex_log.exists())
        stop_payload = {
            "session_id": "late",
            "cwd": str(self.wt),
            "turn_id": "turn-late",
        }
        first = self.hook("codex", "Stop", stop_payload)
        self.assertEqual(first["decision"], "block")
        self.assertIn("catchup", first["reason"])
        self.assertFalse(self.codex_log.exists())
        me.call(
            "ack",
            sid="codex-late",
            through=me.call("peek", sid="codex-late")["last_seq"],
        )
        self.assertEqual(
            self.hook("codex", "Stop", {**stop_payload, "stop_hook_active": True}),
            {"continue": True},
        )
        self.assertFalse(self.codex_log.exists())

    def test_stop_never_blocks_the_same_unread_range_twice(self):
        self.hook("codex", "SessionStart", {"session_id": "once", "cwd": str(self.wt)})
        me = self.daemon.client()
        self.addCleanup(me.close)
        me.call("attach", sid="codex-once", native_id="once")
        self.peer_posts("needs action")
        stop = {"session_id": "once", "cwd": str(self.wt), "turn_id": "turn-once"}
        self.assertEqual(self.hook("codex", "Stop", stop)["decision"], "block")
        self.assertEqual(
            self.hook("codex", "Stop", {**stop, "stop_hook_active": True}),
            {"continue": True},
        )
        self.assertEqual(self.hook("codex", "Stop", stop), {"continue": True})
        self.assertEqual(me.call("peek", sid="codex-once")["unread"], 1)

    def test_compaction_keeps_the_turn_active_and_surfaces_unread_without_queueing(
        self,
    ):
        self.hook(
            "codex", "SessionStart", {"session_id": "compact", "cwd": str(self.wt)}
        )
        me = self.daemon.client()
        self.addCleanup(me.close)
        me.call("attach", sid="codex-compact", native_id="compact")
        self.hook(
            "codex",
            "UserPromptSubmit",
            {
                "session_id": "compact",
                "cwd": str(self.wt),
                "turn_id": "turn-compact",
                "prompt": "long running work",
            },
        )
        self.peer_posts("arrived before automatic compaction")
        compact = self.hook(
            "codex",
            "SessionStart",
            {
                "session_id": "compact",
                "cwd": str(self.wt),
                "source": "compact",
            },
        )
        context = compact["hookSpecificOutput"]["additionalContext"]
        self.assertIn("1 unread event", context)
        self.assertTrue(
            me.call("whoami", sid="codex-compact")["session"]["turn_active"]
        )
        stop_payload = {
            "session_id": "compact",
            "cwd": str(self.wt),
            "turn_id": "turn-compact",
        }
        self.assertEqual(self.hook("codex", "Stop", stop_payload)["decision"], "block")
        me.call(
            "ack",
            sid="codex-compact",
            through=me.call("peek", sid="codex-compact")["last_seq"],
        )
        self.assertEqual(self.hook("codex", "Stop", stop_payload), {"continue": True})
        time.sleep(0.1)
        self.assertFalse(self.codex_log.exists())

    def test_ack_after_enqueue_allows_empty_wake_without_requeueing(self):
        me, prompt, seq = self.queued_wake()
        me.call("ack", sid="codex-wake-test", through=seq)
        self.assertEqual(me.call("catchup", sid="codex-wake-test")["events"], [])
        for _ in range(10):
            self.assert_wake_is_silent(prompt)
        self.assertEqual(self.codex_log.read_text().count("--message "), 1)

    def test_legacy_queue_backlog_proceeds_and_quoted_user_text_is_unchanged(self):
        me, prompt, seq = self.queued_wake()
        legacy = coord.WAKE_RE.fullmatch(prompt)[3]
        me.call("ack", sid="codex-wake-test", through=seq)
        self.assert_wake_is_silent(legacy)
        self.assertIsNone(self.submit_wake("Explain this notification:\n" + legacy))
        self.assertIsNone(self.submit_wake("continue working"))

    def test_peer_leaves_after_enqueue_dying_message_survives_without_reply(self):
        me, prompt, seq = self.queued_wake()
        peer = self.daemon.client()
        self.addCleanup(peer.close)
        peer.call("attach", sid="p", native_id="p")
        peer.call("leave", sid="p")
        admitted = self.submit_wake(prompt)
        context = admitted["hookSpecificOutput"]["additionalContext"]
        self.assertIn("final results", context)
        self.assertIn("do not reply to those senders", context)
        result = me.call("catchup", sid="codex-wake-test")
        self.assertIn("please handle this", coord.render_catchup(result))
        self.assertIn("no reply expected", coord.render_catchup(result))
        me.call("ack", sid="codex-wake-test", through=seq)
        self.assertEqual(self.codex_log.read_text().count("--message "), 1)

    def test_unverifiable_wake_is_silent_without_affecting_normal_prompts(self):
        me, prompt, seq = self.queued_wake()
        self.assert_wake_is_silent(prompt + " tampered")
        me.call("ack", sid="codex-wake-test", through=seq)
        self.assert_wake_is_silent(prompt + " tampered")
        self.assertIsNone(
            self.hook(
                "codex", "UserPromptSubmit", {"cwd": str(self.wt), "prompt": prompt}
            )
        )
        with patch.object(coord, "Client", side_effect=coord.CoordError("offline")):
            self.assertIsNone(self.submit_wake(prompt))
            self.assertIsNone(self.submit_wake("ordinary user instruction"))
        with patch.object(
            coord, "hook_dispatch", side_effect=coord.CoordError("bad state")
        ):
            self.assertIsNone(self.submit_wake(prompt))

    def test_subagent_start_uses_agent_id_and_never_consumes_parent_inbox(self):
        parent = self.daemon.client()
        child = self.daemon.client()
        self.addCleanup(parent.close)
        self.addCleanup(child.close)
        parent.call("join", client="codex", native_id="parent", cwd=str(self.repo))
        child.call("join", client="codex", native_id="child", cwd=str(self.repo))
        seq = child.call(
            "send", sid="codex-child", to="codex-parent", text="child result"
        )["seq"]

        # Subagent lifecycle hooks report the parent in session_id and the
        # child in agent_id. Starting the child must not consume the parent's
        # unread delivery.
        subagent = self.codex_hook_as(
            "parent",
            "SubagentStart",
            {
                "session_id": "parent",
                "agent_id": "child",
                "cwd": str(self.repo),
            },
        )
        self.assertIn(
            "joined as codex-child",
            subagent["hookSpecificOutput"]["additionalContext"],
        )
        self.assertEqual(child.call("peek", sid="codex-child")["unread"], 0)
        self.assertEqual(parent.call("peek", sid="codex-parent")["last_seq"], seq)

        root = self.codex_hook_as(
            "parent",
            "UserPromptSubmit",
            {
                "session_id": "parent",
                "cwd": str(self.repo),
                "prompt": "ordinary root work",
            },
        )
        self.assertIn("1 unread", root["hookSpecificOutput"]["additionalContext"])

    def test_subagent_lifecycle_records_exact_parent_and_stops_exact_child(self):
        for root in ("root-a", "root-b"):
            self.hook(
                "codex",
                "SessionStart",
                {"session_id": root, "cwd": str(self.repo)},
            )

        started = self.hook(
            "codex",
            "SubagentStart",
            {
                "session_id": "root-a",
                "agent_id": "child-a",
                "agent_type": "worker",
                "cwd": str(self.repo),
            },
        )
        self.assertIn(
            "Parent: codex-root-a",
            started["hookSpecificOutput"]["additionalContext"],
        )
        self.hook(
            "codex",
            "SubagentStart",
            {
                "session_id": "root-b",
                "agent_id": "child-b",
                "agent_type": "worker",
                "cwd": str(self.repo),
            },
        )

        observer = self.daemon.client()
        self.addCleanup(observer.close)
        sessions = {s["sid"]: s for s in observer.call("sessions")["sessions"]}
        self.assertEqual(sessions["codex-child-a"]["parent_sid"], "codex-root-a")
        self.assertEqual(sessions["codex-child-b"]["parent_sid"], "codex-root-b")
        with self.assertRaisesRegex(coord.CoordError, "already owned by codex-root-a"):
            observer.call(
                "join",
                client="codex",
                native_id="child-a",
                cwd=str(self.repo),
                parent_sid="codex-root-b",
            )

        child = self.daemon.client()
        parent = self.daemon.client()
        self.addCleanup(child.close)
        self.addCleanup(parent.close)
        child.call("attach", sid="codex-child-a", native_id="child-a")
        parent.call("attach", sid="codex-root-a", native_id="root-a")
        seq = child.call(
            "send",
            sid="codex-child-a",
            to="codex-root-a",
            text="final child result",
        )["seq"]
        self.assertTrue(
            wait_for(
                lambda: (
                    self.codex_log.exists() and "wake v1" in self.codex_log.read_text()
                )
            )
        )
        prompt = self.codex_log.read_text().split("--message ", 1)[1].strip()

        stopped = self.hook(
            "codex",
            "SubagentStop",
            {
                "session_id": "root-a",
                "agent_id": "child-a",
                "agent_type": "worker",
                "cwd": str(self.repo),
            },
        )
        self.assertEqual(stopped, {"continue": True})
        sessions = {s["sid"]: s for s in observer.call("sessions")["sessions"]}
        self.assertIsNotNone(sessions["codex-child-a"]["left_at"])
        self.assertIsNone(sessions["codex-root-a"]["left_at"])

        admitted = self.codex_hook_as(
            "root-a",
            "UserPromptSubmit",
            {
                "session_id": "root-a",
                "cwd": str(self.repo),
                "prompt": prompt,
            },
        )
        context = admitted["hookSpecificOutput"]["additionalContext"]
        self.assertIn("final results", context)
        self.assertIn("do not reply to those senders", context)
        caught = parent.call("catchup", sid="codex-root-a")
        self.assertEqual(caught["last_seq"], seq)
        self.assertIn("sender offline; no reply expected", coord.render_catchup(caught))

    def test_f3_5_claude_hooks_register_the_socket_claude_code_exports(self):
        """F3-5: the socket in a hook's CLAUDE_CODE_MESSAGING_SOCKET is where wakes go.

        A subagent's hooks see its parent's socket, so they record no inbox for it."""
        inbox = self.claude_inbox("s1")
        cwd = str(self.wt)
        with patch.dict(os.environ, {"CLAUDE_CODE_MESSAGING_SOCKET": str(inbox.path)}):
            self.hook("claude-code", "SessionStart", {"session_id": "s1", "cwd": cwd})
            self.hook(
                "claude-code",
                "SubagentStart",
                {"session_id": "s1", "agent_id": "ag1", "cwd": cwd},
            )
        self.peer_posts("wake up")
        self.assertTrue(wait_for(lambda: len(inbox.lines) >= 1))
        self.assertEqual(inbox.lines[0]["type"], "user")
        with contextlib.closing(
            coord.sqlite3.connect(self.home / "ledger.sqlite3")
        ) as db:
            inboxes = dict(db.execute("select sid, inbox from sessions"))
        self.assertEqual(inboxes["cc-s1"], str(inbox.path))
        self.assertIsNone(inboxes["cc-ag1"])

    def test_mcp_4_start_hooks_inject_each_sessions_own_member(self):
        me = self.daemon.client()
        self.addCleanup(me.close)

        def context(output: dict | None) -> str:
            assert output is not None
            return output["hookSpecificOutput"]["additionalContext"]

        def token(sid: str, native: str) -> str:
            return me.call("attach", sid=sid, native_id=native)["session"]["token"]

        cwd = str(self.wt)
        start = context(
            self.hook("claude-code", "SessionStart", {"session_id": "s1", "cwd": cwd})
        )
        root = token("cc-s1", "s1")
        self.assertIn(f"member: {root}", start)
        for source in ("resume", "compact"):
            again = self.hook(
                "claude-code",
                "SessionStart",
                {"session_id": "s1", "cwd": cwd, "source": source},
            )
            self.assertIn(f"member: {root}", context(again))
        child = context(
            self.hook(
                "claude-code",
                "SubagentStart",
                {"session_id": "s1", "agent_id": "ag1", "cwd": cwd},
            )
        )
        own = token("cc-ag1", "ag1")
        self.assertNotEqual(own, root)
        self.assertIn(f"member: {own}", child)
        self.assertNotIn(root, child)
        codex = context(
            self.hook("codex", "SessionStart", {"session_id": "th1", "cwd": cwd})
        )
        self.assertIn(f"member: {token('codex-th1', 'th1')}", codex)

    def test_mcp_manifests_start_the_adapter_without_an_identity(self):
        """MCP-2/3: no manifest names a client; Codex opts its stdio server into 2026-07-28."""
        root = REPO_ROOT / "files/shared_plugins"
        manifests = (
            "agent-coord/.mcp.json",
            "agent-coord/mcp/codex.json",
            "agent-coord-antigravity/mcp_config.json",
        )
        for path in manifests:
            with self.subTest(manifest=path):
                server = json.loads((root / path).read_text())["mcpServers"][
                    "agent_coord"
                ]
                self.assertEqual(
                    (server["command"], server["args"]), ("agent_coord", ["mcp"])
                )
        codex = json.loads((root / "agent-coord/mcp/codex.json").read_text())
        self.assertEqual(
            codex["mcpServers"]["agent_coord"]["env"],
            {"CODEX_MCP_PROTOCOL_VERSION": "2026-07-28"},
        )

    def test_f8_1_claude_code_hooks_join_and_nudge(self):
        start = self.hook(
            "claude-code", "SessionStart", {"session_id": "s1", "cwd": str(self.wt)}
        )
        self.assertIn(
            "joined as cc-s1", start["hookSpecificOutput"]["additionalContext"]
        )
        self.peer_posts("look")
        prompt = self.hook(
            "claude-code", "UserPromptSubmit", {"session_id": "s1", "cwd": str(self.wt)}
        )
        self.assertIn("1 unread", prompt["hookSpecificOutput"]["additionalContext"])
        self.assertIsNone(
            self.hook(
                "claude-code",
                "UserPromptSubmit",
                {"session_id": "s1", "cwd": str(self.wt)},
            )
        )
        self.assertIsNone(self.hook("claude-code", "PostToolUse", {"session_id": "s1"}))
        me = self.daemon.client()
        self.addCleanup(me.close)
        me.call("attach", sid="cc-s1", native_id="s1")
        stop = self.hook("claude-code", "Stop", {"session_id": "s1"})
        self.assertEqual(stop["decision"], "block")
        self.assertIn("catchup", stop["reason"])
        me.call("ack", sid="cc-s1", through=me.call("peek", sid="cc-s1")["last_seq"])
        self.assertIsNone(
            self.hook(
                "claude-code", "Stop", {"session_id": "s1", "stop_hook_active": True}
            )
        )
        self.hook("claude-code", "SessionEnd", {"session_id": "s1"})
        gone = [s for s in me.call("status")["sessions"] if s["sid"] == "cc-s1"][0]
        self.assertEqual((gone["status"], gone["left_at"] is not None), ("done", True))

    def test_f8_claude_subagent_start_uses_agent_id_and_never_consumes_parent_inbox(
        self,
    ):
        """F8: SubagentStart joins cc-<agent_id> with parent cc-<session_id>; context
        names the parent and the --as / SendMessage guidance; the parent's unread stays."""
        self.hook(
            "claude-code", "SessionStart", {"session_id": "root", "cwd": str(self.wt)}
        )
        me = self.daemon.client()
        self.addCleanup(me.close)
        peer = self.daemon.client()
        self.addCleanup(peer.close)
        peer.call("join", sid="p", client="test", cwd=str(self.wt), native_id="p")
        seq = peer.call("send", sid="p", to="cc-root", text="for root")["seq"]

        started = self.hook(
            "claude-code",
            "SubagentStart",
            {"session_id": "root", "agent_id": "child-1", "cwd": str(self.wt)},
        )
        context = started["hookSpecificOutput"]["additionalContext"]
        self.assertIn("joined as cc-child-1", context)
        self.assertIn("Parent: cc-root", context)
        self.assertIn("--as cc-child-1", context)
        self.assertNotIn(
            'as="', context
        )  # MCP calls carry the child's own member instead
        self.assertIn("SendMessage", context)
        me.call("attach", sid="cc-child-1", native_id="child-1")
        self.assertEqual(me.call("peek", sid="cc-child-1")["unread"], 0)
        me.call("attach", sid="cc-root", native_id="root")
        self.assertEqual(me.call("peek", sid="cc-root")["last_seq"], seq)

    def test_f8_claude_post_tool_use_routes_by_agent_id(self):
        """F8: PostToolUse carrying agent_id surfaces the child's unread, not the
        parent's; the same hook without agent_id surfaces the parent's."""
        self.hook(
            "claude-code", "SessionStart", {"session_id": "root", "cwd": str(self.wt)}
        )
        self.hook(
            "claude-code",
            "SubagentStart",
            {"session_id": "root", "agent_id": "child-1", "cwd": str(self.wt)},
        )
        peer = self.daemon.client()
        self.addCleanup(peer.close)
        peer.call("join", sid="p", client="test", cwd=str(self.wt), native_id="p")
        peer.call("send", sid="p", to="cc-child-1", text="for the child")
        for_parent = self.hook(
            "claude-code", "PostToolUse", {"session_id": "root", "cwd": str(self.wt)}
        )
        self.assertIsNone(for_parent)
        for_child = self.hook(
            "claude-code",
            "PostToolUse",
            {"session_id": "root", "agent_id": "child-1", "cwd": str(self.wt)},
        )
        self.assertIn("1 unread", for_child["hookSpecificOutput"]["additionalContext"])

    def test_f8_claude_subagent_stop_leaves_exactly_the_child(self):
        """F8: SubagentStop leaves the child session; the parent stays present."""
        self.hook(
            "claude-code", "SessionStart", {"session_id": "root", "cwd": str(self.wt)}
        )
        self.hook(
            "claude-code",
            "SubagentStart",
            {"session_id": "root", "agent_id": "child-1", "cwd": str(self.wt)},
        )
        stopped = self.hook(
            "claude-code",
            "SubagentStop",
            {"session_id": "root", "agent_id": "child-1", "cwd": str(self.wt)},
        )
        self.assertIsNone(stopped)
        me = self.daemon.client()
        self.addCleanup(me.close)
        sessions = {s["sid"]: s for s in me.call("status")["sessions"]}
        self.assertIsNotNone(sessions["cc-child-1"]["left_at"])
        self.assertIsNone(sessions["cc-root"]["left_at"])

    def test_f8_claude_post_tool_use_first_joins_both_parent_and_child(self):
        """F8: a PostToolUse carrying agent_id as the very first hook of a session
        still joins the parent and the child, with the right parent_sid."""
        surfaced = self.hook(
            "claude-code",
            "PostToolUse",
            {"session_id": "root", "agent_id": "child-1", "cwd": str(self.wt)},
        )
        self.assertIsNone(surfaced)
        me = self.daemon.client()
        self.addCleanup(me.close)
        sessions = {s["sid"]: s for s in me.call("status")["sessions"]}
        self.assertIn("cc-root", sessions)
        self.assertEqual(sessions["cc-child-1"]["parent_sid"], "cc-root")

    def transcript_path(self, root: str) -> str:
        """Claude Code keeps <dir>/<session_id>.jsonl beside the directory <dir>/<session_id>/."""
        directory = self.tmp / "projects"
        directory.mkdir(parents=True, exist_ok=True)
        return str(directory / f"{root}.jsonl")

    def write_agent_meta(self, root: str, agent: str, parent: str | None) -> None:
        directory = self.tmp / "projects" / root / "subagents"
        directory.mkdir(parents=True, exist_ok=True)
        record: dict[str, Any] = {
            "agentType": "general-purpose",
            "spawnDepth": 1 if parent is None else 2,
        }
        if parent:
            record["parentAgentId"] = parent
        (directory / f"agent-{agent}.meta.json").write_text(json.dumps(record))

    def start_root_and_child(self) -> None:
        self.hook(
            "claude-code", "SessionStart", {"session_id": "root", "cwd": str(self.wt)}
        )
        self.write_agent_meta("root", "child-1", None)
        self.hook(
            "claude-code",
            "SubagentStart",
            {
                "session_id": "root",
                "agent_id": "child-1",
                "cwd": str(self.wt),
                "transcript_path": self.transcript_path("root"),
            },
        )

    def start_grandchild(self, agent: str = "grandchild-1") -> dict | None:
        return self.hook(
            "claude-code",
            "SubagentStart",
            {
                "session_id": "root",
                "agent_id": agent,
                "cwd": str(self.wt),
                "transcript_path": self.transcript_path("root"),
            },
        )

    def subagent_hook(self, event: str, agent: str = "grandchild-1") -> dict | None:
        """A later hook for a subagent: session_id still names the root, never the spawner."""
        return self.hook_without_error(
            "claude-code",
            event,
            {
                "session_id": "root",
                "agent_id": agent,
                "cwd": str(self.wt),
                "transcript_path": self.transcript_path("root"),
            },
        )

    def parents(self) -> dict:
        me = self.daemon.client()
        self.addCleanup(me.close)
        return {s["sid"]: s.get("parent_sid") for s in me.call("status")["sessions"]}

    def test_f8_claude_phantom_subagent_stop_joins_nothing(self):
        """F8: Claude Code repeats SubagentStop with a fresh agent_id while a subagent is
        still running; a stop for a sid the ledger never saw must record nothing at all."""
        self.hook(
            "claude-code", "SessionStart", {"session_id": "root", "cwd": str(self.wt)}
        )
        me = self.daemon.client()
        self.addCleanup(me.close)
        before = me.call("status")["service"]["events"]
        stopped = self.hook(
            "claude-code",
            "SubagentStop",
            {
                "session_id": "root",
                "agent_id": "phantom-1",
                "agent_type": "",
                "cwd": str(self.wt),
                "last_assistant_message": "Sleeping 5 seconds (3/8)",
            },
        )
        self.assertIsNone(stopped)
        status = me.call("status")
        self.assertEqual(status["service"]["events"], before)
        self.assertNotIn("cc-phantom-1", {s["sid"] for s in status["sessions"]})
        self.assertNotIn(
            "cc-phantom-1", {s["sid"] for s in me.call("sessions")["sessions"]}
        )

    def test_f8_claude_subagent_start_never_waits_for_the_meta_file(self):
        """F8: Claude Code writes the agent meta file only after SubagentStart has
        returned, so the hook joins under the root at once instead of waiting for it."""
        self.start_root_and_child()
        began = time.monotonic()
        context = self.start_grandchild()["hookSpecificOutput"]["additionalContext"]
        self.assertLess(time.monotonic() - began, 0.3)
        self.assertIn("joined as cc-grandchild-1", context)
        self.assertIn("Parent: cc-root", context)
        subagents = self.tmp / "projects" / "root" / "subagents"
        self.assertFalse((subagents / "agent-grandchild-1.meta.json").exists())

    def test_f8_claude_nested_subagent_is_reparented_by_a_later_hook(self):
        """F8: once the meta file names the spawner, the next hook for the grandchild
        moves it under that agent, surfaces its unread, and repeats neither."""
        self.start_root_and_child()
        self.start_grandchild()
        peer = self.daemon.client()
        self.addCleanup(peer.close)
        peer.call("join", sid="p", client="test", cwd=str(self.wt), native_id="p")
        peer.call("send", sid="p", to="cc-grandchild-1", text="for the grandchild")

        self.write_agent_meta("root", "grandchild-1", "child-1")
        surfaced = self.subagent_hook("PostToolUse")
        self.assertIn(
            "1 unread event(s)", surfaced["hookSpecificOutput"]["additionalContext"]
        )
        parents = self.parents()
        self.assertEqual(parents["cc-grandchild-1"], "cc-child-1")
        self.assertEqual(parents["cc-child-1"], "cc-root")
        self.assertIsNone(self.subagent_hook("PostToolUse"))
        self.assertEqual(self.parents()["cc-grandchild-1"], "cc-child-1")

    def test_f8_claude_reparented_subagent_still_nudges_and_leaves(self):
        """F8: every later hook still carries the root in session_id; a re-parented
        grandchild must not be refused by it -- it keeps its unread and its stop."""
        self.start_root_and_child()
        self.start_grandchild()
        self.write_agent_meta("root", "grandchild-1", "child-1")
        self.subagent_hook("PostToolUse")
        peer = self.daemon.client()
        self.addCleanup(peer.close)
        peer.call("join", sid="p", client="test", cwd=str(self.wt), native_id="p")
        peer.call("send", sid="p", to="cc-grandchild-1", text="second delivery")

        surfaced = self.subagent_hook("PostToolUse")
        self.assertIn(
            "1 unread event(s)", surfaced["hookSpecificOutput"]["additionalContext"]
        )
        self.assertIsNone(self.subagent_hook("SubagentStop"))
        me = self.daemon.client()
        self.addCleanup(me.close)
        sessions = {s["sid"]: s for s in me.call("status")["sessions"]}
        self.assertIsNotNone(sessions["cc-grandchild-1"]["left_at"])
        self.assertEqual(sessions["cc-grandchild-1"]["parent_sid"], "cc-child-1")
        self.assertIsNone(sessions["cc-child-1"]["left_at"])

    def test_f8_claude_spawner_lookup_follows_the_agent_transcript_path(self):
        """F8: SubagentStop names the agent transcript, which Claude Code may keep in a
        subdirectory; the meta file is that path with .jsonl swapped for .meta.json."""
        self.start_root_and_child()
        self.start_grandchild()
        nested = self.tmp / "projects" / "root" / "subagents" / "w1"
        nested.mkdir(parents=True)
        (nested / "agent-grandchild-1.meta.json").write_text(
            json.dumps({"parentAgentId": "child-1", "spawnDepth": 2})
        )
        stopped = self.hook_without_error(
            "claude-code",
            "SubagentStop",
            {
                "session_id": "root",
                "agent_id": "grandchild-1",
                "cwd": str(self.wt),
                "transcript_path": self.transcript_path("root"),
                "agent_transcript_path": str(nested / "agent-grandchild-1.jsonl"),
            },
        )
        self.assertIsNone(stopped)
        self.assertEqual(self.parents()["cc-grandchild-1"], "cc-child-1")

    def test_f8_claude_nested_subagent_keeps_the_root_when_the_spawner_cannot_own_it(
        self,
    ):
        """F8: a meta file naming an agent the ledger never saw, or one that has already
        left, leaves the grandchild under the root instead of failing the hook."""
        self.start_root_and_child()
        self.start_grandchild("grandchild-1")
        self.start_grandchild("grandchild-2")
        self.write_agent_meta("root", "grandchild-1", "ghost-9")
        self.write_agent_meta("root", "grandchild-2", "child-1")
        self.hook(
            "claude-code",
            "SubagentStop",
            {"session_id": "root", "agent_id": "child-1", "cwd": str(self.wt)},
        )

        self.assertIsNone(self.subagent_hook("PostToolUse", "grandchild-1"))
        self.assertIsNone(self.subagent_hook("PostToolUse", "grandchild-2"))
        parents = self.parents()
        self.assertEqual(parents["cc-grandchild-1"], "cc-root")
        self.assertEqual(parents["cc-grandchild-2"], "cc-root")

    def test_cli_as_flag_lets_the_parent_catchup_for_the_child(self):
        """CLI: `--as <child sid>`, proven by the parent's native id, can run
        `catchup` for the child -- what the relay note's `catchup --as <sid>` promises."""
        self.hook(
            "claude-code", "SessionStart", {"session_id": "root", "cwd": str(self.wt)}
        )
        self.hook(
            "claude-code",
            "SubagentStart",
            {"session_id": "root", "agent_id": "child-1", "cwd": str(self.wt)},
        )
        peer = self.daemon.client()
        self.addCleanup(peer.close)
        peer.call("join", sid="p", client="test", cwd=str(self.wt), native_id="p")
        peer.call("send", sid="p", to="cc-child-1", text="for the child")

        args = coord.parse_cli(["--as", "cc-child-1", "catchup"])
        identity = coord.Identity("claude-code", "root", str(self.wt))
        client = self.daemon.client()
        self.addCleanup(client.close)
        result = coord.run_command(client, args, identity)
        self.assertEqual(
            [e["body"]["text"] for e in result["events"]], ["for the child"]
        )

    def test_cli_as_flag_accepts_any_live_ancestor_native_id(self):
        """F7/CLI: a nested subagent's own processes carry the root session id, so
        `--as <grandchild sid>` must be provable by any live ancestor, not just the parent."""
        self.start_root_and_child()
        self.start_grandchild()
        self.write_agent_meta("root", "grandchild-1", "child-1")
        self.subagent_hook("PostToolUse")
        peer = self.daemon.client()
        self.addCleanup(peer.close)
        peer.call("join", sid="p", client="test", cwd=str(self.wt), native_id="p")
        peer.call("send", sid="p", to="cc-grandchild-1", text="for the grandchild")

        me = self.daemon.client()
        self.addCleanup(me.close)
        attached = me.call("attach", sid="cc-grandchild-1", native_id="root")
        self.assertEqual(attached["session"]["sid"], "cc-grandchild-1")
        args = coord.parse_cli(["--as", "cc-grandchild-1", "catchup"])
        identity = coord.Identity("claude-code", "root", str(self.wt))
        client = self.daemon.client()
        self.addCleanup(client.close)
        result = coord.run_command(client, args, identity)
        self.assertEqual(
            [e["body"]["text"] for e in result["events"]], ["for the grandchild"]
        )

    def test_f8_1_antigravity_session_start_joins_before_any_model_call(self):
        """F8-1: SessionStart registers the conversation and hands it its member; the first
        invocation then only repeats the member."""
        manifest = json.loads(
            (
                REPO_ROOT / "files/shared_plugins/agent-coord-antigravity/hooks.json"
            ).read_text()
        )["agent-coord"]
        self.assertEqual(
            manifest["SessionStart"],
            [
                {
                    "type": "command",
                    "command": "agent_coord hook --client antigravity SessionStart",
                    "timeout": 10,
                }
            ],
        )
        payload = {"conversationId": "c2", "workspacePaths": [str(self.wt)]}
        start = self.hook("antigravity", "SessionStart", payload)
        text = start["injectSteps"][0]["ephemeralMessage"]
        self.assertIn("joined as agy-c2", text)
        me = self.daemon.client()
        self.addCleanup(me.close)
        token = me.call("attach", sid="agy-c2", native_id="c2")["session"]["token"]
        member = f"[agent-coord] member: {token} (pass it as `member` in agent_coord MCP calls)."
        self.assertIn(member, text)
        first = self.hook(
            "antigravity", "PreInvocation", {**payload, "invocationNum": 0}
        )
        self.assertEqual(first["injectSteps"][0]["ephemeralMessage"], member)

    def test_f8_1_antigravity_hooks_speak_its_own_schema(self):
        manifest = json.loads(
            (
                REPO_ROOT / "files/shared_plugins/agent-coord-antigravity/hooks.json"
            ).read_text()
        )["agent-coord"]
        self.assertEqual(set(manifest), {"SessionStart", "PreInvocation", "Stop"})
        self.assertEqual(manifest["PreInvocation"][0]["type"], "command")
        self.assertEqual(manifest["Stop"][0]["type"], "command")
        payload = {"conversationId": "c1", "workspacePaths": [str(self.wt)]}
        first = self.hook(
            "antigravity", "PreInvocation", {**payload, "invocationNum": 0}
        )
        self.assertIn("joined as agy-c1", first["injectSteps"][0]["ephemeralMessage"])
        me = self.daemon.client()
        self.addCleanup(me.close)
        token = me.call("attach", sid="agy-c1", native_id="c1")["session"]["token"]
        quiet = self.hook(
            "antigravity", "PreInvocation", {**payload, "invocationNum": 1}
        )
        self.assertEqual(
            quiet["injectSteps"][0]["ephemeralMessage"],
            f"[agent-coord] member: {token} (pass it as `member` in agent_coord MCP calls).",
        )
        # Ending an execution loop does not end the conversation.
        self.assertEqual(
            self.hook("antigravity", "Stop", payload), {"decision": "stop"}
        )
        self.assertIsNone(me.call("whoami", sid="agy-c1")["session"]["left_at"])
        self.peer_posts("look")
        nudge = self.hook(
            "antigravity", "PreInvocation", {**payload, "invocationNum": 2}
        )
        self.assertIn("1 unread", nudge["injectSteps"][0]["ephemeralMessage"])
        stop = self.hook("antigravity", "Stop", {**payload, "fullyIdle": True})
        self.assertEqual(stop["decision"], "continue")
        self.assertIn("catchup", stop["reason"])
        self.peer_posts("arrived during the forced continuation")
        self.assertEqual(
            self.hook("antigravity", "Stop", {**payload, "fullyIdle": True}),
            {"decision": "stop"},
        )
        me.call("ack", sid="agy-c1", through=me.call("peek", sid="agy-c1")["last_seq"])
        self.assertEqual(
            self.hook("antigravity", "Stop", {**payload, "fullyIdle": True}),
            {"decision": "stop"},
        )
        self.peer_posts("new work after the previous batch was acked")
        self.assertEqual(
            self.hook("antigravity", "Stop", {**payload, "fullyIdle": True})[
                "decision"
            ],
            "continue",
        )


META = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientCapabilities": {},
}


class CheckoutTest(HookFixture):
    """F5: real processes stand for the agents; the hook finds them as it does for the real ones."""

    def agent(self, above: subprocess.Popen | None = None) -> subprocess.Popen:
        env = {"PATH": "/usr/bin:/bin"}
        if above:
            env["CLAUDE_PID"] = str(above.pid)
        proc = subprocess.Popen(["sleep", "600"], env=env)
        self.addCleanup(self.end, proc)
        wait_for(lambda: Path(f"/proc/{proc.pid}/comm").read_text() == "sleep\n")
        return proc

    @staticmethod
    def end(proc: subprocess.Popen) -> None:
        proc.kill()
        proc.wait()

    def gate(
        self,
        proc: subprocess.Popen,
        cwd: Path,
        file: Path | str | None = None,
        *,
        client: str = "claude-code",
        session: str | None = None,
        event: str = "PreToolUse",
        **extra: Any,
    ) -> str | None:
        """What the agent is told: None if the call goes through."""
        payload = {
            "session_id": session or f"s{proc.pid}",
            "cwd": str(cwd),
            "tool_name": "Edit" if file else "Bash",
            "tool_input": {"file_path": str(file)} if file else {"command": "ls"},
            **extra,
        }
        with patch.dict(os.environ, {"CLAUDE_PID": str(proc.pid)}):
            out = self.hook(client, event, payload)
        if not out:
            return None
        if "systemMessage" in out:
            return out["systemMessage"]
        answer = out["hookSpecificOutput"]
        if event != "PreToolUse":
            return answer["additionalContext"]
        self.assertEqual(answer["permissionDecision"], "deny")
        return answer["permissionDecisionReason"]

    def test_f5_1_the_first_in_a_tree_has_it_and_others_are_refused(self):
        a, b = self.agent(), self.agent()
        self.assertIsNone(self.gate(a, self.repo))
        self.assertIsNone(self.gate(a, self.repo / ".git"))
        refused = self.gate(b, self.repo)
        self.assertIn(f"{self.repo} is in use by another session", refused)
        self.assertIn(f"pid {a.pid}", refused)
        self.assertIn("EnterWorktree", refused)
        self.assertIsNotNone(self.gate(b, self.repo, self.repo / "README"))
        self.assertIsNotNone(self.gate(b, self.repo, self.repo / "new" / "file"))
        self.assertIsNone(self.gate(a, self.repo, self.repo / "README"))
        self.assertIsNone(self.gate(b, self.wt))

    def test_f5_1_two_at_the_same_moment_one_wins(self):
        agents = [self.agent() for _ in range(6)]
        told: list[bool] = []

        def ask(proc: subprocess.Popen) -> None:
            client = coord.Client()
            answer = client.call(
                "checkout_gate",
                proc=coord.proc_id(proc.pid),
                stand=str(self.repo),
                take=True,
            )
            told.append(answer["allow"])
            client.close()

        threads = [threading.Thread(target=ask, args=(a,)) for a in agents]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(told), [False] * 5 + [True])

    def test_f5_2_the_tree_is_free_when_the_process_has_ended(self):
        a, b = self.agent(), self.agent()
        self.gate(a, self.repo)
        self.assertIsNotNone(self.gate(b, self.repo))
        self.end(a)
        self.assertIsNone(self.gate(b, self.repo))

    def test_f5_2_a_reused_pid_is_not_the_owner(self):
        a, b = self.agent(), self.agent()
        me = self.daemon.client()
        self.addCleanup(me.close)
        stale = f"{b.pid}:1"
        with patch.object(coord, "proc_alive", lambda ident: True):
            me.call("checkout_gate", proc=stale, stand=str(self.repo), take=True)
        self.assertIsNone(self.gate(a, self.repo))

    def test_f5_2_the_tree_is_free_when_the_session_works_in_another(self):
        a, b = self.agent(), self.agent()
        self.gate(a, self.repo)
        self.gate(a, self.wt)
        self.assertIsNone(self.gate(b, self.repo))
        self.assertIn(str(self.repo), self.gate(a, self.repo))
        self.assertIsNotNone(self.gate(b, self.wt))

    def test_f5_3_clear_and_subagents_keep_the_tree(self):
        a, b = self.agent(), self.agent()
        self.gate(a, self.repo, session="one")
        self.gate(a, self.repo, session="one", event="SessionEnd")
        self.assertIsNotNone(self.gate(b, self.repo))
        self.assertIsNone(self.gate(a, self.repo, session="two"))
        self.assertIn("cc-two", self.gate(b, self.repo))
        self.assertIsNone(self.gate(a, self.repo, session="two", agent_id="sub"))

    def test_f5_3_a_subagent_in_its_own_tree_leaves_the_root_where_it_is(self):
        a, b = self.agent(), self.agent()
        self.gate(a, self.repo)
        self.gate(a, self.wt, agent_id="sub")
        self.assertIsNotNone(self.gate(b, self.repo))
        self.assertIsNotNone(self.gate(b, self.wt))
        self.gate(a, self.repo, event="SubagentStop", agent_id="sub")
        self.assertIsNotNone(self.gate(b, self.repo))
        self.assertIsNone(self.gate(b, self.wt))

    def test_f5_3_a_nested_claude_belongs_to_the_session_that_runs_it(self):
        a, b = self.agent(), self.agent()
        nested = self.agent(above=a)
        self.gate(a, self.repo)
        self.assertIsNone(self.gate(nested, self.repo))
        self.assertIsNone(self.gate(nested, self.wt))
        self.assertIsNotNone(self.gate(b, self.repo))
        self.assertIsNotNone(self.gate(b, self.wt))
        self.assertIsNone(self.gate(a, self.wt, self.wt / "README"))

    def test_f5_3_a_task_given_to_codex_belongs_to_claude_code(self):
        a, b = self.agent(), self.agent()
        self.gate(a, self.repo)
        self.assertIsNone(self.gate(a, self.repo, client="codex", session="t1"))
        self.assertIsNone(self.gate(a, self.wt, client="codex", session="t2"))
        self.assertIsNotNone(self.gate(b, self.repo))
        self.assertIsNotNone(self.gate(b, self.wt, client="codex", session="t3"))
        self.gate(a, self.wt, client="codex", session="t2", event="SessionEnd")
        self.assertIsNone(self.gate(b, self.wt))

    def test_f5_3_codex_without_a_living_claude_is_not_refused(self):
        a, gone = self.agent(), self.agent()
        self.end(gone)
        self.gate(a, self.repo)
        self.assertIsNone(self.gate(gone, self.repo, client="codex", session="t1"))

    def test_f5_3_codex_on_its_own_is_an_agent_like_any_other(self):
        a = self.agent()
        self.gate(a, self.repo)
        payload = {
            "session_id": "t1",
            "cwd": str(self.repo),
            "tool_name": "apply_patch",
            "tool_input": {
                "command": "*** Begin Patch\n*** Update File: README\n@@\n-x\n+y\n*** End Patch"
            },
        }
        with patch.object(coord, "parent_process", lambda: str(os.getpid())):
            os.environ.pop("CLAUDE_PID", None)
            out = self.hook("codex", "PreToolUse", payload)
        reason = out["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn(f"pid {a.pid}", reason)
        self.assertNotIn("EnterWorktree", reason)

    def test_f5_4_an_edit_elsewhere_is_refused_only_in_a_taken_tree(self):
        a, b = self.agent(), self.agent()
        self.gate(a, self.repo)
        self.assertIsNone(self.gate(a, self.repo, self.wt / "README"))
        self.assertIsNone(self.gate(b, self.wt))
        self.assertIsNotNone(self.gate(a, self.repo, self.wt / "README"))
        link = self.tmp / "link"
        link.symlink_to(self.wt)
        self.assertIsNotNone(self.gate(a, self.repo, link / "README"))
        self.assertIsNotNone(self.gate(a, self.repo, "../wt/repo/feature/README"))
        self.assertIsNone(self.gate(a, self.repo, self.tmp / "loose"))

    def test_f5_5_what_counts_as_a_tree(self):
        git(
            "-c",
            "protocol.file.allow=always",
            "submodule",
            "--quiet",
            "add",
            str(self.other),
            "sub",
            cwd=str(self.repo),
        )
        self.assertEqual(
            coord.checkout_of(str(self.repo / "sub" / "x")), str(self.repo)
        )
        self.assertEqual(coord.checkout_of(str(self.wt / "a" / "b")), str(self.wt))
        (self.tmp / "loose" / ".git").mkdir(parents=True)
        self.assertNotEqual(
            coord.checkout_of(str(self.tmp / "loose")), str(self.tmp / "loose")
        )
        a, b = self.agent(), self.agent()
        self.assertIsNone(self.gate(a, self.tmp))
        self.assertIsNone(self.gate(b, self.tmp))

    def test_f5_6_a_restart_keeps_the_owner(self):
        a, b = self.agent(), self.agent()
        self.gate(a, self.repo)
        self.daemon.stop()
        self.daemon = Daemon(self.home)
        self.addCleanup(self.daemon.stop)
        self.assertIsNotNone(self.gate(b, self.repo))
        self.assertIsNone(self.gate(a, self.repo))

    def test_f5_6_without_the_daemon_nothing_is_refused_and_the_user_is_told(self):
        a = self.agent()
        self.daemon.stop()
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertIn("could not check", self.gate(a, self.repo))

    def stand_in(self, serve_one: Any) -> None:
        """Take the daemon's place on the socket: accept, and let serve_one end the connection."""
        path = self.home / "coord.sock"
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(path))
        listener.listen(8)

        def loop() -> None:
            while listener.fileno() >= 0:
                try:
                    conn, _ = listener.accept()
                except OSError:
                    return
                with conn:
                    serve_one(listener, conn)

        thread = threading.Thread(target=loop, daemon=True)
        thread.start()

        def end() -> None:
            with contextlib.suppress(OSError):
                listener.shutdown(socket.SHUT_RDWR)
            listener.close()
            thread.join(5)

        self.addCleanup(end)

    def test_f5_8_a_connection_that_breaks_is_made_again_and_the_check_still_counts(
        self,
    ):
        a, b = self.agent(), self.agent()
        self.gate(a, self.repo)
        endings = {
            "reset": lambda conn: conn.recv(1),
            "end of file": lambda conn: conn.recv(65536),
            "half a reply": lambda conn: (conn.recv(65536), conn.sendall(b'{"id"')),
        }
        for name, ending in endings.items():
            with self.subTest(name):
                self.daemon.stop()

                def restart(listener, conn, ending=ending) -> None:
                    ending(conn)
                    listener.close()
                    self.daemon.start()

                self.stand_in(restart)
                self.assertIn("is in use by another", self.gate(b, self.repo) or "")
        self.assertIsNone(self.gate(a, self.repo))

    def test_f5_8_a_daemon_that_closes_slowly_is_waited_for(self):
        a, b = self.agent(), self.agent()
        self.gate(a, self.repo)
        self.daemon.stop()
        lock = coord.acquire_singleton(self.home)
        release = threading.Timer(1.5, os.close, (lock,))
        release.start()
        self.addCleanup(release.join)

        def stop() -> None:
            with (
                contextlib.suppress(coord.CoordError),
                contextlib.closing(self.daemon.client()) as client,
            ):
                client.call("shutdown")
            wait_for(lambda: not (self.home / "coord.sock").exists())

        self.addCleanup(stop)
        with patch.dict(os.environ):
            del os.environ["AGENT_COORD_NO_AUTOSTART"]
            self.assertIn("is in use by another", self.gate(b, self.repo) or "")

    def test_f5_8_the_user_is_told_when_the_time_is_up(self):
        a = self.agent()
        self.daemon.stop()
        silent = threading.Event()
        self.addCleanup(silent.set)
        endings = {
            "never answers": lambda listener, conn: silent.wait(20),
            "breaks every time": lambda listener, conn: conn.recv(1),
        }
        for name, ending in endings.items():
            with self.subTest(name), patch.object(coord, "GATE_WAIT", 0.5):
                (self.home / "coord.sock").unlink(missing_ok=True)
                self.stand_in(ending)
                start = time.monotonic()
                with contextlib.redirect_stderr(io.StringIO()):
                    told = self.gate(a, self.repo)
                self.assertIn("could not check", told or "")
                self.assertLess(time.monotonic() - start, 2)

    def test_f5_8_the_gate_gives_up_before_its_host_does(self):
        hooks = REPO_ROOT / "files/shared_plugins/agent-coord/hooks"
        for name in ("claude-code.json", "codex.json"):
            for entry in json.loads((hooks / name).read_text())["hooks"]["PreToolUse"]:
                for hook in entry["hooks"]:
                    self.assertLessEqual(coord.GATE_WAIT + 2, hook["timeout"])

    def test_f5_7_a_session_that_starts_in_a_taken_tree_is_told(self):
        a, b = self.agent(), self.agent()
        self.assertNotIn("in use", self.gate(a, self.repo, event="SessionStart"))
        self.gate(a, self.repo)
        self.assertIn("in use", self.gate(b, self.repo, event="SessionStart"))
        self.assertNotIn("in use", self.gate(b, self.wt, event="SessionStart"))
        self.assertIsNone(self.gate(a, self.repo))

    def test_f6_1_status_lists_the_trees(self):
        a = self.agent()
        self.gate(a, self.repo, session="one")
        me = self.daemon.client()
        self.addCleanup(me.close)
        text = coord.render_status(me.call("status"))
        self.assertRegex(text, rf"{re.escape(str(self.repo))} +cc-one +{a.pid}")


class McpTest(Fixture):
    def setUp(self) -> None:
        super().setUp()
        self.daemon = Daemon(self.home)
        self.addCleanup(self.daemon.stop)
        self.client = self.daemon.client()
        self.addCleanup(self.client.close)
        self.adapter = coord.McpAdapter(self.daemon.client)

    def member(self, sid: str, **extra: Any) -> str:
        """Join as a start hook would and return the member token it injects."""
        hook = self.daemon.client()
        self.addCleanup(hook.close)
        joined = hook.call(
            "join",
            sid=sid,
            client="claude-code",
            native_id=sid,
            cwd=str(self.wt),
            **extra,
        )
        return joined["session"]["token"]

    def rpc(self, method: str, params: dict | None = None, meta: Any = META) -> dict:
        body = dict(params or {})
        if meta is not None:
            body["_meta"] = meta
        return self.adapter.dispatch(
            {"jsonrpc": "2.0", "id": 1, "method": method, "params": body}
        )

    def tool(self, name: str, **arguments: Any) -> dict:
        return self.rpc("tools/call", {"name": name, "arguments": arguments})["result"]

    def text(self, name: str, **arguments: Any) -> str:
        result = self.tool(name, **arguments)
        self.assertFalse(result["isError"], result)
        return result["content"][0]["text"]

    def test_mcp_1_every_call_names_its_session_by_member(self):
        a = self.member("cc-a")
        self.assertIn("cc-a", self.text("whoami", member=a))
        for arguments in ({}, {"member": ""}, {"member": "forged"}):
            with self.subTest(arguments=arguments):
                result = self.tool("send", to="self", text="MUST-NOT-SEND", **arguments)
                self.assertTrue(result["isError"], result)
        self.text("update", member=a, sid="cc-other", status="done")
        self.assertEqual(
            self.client.call("attach", token=a)["session"]["status"], "done"
        )
        odd = self.tool("send", member=a, text=["not", "a", "string"])
        self.assertTrue(odd["isError"], odd)
        self.assertNotIn("MUST-NOT-SEND", self.text("catchup", member=a))

    def test_mcp_2_one_process_serves_each_session_by_its_own_member(self):
        root = self.member("cc-root")
        child = self.member("cc-child", parent_sid="cc-root")
        self.text("update", member=child, status="working")
        self.text("send", member=root, to="cc-child", text="PING-CHILD")
        self.assertIn("PING-CHILD", self.text("catchup", member=child))
        self.assertNotIn("PING-CHILD", self.text("catchup", member=root))
        statuses = {
            s["sid"]: s["status"] for s in self.client.call("status")["sessions"]
        }
        self.assertEqual(
            (statuses["cc-root"], statuses["cc-child"]), ("unset", "working")
        )

    def test_mcp_2_a_left_session_is_not_revived_by_its_member(self):
        a = self.member("cc-a")
        self.text("leave", member=a)
        again = self.tool("whoami", member=a)
        self.assertTrue(again["isError"], again)
        self.assertIn("join again", again["content"][0]["text"])

    def test_mcp_2_the_spawn_environment_and_meta_pick_no_session(self):
        """MCP-2: an MCP process keeps its spawn env, so neither it nor _meta may name a session."""
        a = self.member("cc-a")
        call = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "_meta": {**META, "threadId": "th1"},
                "name": "whoami",
                "arguments": {"member": a},
            },
        }
        spawn = {
            "CLAUDECODE": "1",
            "CLAUDE_CODE_SESSION_ID": "stale",
            "CODEX_THREAD_ID": "th1",
        }
        out = io.StringIO()
        with patch.dict(os.environ, spawn):
            self.assertEqual(
                coord.run_mcp(io.StringIO(json.dumps(call) + "\n"), out), 0
            )
        self.assertIn(
            "cc-a", json.loads(out.getvalue())["result"]["content"][0]["text"]
        )
        sids = {s["sid"] for s in self.client.call("status")["sessions"]}
        self.assertEqual(sids, {"cc-a"})
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            coord.parse_cli(["mcp", "--client", "codex"])

    def test_mcp_3_only_2026_07_28_is_served(self):
        discover = self.rpc("server/discover")["result"]
        self.assertEqual(discover["supportedVersions"], ["2026-07-28"])
        self.assertIn("member", discover["instructions"])
        for method, params in (
            ("server/discover", {}),
            ("tools/list", {}),
            ("tools/call", {"name": "whoami", "arguments": {}}),
        ):
            with self.subTest(method=method):
                result = self.rpc(method, params)["result"]
                self.assertEqual(result["resultType"], "complete")
                info = result["_meta"]["io.modelcontextprotocol/serverInfo"]
                self.assertEqual(
                    info, {"name": "agent-coord", "version": coord.VERSION}
                )
        listed = self.rpc("tools/list")["result"]
        self.assertEqual((listed["ttlMs"], listed["cacheScope"]), (300000, "public"))
        legacy = self.rpc("initialize", {"protocolVersion": "2025-11-25"}, meta=None)
        self.assertEqual(legacy["error"]["code"], -32602)
        self.assertIn("2026-07-28", legacy["error"]["message"])
        self.assertEqual(legacy["error"]["data"], {"supported": ["2026-07-28"]})
        old = {**META, "io.modelcontextprotocol/protocolVersion": "2025-11-25"}
        self.assertEqual(self.rpc("tools/list", meta=old)["error"]["code"], -32022)
        bare = {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}
        self.assertEqual(self.rpc("tools/list", meta=bare)["error"]["code"], -32602)
        for method in ("initialize", "ping"):
            with self.subTest(removed=method):
                self.assertEqual(self.rpc(method)["error"]["code"], -32601)
        unknown = self.rpc("tools/call", {"name": "nope", "arguments": {}})
        self.assertEqual(unknown["error"]["code"], -32602)
        self.assertIsNone(
            self.adapter.dispatch(
                {"jsonrpc": "2.0", "method": "notifications/initialized"}
            )
        )

    def test_mcp_5_a_restarted_daemon_serves_the_next_call(self):
        """MCP-5: the adapter keeps no daemon connection, so a daemon restart strands no session."""
        a = self.member("cc-a")
        self.assertIn("cc-a", self.text("whoami", member=a))
        self.daemon.stop()
        self.daemon.start()
        self.assertIn("cc-a", self.text("whoami", member=a))

    def test_mcp_5_an_unreachable_daemon_fails_only_the_tool_call(self):
        """MCP-5: without a daemon the server still answers discovery and says why a call failed."""
        self.daemon.stop()
        lines = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "server/discover",
                "params": {"_meta": META},
            },
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "_meta": META,
                    "name": "whoami",
                    "arguments": {"member": "m"},
                },
            },
        ]
        out = io.StringIO()
        with patch.dict(os.environ, {"AGENT_COORD_NO_AUTOSTART": "1"}):
            code = coord.run_mcp(
                io.StringIO("".join(json.dumps(m) + "\n" for m in lines)), out
            )
        self.assertEqual(code, 0)
        discover, call = (json.loads(line) for line in out.getvalue().splitlines())
        self.assertEqual(discover["result"]["supportedVersions"], ["2026-07-28"])
        self.assertTrue(call["result"]["isError"])
        self.assertIn(
            "start it with: agent_coord serve --daemon",
            call["result"]["content"][0]["text"],
        )

    def test_mcp_tool_schemas_ask_for_the_member_and_no_other_identity(self):
        for spec in self.rpc("tools/list")["result"]["tools"]:
            with self.subTest(tool=spec["name"]):
                schema = spec["inputSchema"]
                self.assertIn("member", schema["required"])
                self.assertFalse(
                    {"as", "sid", "token", "native_id"} & set(schema["properties"])
                )
        names = {t["name"] for t in coord.MCP_TOOLS}
        self.assertIn("send", names)
        self.assertFalse({"worktree", "force_release"} & names)


class DoctorTest(Fixture):
    def test_f8_2_doctor_separates_the_capability_lanes(self):
        daemon = Daemon(self.home)
        self.addCleanup(daemon.stop)
        out = io.StringIO()
        identity = coord.Identity("claude-code", "d1", str(self.repo))
        self.assertEqual(coord.doctor(identity, autostart=False, out=out), 0)
        text = out.getvalue()
        for lane in ("connect:", "session:", "notify:", "sandbox:"):
            self.assertIn(lane, text)


class WaitTest(Fixture):
    """`wait --timeout N` / wait(timeout=N) blocks for the NEXT arrival, not the backlog."""

    def setUp(self) -> None:
        super().setUp()
        self.daemon = Daemon(self.home)
        self.addCleanup(self.daemon.stop)
        os.environ["AGENT_COORD_NO_AUTOSTART"] = "1"
        self.addCleanup(os.environ.pop, "AGENT_COORD_NO_AUTOSTART", None)

    def waiter(self, native: str) -> tuple[Any, Any]:
        """The CLI connection of the session that waits, plus its identity."""
        client = self.daemon.client()
        self.addCleanup(client.close)
        return client, coord.Identity("claude-code", native, str(self.wt))

    def peer(self, sid: str) -> Any:
        client = self.daemon.client()
        self.addCleanup(client.close)
        client.call("join", sid=sid, client="test", native_id=sid, cwd=str(self.wt))
        return client

    def cli(self, client: Any, identity: Any, *argv: str) -> dict:
        return coord.run_command(client, coord.parse_cli(list(argv)), identity)

    def test_wait_returns_at_once_when_a_newer_event_is_already_there(self):
        client, identity = self.waiter("w1")
        self.cli(client, identity, "catchup")  # join before the peer addresses it
        peer = self.peer("peer1")
        peer.call("send", sid="peer1", to="cc-w1", text="old one")
        seen = self.cli(client, identity, "catchup")["last_seq"]
        peer.call("send", sid="peer1", to="cc-w1", text="new one")
        result = self.cli(
            client, identity, "wait", "--timeout", "5", "--after", str(seen)
        )
        self.assertEqual([e["body"]["text"] for e in result["events"]], ["new one"])
        self.assertFalse(result["timed_out"])
        self.assertLess(result["waited"], 0.5)

    def test_wait_ignores_the_unread_backlog_it_has_already_been_shown(self):
        client, identity = self.waiter("w2")
        self.cli(client, identity, "catchup")
        self.peer("peer2").call("send", sid="peer2", to="cc-w2", text="old unread")
        self.assertGreater(client.call("peek")["unread"], 0)  # still unacked
        result = self.cli(client, identity, "wait", "--timeout", "1")
        self.assertEqual(result["events"], [])
        self.assertTrue(result["timed_out"])
        self.assertGreaterEqual(result["waited"], 0.9)
        self.assertLess(result["waited"], 3)
        self.assertIn("No new events within 1s", coord.render_tool("wait", result))

    def test_wait_blocks_until_a_peer_sends(self):
        client, identity = self.waiter("w3")
        self.cli(client, identity, "catchup")
        sender = self.peer("peer3")

        def send_later() -> None:
            time.sleep(0.3)
            sender.call("send", sid="peer3", to="cc-w3", text="late reply")

        thread = threading.Thread(target=send_later, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        result = self.cli(client, identity, "wait", "--timeout", "5")
        self.assertEqual([e["body"]["text"] for e in result["events"]], ["late reply"])
        self.assertGreaterEqual(result["waited"], 0.25)
        rendered = coord.render_tool("wait", result)
        self.assertIn("late reply", rendered)
        self.assertIn(
            f"-- 1 new event(s). Ack with ack(through={result['last_seq']}).", rendered
        )

    def test_mcp_lists_and_runs_the_wait_tool(self):
        adapter = coord.McpAdapter(self.daemon.client)
        member = self.peer("w4").call("whoami", sid="w4")["session"]["token"]
        listed = adapter.dispatch(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/list",
                "params": {"_meta": META},
            }
        )["result"]["tools"]
        spec = next(t for t in listed if t["name"] == "wait")
        self.assertEqual(
            set(spec["inputSchema"]["properties"]), {"member", "timeout", "after"}
        )
        answer = adapter.dispatch(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "_meta": META,
                    "name": "wait",
                    "arguments": {"member": member, "timeout": 1},
                },
            }
        )
        self.assertFalse(answer["result"]["isError"])
        self.assertIn("No new events", answer["result"]["content"][0]["text"])

    def test_wait_rejects_a_negative_timeout(self):
        client, identity = self.waiter("w5")
        with self.assertRaises(coord.CoordError) as caught:
            self.cli(client, identity, "wait", "--timeout=-1")
        self.assertEqual(caught.exception.code, -32602)
        self.assertIn("timeout must not be negative", str(caught.exception))

    def test_catchup_no_longer_takes_a_wait_of_its_own(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            coord.parse_cli(["catchup", "--wait", "5"])
        catchup = next(t for t in coord.MCP_TOOLS if t["name"] == "catchup")
        self.assertNotIn("wait", catchup["inputSchema"]["properties"])


if __name__ == "__main__":
    unittest.main()
