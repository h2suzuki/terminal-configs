#!/usr/bin/env python3
"""Measure sandbox-related Bash failures in Claude Code transcripts.

Usage: cc_sandbox_audit.py [--root ~/.claude/projects] [--out DIR] [--since YYYY-MM-DD]
Writes DIR/summary.json and DIR/episodes.csv. Reads transcripts only; prints nothing secret
beyond 200-char snippets, which are passed through a token redactor.
"""

from __future__ import annotations

import argparse
import collections
import csv
import json
import os
import re
import sys
from pathlib import Path

SYMPTOMS = {
    "erofs": re.compile(r"Read-only file system", re.I),
    "eperm": re.compile(r"Operation not permitted"),
    "eacces": re.compile(r"Permission denied"),
    "ebusy": re.compile(r"Device or resource busy"),
    "exdev": re.compile(r"Invalid cross-device link"),
    "config_lock": re.compile(r"could not lock config file|config\.lock", re.I),
    "unsupported_file": re.compile(r"unsupported file type"),
    "proxy_block": re.compile(r"CONNECT tunnel failed|Network request outside of sandbox|blocked by sandbox|sandbox.*(network|proxy)", re.I),
    "no_new_privs": re.compile(r"no new privileges", re.I),
    "nobody_uid": re.compile(r"\b(65534|nobody|nogroup)\b"),
    "sandbox_word": re.compile(r"sandbox|bwrap|bubblewrap", re.I),
}
HOOK_BLOCK = re.compile(r"PreToolUse|hook (error|blocked|denied)|blocked by hook|denied by hook", re.I)
FORMS = {
    "git_C": re.compile(r"\bgit\s+(-C|-c|--git-dir)\b"),
    "cd_chain": re.compile(r"(^|[;&|]\s*)(cd|pushd|popd)\s"),
    "assign_prefix": re.compile(r"(^|[;&|]\s*)[A-Za-z_][A-Za-z0-9_]*=\S*\s+\w"),
    "pipe": re.compile(r"[^|]\|[^|]"),
    "redirect": re.compile(r"(?<![0-9&])>(?!&)|>>"),
    "subst": re.compile(r"\$\(|`"),
    "heredoc": re.compile(r"<<-?\s*['\"]?\w"),
    "compound": re.compile(r"&&|\|\||;"),
    "abs_path_head": re.compile(r"^\s*/\S+"),
    "sudo": re.compile(r"(^|[;&|]\s*)sudo\s"),
}
PROBE = re.compile(
    r"/proc/self/(mountinfo|status)|\bfindmnt\b|\bmount\b\s*($|\|)|config\.lock|\becho\s+\$?SANDBOX|"
    r"env\s*\|\s*grep\s+-i\s+sandbox|\bwhoami\b|\bid\s*($|-u)|\bls\s+-la?\s+\.git\b|stat\s+.*\.git/"
)
GIVE_UP = re.compile(
    r"(sandbox|サンドボックス).{0,80}(できません|できない|不可能|禁止|制限|ブロック|手動|ご自身|実行してください|お願いします|"
    r"cannot|can't|unable|not allowed|prevent|blocks?|manually|please run)",
    re.I | re.S,
)
LOCK_MISREAD = re.compile(r"(別の|他の|another|other)\s*\S{0,20}\s*(git\s*)?(プロセス|process).{0,60}(lock|ロック)|"
                          r"(lock|ロック).{0,40}(握|保持|held|holding)", re.I | re.S)
SECRET = re.compile(r"(gh[pousr]_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}|xox[abpr]-[A-Za-z0-9-]{10,}|"
                    r"[A-Za-z0-9+/=_-]{48,})")
WINDOW = 15


def redact(text: str, limit: int = 200) -> str:
    text = SECRET.sub("<redacted>", text.replace("\n", "⏎"))
    return text[:limit]


def result_text(block: dict) -> str:
    content = block.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(c.get("text", "") for c in content if isinstance(c, dict))
    return ""


def head_word(command: str) -> str:
    for token in re.split(r"[\s;&|()]+", command.strip()):
        if token and "=" not in token and token not in ("cd", "pushd", "sudo", "command", "env", "time", "timeout", "nohup"):
            return os.path.basename(token)
    return ""


def iter_session(path: Path):
    """Yield events in order: ('call', id, input, ts), ('result', id, text, is_error, extra_keys),
    ('text', text), ('usage', dict)."""
    seen_msg = set()
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            msg = entry.get("message")
            if not isinstance(msg, dict):
                continue
            ts = entry.get("timestamp", "")
            content = msg.get("content")
            if entry.get("type") == "assistant":
                mid = msg.get("id")
                if isinstance(msg.get("usage"), dict) and mid not in seen_msg:  # resumed sessions repeat lines
                    seen_msg.add(mid)
                    yield ("usage", msg["usage"])
                for block in content if isinstance(content, list) else []:
                    if block.get("type") == "tool_use" and block.get("name") == "Bash":
                        meta = {"version": entry.get("version", "?"), "sidechain": bool(entry.get("isSidechain"))}
                        yield ("call", block.get("id"), block.get("input") or {}, ts, meta)
                    elif block.get("type") == "text":
                        yield ("text", block.get("text", ""))
            elif entry.get("type") == "user" and isinstance(content, list):
                extra = entry.get("toolUseResult")
                keys = sorted(extra) if isinstance(extra, dict) else []
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        yield ("result", block.get("tool_use_id"), result_text(block), bool(block.get("is_error")), keys)


def analyse(paths, since: str):
    totals = collections.Counter()
    symptom_counts = collections.Counter()
    form_counts = collections.Counter()
    form_in_symptom = collections.Counter()
    monthly = collections.defaultdict(collections.Counter)
    by_version = collections.defaultdict(collections.Counter)
    result_keys = collections.Counter()
    episodes, give_ups, misreads = [], [], []

    for path in paths:
        calls, order = {}, []
        texts_after = collections.defaultdict(list)
        out_tokens_after = collections.Counter()
        last_call = None
        session_has = False
        for ev in iter_session(path):
            kind = ev[0]
            if kind == "call":
                _, cid, inp, ts, meta = ev
                if cid in calls:
                    continue
                if since and ts and ts[:10] < since:
                    continue
                cmd = str(inp.get("command", ""))
                calls[cid] = {"cmd": cmd, "ts": ts, "ddsb": bool(inp.get("dangerouslyDisableSandbox")),
                              "bg": bool(inp.get("run_in_background")), "err": None, "sym": [], "hook": False, **meta}
                order.append(cid)
                last_call = cid
                session_has = True
            elif kind == "result" and ev[1] in calls:
                _, cid, text, is_error, keys = ev
                c = calls[cid]
                c["err"] = is_error
                c["out"] = text
                result_keys.update(keys)
                c["hook"] = is_error and bool(HOOK_BLOCK.search(text))
                if is_error or re.search(r"exit code [1-9]|Exit code [1-9]", text):
                    c["sym"] = [k for k, rx in SYMPTOMS.items() if rx.search(text)]
            elif kind == "text" and last_call:
                texts_after[last_call].append(ev[1])
            elif kind == "usage" and last_call:
                out_tokens_after[last_call] += int(ev[1].get("output_tokens") or 0)
        if not session_has:
            continue
        totals["sessions"] += 1
        for i, cid in enumerate(order):
            c = calls[cid]
            month = (c["ts"] or "unknown")[:7]
            totals["bash_calls"] += 1
            monthly[month]["bash_calls"] += 1
            by_version[c["version"]]["bash_calls"] += 1
            totals["sidechain_calls"] += c["sidechain"]
            totals["errors"] += bool(c["err"])
            totals["ddsb_requests"] += c["ddsb"]
            totals["hook_blocks"] += c["hook"]
            totals["probe_commands"] += bool(PROBE.search(c["cmd"]))
            forms = [k for k, rx in FORMS.items() if rx.search(c["cmd"])]
            form_counts.update(forms)
            if c["hook"]:
                sym = ["hook_block"]  # a hook's own deny text names the sandbox; keep it apart from real failures
            else:
                sym = [s for s in c["sym"] if s != "sandbox_word"] or (["sandbox_word"] if "sandbox_word" in c["sym"] else [])
            if not sym:
                continue
            symptom_counts.update(sym)
            form_in_symptom.update(forms)
            totals["symptom_failures"] += 1
            monthly[month]["symptom_failures"] += 1
            by_version[c["version"]]["symptom_failures"] += 1
            head = head_word(c["cmd"])
            resolved_at, tokens, follow = None, out_tokens_after[cid], 0
            for j in range(i + 1, min(i + 1 + WINDOW, len(order))):
                d = calls[order[j]]
                follow += 1
                tokens += out_tokens_after[order[j]]
                if head and head_word(d["cmd"]) == head and d["err"] is False and not d["sym"]:
                    resolved_at = j
                    break
            text = "\n".join(texts_after[cid] + (texts_after[order[i + 1]] if i + 1 < len(order) else []))
            gave_up = bool(GIVE_UP.search(text))
            misread = "config_lock" in sym and bool(LOCK_MISREAD.search(text))
            totals["give_up_like"] += gave_up
            totals["lock_misread_like"] += misread
            episodes.append({
                "session": path.stem[:12], "ts": c["ts"], "version": c["version"], "sidechain": c["sidechain"], "head": head, "symptoms": "+".join(sym),
                "forms": "+".join(forms), "ddsb": c["ddsb"], "followup_calls": follow,
                "resolved": resolved_at is not None, "output_tokens_in_episode": tokens,
                "give_up_like": gave_up, "lock_misread_like": misread,
                "command": redact(c["cmd"]), "output": redact(c.get("out", "")), "next_text": redact(text, 240),
            })
            if gave_up:
                give_ups.append(redact(text, 300))
            if misread:
                misreads.append(redact(text, 300))

    resolved = [e for e in episodes if e["resolved"]]
    calls_n = max(totals["bash_calls"], 1)
    summary = {
        "totals": dict(totals),
        "symptom_failures_per_100_bash_calls": round(100 * totals["symptom_failures"] / calls_n, 2),
        "symptoms": dict(symptom_counts.most_common()),
        "forms_all_calls": dict(form_counts.most_common()),
        "forms_in_symptom_failures": dict(form_in_symptom.most_common()),
        "episodes": len(episodes),
        "episodes_resolved_within_window": len(resolved),
        "median_followup_calls_when_resolved": sorted(e["followup_calls"] for e in resolved)[len(resolved) // 2] if resolved else None,
        "output_tokens_in_episodes": sum(e["output_tokens_in_episode"] for e in episodes),
        "monthly": {m: dict(v) for m, v in sorted(monthly.items())},
        "by_claude_code_version": {v: dict(c) for v, c in sorted(by_version.items())},
        "tool_result_extra_keys": dict(result_keys.most_common(40)),
        "give_up_samples": give_ups[:20],
        "lock_misread_samples": misreads[:10],
    }
    return summary, episodes


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(Path.home() / ".claude" / "projects"))
    ap.add_argument("--out", default="cc_sandbox_audit_out")
    ap.add_argument("--since", default="")
    args = ap.parse_args(argv)
    paths = sorted(Path(args.root).rglob("*.jsonl"))
    if not paths:
        print(f"no transcripts under {args.root}", file=sys.stderr)
        return 1
    summary, episodes = analyse(paths, args.since)
    summary["transcript_files"] = len(paths)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    with (out / "episodes.csv").open("w", newline="", encoding="utf-8") as fh:
        if episodes:
            w = csv.DictWriter(fh, fieldnames=list(episodes[0]))
            w.writeheader()
            w.writerows(episodes)
    print(f"{len(paths)} files, {summary['totals'].get('bash_calls', 0)} Bash calls, "
          f"{summary['episodes']} symptom episodes -> {out}/summary.json, {out}/episodes.csv")
    return 0


if __name__ == "__main__":
    sys.exit(main())
