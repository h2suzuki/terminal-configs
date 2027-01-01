#!/usr/bin/env python3
# /etc/claude-code/hooks/session_cleanup.py
#
# SessionEnd hook: removes this session's per-session temp files — the
# statusline cache (<cache>/claude-tui-statusline/<session_id>.json, written by
# statusline.sh) and the wind-down signal/sticky state (written per session by the UserPromptSubmit hook).
# The turn counters (<transcript>.turns, <cache>/claude-turn-counter/<session_id>.turns) are kept so a
# resumed session keeps counting; only orphans (no .jsonl, older than CRUFT_TTL) are swept.
# It also drops this session's /tmp scratch: the harness scratchpad
# (/tmp/claude-<uid>/<project>/<session_id>/scratchpad/) and the legacy
# /tmp/claude-scratch-<session_id>/, the scratch-file-management skill's area for small temp.
#
# SessionEnd does NOT fire on crash/kill, so abnormally-ended sessions would
# leak their files forever. To bound these areas we ALSO sweep entries
# older than CRUFT_TTL on clean exit (active sessions keep mtime fresh, so
# only true orphans are reaped). Every error is swallowed (exit 0) — teardown
# must never fail.

import glob
import json
import os
import re
import shutil
import sys
import time

CRUFT_TTL = 7 * 86400  # reap orphans untouched for a week
# a UUID-shaped id only, so a crafted session_id cannot widen the removal
SESSION_ID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)


def _rm(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _sweep(directory, patterns):
    cutoff = time.time() - CRUFT_TTL
    for pat in patterns:
        for path in glob.glob(os.path.join(directory, pat)):
            try:
                if os.stat(path).st_mtime < cutoff:
                    os.remove(path)
            except OSError:
                pass


def _sweep_orphan_turns(transcript):
    # a .turns with its .jsonl is a resumable session's counter, kept at any age;
    # the TTL spares a new session whose transcript is not written yet
    cutoff = time.time() - CRUFT_TTL
    for path in glob.glob(
        os.path.join(glob.escape(os.path.dirname(transcript)), "*.turns")
    ):
        try:
            if (
                not os.path.exists(os.path.splitext(path)[0] + ".jsonl")
                and os.stat(path).st_mtime < cutoff
            ):
                os.remove(path)
        except OSError:
            pass


def _rmtree(path):
    try:
        shutil.rmtree(path)
    except OSError:
        pass


def _clean_tmp_scratch(session_id):
    # scratch-file-management skill: per-session scratch at /tmp/claude-scratch-<id>.
    if session_id:
        _rmtree("/tmp/claude-scratch-" + session_id)
    cutoff = time.time() - CRUFT_TTL
    for path in glob.glob("/tmp/claude-scratch-*"):
        try:
            if os.path.isdir(path) and os.stat(path).st_mtime < cutoff:
                _rmtree(path)
        except OSError:
            pass


def _clean_session_scratchpad(session_id):
    if not SESSION_ID_RE.fullmatch(session_id):
        return
    root = os.environ.get("SESSION_CLEANUP_TMP_ROOT") or f"/tmp/claude-{os.getuid()}"
    for path in glob.glob(
        os.path.join(glob.escape(root), "*", session_id, "scratchpad")
    ):
        _rmtree(path)


def main():
    if os.environ.get("CLAUDE_HOOK_CHILD"):
        return  # a one-off session spawned by another hook runs no session hooks
    payload = json.load(sys.stdin)
    cache = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    sl_dir = os.path.join(cache, "claude-tui-statusline")
    tc_dir = os.path.join(cache, "claude-turn-counter")

    session_id = payload.get("session_id") or ""
    if session_id:
        _rm(os.path.join(sl_dir, session_id + ".json"))

    wd_dir = os.path.expanduser("~/.claude/hooks/state/wind_down_signal")
    if session_id:
        _rm(os.path.join(wd_dir, session_id))
        _rm(os.path.join(wd_dir, session_id + ".sticky"))

    # Best-effort GC of orphans from sessions that did not fire SessionEnd
    # (includes leftover atomic-write temps .<session_id>.XXXXXX.json).
    _sweep(sl_dir, ("*.json", ".*.json"))
    _sweep(tc_dir, ("*.turns",))
    transcript = payload.get("transcript_path") or ""
    if transcript:
        _sweep_orphan_turns(transcript)
    _sweep(wd_dir, ("*",))

    _clean_tmp_scratch(session_id)
    _clean_session_scratchpad(session_id)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass  # best-effort cleanup: never fail the session teardown
    sys.exit(0)
