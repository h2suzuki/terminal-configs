---
name: auto-mode-denial-recovery
description: After the auto mode classifier blocks an action, pick a recovery that works — approve it on the "Recently blocked" tab of /permissions, state the intent in the next message, run it by hand with `!`, add a narrow allow rule or an autoMode entry, or skip it. Broad allow rules do not help, because auto mode drops them.
when_to_use: TRIGGER when auto mode で a tool call is denied / blocked by the classifier, or about to tell the user how to get past such a denial ("settings.json に permission を足せば通る" / "設定では通らない" etc). SKIP for a non-auto permission mode, and for a denial that comes from a hook or a deny rule.
---

# Auto-Mode Denial Recovery

auto mode の classifier が止めた操作を、 どう進めるかの手順。 止められた操作を、 別の道具・script・wrapper・subagent で代わりに行わない。

## Process

1. **誰が止めたかを見る** — denial message が hook か deny rule のものなら、 この skill は使わない。
2. **無くても進められるか** — 進められるなら skip し、 残りを終えてから、 止められた操作を報告する。
3. **必要なら、 下の表から 1 つ選んで user に頼む** — 選択肢を並べて選ばせず、 場面に合う 1 つを理由と一緒に示す。

| 場面 | 頼むこと |
|---|---|
| 今回だけ必要 | `/permissions` の **Recently blocked** tab で `r` を押す。 承認と再試行が起きる。 rule は増えず、 再試行はもう一度判定されるので、 また止まることがある |
| 意図が伝わっていなかった | 次の発言で、 何を・どこに行うかと、 危険に見える部分を具体的に書いてもらう |
| user が自分で実行できる | `! <command>` を入力してもらう (出力は会話に入る) |
| 決まった command を何度も使う | 範囲の狭い allow rule を足してもらう |
| 信頼する送信先や repo が止められる | `autoMode.environment` に足してもらう。 soft block の例外は `autoMode.allow` |

## Rules

### 設定が効く範囲を正しく伝える

判定は決まった順に進み、 最初に当てはまった段で決まる。

1. allow / ask / deny rule に当てはまる → その場で決まり、 classifier は見ない。 例外は、 保護された path への書込みと、 command ごとの許可 domain を付けた shell command
2. 読み取りと、 作業 dir の中の編集 → 自動で許可
3. それ以外 → classifier

- **狭い allow rule は効く** — `Bash(npm test)` など。
- **広い allow rule は auto mode に入る時に外される** — `Bash(*)`、 `Bash(python*)` のような interpreter の wildcard、 `Bash(timeout *)` のような wrapper だけの rule、 package manager の run、 `Agent`、 `Monitor`。 これらを足すように勧めない。
- **`autoMode` は project の settings では読まれない** — 読まれるのは `~/.claude/settings.json`、 managed settings、 `--settings`。

### 設定を自分で書き換えない

どの設定を足すかは user が決める。 止められた操作を通すために、 Claude が settings を編集しない。

### 繰り返し止められたら原因を変える

3 回続くか、 合計 20 回になると、 auto mode は止まって確認の prompt に戻る。 同じ送信先で続くなら、 classifier に背景が足りない。 言い換えて試し続けず、 `autoMode.environment` を勧める。

## Sources

2026-12-29 に確認。

- <https://code.claude.com/docs/en/permission-modes> — How the classifier evaluates actions / When auto mode falls back
- <https://code.claude.com/docs/en/auto-mode-config> — Review denials / Where the classifier reads configuration

## Related

- `sandbox-host-recovery` — sandbox や権限の error で失敗した時の手順。 classifier の拒否とは別に扱う
- `verify-before-claim` — denial message の案内を、 そのまま事実として伝えない
