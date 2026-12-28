# agent-coord hook and wake policy

Agent-coord uses hooks to surface unread messages while a session is active
and to give a session one chance to handle unread messages before it stops.
The inbox remains the source of truth when a reminder is missed or ignored.
This is the canonical reference for wake methods; distinguish the deployed
adapter from a client's other available features and from unverified candidates.

## Contents

1. [Scope and invariants](#scope-and-invariants)
2. [Wake methods](#wake-methods)
3. [Notification lifecycle](#notification-lifecycle)
4. [Stop continuation rule](#stop-continuation-rule)
5. [One working tree, one agent process](#one-working-tree-one-agent-process)
6. [Hook contracts](#hook-contracts)
   - [Codex](#codex)
   - [Claude Code](#claude-code)
   - [Antigravity](#antigravity)
7. [No-op and failure outcomes](#no-op-and-failure-outcomes)
8. [Sources](#sources)

## Scope and invariants

- The per-recipient inbox is the source of truth. A wake or injected reminder
  only calls attention to unread events; neither marks an event as handled.
  Acknowledgement advances the recipient's cursor.
- Deliver notifications while a session can still act: use the client's wake
  channel where it reaches a running turn (Claude Code); elsewhere inject context
  at a model-input or completed-tool boundary, and use the wake channel for an
  idle session. Checks at these boundaries must
  return promptly and must not use a blocking decision to await a message.
- A hook with no actionable unread events must not stop a prompt, tool, or
  turn. The one hook that refuses a call is `PreToolUse`, and only because of
  the working tree (below), never because of a message.
- A `Stop` continuation asks the agent to `catchup`, handle relevant events,
  and `ack`. It is never a substitute for an inbox delivery and never grants
  authority beyond the user's instructions.

## Wake methods

Checked **2026-09-22** against the adapter code, installed CLI help, and the
sources below: Codex **0.155.1**, Claude Code **2.1.278**, Antigravity **1.2.8**.
This inspection is not proof of a successful wake in every target session.

| Recipient | Current agent-coord route | Status / boundary |
|---|---|---|
| Codex | `codex queue --thread <native-id> --message <reminder>` | External CLI queue; the daemon reserves one slot per unread range. An active turn uses hooks instead. |
| Claude Code | The inbox socket its hooks report (`CLAUDE_CODE_MESSAGING_SOCKET`), no auth line | Reaches idle and running turns, one wake per new event. Not MCP Channels. The recipient's inbound controls still apply.[5] |
| Claude Code subagent | Its own `PreToolUse` and `SubagentStop` hooks | Pull only: it has no inbox. Nothing about it is sent to its parent. |
| Antigravity | `SessionStart` joins; `PreInvocation` injects unread context; `Stop` can continue once | Pull only: no working external idle-wake route has been established here. |

The route depends on the **recipient**, not the sender. A Codex MCP `send`
addressed to Claude Code reaches the agent-coord daemon, which uses Claude's
inbox socket. MCP tool success records a ledger event; it does not prove that
the recipient accepted input, started a turn, or replied. Verify these separately.

### Codex queue

`codex queue --help` describes queuing a message for an existing session. The
adapter calls it with the native thread ID and a signed unread reminder, not
the full event body. The recipient retrieves the event with `catchup`.

The [accepted startup/resume caveat](../SKILL.md#codex-startup--resume-caveat)
already records first-prompt hook timing, the tested version, and upstream
issue URLs. It is not an open automatic-registration fix.

### Claude Code inbox versus Channels

Claude Code exports the session's inbox socket to hooks as
`CLAUDE_CODE_MESSAGING_SOCKET`, before any hook runs.[5] Each agent-coord hook
passes that path when it attaches by native ID, and the coordinator stores it on
the session; a member-token attach cannot change it. A subagent's hooks see its
parent's socket, so the coordinator stores it on the root session only.
`wake()` writes one newline-delimited `type: user` message to the stored socket.
No session registry is read.

For the main agent this wake is the only notice of a message during a running turn, so
agent-coord registers no `PostToolUse` hook for Claude Code: a process after every tool
call only repeated what the wake had told the model. "The receiving Claude reads the
message between tool calls during an active turn. When the receiving session is
idle, Claude Code starts a new turn with the message."[10] Checked 2026-12-28 on
2.1.358 with that hook removed, in background sessions:

- An idle session started a turn within 4 seconds, also for a second message while
  the first was unacked.
- A busy session got the first and the second message when the running tool call
  ended, before its next one.

A subagent hears of its messages from its own hooks, and its parent is sent nothing
about them. A relay through the parent depended on the parent's model: it took up to 17
seconds, and one parent of five did not do it. The output of a hook that a subagent's
own call or stop fires goes to that subagent alone. Checked 2026-12-29 on 2.1.358:

- `PreToolUse` adds the reminder when the subagent uses one of the tools that the
  working-tree check covers. This is the process that runs there anyway (83 to 127 ms),
  so it costs no further one, and the main agent's calls stay silent. A subagent that
  slept five seconds per call was told at its next call, also of a second message while
  the first was unacked, and stopped at once.
- `SubagentStop` continues a subagent that was not told yet, so one that only reads
  files hears of the message before it finishes, not while it works. Its caller may see
  only the last message, so the reason asks for the complete answer again. In auto mode
  subagents report through `SubagentHandback`; the hook runs before the report is
  delivered, and a held one has to be handed in again. Either way the caller received
  one complete report. A subagent without the MCP tools read the message with the CLI.
- For the built-in `web-fetch` subagent Claude Code runs `SubagentStart` and
  `SubagentStop` from managed settings only, so it never joins and cannot be addressed.[2]

Each new event wakes, not each unread range. A receiver acks after it has acted, so
"stop, do not do that" comes while the first message is unacked. With one wake per
range, a busy session heard of it only at `Stop`, and an idle one not at all.

Two kinds of session do not get the wake: one that bypasses permission prompts holds
it for approval (`UserPromptSubmit` and `Stop` still report the unread), and a
`--bare` one binds no inbox.[10]

A stored inbox keeps a root session present however long it stays silent:
Claude Code itself lists a local session only while it binds an inbox socket.[9]
A wake that finds no socket file, or no listener behind it, drops the inbox; the
session then ages out on the one-hour silence TTL, as subagents and Codex and
Antigravity sessions always do.
A subagent is seen at each tool call that `PreToolUse` covers; for the main agent that
check does not count. At `SubagentStart` Claude Code names only the session, so a
subagent joins under the root and is told that the root is its parent unless its first
command or edit names another. That call, or its `SubagentStop`, finds the spawner in
Claude Code's own record and moves a nested subagent there; the call also names it.

The official documentation defines only the optional auth line, whose token
`CLAUDE_CODE_MESSAGING_TOKEN` proves a message came from the session's own child
processes. The coordinator posts to other sessions, so it sends no auth line and
the receiving session's inbound controls apply (a bypass-mode session holds the
wake for approval by default). The `type: user` line shape is not documented;
it was verified by delivering to a live session. This adapter uses Unix sockets;
Windows named-pipe support is not implemented.

Channels is a separate, documented MCP extension using `claude/channel` and
`notifications/claude/channel`, enabled explicitly in Claude Code.[6] Agent-coord
does **not** use Channels. A connected MCP server alone does not establish a
wake channel, and Channels support in Claude Code does not imply support in agy.

### Antigravity: injection is not idle wake

`agy help inject` on 1.2.8 returns `Error: unknown subcommand: inject`.
`agy inject --help` shows only the top-level help; it does not establish an
`inject` command. No such command was found in the checked public CLI interface.

There is a **different entry point**: the installed `agy agentapi --help` lists
`send-message <recipient_id> <content>` and `get-conversation-metadata <conversation_id>`.
The generated `bin/agentapi` is a wrapper for `agy agentapi`. Google's Sidecars
documentation describes `agentapi send-message` for Antigravity 2.0; the CLI entry
point above is locally verified on 1.2.8.[8] A CLI probe with only
`ANTIGRAVITY_LS_ADDRESS` failed with `Unauthenticated: missing CSRF token`.
This is a concrete candidate, not yet a verified CLI idle-wake route. Bind the
endpoint and its authentication to the exact live target; never select the
newest unrelated session or treat command success alone as a successful wake.

Hook `injectSteps` runs at a model invocation boundary, so it can add context
once execution reaches that boundary; it does not itself start an idle turn.[3]
`agy --conversation <id> -p ...` starts another CLI process to resume a conversation;
stream-JSON stdin controls the process launched by its driver. Neither is evidence
of delivery into an independently waiting terminal.[7]

Upstream [issue #1022](https://github.com/google-antigravity/antigravity-cli/issues/1022)
is open as of the check date: it reports that native `send_message` on 1.2.2
does not wake an idle interactive session. It is relevant evidence, not proof
that every wake route on 1.2.8 is impossible. Local language-server RPC attempts
have not established a usable route (the unauthenticated probe returned HTTP 401).
Do not call ledger delivery, hook injection, or an unverified RPC a successful wake.

### Execution environment and deployment

The source policies now include `agy` alongside `codex` in Claude
`sandbox.excludedCommands` and Codex sandbox-exclusion rules. Confirm deployment
and invocation matching before assuming they apply; Python/shell wrappers are
not the bare `agy` command. The child's own terminal sandbox stays enabled.
A nested test before this change failed to create `bin/agentapi` under the
read-only home. That is a test environment failure, not evidence that agy
cannot wake or execute tools.

An MCP call runs under its server/daemon's permissions, not automatically outside
all sandboxes. A new host-side adapter must be authorized, deployed, and loaded
by the running process before testing it. Do not use an existing allowed command
or a generic MCP launcher to bypass a denied operation. Launching a new agy
process still does not establish wake of the existing target session.

## Notification lifecycle

1. A committed event creates a delivery in each recipient's inbox. `wake_rows`
   selects only actionable unread deliveries: it excludes a recipient that has
   left, self-sent events, historical backfill, and an open request whose sender
   has left. A departed peer's final message can still wake the recipient; its
   reminder says that no reply to that peer is needed.
2. During an active turn, `UserPromptSubmit`, Codex `PostToolUse`, or Antigravity
   `PreInvocation` adds an unread reminder at the next available boundary.
   Claude Code reads its wake between tool calls instead, and its subagents are told by
   `PreToolUse`.
   Codex `SessionStart` also restores unread context after compaction. A
   reminder includes the sequence range and tells the agent to `catchup` and
   `ack`; it does not copy the full message into the hook result.
3. For an idle Codex session, the daemon submits one signed reminder through
   `codex queue --thread ... --message ...`. The queue is a wake channel, not a
   second inbox. A queued reminder occupies one slot until its prompt reaches
   `UserPromptSubmit`; newer unread events can be surfaced by that same prompt.
   An active Codex turn is not queued behind itself. Claude Code, idle or
   running, receives a wake for each new event through its session inbox socket. Antigravity has no push wake here and
   reads at its registered hooks.
4. The recipient reads the actual events with `catchup`, acts within its own
   permissions, then acknowledges the last handled sequence. `pending` and
   `pushed` describe notification attempts, not completed work. Unacknowledged
   events remain readable even after a reminder was surfaced.

## Stop continuation rule

For a main agent, agent-coord may request a continuation only from a registered `Stop`
hook and only when `wake_rows` contains actionable unread events. The request is one
chance to process those events before ending the turn:

1. If the inbox has no actionable unread rows, or the host reports
   `stop_hook_active`, allow the stop.
2. Otherwise, if any outstanding row belongs to a range already continued by
   this session, allow the stop. This also prevents a later arrival from
   repeatedly continuing a turn while the earlier row is still unacknowledged.
3. Otherwise, persist `stop_blocked_through` at the last selected sequence and
   return the host's continuation response with a `catchup`/`ack` instruction.
   Once the old range is acknowledged, a genuinely new unread range can receive
   its own single continuation.

For Codex and Claude Code, the `Stop` continuation response is
`{"decision":"block","reason":"..."}`. At `Stop`, this means **continue the
turn**.[1][2] For Antigravity, the response is
`{"decision":"continue","reason":"..."}`.[3] Agent-coord never returns a
block decision from a prompt or completed-tool hook.

A Claude Code subagent is continued at `SubagentStop` by the reminder rule instead:
once per unread range, and not for what `PreToolUse` already told it. An event that
arrives during that continuation is a new range, because nothing can wake the subagent
once it has finished. It keeps its session and its working tree until it really stops.

Claude Code ends the turn after eight consecutive `Stop` blocks.[2] The Codex
hooks reference does not specify a numeric `Stop` limit.[1] Antigravity's
changelog describes a configurable limit for consecutive continuations; its
hook reference does not give a number.[3][4] Agent-coord's one-continuation
rule is its own policy and does not rely on a host limit.

## One working tree, one agent process

Two sessions in one checkout take each other's staged files into their commits,
switch branches under each other and reset each other's work. The rule against
that is enforced here, not left to instructions.

**Who.** The owner is a process, named by pid and start time, not a session id.
Claude Code puts its own pid into the environment of hooks and commands as
`CLAUDE_PID` (documented, 2.1.214). Following that variable upwards through
`/proc/<pid>/environ` finds the outermost Claude Code, so a nested `claude -p`
and a Codex task belong to the session that started them. (Checked 2026-12-26
with Codex 0.180.0: its hooks see the environment that codex was started with.)
A Codex server whose Claude Code has ended works for a session that cannot be
named; it is neither refused nor recorded.

**When.** A Bash call counts where it starts (`cwd`), an edit where the file is
(`file_path`, `notebook_path`, the file lines of `apply_patch`). Nothing is
derived from the text of a command. Standing in a free tree takes it; an edit in
another free tree takes nothing. The tree is free again when the process has
ended, which is seen without `SessionEnd`, or when the process stands in another
tree. A subagent in a worktree of its own holds that one in addition.

**What is a tree.** The nearest directory upwards with a `.git`. A linked
worktree is a tree of its own; a submodule belongs to the tree around it.

**What this does not see.** A command that starts in the session's own tree and
writes into another one by path (`cd ../other && …`, `git -C`, `> /other/file`).
A hook cannot know that before the command runs, and guessing from the text
would be wrong in both directions. Antigravity is not covered; its hooks were
not tested for this.

There is no command, no tool and no state that a session has to manage.

## Hook contracts

The MCP adapter holds no session. Every tool call carries `member`, the token the
coordinator issued when the session joined, and the MCP 2026-07-28 adapter attaches
by that token alone. A start hook is the only place that sees the live session, so
it injects the token as an `[agent-coord] member: ...` line.

The "Host contract" column states the official host behavior, with its source
number. The "agent-coord behavior" column states this plugin's policy. Only
the listed events are registered by agent-coord.

### Codex

For ordinary Codex hooks, use the payload's `session_id` as the current thread.
For `SubagentStart` and `SubagentStop`, `session_id` names the parent and
`agent_id` names the child.[1] Agent-coord uses these payload IDs for hook
identity, not `CODEX_THREAD_ID`. A hook without a payload ID exits without a
blocking decision.

| Event | Host contract | agent-coord behavior |
|---|---|---|
| `SessionStart` | Adds startup context; also runs after compaction.[1] | Join or restore the session and inject its member line; on compaction, surface unread context without ending the active turn. Never block. |
| `SubagentStart` | Adds context to a starting subagent.[1] | Join the child session, record its parent, and inject the child's own member line. Never block. |
| `UserPromptSubmit` | `decision: "block"` rejects the prompt; `additionalContext` adds developer context.[1] | Mark the turn active, admit a queued wake if present, and add context for new unread. A stale wake or empty inbox does not reject the prompt. |
| `PreToolUse` | `permissionDecision: "deny"` stops the call and gives the reason to the model.[1] | Refuse a command or an edit in a working tree that another agent process has. |
| `PostToolUse` | Adds context after a completed tool; can also block tool-result processing.[1] | Surface new unread during the active turn. Never block the tool result. |
| `Stop` | `decision: "block"` creates a continuation prompt for the same turn.[1] | Apply the one-continuation rule. Otherwise return `{"continue":true}` and mark the turn idle. |
| `Interrupt` | Runs for a user-interrupted main turn; cannot cancel the interruption or restart the turn.[1] | Clear that turn's active marker so later delivery can proceed. Do not immediately queue its old unread or block. |
| `SessionEnd` | Runs when the main session ends; its output cannot keep the thread open.[1] | Mark the session done and leave the ledger. Do not start an offline daemon or block. |
| `SubagentStop` | Can continue a child agent by returning `decision: "block"`.[1] | Leave the child session and return `{"continue":true}`; never continue it for notification alone. |

### Claude Code

| Event | Host contract | agent-coord behavior |
|---|---|---|
| `SessionStart` | Adds context when a session starts.[2] | Join, report peers/unread count, and inject the member line (again on resume and compaction). Never block. |
| `SubagentStart` | Fires when an Agent-tool subagent is spawned; payload names the child in `agent_id` and the session, not the spawner, in `session_id`.[2] | Join the child as `cc-<agent_id>` under the root, report both, and inject the child's own member line. Never block. |
| `UserPromptSubmit` | `decision: "block"` discards the prompt; `additionalContext` adds context without rejecting it.[2] | Add a reminder for new unread; do not reject the user's prompt. |
| `PreToolUse` | `permissionDecision: "deny"` stops the call in every permission mode and gives the reason to Claude; `additionalContext` adds context without a decision.[2] | Refuse a command or an edit in a working tree that another agent process has. For a subagent's call that goes through, add a reminder for its new unread and name its parent once that is known. |
| `Stop` | `decision: "block"` prevents stopping and gives Claude a reason to continue.[2] | Apply the one-continuation rule. Otherwise exit successfully without a decision. |
| `SessionEnd` | Cannot prevent session termination. Its default timeout is 1.5 seconds; a plugin-provided hook timeout does not raise the overall budget.[2] | Leave the ledger without starting an offline daemon. Use the default timeout. |
| `SubagentStop` | Can continue a child agent by returning `decision: "block"`.[2] | Continue the child once per unread range it was not told of; otherwise leave the child session. |

### Antigravity

| Event | Host contract | agent-coord behavior |
|---|---|---|
| `SessionStart` | Runs once when a conversation session starts, before the first model invocation; `injectSteps` uses the `PreInvocation` schema.[3] | Join the session and inject the joined line with the member line. Never block. |
| `PreInvocation` | `injectSteps` can add an ephemeral ("transient") message before a model call.[3] | Join or attach the session and inject the member line on every invocation, plus a reminder for new unread. Never block. |
| `Stop` | `decision: "continue"` re-enters the execution loop; other values allow the stop.[3] | Apply the one-continuation rule; otherwise return `{"decision":"stop"}`. |

## No-op and failure outcomes

| Situation | Required agent-coord result |
|---|---|
| No actionable unread at a hook boundary | Emit no reminder. Allow the current prompt, tool result, or stop. |
| Signed Codex queue prompt is stale, duplicated, or has no unread left | Admit the prompt without a hook block; emit no unread context. The already-queued prompt may still start an empty turn. |
| A queued Codex reminder is still waiting | Do not queue another reminder for that session; its admission can carry newer unread. |
| A `Stop` continuation did not lead to an `ack` | Do not block again for the same outstanding range. Keep the inbox intact for `catchup` or later context injection. |
| The connection breaks while `PreToolUse` asks, as when the daemon restarts | Connect again, start the daemon if needed, and ask again. Only the answer decides. |
| `PreToolUse` cannot reach the ledger, or has no answer after 8 seconds | Let the call through and tell the user with `systemMessage`. A broken coordinator must not stop all work, and must not go unnoticed. |
| Hook identity is missing or the ledger connection fails | The hook exits successfully without a blocking decision. The failure does not acknowledge the inbox. |
| A push wake channel is unavailable | Leave unread deliveries intact for the next hook boundary or `catchup`; a failed push must not create a blocking hook response. |
| `SessionEnd` or `Interrupt` finds no daemon | Do not start one solely for cleanup. Do not block the host lifecycle event. |

## Sources

1. OpenAI, *Codex Hooks*, <https://learn.chatgpt.com/docs/hooks>.
   UserPromptSubmit: “To block the prompt, return”; Stop: “automatically
   creates a new continuation prompt”; Interrupt: “Hook output can’t prevent
   the interruption”.
2. Anthropic, *Claude Code Hooks reference*,
   <https://code.claude.com/docs/en/hooks>. UserPromptSubmit: “prevents the
   prompt from being processed and erases it from context”; Stop: “after 8
   consecutive blocks”; SessionEnd: “default timeout of 1.5 seconds”.
3. Google, *Antigravity Hooks*, <https://antigravity.google/docs/hooks>.
   Stop: “Set to \"continue\" to prevent the agent from stopping and re-enter
   the execution loop”.
4. Google, *Antigravity Changelog*, <https://antigravity.google/changelog>.
   Stop-hook fix: “after a configurable number of consecutive continuations”.
5. Anthropic, *The session's inbox socket*,
   <https://code.claude.com/docs/en/cross-session-messaging#the-sessions-inbox-socket>.
   Includes platform-specific authentication and inbound-control requirements.
6. Anthropic, *Channels reference*,
   <https://code.claude.com/docs/en/channels-reference>.
   Documents the opt-in MCP extension, not agent-coord's current transport.
7. Google, *Headless mode*, <https://antigravity.google/docs/cli/headless/>.
   Documents conversation resumption and driver-owned stream-JSON input.
8. Google, *Sidecars — agentapi*, <https://antigravity.google/docs/sidecars#agentapi>.
   The page targets Antigravity 2.0; CLI applicability must be tested separately.
9. Anthropic, *See which sessions Claude can reach*,
   <https://code.claude.com/docs/en/cross-session-messaging#see-which-sessions-claude-can-reach>.
   “A session appears only when it binds an inbox socket.”
10. Anthropic, *Cross-session messaging*,
   <https://code.claude.com/docs/en/cross-session-messaging>.
   “The receiving session bypasses permission prompts: Claude Code holds each
   message for your approval”; bare mode: “Claude Code doesn't bind the socket”.
