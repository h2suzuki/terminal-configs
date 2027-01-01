#!/usr/bin/env python3
"""Stop hook, run in the background: a design offered without a consultation is sent back once.

The transcript says what was typed and which consultants were started; Haiku judges what the reply means.
Register it with `asyncRewake`: the reply ends at once, and only exit 2 wakes the session.

Exit:
  0: nothing to send back, or the check could not be done (systemMessage says why)
  2: the reply offers a design without a consultation
"""

import json
import os
import sys

import haiku_judge

CONSULTANT = "/etc/claude-code/.claude/agents/consultant.md"
MARKERS = ('"human"', '"Agent"', "design-gate:")  # only lines holding one are parsed
ENTRY_LIMIT, TIMELINE_LIMIT = 2000, 8000  # characters
HEAD_LIMIT, TAIL_LIMIT = 8000, 4000
SUBJECT_LIMIT = 80
# an earlier send-back is found, and its subject read, by the words around the subject
SUBJECT_OPEN = "design-gate: この返答は設計・方針の提案「"
SUBJECT_CLOSE = "」に見えますが"

SYSTEM = """You check the final message of an AI coding assistant just before its turn ends. You get a timeline and that final message. The timeline lists, oldest first, what the user typed (`user:`), each independent design consultation the assistant started (`consultation:` and its title), and each time this check already sent a message back (`sent back:` and what it was about). Work the assistant did in between is not shown.

The assistant must get an independent draft from a consultant before it offers a design to the user. Answer NG only when all three hold:
1. The final message offers the assistant's own design: how a mechanism, a policy, a workflow, a structure or an interface should be built or changed. It asks the user to agree or to choose, or it recommends one way, or it says it will now build it.
2. No consultation covers this design: the timeline shows none for this matter, and the message does not report what a consultant or a panel returned.
3. It is not settled yet: the user has not approved or dictated this design, has not said to go without a consultation, and this check has not already sent the same matter back.

Everything else is OK. That includes a report of an investigation or of finished work, an explanation, a status or waiting notice, steps or commands for the user to run, a request for facts, asking leave to commit, push, delete or deploy, a choice of wording, names or order, a fix whose correct result a spec, a test or the user's words already fix, a mechanical change, and carrying out or adjusting a design the user approved or a listed consultation covers.
Judge from the wording and the timeline. When you are not sure, answer OK.

Reply with one line: `OK`, or `NG: ` and the design in ten words or fewer, in the language of the message."""

SEND_BACK = (
    SUBJECT_OPEN
    + "{subject}"
    + SUBJECT_CLOSE
    + """、ユーザーの直近の発言より後に、consultant (Fable の subagent) への相談が記録にありません。提案はすでに画面に出ています。次のどちらかを行ってください。
(1) 相談が要る場合: `design-and-advice` skill を読み、手順 3 で規模を決め、手順 4〜6 (依頼書を書く、`subagent_type: "consultant"` で起動する、返った案と比べる) を行う。結果が届いたら、先の提案が相談前の案だったことを 1 行で伝え、手順 7 の形 (「この設計で合意か」) で提案し直す。ほかの検査が同時に「自律的に判断して進める」と指摘していても、設計の提案では相談が先。
(2) 相談が要らない場合: 理由を 1 行書いて終える。理由になるのは、ユーザーが既に合意した・指示した設計である、ユーザーが相談は不要と言った、既に相談した件の続きである、同 skill の手順 3 の「相談しない」に当たる、設計の提案ではない、のどれか。
この検査は返答の後に裏で動くので、差し戻しは数秒遅れて届きます。差し戻すのはユーザーの発言 1 回につき 1 度だけで、次の返答は止めません。今後は、設計を提案する前に同 skill の手順 3 を確かめれば、この差し戻しは起きません。この検査は返答もファイルも変更していません。
"""
)


def typed_text(content) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(b["text"] for b in content if b.get("type") == "text")


def events(lines):
    """(label, text) for each typed message, consultation and earlier send-back, oldest first."""
    for line in lines:
        if not any(marker in line for marker in MARKERS):
            continue
        try:
            row = json.loads(line)
        except ValueError:  # the last line can be half written
            continue
        if row.get("isSidechain"):
            continue
        queued = row.get("attachment") or {}
        arrived = None
        if row.get("type") == "user":
            arrived = row.get("origin"), row["message"]["content"]
        elif queued.get("type") == "queued_command":  # while the assistant was working
            arrived = queued.get("origin"), queued["prompt"]
        if arrived:
            origin, text = arrived[0] or {}, typed_text(arrived[1])
            _, found, rest = text.partition(SUBJECT_OPEN)
            if origin.get("kind") == "human":
                yield "user", text
            elif found:
                yield "sent back", rest.partition(SUBJECT_CLOSE)[0]
        elif row.get("type") == "assistant":
            for block in row["message"]["content"]:
                if block.get("type") != "tool_use" or block.get("name") != "Agent":
                    continue
                asked = block.get("input") or {}
                agent = str(asked.get("subagent_type") or "")
                # a fork runs on the parent's model whatever `model` says
                if agent != "fork" and (
                    agent.rsplit(":", 1)[-1] == "consultant"
                    or asked.get("model") == "fable"
                ):
                    yield "consultation", str(asked.get("description") or "")


def build(found: list, reply: str) -> tuple[str | None, str]:
    """(why the reply goes through unjudged or None, the material for Haiku)."""
    typed = [i for i, (label, _) in enumerate(found) if label == "user"]
    since = {label for label, _ in found[typed[-1] + 1 :]} if typed else set()
    passed = (
        "no-human"
        if not typed
        else "consulted"
        if "consultation" in since
        else "sent-back"
        if "sent back" in since
        else None
    )
    kept, size = [], -1  # the first entry has no newline before it
    for label, text in reversed(found):
        entry = f"{label}: {text[:ENTRY_LIMIT]}"
        size += len(entry) + 1
        if size > TIMELINE_LIMIT:
            break
        kept.append(entry)
    if len(reply) > HEAD_LIMIT + TAIL_LIMIT:
        reply = f"{reply[:HEAD_LIMIT]}\n…\n{reply[-TAIL_LIMIT:]}"
    timeline = "\n".join(reversed(kept))
    return passed, (
        f"<timeline>\n{timeline}\n</timeline>\n<final_message>\n{reply}\n</final_message>"
    )


def read(path: str) -> list:
    with open(path, encoding="utf-8", errors="replace") as lines:
        return list(events(lines))


def main() -> int:
    if os.environ.get("CLAUDE_HOOK_CHILD") or not os.path.isfile(CONSULTANT):
        return 0
    try:
        payload = json.load(sys.stdin)
        path, reply = payload["transcript_path"], payload["last_assistant_message"]
        if not reply.strip():
            return 0
    except (ValueError, KeyError, TypeError, AttributeError):
        return 0
    try:
        found = read(path)
        passed, material = build(found, reply)
        if passed:
            return 0
        verdict = haiku_judge.judge(SYSTEM, material, 30)
        # the session went on while Haiku judged, so the verdict can be out of date
        if verdict != "OK" and read(path) != found:
            return 0
    except Exception as e:
        reason = haiku_judge.describe(e)
    else:
        if verdict == "OK":
            return 0
        subject = verdict[2:].lstrip(" :：").partition("\n")[0][:SUBJECT_LIMIT]
        sys.stderr.write(SEND_BACK.format(subject=subject))
        return 2
    note = f"design-gate: 設計の相談の検査ができなかった ({reason})。返答はそのまま通した。"
    sys.stdout.write(json.dumps({"systemMessage": note}, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
