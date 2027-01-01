#!/usr/bin/env python3
"""PreToolUse:^(Task|Agent)$ hook — deny a subagent spawn that never chose a model.

An omitted `model` silently inherits the parent (often the most expensive
model) for work a smaller one would do. Choosing the parent model is fine;
not choosing is not. Forks are exempt: they always run on the parent model,
and so is an agent whose definition names a model other than `inherit`.
Fail-open on unreadable input.
"""

from __future__ import annotations

import json
import os
import sys

# Deliberately long: it tells the model what to do next, not just what went wrong.
REASON = (
    "subagent-model-gate: `model` が未指定です。 未指定は親 model の無検討継承になり、 "
    "検索・要約なら haiku か sonnet、 レビューなら opus です。 作業に必要な model を判断して "
    "`model` を alias (haiku / sonnet / opus / fable) で明示指定してから再実行してください "
    "(検討の結果 親と同じ model を選ぶのは問題ありません。 その場合も名前を明示します)。 "
    'fork (`subagent_type: "fork"`) は親 model 固定なので対象外です。 '
    '調査は `subagent_type: "investigator"`、 実装・テストは `subagent_type: "implementer"` '
    "(どちらも定義で `sonnet`・effort xhigh に固定)、 対象が決まった検索・抜き出し・要約は "
    '`subagent_type: "scout"` (定義で `haiku`・effort max に固定、 入力は 100K token 未満に絞る) '
    "を使えば `model` は不要です。 設計の起草と助言は "
    '`subagent_type: "consultant"` (定義で `fable`・effort high・編集不可に固定、 `model` は不要) '
    "を使い、 依頼書は `consult-before-deciding` skill に従って書きます。"
)
MANAGED_AGENTS = "/etc/claude-code/.claude/agents"


def _defines_model(name: str, cwd: object) -> bool:
    roots = [MANAGED_AGENTS, os.path.expanduser("~/.claude/agents")]
    if isinstance(cwd, str) and cwd:
        roots.append(os.path.join(cwd, ".claude", "agents"))
    for root in roots:
        try:
            entries = sorted(os.listdir(root))
        except OSError:
            continue
        for entry in entries:
            if not entry.endswith(".md"):
                continue
            try:
                with open(os.path.join(root, entry), encoding="utf-8") as f:
                    parts = f.read().split("---\n", 2)
            except (OSError, UnicodeDecodeError):
                continue
            if len(parts) < 3 or parts[0]:
                continue
            fields = dict(
                line.split(":", 1) for line in parts[1].splitlines() if ":" in line
            )
            model = fields.get("model", "").strip()
            if fields.get("name", "").strip() == name and model not in ("", "inherit"):
                return True
    return False


def _run(payload: object) -> int:
    if not isinstance(payload, dict) or payload.get("tool_name") not in (
        "Task",
        "Agent",
    ):
        return 0
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return 0
    agent = str(tool_input.get("subagent_type") or "").strip()
    if agent == "fork" or str(tool_input.get("model") or "").strip():
        return 0
    if agent and _defines_model(agent, payload.get("cwd")):
        return 0
    sys.stdout.write(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": REASON,
                }
            },
            ensure_ascii=False,
        )
        + "\n"
    )
    return 0


def main() -> int:
    try:
        return _run(json.loads(sys.stdin.read() or "{}"))
    except Exception:
        return 0


if __name__ == "__main__":
    sys.exit(main())
