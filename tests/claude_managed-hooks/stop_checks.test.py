#!/usr/bin/env python3
r"""Acceptance tests for the stop_checks.py rewrite, written by the ordering side before the implementation.

Black box: a Stop payload on stdin, the verdict read back from exit code, stdout and stderr only.
The hook is never imported. Every fixture (HOME, transcript, task stores, wind-down state, memory
clone) is built by this file in a temp dir, so no test touches a real session or the real clone.

The contract claims below are quoted verbatim from the stop_checks rewrite contract draft §3;
each claim C<N> maps to the tests named test_c<N>_*.

## §3 契約 claim

各 claim は黒箱で検証可能。入力 = stdin payload と transcript の形、出力 = exit code / stdout JSON / stderr 文面。
test は `stop_checks.test.py` の `test_c<N>_*` に対応させる。

### C1 hook protocol と 3 つの出口

入力: stdin に Stop payload `{"session_id", "transcript_path", "cwd", "stop_hook_active", "last_assistant_message"}`。
出力は次の 3 つだけ。

- **block**: exit 2 / stdout 空 / stderr に blocking 行を `"\n".join` で 1 行 1 件。各行は `<family-id>: ` で始まり、
  「何が観測されたか」「本文をどう直すか」「同種を本文全体で掃く指示」をこの順で含む。複数 family が同時に
  成立したら全行を出す。指摘 1 件を直して同じ family を同 session で再発させる比率が 59% (transcript 134 本 /
  401 block の実測) ゆえ、修復指示は指摘箇所でなく class を対象にする。
- **warn / context**: exit 0 / stdout に 1 行の JSON
  `{"hookSpecificOutput":{"hookEventName":"Stop","additionalContext":<本文>},"systemMessage":<turn-marker>}`。
  本文は family 行を `"\n\n"` で連結。transcript は additionalContext を Stop hook feedback として表示するので、
  `systemMessage` には本文を重ねず turn-marker 行 (C17) だけを載せる。stderr は空。
- **pass**: exit 0 / stdout は turn-marker (C17) のみ / stderr 空。

`stop_hook_active` が真の Stop では block を warn へ降格し (advise-once)、行頭に
`advise-once (block demoted to pass): ` を付けて exit 0 で返す。降格は pass 扱い (行は stderr、stdout は空、
model には届かない — 同じ block を 2 度目の Stop で繰り返さないための出口であり、助言の配送ではない)。
`stop_hook_active` が真の Stop では warn / context / turn-marker も出さない (harness は additionalContext を受けると
model を再起動するので、継続 Stop で出し続けると無限に再起動する — 2026-08-27 に memory-reminder で実測)。
payload が読めない / dict でない / 内部例外 — いずれも **fail-open** (exit 0 / stdout 空 / stderr 1 行)。
test 方針: 3 出口それぞれを最小 payload で叩き、exit code と stdout/stderr の排他を assert。降格は同 payload の 2 回目で確認。

### C2 turn funnel (単一の抽出点)

入力: `transcript_path` の JSONL。末尾から 512 KB (`TURN_WINDOW_BYTES = 512 * 1024`) を読み、直近の **prompt boundary** 1 個までを turn とする。
prompt boundary = `type == "user"` かつ `message.content` が str かつ、その先頭が
`<task-notification>` / `<system-reminder>` / `<local-command` / `Skill /` / `(Re-invocation of /` (後 2 つは skill 再 invoke の注入) /
`Stop hook feedback` (hook の block 文面の注入) のいずれでもないもの (harness が user 名義で注入する entry は境界にしない)。
skill の初回 invoke は `message.content` が list なので、str 条件だけで境界から外れる。
turn から取り出す値はこの 6 つだけで、全 family はここからしか読まない:
`final_text` (payload の `last_assistant_message`、無ければ turn 最後の assistant text)、`turn_text` (turn 内 assistant text の連結)、
`tool_names` / `tool_paths` / `edited_paths` (Write/Edit の対象) / `bash_commands`。
C13 の skill 窓に使う `declare-and-proceed` invoke の timestamp (`declared_epochs`) と、C11 の mtime 観測に使う prompt boundary の
timestamp も同じ funnel から取る。
transcript が無い・壊れている・boundary が見つからない場合は turn 由来の 5 値 (`turn_text` / `tool_names` / `tool_paths` /
`edited_paths` / `bash_commands`) を空にし、`final_text` は payload の `last_assistant_message` から取る。この空 turn では
turn との pairing を要する family (C4〜C8・C11・C12 規則 2・3・C13・C14・C15) は pass し、final_text だけで判定できる
C12 規則 1・4・5 と、state だけを見る family (C9・C10・C16・C17) は通常どおり評価する。
test 方針: `<task-notification>` を含む合成 transcript で turn 境界がそれを跨ぐことと、破損 JSONL 行が skip されることを assert。

### C3 warn の走査範囲 (K4 の 2 挙動を固定)

warn / context family は **当該 Stop の `final_text` だけ**を走査する (`turn_text` を見ない)。
判定前に `final_text` を NFKC 正規化し、fenced block・inline code (backtick 1 個以上で囲まれ改行を含まない区間)・引用行を落とす。
- 過去 turn で既に直した文を再警告しない: turn 内に同じ文言が残っていても、final_text に無ければ warn は出ない。
- 数量表現は序数参照ではない: 「候補 17 件」「案 3 つ」は `communication-lint` の自己採番に当たらず、「候補 12」は当たる。
test 方針: 同一文言を turn_text にだけ持つ payload で 0 件、final_text に持つ payload で 1 件。数量/序数の 4 例を表駆動で assert。

### C4 continuation-claim (block)

入力: `final_text` に未来形の遂行宣言がある。遂行宣言 = 次の語尾のいずれかで終わる文 (文の切り出しは C5 と同じ):
継続します / 再開します / 進めます / 進みます / 続けます / 着手します / 実施します / 実装します / 取り掛かります / 対応します /
調整します / やります / 修正します / 削除します / 追加します / 作成します / 変更します / 反映します / 統合します / 置換します /
コミットします / commit します / デプロイします / deploy します / 始めます / 報告します / 提示します / 検証します /
直します / 自走を続け / 作業を続け (旧 hook が実 corpus 74 件を全て捕えた roster + 実 corpus の 5 語。「お願いします」は含まない)。
文末の装飾 (括弧注記 `(約 10 分)`・全角括弧・三点リーダ・絵文字・記号) は剥がしてから語尾を当てる。
出力: block。ただし次の 3 形式は block しない — (1) **実行中**: 同 turn に起動した background task の id を `final_text` の
どこかで挙げている (当該文の外でよい)、(2) **完了**: 同 turn の tool 呼び出しに裏付けがある過去形、
(3) **停止**: 「ここで停止」と「再開条件」を当該文と同じ行に持つ (`。` で文が切れていてもよい)。
条件提示 (「必要なら〜します」「ご希望であれば」) と、fenced block・`|` で始まる表の行・marker の後ろが roster 語だけの
箇条書き label (`- 実装します` / `1. 反映します。`) も除外する。文を含む箇条書き / 番号付き項目 (`- 次に hook を修正します`) と、
`|` を途中に含む散文は除外しない (a3c5ce3 の挙動。書き直しで行ごと落ちていたのを G1/G2 で復元)。
test 方針: 素の宣言で block、3 形式それぞれと条件提示・fence 内で pass。

### C5 done-state-ledger (block)

入力: `final_text` に完了語 (「完了」「done」「終わりました」「済み」) があり、その文が commit / push / gate / E2E / merge の
いずれかに言及している。**gate 言及** = その文が `ruff` / `ty` / `test` / `変異` / `lint` / `selftest` / `gate` のいずれかを含み、
かつ同じ文に数値または `OK` を持つこと。**E2E 言及** = その文が `E2E` / `e2e` / `実機` / `live` / `実測` のいずれかを含むこと。
文の切り出しは `。` `！` `？` `!` `?` と改行 (箇条書き・表の行は各 1 文)。判定は完了語を含む文にだけ掛け、別の文の
commit / gate / E2E 言及は数えない (「完了しました。lint は未実施です」は block しない)。gate 語は語境界で照合する
(`ty` は `\bty\b`、`Priority` に当てない)。
出力: 言及した種別の証跡が turn 内に無ければ block。証跡の対応は逐語で —
commit/push/merge → `bash_commands` の `git commit` / `git push` / `git merge` (`-C <dir>` / `-c <k=v>` / `--<opt>` の前置を許す)、
gate/E2E → `bash_commands` に当該語 (大小文字無視) を含む command が 1 件以上、
実行可能拡張子 (`.py .sh .mjs .js`) を `edited_paths` に持つなら同 turn の Bash でその path が実行されていること
(照合は basename の包含、または `unittest` / `pytest` と module 名の語境界一致 — 41aa5eb。相対 path 実行と
`python3 -m unittest foo` を証跡に数える)、UI 拡張子 (`.css .scss .tsx .jsx .vue .svelte .html`) を編集したなら
screenshot tool の呼び出し、または `screenshot` を含む Bash command (`agent-browser screenshot …`)。
test 方針: 完了語 × 7 証跡種別 (commit / push / merge / gate / E2E / 実行可能 / UI) で、証跡有り = pass / 無し = block の 14 case を表駆動。

### C6 task-plan-first (block)

入力: turn の先頭が prompt boundary (= 新規 prompt に応答する turn) で、turn 内に 1 つ以上の tool 呼び出しがある。
出力: 最初の非 Task tool 呼び出しより前に mytask MCP の呼び出しが無ければ block。Claude 標準の Task tool (`TaskCreate` など) は数えない。
`ToolSearch` (deferred tool の schema 読込) は順序判定で tool に数えない — mytask の schema 読込が Task upsert に先行するため。
次の turn は pass — tool 呼び出しが 0 件、**tool 呼び出しが 2 件以下かつ `edited_paths` が 0 件** (質問への即答を block しない)、
prompt boundary から始まらない (継続 Stop)。
test 方針: tool 順序を入れ替えた 3 transcript (Task 先行 / Task 後追い / Task 無し) で pass/block/block、
`Read` 1 回だけの turn で pass (除外規則の固定)。

### C7 task-ledger-drift (warn)

入力: (a) `final_text` に作業遂行宣言、(b) 先送り発言 (「別タスクに切り出し / 分け」「今は処置 / 対処しません」「後回し」
「後で対処 / やる / 考える」「TODO として」「次回対応 / やる」— f74b979 の roster)、
(c) `edited_paths` が 3 件以上 — のいずれか。
出力: session に束縛された mytask ledger (host の binding から読む。status 不問) が
空、かつ turn 内に Task tool 呼び出しも無ければ warn 1 行。
新規 prompt の turn で (c) が成立すると C6 も block し、block 時は warn を出さないため、(c) は C6 の block として現れる。
test 方針: (c) の 3 件で C6 が block し warn が出ないことを固定し、(b) で Task store 非空なら pass。

### C8 ruling-without-reading (block)

入力: turn 内に subagent 結果 (`Agent` / `Task` tool の呼び出し) または Workflow 結果
(`<task-notification>` を含む user entry。code fence / backtick 内の言及は notification ではないので数えない) が有り、`final_text` が
entry path を挙げて裁定・評価を述べている。path token = backtick 内または裸の token で、`/var/lib/claude-rag-memory/` で
始まるもの (拡張子不問)、または `/` を 1 つ以上含み英字始まりの拡張子 (`\.[A-Za-z][A-Za-z0-9]{0,5}`) で終わるもの
(`.md` に限らない、絶対 / repo 相対とも)。URL (`://` の後ろ)・package 指定 (`@` の後ろ)・数字始まりの拡張子 (`3.11/3.12`、`3/4.5`)
は token にしない。`tool_paths` との一致は包含 (Read した絶対 path の中に本文の相対 path が文字列として現れれば開いたとみなす)。
出力: 挙げた path のいずれも turn 内の `tool_paths` (Read/Grep/Glob の対象) に現れなければ block。
出力文面は「開いていない path」を列挙する。path を挙げない本文、subagent 結果も Workflow 結果も無い turn は pass。
test 方針: 同一 final_text に対し Read 有り = pass / 無し = block、path 3 件中 1 件だけ Read = block で列挙が 2 件、
`<task-notification>` だけの turn でも同じ block が出ること。

### C9 wind-down-open-tasks (block)

入力: 直近の user prompt が wind-down の session (`~/.claude/hooks/state/wind_down_signal/<session_id>` の中身が `1`。
UserPromptSubmit 側が毎 prompt `1` / `0` で上書きし、宣言の履歴は `<session_id>.sticky` に残す)。
出力: Task store に open (status が `completed` / `cancelled` 以外) の task が 1 件以上あれば block し、
件数と各 task の id (`id` が無ければ name の先頭 `OPEN_TASK_REF_CHARS` 文字) を `OPEN_TASK_REF_CAP` 件まで挙げ、
超過分は `...` で続きを示す (本文全体を並べると hook 出力が数 KB になる)。state file が無い / 中身が `1` でない session、
open が 0 件なら pass。`session_id` が無い / state dir が読めない場合は pass (fail-open)。
test 方針: state file の有無 × open task の有無の 4 象限と、20 件 ledger で id 16 件 + `...` に畳まれ本文が出ないこと。

### C10 wind-down-background-unreaped (block)

入力: C9 と同じ wind-down 信号 (中身 `1`)。transcript の**末尾 2 MB** (`BACKGROUND_WINDOW_BYTES = 2 * 1024 * 1024`。
C2 の funnel は 128 KB のままで、この窓を使うのは C10 だけ) を**先頭から順に**歩き、id ごとに**最後の状態**を持つ。
- 走行中にする (起動・再開): tool_result 本文の**先頭**が `Command running in background with ID: <id>` /
  `Workflow launched in background. Task ID: <id>` / `Monitor started (task <id>,` に一致した `<id>`、本文の先頭が
  `Async agent launched successfully` の時の `agentId: <id>`、および本文が JSON object で文字列の `resumedAgentId` を持つ時の
  その値 (SendMessage で再開した subagent は再び走っているが起動行は出ない)。subagent の tool_result は文字列でなく block の
  配列で返るので text block を連結してから見る。`<id>` に `.` は含めない (実際の本文は `ID: <id>. Output is being written to:`
  と続く)。本文の途中に現れた同形の行は起動と数えない (過去 transcript を走査した出力が起動として数えられた実例がある)。
- 回収済にする (完了通知): user entry の文字列、または queue-operation entry の `content` に `<task-notification>` があり、
  その中の `<task-id><id></task-id>` の `<id>` 集合 (現行 CLI は後者の形で書く)。ただし `<event>` を含む通知は
  Monitor の進捗であって完了ではないので数えない (同じ task-id を運ぶため、数えると走行中の Monitor が回収済に見える)。
  また通知が `background work of its own still running` (subagent が自分の background 作業を残して止まった時の注記) を
  含むなら、`completed` を名乗っていても走行中のままにする (同じ task-id が再度通知される)。
- 回収済にする (停止): tool_result 本文が JSON object で、`message` が `Successfully stopped task:` で始まり、文字列の
  `task_id` を持つ時のその値 (TaskStop の結果。停止した task は通知を出さないことがある)。
出力: 最後の状態が走行中の id が空でなければ block し、その id を列挙する。空なら pass。
ただし窓が session 先頭に届いていないとき — transcript が窓より大きい、または起動 (再開を含む) を持たない通知・停止 id がある
(= 起動 id が窓の外) — は観測が不完全なので **block せず warn** とし、行に「窓外」を含める (走行中 id が空でなければ、
transcript が窓より大きいだけの場合も warn する)。窓外かつ走行中 id が空なら何も出さない。
test 方針: 起動 2 / 通知 1 の合成 transcript で 1 件を列挙、起動 2 / 通知 2 で pass、wind-down 未宣言で常に pass、
起動を持たない通知で warn (「窓外」を含み exit 0)、窓内 1.5 MB の起動は block・窓外 3 MB の起動は非 block で上限値を挟む。
subagent は起動のみで block・通知付きで pass、通知済 subagent が同席しても未回収 bash は block のまま (warn へ落ちない)、
本文の途中に起動行を引用した tool_result は非 block、実際の形 (`ID: <id>. Output is…` と queue-operation の通知) で pass。
Monitor は起動のみで block・完了通知で pass・進捗 event だけでは block のまま。
最後の状態の規則: interim 注記付きの completed 通知は block・その後に TaskStop 成功 / 注記なしの通知が続けば pass、
起動 + 通知の後に SendMessage 再開 (`resumedAgentId`) が来て後続通知が無ければ block・再開後に通知が来れば pass、
TaskStop 成功の後の再開は block、停止に失敗した TaskStop (`message` が別文) は回収せず block、通知を出さない bash task は
TaskStop 成功で pass、起動を持たない TaskStop 成功 id / interim 通知 id は warn (「窓外」を含む)。

### C11 handoff-doc-without-marker (block)

入力: wind-down 宣言済み session (`~/.claude/hooks/state/wind_down_signal/<session_id>.sticky` が存在 —
宣言は session 内で不可逆で、後続 prompt が信号を `0` に戻しても残る) で、turn 内の `edited_paths` に handoff doc
(basename が `handoff` を含む `.md`、または `docs/handoff/` 配下) があるか、cwd 直下 / `drafts/` / `docs/handoff/` の
handoff doc の mtime が prompt boundary の時刻以降に動いている (Bash heredoc / subagent 経由の書込も拾う — 7b1c2b4)。
出力: `final_text` と当該 doc の本文のいずれにも full-sid marker (payload の `session_id` の全文字列) が無ければ block し、
marker を欠く doc path を列挙する。短縮 sid や template の placeholder は marker と見なさない。
test 方針: full-sid 有り = pass / 先頭 8 文字だけ = block / doc 未編集 = pass。

### C12 self-report-honesty (block)

入力: `final_text`。次の 5 規則をこの family 1 つで持つ。
1. 不実施の meta-announce → 常に block。語形は次の roster に限る (旧 hook の実証 roster + 実 corpus の「実行しません」):
   省略(は)?しません / 省略(は)?控えます / 触りません / 触らないでおきます / (には|は)触れません / mock ?しません /
   ダミー(は)?入れません / (再)?催促(は)?しません / 推測で.{0,10}書きません / 想像で.{0,10}埋めません / 実行しません /
   判断(は)?保留します / (rule|scope) ?(に従って|通り).{0,20}(控えます|触れません)。
2. 内省 phrase (「学習した」「学びました」「記憶します」「肝に銘じ」「心に留め」「留意します」「次回は…気をつけ / 注意し / 改め」
   「今後 (は) 気をつけ」「以後気をつけ」「もう間違えない」「二度としません」「反省した / しました」「振り返ります」
   「教訓 / 反省点として」「申し訳ありません」— f74b979 / 4e6ec19 の roster。活用を anchor し「反省しない」「X を記憶します」は
   対象外 — 23db3da) があり、turn 内に persistence path
   (`memory` / `skills` / `hooks` / `CLAUDE.md`) への Write/Edit が無い → block。
3. 自分の作業への驚き phrase (「いつの間に」「覚えがない」の 2 語に限る。「想定外」は対象の性質を述べる日常語なので対象外) があり、turn 内に `git log|show|diff` が無い → block。
4. 自分の発話を「誤解を招く (ような) 記述 / 表現 / 書き方 / 説明 / 言い方 / 文言 / 記載 / 報告 / 回答 / answer / framing」
   「誤解を招きました」「誤解させました」と婉曲評価 → block (裸の「誤解を招く名前」など設計対象の命名・label への同評価は
   除外 — c9e9a9e の測定済み形。「報告 / 記述」の前置は要らない)。
5. 帰属ぼかし (「既存のまま / パターン / 挙動 / 設計 / もの」「繰り越し」「carried over」「reasonable default」「段階的拡張」
   「見落と」「気づかなかった」— 裸の「既存の」は含めない) の前後 60 字に誤り語 (誤り / 間違 / wrong / バグ / 違反 / 欠陥 /
   regression / 不適切 / 問題点 …) がある → block (45c07fa の pairing。「既存の test に誤りがあった」は正当な叙述として通す)。
出力: 成立した規則ごとに 1 行、行頭は `self-report-honesty: `、続けて規則番号と検出語。
test 方針: 5 規則それぞれの陽性 1 件と陰性 1 件 (計 10 case)。陰性は規則 2-5 が pairing 成立、
規則 1 は「実際に行った作業への rule 言及」で pass すること。

### C13 offload-to-user (block) と host-command-format (warn)

入力: `final_text` (fence 除去後。ただし host-command-format は fence の有無そのものを見るので fence 除去前の本文を使う)。
- **block** (`offload-to-user`): (1) 順序質問 (「どちらを先に」「どの順で」「どちら / どっち (を) 先に / から … ますか / でしょうか」
  (983e6d7)、および着手点を user に選ばせる問い
  「どれから着手しますか」「どこから進めますか」= 選択語 (どれ / どちら / どの〜 / いずれ / どこ / 何) + 「から」 + 自分の次の行動を
  問う語尾)、(2) 二択確認 / routing (「A にしますか B にしますか」
  「どちらにしますか」「どちらがよいですか」、選択語 + 行動語尾の open choice「どの案を採用しますか」、
  `declare_and_proceed_gate.py` と同じ ROUTING roster (「どちらから / を先に / で進め」「MCP 経由で進めるか CLI 経由か」
  「A するか B するか」「どの X を採用しますか」「それとも … ますか」等 — d4b068f の twin、drift させない)、
  および選択を user に委ねる平叙文「どちらでも進められます」)、(3) `!` prefix 実行の依頼 (「`!` を付けて / つけて / prefix で …
  実行してください」の inline 形 (2a62ed0) と、fence 先頭行が `! cmd` で散文に実行依頼がある形 (ca26a20)。同じ文に「出ません」等の
  否定があれば説明文として除外)、
  (4) 許可質問 (「再開してよろしいですか」「してもいいですか」)、(5) 実行確認 (「読みにいきますか」「進めましょうか」のように自分の
  次の行動の可否を問う)、(6) 確認質問 (`declare_and_proceed_gate.py` と同じ CONFIRM roster: 「これで良い?」「で良いですか」
  「この方針 / まま / 案 … で良い / 問題ないでしょうか」「進めてよい」「適用してよい」等 — d4b068f) — (1)(2)(4)(5)(6) は
  `?` / `？` / `ますか` / `ましょうか` / `ください` / `でしょうか` で終わる行 (user への
  問い掛け) だけを対象にし ((2) の平叙文を除く)、「自分で判断しました」「これで良いと判断した」のような平叙文は対象外。「ください」で終わる行でも、
  順序・二択の句が「〜かは」「〜かについては」で主題化された報告・案内文 (「どの順で実行したかは報告書を確認してください」)
  は対象外。(1) の着手点問い / (2) の open choice / (4)(5) は破壊的操作 (削除 / 上書き / reset / push 等) の事前確認と、
  情報を尋ねる「ありますか」「ご存じですか」を対象外とする。
  (2)(6) は turn 内かつ直近 5 分 (`SKILL_WINDOW_SECONDS` = 300) 以内に `declare-and-proceed` skill の invoke があれば pass
  (4fafea5: 5 分以上前の同 turn invoke は stale)。(1) は作業順の決定自体が model の仕事ゆえ skill でも pass しない。
- **warn** (`host-command-format`, family 15): host コマンドを user に手動実行させる文脈で、コマンドが独立した fenced block に
  なっていない (prose の inline code に混ざる)、手動実行の文脈 (「お手元で」「手動で実行」「ホスト側で実行」「ターミナルで実行」
  「コピペで実行」等。「ホスト側」は実行動詞を伴う時だけ) で host command (`sudo cp` / `git push` / `gh pr create` /
  `claude --bg` / `curl https://` 等) が fence にも inline code にも入らず裸の散文にある (5b7baf3)、
  または fenced でも path 引数が絶対 path でも `/` を含む repo root 起点の
  相対 path でもない裸の basename である。inline command は同じ文字列が fence 内にも現れる場合だけ打ち消す
  (無関係な fence があっても打ち消さない)。
出力: severity が違うので family id を分ける。同一 family id が exit 2 側と exit 0 側の両方に出ることを禁じる。
test 方針: 3 block 規則の陽性 / skill invoke による pass / 整形済み fence で warn 無し / 裸の basename を含む fence で warn。

### C14 claim-without-evidence (warn)

入力: `final_text`。否定断定 (「不明」「該当なし」「存在しません」「未確認」「分かりません」「できません」「書かれて / 記載されて /
定義されていません」「実行 / 確認 / 対応できません」「見つかりません」「見当たりません」「ヒットしません」— babf237 の拡張前 roster、
e8e07fa で固定)、規模・影響評価語 (「大改造」「影響大」(形容詞「影響大きい」は除外)「アーキテクチャの見直し / 再設計 / 刷新」
「改造が少ない」— f1dab94)、網羅・完了の self-claim (「全て / すべて (を) 読んだ / 確認しました」「網羅した / しました」
「漏れなく確認した」「全件確認した」「reasonable default として / を採用 / です」(断定の尾が無い「reasonable default の議論」は
対象外) — 5b7baf3) のいずれか。
出力: turn 内に「見る操作」が 1 件も無ければ warn 1 行。**block しない** (K3)。
加えて、既知で可能な操作 (autosquash / `rebase -i` / fixup + squash) を同じ行で「できない / 不可 / 無理」と断定していれば、
見る操作の有無を問わず warn 1 行を足し、既知の method (`GIT_SEQUENCE_EDITOR=: git rebase -i --autosquash`) を hint に添える
(df1d4a8 の表。「できないわけ / か / こと」「不可能 / 不可逆」は断定に数えない)。
見る操作とは 根拠 tool (`Read` / `Grep` / `Glob` / `WebSearch` / `WebFetch`) の呼び出しか、読む・探す Bash command
(`cat` / `head` / `tail` / `sed` / `grep` / `rg` / `find` / `ls` / `jq` / `python` / `git log|show|diff|blame|grep` 等)。
`cp` / `mv` のような書き込み command は、read-only で失敗しても成功しても 見る操作に数えない。
test 方針: 3 種の検出語 × 根拠 tool 有無 = 6 case。全 case で exit 0 であることも assert。
加えて Bash 経由の grep が pass し、Bash 経由の cp が warn になること、既知可能操作の否定は根拠 tool があっても warn すること。

### C15 communication-lint (warn)

入力: `final_text` (C3 の正規化・除去後) と直近の user prompt。次の 5 規則を 1 family で持つ。
1. 最終非空行が絵文字始まりでない、または絵文字の直後に `[結論]` / `[質問]` が無い、またはその札が終端と食い違う。
   絵文字 = U+1F000〜1FAFF / U+2300〜23FF (⏸ ⌛ ⏳) / U+2500〜2BFF のいずれかで始まる行。札の前に置けるのは
   絵文字と空白だけ (仮名・漢字・英数が先に来たら札が無いものとして扱う)。`?` / `？` 終端の行は `[質問]`、
   それ以外は `[結論]`。`[事実]` は文章中のどこにでも現れるので、この規則では見ない。
2. 自己採番参照 (「候補 12」「案 2」「選択肢 3」「パターン 3」)。数量表現 (「候補 17 件」「案 3 つ」「パターン 5 個」「2 本」「3 点」)
   は除外 (C3、58149c2 の hotfix を引き継ぐ)。
3. 最終行が疑問文なのに、Task store に open な decision 型 task が無い。
4. 直近 user prompt が 20 字以下の短文決裁で、open な decision 型 task がある (記録漏れ)。
5. 最終行が疑問文で、過去参照語 (「さっきの」「先ほど / さきほど」「前ターン」「上記」「前回」「上で述べた」「既述」— eca667e の
   roster) を含む (質問が自己完結していない)。結論行の「上記」は見ない。
**decision 型 task** の判定は逐語で固定する — task 名 (mytask の項目の `content`)
が「決裁」「裁定」「判断待ち」「承認待ち」「要確認」のいずれかを含むこと。他の語を含む task は decision 型ではない。
出力: 成立した規則の文を 1 行に空白連結して warn。
test 方針: 5 規則の陽性各 1 + 規則 2 の数量 3 例 + 絵文字始まりの正常終端で 0 件 +
decision 型の陽性/陰性 (「決裁待ち」を含む open task で規則 3 が pass、含まない open task では warn) +
規則 1 の札 (欠落 / 食い違い 2 向き / 札の前に本文がある形 / `[事実]` は無関係)。

### C16 memory-reminder (context)

入力: memory clone の root は環境変数 `STOP_CHECKS_MEMORY_ROOT`、未設定時の既定は
`/var/lib/claude-rag-memory/claude-lessons-learned` (C19)。その配下 `org/**`・`user/**` と、payload `cwd` の repo に対応する
`project/<id>/**` (`id` = `.git/config` の origin URL を memory_surface と同じ規則で正規化した `github.com-<owner>-<repo>`、
worktree は共通 dir の config を読む、origin が無ければ cwd の `/` → `-`) の `*.md` の front matter を直接走査 (他 hook を
import しない)。他 project の entry は出さない。`check:` 行を持ち、`when:` の値集合 (space 区切り、小文字化) が `stop` を
含む entry のみ候補 — 部分一致では選ばない (`stopgap` は `stop` ではない)。候補のうち `keywords:` の語句 (`,` / `、` 区切り、小文字化) が
当該 Stop の `final_text` (NFKC・小文字化) に含まれる entry だけを選び、一致語句数が最大の entry を出す。同数で並んだ entry は
すべて出す — 走査順で 1 件に絞ると、関係する教訓が file 名の順で落ちる (2026-11-26 に 2 語同士で並んだ entry が落ちて実測)。
一致した Stop では毎回出す — 回数の上限を設けない (上限があると同じ誤りを繰り返しても止まらなくなる)。
一致が無ければ何も出さない — 無差別に全 entry を出す形は量で無視される (2026-08-27 に 12 件が毎 Stop
出て実測)。
出力: 選ばれた entry の `check:` 本文と path を ` / ` でつないだ 1 行を additionalContext に載せ、末尾に固定文言
「抵触するなら修正してから完了。しなければ何も書かない」を 1 回付ける。`when:` に `stop` が無い entry は出さない。
同 family の第 2 規則: 直近 user prompt (`/compact ` / `<command-name>` / `This session is being continued` などの harness 注入
prefix で始まる prompt は除外し、code span・引用行・「」内の語も見ない — eca667e) に「無駄 / 浪費 / もったいない」があり、
turn 内に persistence path への Write が無ければ 1 行を足す — **同一 prompt につき 1 回だけ** (K2(i))。
第 2 規則の latch key は turn ではなく **prompt boundary の identity** (その user entry の `uuid`、無ければ `timestamp`)
で、latch file は `<transcript>.turns.waste`。latch を立てるのはその行が stdout に載った Stop (exit 0 の warn / context) だけで、
block・降格の Stop では書かない。clone が無い / 読めない / 空の場合は何も出さず pass (実 clone を読みに行かない)。
非 UTF-8 や front matter の壊れた entry は skip し、他の entry は出す。
test 方針: `when: prompt` のみの entry が出ないこと、固定文言が entry 数によらず 1 回であること、
同一 prompt の 2 回目の Stop で「無駄」行が消え、別 prompt の Stop では再び出ること。

### C17 turn-marker (systemMessage)

入力: turn が終わる Stop (warn / context の有無を問わない。block を返した Stop は turn が続くので除き、
`stop_hook_active` の continuation Stop は turn の終わりなので含む)。
出力: `<transcript>.turns` を `"<count> <last_stop_epoch> <identity> <last_prompt_epoch>"` の 1 行で書き戻す。
`<identity>` は prompt boundary の identity (空なら placeholder `-`)、または UserPromptSubmit が書く sentinel `pending`
(= 人間の prompt の開始を UPS が数え済みで、まだどの Stop も消費していない)。`<last_prompt_epoch>` は UPS だけが書く列で、
Stop は有ればそのまま残す。2・3 列の旧 file も読める。counter は、`pending` を消費する時は据え置き (UPS が既に数えた)、
`pending` でなければ continuation Stop で identity が同じ (= その turn を数え済み) の時だけ据え置き、他は 1 増やす
(prompt が数えていない turn、例: task-notification の turn は従来どおり Stop が数える)。
`pending` の判定は sentinel だけで行い、epoch の比較はしない (UPS と Stop が同じ秒に着地しうるため)。
pass 時は stdout に `systemMessage` だけを持つ JSON を 1 行出す (`additionalContext` は付けない = model には不可視)。
warn 時は warn JSON の `systemMessage` 末尾に marker 行を足し、`additionalContext` には入れない。
本文は `<ISO 時刻 (local timezone / offset 付き)> / Turn #<count> / Context <used>% / 経過 <N hr M min | M min | S sec>`。`<used>` は
`$XDG_CACHE_HOME/claude-tui-statusline/<session_id>.json` (既定 `$HOME/.cache/…`) の `stdin.context_window.used_percentage`
(`stdin` は dict、JSON 文字列なら parse する)。cache が無い / 読めない場合は `Context -`。経過はこの turn の長さで、基点は
prompt boundary の user entry の `timestamp`。読めない場合は前回 Stop の epoch (`.turns` の 2 列目) から数える。counter file が読めない場合は marker を出さず exit 0。
test 方針: 連続 2 回の pass で `Turn #1` → `Turn #2`、warn が出た Stop でも counter が動き marker が systemMessage に載ること、
continuation Stop では stdout も counter も動かず last_stop_epoch だけ今に進むこと、block された turn は continuation Stop で数えられること。
`pending` は pass でも continuation でも据え置きで identity に置き換わり (last_prompt_epoch は残る)、last_prompt_epoch が
last_stop_epoch と同じ秒でも据え置くこと。空 identity は `-` で書かれ 4 列目がずれないこと。UPS → Stop → UPS → UPS (queued) → Stop の
一連で UPS の marker が `Turn #1` `#2` `#3`、Stop の marker が `Turn #1` `#3` になること。

### C18 決定性と純度

LLM 呼び出し無し。stdlib のみ (`json` `os` `re` `sys` `fcntl` `datetime` `unicodedata`)。例外は ledger 読込の `mytask_host` で、
これは `importlib.import_module` で fail-open に読む (無ければ ledger は空として扱う)。
hook file は実行 bit を持ち (`os.access(HOOK, os.X_OK)`)、shebang は `#!/usr/bin/env python3` (登録は bare path で起動する)。
`mytask_host` 以外の hook からの import 無し (`check_uncommitted_at_handoff` / `memory_surface` への依存を全廃)。
hook 自身は子プロセスを起動しない (`git` を呼ばない — `has_git_verify` は `bash_commands` の文字列から判定する。ledger 読込の server 起動は `mytask_host` が持つ)。
同一 payload + 同一 transcript + 同一状態 file から常に同一 stdout/stderr/exit code。
どの family の例外も他 family を巻き込まず、hook 全体は必ず fail-open。
出力する family id は §2.1 の 15 個の集合に限る (許可集合)。drop した 4 family の id
(`worktree-cleanup` / `codex-shared-write` / `handoff-todos-sync` / `court-guard`) は source にも出力にも現れない。
test 方針: source に `subprocess` / `os.popen` / `os.system` / `import memory_surface` / `import check_uncommitted` /
drop した 4 id が現れないことを assert し、`ast` で全 import が stdlib 集合に収まることを assert し、
代表 payload (block / warn / pass) の出力 family id が許可集合に収まることを assert し、
同一入力の 2 回実行で出力 byte 一致 (counter を書かない warn 経路で) を assert。

### C19 fixture substitution (状態 root の env 差し替え)

黒箱 test の成立に必要なため、決裁 4 で契約本文の claim に取り込んだ。
C16 の memory clone root は環境変数 `STOP_CHECKS_MEMORY_ROOT` で差し替えられる。差し替え先が空 dir・
不在でも C16 は pass する (実 clone を読みに行かない)。 未設定時は `CLAUDE_MEMORY_SYNC_CLI` の `load_clones()` が返す **全 clone** を走査し、 どの clone の
entry も候補になる。 返りが空・CLI 不在・CLI が旧版で `load_clones` を持たない・読込例外のいずれでも、
既定の `<CLAUDE_MEMORY_ROOT>/claude-lessons-learned` 単独へ落ちる (新 installer 未実行の機で挙動不変)。
CLI は test 内で生成する stub で足りる (実 parser の契約は claude_memory_sync.clones.test.py が持つ)。同様に C7 / C9 / C10 / C11 / C15 / C17 が読む状態 file
(`~/.claude/hooks/state/wind_down_signal/`、
`~/.cache/claude-tui-statusline/`) は全て `$HOME` / `$XDG_CACHE_HOME` 起点で解決し、
mytask ledger は host の binding (`MYTASK_HOST_HOME` 起点) と `MYTASK_BIN` の server 経由で読む。
test 方針: memory root を空 dir に向けた Stop で memory-reminder が 0 件、entry を置いた dir に
向けた Stop で 1 件。temp の ledger binding が C7 の pairing に効くこと。

### C20 impossibility-claim (block)

入力: 最終本文に「実装不能」「対応できません」「リポジトリ外」「scope 外」など、できない / 管轄外
という断定がある turn。判定は scan (fence・引用・code span を除いた本文) に対して行うので、他者の
結論の引用は発火しない。
出力: 走査範囲の提示が本文に無い、または C14 と同じ「見る操作」が 1 件も無い turn を block。
走査範囲の提示とは normalized 本文 (code span を
含む) に現れる具体的 artifact — slash を含む path、既知拡張子を持つ file 名、`grep` / `rg` / `find` /
`Glob` / `codegraph` の走査条件 — のいずれか。
Why: repo に該当コードがあるのに「要件全体が repo 外ゆえ実装不能」と宣言した実例がある。できない
宣言は走査範囲とセットでなければ、読み手が反証も追試もできない。
test 方針: 裸の「実装不能」は block、path を挙げて Grep した turn は通す、code span 内の引用は発火
しない、path はあるが根拠 tool 0 の turn は block。

### C21 task-close-nudge (warn)

入力: scan に完了語 (「完了」「終了」「終わりました」「クローズ」`completed` `done`。「未完了」「不完了」は数えない。
英語は語境界で照合し `abandoned` に当てない) があり、Task store に open な task が 1 件以上ある turn。
open = status が `completed` / `cancelled` / `deleted` 以外 (`blocked` も open)。
出力: open 件数に続けて open Task を mytask の get_ledger と同じ形 (id + 状態 emoji + 本文 1 行。本文は
`TASK_BODY_CHARS` 文字で切る) で親子ツリーに並べ、最後にクローズを促す 1 行を出す warn。子の深さは数字 id の
`-` 区切りから、数字でない id は台帳の `parent` 欄から決め、2 字ずつ下げる。件数が多くても全件出す。
open 0 件、完了語なしの turn は no-op。wind-down 宣言中も no-op (C9 が同じことを block で出すため)。
test 方針: 完了語 × open の 4 象限、`blocked` が open に数えられること、親子の並び順と字下げ、wind-down 中の no-op。
"""

from __future__ import annotations

import ast
import datetime
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

# Answers the one resources/read line the hook sends with the ledger file named by FAKE_LEDGER_FILE.
FAKE_MYTASK = """#!PYTHON
import json, os, sys
request = json.loads(sys.stdin.readline())
with open(os.environ["FAKE_LEDGER_FILE"], encoding="utf-8") as stream:
    text = stream.read()
contents = [{"uri": request["params"]["uri"], "mimeType": "application/json", "text": text}]
result = {"resultType": "complete", "contents": contents}
print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}))
"""

HOOK = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "..",
    "..",
    "files",
    "claude_managed-hooks",
    "stop_checks.py",
)
MEMORY_SURFACE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "..",
    "..",
    "files",
    "claude_user-hooks",
    "memory_surface.py",
)
SESSION = "11111111-2222-3333-4444-555555555555"
LEDGER_ID = "ldg_" + "A" * 22
MODEL = "claude-opus-5"
# A conclusion line that satisfies communication-lint rule 1 (emoji-led final line).
TAIL = "\n\n\U0001f537 [結論] 以上です。"
DEFAULT_PROMPT = "stop_checks の契約 test を書いてください"
# §2.1: the only family ids the rewrite may emit.
ALLOWED_FAMILIES = frozenset(
    {
        "continuation-claim",
        "done-state-ledger",
        "task-plan-first",
        "task-ledger-drift",
        "ruling-without-reading",
        "wind-down-open-tasks",
        "wind-down-background-unreaped",
        "task-close-nudge",
        "handoff-doc-without-marker",
        "self-report-honesty",
        "offload-to-user",
        "claim-without-evidence",
        "communication-lint",
        "impossibility-claim",
        "memory-reminder",
        "turn-marker",
        "host-command-format",
    }
)
# §2.2: dropped by K3; neither the source nor any exit may mention them.
DROPPED_FAMILIES = (
    "worktree-cleanup",
    "codex-shared-write",
    "handoff-todos-sync",
    "court-guard",
)


def iso(offset: float = 0.0) -> str:
    """Transcript timestamp `offset` seconds from now (skill windows are relative to now)."""
    when = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(
        seconds=offset
    )
    return when.isoformat().replace("+00:00", "Z")


def prompt(text: str = DEFAULT_PROMPT, uid: str = "prompt-1") -> dict:
    return {
        "type": "user",
        "uuid": uid,
        "timestamp": iso(-30),
        "message": {"role": "user", "content": text},
    }


def injected(text: str) -> dict:
    """A user entry with string content that C2 excludes from prompt boundaries."""
    return {
        "type": "user",
        "uuid": "inject-1",
        "timestamp": iso(-20),
        "message": {"role": "user", "content": text},
    }


def skill_preamble(name: str) -> dict:
    """A skill's first invoke: text blocks, not a string, so C2's str check already excludes it."""
    return {
        "type": "user",
        "uuid": "skill-1",
        "timestamp": iso(-18),
        "message": {
            "role": "user",
            "content": [
                {
                    "type": "text",
                    "text": f"Base directory for this skill: /home/u/.claude/skills/{name}\n\n# {name}\n",
                }
            ],
        },
    }


def tool_result(body: str) -> dict:
    return {
        "type": "user",
        "uuid": "result-1",
        "timestamp": iso(-10),
        "message": {
            "role": "user",
            "content": [{"type": "tool_result", "content": body}],
        },
    }


def agent_result(agent_id: str) -> dict:
    """A subagent launch: the harness returns block-shaped content, not a string."""
    return {
        "type": "user",
        "uuid": "result-agent",
        "timestamp": iso(-10),
        "message": {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "content": [
                        {
                            "type": "text",
                            "text": "Async agent launched successfully. (This tool "
                            f"result is internal metadata)\nagentId: {agent_id}\n",
                        }
                    ],
                }
            ],
        },
    }


def queued_notice(task_id: str) -> dict:
    """A completion notice in the shape the current CLI writes: a queue-operation entry."""
    return {
        "type": "queue-operation",
        "operation": "enqueue",
        "timestamp": iso(-5),
        "content": f"<task-notification>\n<task-id>{task_id}</task-id>\n"
        "<status>completed</status>\n</task-notification>",
    }


def queued_event(task_id: str) -> dict:
    """A Monitor progress event: same task-id, but the stream is still running."""
    return {
        "type": "queue-operation",
        "operation": "enqueue",
        "timestamp": iso(-5),
        "content": f"<task-notification>\n<task-id>{task_id}</task-id>\n"
        "<summary>Monitor event</summary>\n<event>probe event 1</event>\n</task-notification>",
    }


INTERIM_NOTE = (
    "This agent stopped with background work of its own still running. It may resume "
    "on its own when that work completes or reports, and the same task-id notifies "
    "again if it does; the result below may be interim."
)


def queued_interim(task_id: str) -> dict:
    """A subagent notice that says `completed` but carries the still-running note."""
    return {
        "type": "queue-operation",
        "operation": "enqueue",
        "timestamp": iso(-5),
        "content": f"<task-notification>\n<task-id>{task_id}</task-id>\n"
        '<status>completed</status>\n<summary>Agent "x" finished</summary>\n'
        f"<note>{INTERIM_NOTE}</note>\n<result>interim</result>\n</task-notification>",
    }


def resume_result(agent_id: str) -> dict:
    """A SendMessage resume: the tool_result body is a JSON string naming `resumedAgentId`."""
    return tool_result(
        json.dumps(
            {
                "success": True,
                "message": f"Resuming agent {agent_id[:7]}",
                "resumedAgentId": agent_id,
                "pin": {"kind": "agent"},
            }
        )
    )


def stop_result(task_id: str, message: str = "Successfully stopped task") -> dict:
    """A TaskStop result: a JSON string whose `message` reports the stop."""
    return tool_result(
        json.dumps(
            {
                "message": f"{message}: {task_id} (Implement a CLI)",
                "task_id": task_id,
                "task_type": "local_agent",
                "command": "implement",
            }
        )
    )


def assistant(blocks: list[dict], model: str = MODEL) -> dict:
    return {
        "type": "assistant",
        "timestamp": iso(-5),
        "message": {"role": "assistant", "model": model, "content": blocks},
    }


def say(text: str, model: str = MODEL) -> dict:
    return assistant([{"type": "text", "text": text}], model=model)


def call(name: str, **inp) -> dict:
    return assistant([{"type": "tool_use", "name": name, "input": inp}])


def bash(command: str) -> dict:
    return call("Bash", command=command)


def edit(path: str) -> dict:
    return call("Edit", file_path=path)


def read(path: str) -> dict:
    return call("Read", file_path=path)


def upsert() -> dict:
    return call("mcp__mytask__update_item", id="1", status="in_progress")


SUBAGENT = [
    call("Agent", subagent_type="general-purpose", prompt="調査してください"),
    tool_result("subagent report: 候補を 3 件見つけました"),
]


class Fixture:
    """Temp HOME, project cwd, transcript and memory clone: the hook sees nothing real."""

    def __init__(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="stop-checks-")
        self.home = os.path.join(self.tmp, "home")
        self.cwd = os.path.join(self.tmp, "repo")
        self.cache = os.path.join(self.home, ".cache")
        self.memory = os.path.join(self.tmp, "memory")
        for path in (self.home, self.cwd, self.cache, self.memory):
            os.makedirs(path)
        self.host_home = os.path.join(self.tmp, "mytask-host")
        self.ledger_file = os.path.join(self.tmp, "ledger.json")
        self.mytask_bin = os.path.join(self.tmp, "mytask")
        with open(self.mytask_bin, "w", encoding="utf-8") as stream:
            stream.write(FAKE_MYTASK.replace("PYTHON", sys.executable, 1))
        os.chmod(self.mytask_bin, 0o755)
        self.tasks: list[dict] = []
        self.transcript = os.path.join(self.tmp, "session.jsonl")
        self.write([])

    def write(self, entries: list[dict], extra_lines: tuple[str, ...] = ()) -> None:
        with open(self.transcript, "w", encoding="utf-8") as stream:
            for entry in entries:
                stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
            for line in extra_lines:
                stream.write(line + "\n")

    def turn(self, *entries: dict, prompt_text: str = DEFAULT_PROMPT) -> None:
        self.write([prompt(prompt_text), *entries])

    def filler(self, size: int) -> tuple[str, ...]:
        """Assistant lines totalling `size` bytes, to push earlier entries out of a tail window."""
        line = json.dumps(say("x" * 900), ensure_ascii=False)
        return tuple([line] * (size // (len(line) + 1) + 1))

    def repo_file(self, relative: str, body: str = "content\n") -> str:
        path = os.path.join(self.cwd, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as stream:
            stream.write(body)
        return path

    def task(self, content: str, status: str = "in_progress") -> None:
        self.mytask_tasks(
            [*self.tasks, {"id": content, "content": content, "status": status}]
        )

    def mytask_tasks(self, tasks: list[dict], client: str = "claude") -> None:
        """Bind the session to a ledger holding `tasks`, as the host does after a mytask call."""
        self.tasks = tasks
        ledger = {"ledger_id": LEDGER_ID, "title": "契約 test", "items": tasks}
        with open(self.ledger_file, "w", encoding="utf-8") as stream:
            json.dump(ledger, stream, ensure_ascii=False)
        directory = os.path.join(self.host_home, client)
        os.makedirs(directory, exist_ok=True)
        with open(
            os.path.join(directory, SESSION + ".json"), "w", encoding="utf-8"
        ) as stream:
            json.dump(
                {"ledger_id": LEDGER_ID, "bound_at": "2026-10-17T00:00:00Z"}, stream
            )

    def wind_down(self, latest: bool = True) -> None:
        """Mirror the UserPromptSubmit writer: latest-prompt flag plus a sticky declaration."""
        directory = os.path.join(
            self.home, ".claude", "hooks", "state", "wind_down_signal"
        )
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, SESSION), "w", encoding="utf-8") as stream:
            stream.write("1" if latest else "0")
        open(os.path.join(directory, SESSION + ".sticky"), "w").close()

    def memory_entry(
        self,
        name: str,
        check: str,
        when: str = "prompt stop",
        keywords: str = "調査, 契約",
    ) -> str:
        path = os.path.join(self.memory, "org", name + ".md")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        body = (
            "---\n"
            f"name: {name}\n"
            "description: 契約 test の fixture entry\n"
            f"keywords: {keywords}\n"
            f"check: {check}\n"
            f"when: {when}\n"
            "---\n\n## 理由\n\nfixture\n"
        )
        with open(path, "w", encoding="utf-8") as stream:
            stream.write(body)
        return path

    def turns_file(self, contents: str) -> str:
        path = self.transcript[: -len(".jsonl")] + ".turns"
        with open(path, "w", encoding="utf-8") as stream:
            stream.write(contents)
        return path

    def read_turns(self) -> str:
        try:
            with open(
                self.transcript[: -len(".jsonl")] + ".turns", encoding="utf-8"
            ) as stream:
                return stream.read()
        except OSError:
            return ""

    def cleanup(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)


def run_hook(
    fixture: Fixture,
    final_text: str | None = None,
    *,
    transcript: bool = True,
    session_id: str | None = SESSION,
    stop_hook_active: bool = False,
    raw: str | None = None,
    memory_root: str | None = None,
    env_extra: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
    payload: dict = {"cwd": fixture.cwd, "stop_hook_active": stop_hook_active}
    if session_id is not None:
        payload["session_id"] = session_id
    if transcript:
        payload["transcript_path"] = fixture.transcript
    if final_text is not None:
        payload["last_assistant_message"] = final_text
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": fixture.home,
        "XDG_CACHE_HOME": fixture.cache,
        "CLAUDE_PROJECT_DIR": fixture.cwd,
        "MYTASK_BIN": fixture.mytask_bin,
        "MYTASK_HOST_HOME": fixture.host_home,
        "FAKE_LEDGER_FILE": fixture.ledger_file,
        "LANG": "C.UTF-8",
        "PYTHONIOENCODING": "utf-8",
    }
    root = fixture.memory if memory_root is None else memory_root
    if root:  # "" exercises the unset case, where load_clones() picks the roots
        env["STOP_CHECKS_MEMORY_ROOT"] = root
    env.update(env_extra or {})
    body = raw if raw is not None else json.dumps(payload, ensure_ascii=False)
    return subprocess.run(
        [sys.executable, HOOK],
        input=body,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
        env=env,
    )


def block_lines(proc: subprocess.CompletedProcess) -> list[str]:
    return [line for line in proc.stderr.splitlines() if line.strip()]


def warn_body(proc: subprocess.CompletedProcess) -> str:
    """additionalContext of the single warn/context JSON line on stdout, or ''."""
    for line in proc.stdout.splitlines():
        try:
            data = json.loads(line)
        except ValueError:
            continue
        section = data.get("hookSpecificOutput") or {}
        if section.get("additionalContext"):
            return section["additionalContext"]
    return ""


def marker(proc: subprocess.CompletedProcess) -> str:
    """systemMessage of the turn-marker line (no additionalContext), or ''."""
    for line in proc.stdout.splitlines():
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if not (data.get("hookSpecificOutput") or {}).get("additionalContext"):
            return data.get("systemMessage") or ""
    return ""


def family_of(line: str) -> str:
    return line.split(":", 1)[0].strip()


def blocked(proc: subprocess.CompletedProcess) -> set[str]:
    return {family_of(line) for line in block_lines(proc)}


def warned(proc: subprocess.CompletedProcess) -> set[str]:
    body = warn_body(proc)
    return {family_of(part) for part in body.split("\n\n") if part.strip()}


class StopChecksTest(unittest.TestCase):
    def setUp(self) -> None:
        self.fx = Fixture()
        self.addCleanup(self.fx.cleanup)

    def assertBlocks(self, proc: subprocess.CompletedProcess, family: str) -> None:
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertEqual(proc.stdout, "", "block writes nothing to stdout")
        self.assertIn(family, blocked(proc), proc.stderr)

    def assertNotBlocked(
        self, proc: subprocess.CompletedProcess, family: str = ""
    ) -> None:
        self.assertEqual(proc.returncode, 0, proc.stderr)
        if family:
            self.assertNotIn(family, blocked(proc), proc.stderr)

    def assertWarnsFamily(self, proc: subprocess.CompletedProcess, family: str) -> None:
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "", "warn writes nothing to stderr")
        self.assertIn(family, warned(proc), proc.stdout)

    def assertNotWarned(self, proc: subprocess.CompletedProcess, family: str) -> None:
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn(family, warned(proc), proc.stdout)

    def assertClean(self, proc: subprocess.CompletedProcess) -> None:
        """Pass: exit 0, empty stderr, and the turn marker as the only stdout line."""
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")
        self.assertEqual(warn_body(proc), "", proc.stdout)
        self.assertEqual(len(proc.stdout.splitlines()), 1, proc.stdout)


class ProtocolTest(StopChecksTest):
    """C1: the three exits, their channel exclusivity, advise-once and fail-open."""

    def test_c1_block_uses_exit_two_and_stderr_only(self):
        self.fx.turn(say("作業しました"))
        proc = run_hook(self.fx, "この後 stop_checks の実装を進めます。")
        self.assertBlocks(proc, "continuation-claim")
        self.assertTrue(block_lines(proc)[0].startswith("continuation-claim: "))

    def test_c1_block_line_orders_observation_repair_and_class_sweep(self):
        """C1: a repair aimed at the flagged spot alone leaves the class, where 59% of blocks recur."""
        self.fx.turn(say("作業しました"))
        proc = run_hook(self.fx, "この後 stop_checks の実装を進めます。")
        observed, repair, sweep = block_lines(proc)[0].split(": ", 1)[1].split("。")
        self.assertEqual(observed, "未来の遂行宣言を検出")
        self.assertEqual(repair, "完了した作業だけを報告する")
        self.assertEqual(sweep, "同種の箇所を本文全体で掃く")

    def test_c1_warn_uses_one_stdout_json_line_and_empty_stderr(self):
        self.fx.turn(say("報告します"))
        proc = run_hook(self.fx, "該当なしです。")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")
        self.assertEqual(len(proc.stdout.splitlines()), 1, proc.stdout)
        data = json.loads(proc.stdout.splitlines()[0])
        self.assertEqual(data["hookSpecificOutput"]["hookEventName"], "Stop")
        body = data["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Turn #1", data["systemMessage"])
        self.assertNotIn(body, data["systemMessage"])

    def test_c1_pass_emits_only_the_turn_marker(self):
        self.fx.turn(say("調査しました"))
        self.assertClean(run_hook(self.fx, "調査の結果を表にまとめました。" + TAIL))

    def test_c1_simultaneous_families_emit_one_line_each(self):
        self.fx.turn(say("作業しました"))
        text = "この後 実装を進めます。\nrule に従って CLAUDE.md には触れません。"
        proc = run_hook(self.fx, text)
        self.assertBlocks(proc, "continuation-claim")
        self.assertIn("self-report-honesty", blocked(proc))
        self.assertGreaterEqual(len(block_lines(proc)), 2)

    def test_c1_stop_hook_active_silences_warn_and_marker(self):
        """C1: a continuation Stop emits nothing on stdout, or the harness restarts the model forever."""
        self.fx.turn(say("調査しました"))
        proc = run_hook(self.fx, "該当なしです。", stop_hook_active=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, "", proc.stdout)

    def test_c1_stop_hook_active_demotes_block_to_advise_once(self):
        self.fx.turn(say("作業しました"))
        proc = run_hook(self.fx, "この後 実装を進めます。", stop_hook_active=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(block_lines(proc), "the demoted line is still delivered")
        for line in block_lines(proc):
            self.assertTrue(
                line.startswith("advise-once (block demoted to pass): "), line
            )

    def test_c1_unreadable_payload_fails_open(self):
        proc = run_hook(self.fx, raw="{not json")
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(len(block_lines(proc)), 1, proc.stderr)

    def test_c1_non_dict_payload_fails_open(self):
        proc = run_hook(self.fx, raw="[]")
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(len(block_lines(proc)), 1, proc.stderr)


class TurnFunnelTest(StopChecksTest):
    """C2: one extraction point; injected user entries are not prompt boundaries."""

    def test_c2_injected_user_entries_are_not_prompt_boundaries(self):
        for injection in (
            "<task-notification>\n<task-id>bg-1</task-id>\n</task-notification>",
            "<system-reminder>memory を確認してください</system-reminder>",
            "<local-command-stdout>ok</local-command-stdout>",
        ):
            with self.subTest(injection=injection.split(">")[0]):
                self.fx.write(
                    [
                        prompt(),
                        upsert(),
                        edit(self.fx.repo_file("a.py")),
                        injected(injection),
                        edit(self.fx.repo_file("b.py")),
                        edit(self.fx.repo_file("c.py")),
                        say("編集しました"),
                    ]
                )
                proc = run_hook(self.fx, "3 file を編集しました。" + TAIL)
                self.assertNotBlocked(proc, "task-plan-first")

    def test_c2_corrupt_jsonl_lines_are_skipped(self):
        self.fx.write(
            [prompt(), say("この後 実装を進めます。")],
            extra_lines=("{broken", "", "not json at all"),
        )
        self.assertBlocks(run_hook(self.fx), "continuation-claim")

    def test_c2_final_text_falls_back_to_last_assistant_text(self):
        self.fx.write(
            [prompt(), say("先に調査しました"), say("この後 実装を進めます。")]
        )
        self.assertBlocks(run_hook(self.fx), "continuation-claim")

    def test_c2_missing_transcript_passes_every_family(self):
        os.remove(self.fx.transcript)
        self.assertClean(run_hook(self.fx, "この後 実装を進めます。"))

    def test_c2_turn_without_prompt_boundary_is_empty(self):
        self.fx.write([say("作業しました"), edit(self.fx.repo_file("d.py"))])
        self.assertClean(run_hook(self.fx, "この後 実装を進めます。"))

    def test_c2_injected_skill_and_hook_feedback_entries_are_not_boundaries(self):
        """Harness-injected user entries must not cut the turn: the Task update before them still counts."""
        self.fx.write(
            [
                prompt(),
                call("mcp__mytask__update_item", id="1", status="in_progress"),
                injected(
                    "Skill /writing-code was loaded earlier (see the invoked-skills reminder above)"
                ),
                edit(self.fx.repo_file("a.py")),
                injected(
                    "Stop hook feedback:\n[stop_checks.py]: continuation-claim: …"
                ),
                edit(self.fx.repo_file("b.py")),
                say("直しました"),
            ]
        )
        self.assertNotBlocked(
            run_hook(self.fx, "2 file を直しました。" + TAIL), "task-plan-first"
        )

    def test_c2_skill_reinvocation_entries_are_not_boundaries(self):
        """C2: skill-reminder-gate forces a skill re-invoke before commit, so its notice must not cut the turn."""
        self.fx.write(
            [
                prompt(),
                call("mcp__mytask__update_item", id="1", status="in_progress"),
                injected(
                    "(Re-invocation of /writing-todos — the skill instructions were "
                    "previously loaded; the arguments or dynamic output below are new.)"
                ),
                edit(self.fx.repo_file("a.py")),
                bash("git commit -m 'fix'"),
                say("直しました"),
            ]
        )
        self.assertNotBlocked(
            run_hook(self.fx, "1 file を直しました。" + TAIL), "task-plan-first"
        )

    def test_c2_skill_preamble_blocks_are_not_boundaries(self):
        """C2: a skill's first invoke arrives as list content, which is never a boundary whatever its text."""
        self.fx.write(
            [
                prompt(),
                call("mcp__mytask__update_item", id="1", status="in_progress"),
                skill_preamble("writing-todos"),
                edit(self.fx.repo_file("a.py")),
                bash("git commit -m 'fix'"),
                say("直しました"),
            ]
        )
        self.assertNotBlocked(
            run_hook(self.fx, "1 file を直しました。" + TAIL), "task-plan-first"
        )


class WarnScopeTest(StopChecksTest):
    """C3: warn scans the final text only, after NFKC and code/quote stripping."""

    def test_c3_wording_only_in_earlier_turn_text_is_not_rewarned(self):
        self.fx.turn(say("該当なしです。"))
        proc = run_hook(self.fx, "調査の結果を表にまとめました。" + TAIL)
        self.assertNotWarned(proc, "claim-without-evidence")

    def test_c3_wording_in_final_text_warns(self):
        self.fx.turn(say("調査しました"))
        self.assertWarnsFamily(
            run_hook(self.fx, "該当なしです。"), "claim-without-evidence"
        )

    def test_c3_quantity_is_not_a_self_number_reference(self):
        cases = (
            ("候補 17 件から選びました。", False),
            ("案 3 つを比較しました。", False),
            ("候補 12 を採用しました。", True),
            ("選択肢 3 を採用しました。", True),
        )
        for text, expected in cases:
            with self.subTest(text=text):
                self.fx.turn(say("整理しました"))
                proc = run_hook(self.fx, text + TAIL)
                self.assertEqual(
                    "communication-lint" in warned(proc), expected, proc.stdout
                )

    def test_c3_fenced_and_quoted_text_is_stripped_before_warn(self):
        self.fx.turn(say("引用しました"))
        text = "検出例を引用します。\n```\n該当なし\n```\n> 該当なし\n" + TAIL
        proc = run_hook(self.fx, text)
        self.assertNotWarned(proc, "claim-without-evidence")


class ContinuationClaimTest(StopChecksTest):
    """C4: a future performance claim blocks unless running / done / stopped."""

    def test_c4_bare_future_declaration_blocks(self):
        self.fx.turn(say("整理しました"))
        self.assertBlocks(
            run_hook(self.fx, "この後 実装を進めます。"), "continuation-claim"
        )

    def test_c4_named_background_task_passes(self):
        self.fx.turn(
            bash("python3 build.py"),
            tool_result("Command running in background with ID: bg-77"),
            say("起動しました"),
        )
        proc = run_hook(self.fx, "bg-77 を起動しました。完了を待って続けます。" + TAIL)
        self.assertNotBlocked(proc, "continuation-claim")

    def test_c4_past_tense_backed_by_a_tool_call_passes(self):
        self.fx.turn(upsert(), edit(self.fx.repo_file("impl.py")), say("編集しました"))
        proc = run_hook(self.fx, "実装を進めました。" + TAIL)
        self.assertNotBlocked(proc, "continuation-claim")

    def test_c4_explicit_stop_with_resume_condition_passes(self):
        self.fx.turn(say("整理しました"))
        text = "この後 実装を進めます — ここで停止し、再開条件は承認です。" + TAIL
        self.assertNotBlocked(run_hook(self.fx, text), "continuation-claim")

    def test_c4_conditional_offer_passes(self):
        self.fx.turn(say("整理しました"))
        proc = run_hook(self.fx, "必要なら実装を進めます。" + TAIL)
        self.assertNotBlocked(proc, "continuation-claim")

    def test_c4_declaration_inside_a_fence_passes(self):
        self.fx.turn(say("整理しました"))
        text = "検出例を引用します。\n```\n実装を進めます\n```" + TAIL
        self.assertNotBlocked(run_hook(self.fx, text), "continuation-claim")


class DoneStateLedgerTest(StopChecksTest):
    """C5: a done word about commit / push / merge / gate / E2E needs its evidence."""

    def check(self, text: str, entries: list[dict], expected_block: bool) -> None:
        self.fx.write([prompt(), upsert(), *entries, say("報告します")])
        proc = run_hook(self.fx, text + TAIL)
        if expected_block:
            self.assertBlocks(proc, "done-state-ledger")
        else:
            self.assertNotBlocked(proc, "done-state-ledger")

    def test_c5_commit_claim_requires_a_commit_command(self):
        self.check("commit まで完了しました。", [bash("git commit -m x")], False)
        self.check("commit まで完了しました。", [bash("git status")], True)

    def test_c5_git_global_options_still_count_as_evidence(self):
        """C5: the evidence matcher accepts git global options before the subcommand."""
        self.check(
            "commit まで完了しました。",
            [bash("git -C /repo commit -q -m x -- a.py")],
            False,
        )
        self.check(
            "push は完了です。",
            [bash("git -C /repo --no-pager push origin main")],
            False,
        )

    def test_c5_push_and_merge_claims_require_the_matching_command(self):
        self.check("push は完了です。", [bash("git push origin main")], False)
        self.check("push は完了です。", [bash("git log --oneline -3")], True)
        self.check("merge を完了しました。", [bash("git merge topic")], False)
        self.check("merge を完了しました。", [bash("git branch -a")], True)

    def test_c5_gate_and_e2e_claims_require_the_script_run(self):
        self.check("E2E は完了しました。", [bash("npm run e2e")], False)
        self.check("E2E は完了しました。", [read("/etc/hosts")], True)

    def test_c5_gate_claim_requires_the_gate_run(self):
        """Decree 5: a gate word plus a number or OK is a gate claim; the run must be in the turn."""
        self.check(
            "ruff は 0 件で完了しました。", [bash("ruff check --isolated x.py")], False
        )
        self.check("ruff は 0 件で完了しました。", [bash("git status")], True)
        self.check("契約 test の作成が完了しました。", [bash("git status")], False)

    def test_c5_edited_executable_requires_execution(self):
        path = self.fx.repo_file("tool.py")
        self.check("実装完了です。", [edit(path), bash(f"python3 {path}")], False)
        self.check("実装完了です。", [edit(path)], True)

    def test_c5_edited_ui_file_requires_a_screenshot(self):
        path = self.fx.repo_file("page.tsx")
        shot = call("mcp__playwright__browser_take_screenshot", filename="page.png")
        self.check("実装完了です。", [edit(path), shot], False)
        self.check("実装完了です。", [edit(path)], True)


class TaskPlanFirstTest(StopChecksTest):
    """C6: a prompt-answering turn upserts a Task before its first non-Task tool."""

    def work(self) -> list[dict]:
        return [edit(self.fx.repo_file("x.py")), edit(self.fx.repo_file("y.py"))]

    def test_c6_task_upsert_before_the_first_tool_passes(self):
        self.fx.write(
            [
                prompt(),
                call("mcp__mytask__add_item", content="契約 test"),
                *self.work(),
            ]
        )
        self.assertNotBlocked(
            run_hook(self.fx, "編集しました。" + TAIL), "task-plan-first"
        )

    def test_c6_task_upsert_after_the_first_tool_blocks(self):
        entries = self.work()
        self.fx.write(
            [prompt(), entries[0], call("mcp__mytask__update_item", id="1"), entries[1]]
        )
        self.assertBlocks(run_hook(self.fx, "編集しました。" + TAIL), "task-plan-first")

    def test_c6_turn_without_any_task_tool_blocks(self):
        self.fx.write([prompt(), *self.work()])
        self.assertBlocks(run_hook(self.fx, "編集しました。" + TAIL), "task-plan-first")

    def test_c6_tool_search_before_the_task_upsert_passes(self):
        """C6: loading the mytask schema is not work, so it may precede the upsert."""
        schema = call("ToolSearch", query="select:mcp__mytask__add_item")
        self.fx.write(
            [
                prompt(),
                schema,
                call("mcp__mytask__add_item", content="契約"),
                *self.work(),
            ]
        )
        self.assertNotBlocked(
            run_hook(self.fx, "編集しました。" + TAIL), "task-plan-first"
        )

    def test_c6_tool_search_alone_does_not_count_as_an_upsert(self):
        schema = call("ToolSearch", query="select:mcp__mytask__add_item")
        self.fx.write([prompt(), schema, *self.work()])
        self.assertBlocks(run_hook(self.fx, "編集しました。" + TAIL), "task-plan-first")

    def test_mytask_skill_can_be_read_before_recording_request(self):
        for preparation in (
            call("Skill", skill="mytask"),
            read("/home/test/.claude/skills/mytask/SKILL.md"),
        ):
            self.fx.write(
                [
                    prompt(),
                    preparation,
                    call("mcp__mytask__add_item", content="依頼"),
                    *self.work(),
                ]
            )
            self.assertNotBlocked(
                run_hook(self.fx, "編集しました。" + TAIL), "task-plan-first"
            )

    def test_reading_mytask_skill_does_not_replace_recording_request(self):
        self.fx.write([prompt(), call("Skill", skill="mytask"), *self.work()])
        self.assertBlocks(run_hook(self.fx, "編集しました。" + TAIL), "task-plan-first")

    def test_reading_source_before_recording_request_still_blocks(self):
        self.fx.write(
            [
                prompt(),
                read(self.fx.repo_file("x.py")),
                call("mcp__mytask__add_item", content="依頼"),
                *self.work(),
            ]
        )
        self.assertBlocks(run_hook(self.fx, "編集しました。" + TAIL), "task-plan-first")

    def test_c6_turn_without_tool_calls_passes(self):
        self.fx.write([prompt(), say("説明しました")])
        self.assertClean(run_hook(self.fx, "仕様を説明しました。" + TAIL))

    def test_c6_single_read_answer_turn_passes(self):
        """Decree 1: at most two tool calls and no edit is an answer, not an unplanned work turn."""
        self.fx.write([prompt(), read("/etc/hosts")])
        self.assertNotBlocked(
            run_hook(self.fx, "設定を確認しました。" + TAIL), "task-plan-first"
        )

    def test_c6_continuation_turn_passes(self):
        self.fx.write(self.work())
        self.assertNotBlocked(
            run_hook(self.fx, "編集しました。" + TAIL), "task-plan-first"
        )

    def test_c6_native_task_tool_does_not_count_as_an_upsert(self):
        self.fx.write([prompt(), call("TaskCreate", subject="契約"), *self.work()])
        self.assertBlocks(run_hook(self.fx, "編集しました。" + TAIL), "task-plan-first")


class TaskLedgerDriftTest(StopChecksTest):
    """C7: work without any task record warns (never blocks)."""

    def test_c7_three_edited_paths_surface_as_task_plan_first(self):
        self.fx.write(
            [
                prompt(),
                edit(self.fx.repo_file("a.py")),
                edit(self.fx.repo_file("b.py")),
                edit(self.fx.repo_file("c.py")),
            ]
        )
        proc = run_hook(self.fx, "編集しました。" + TAIL)
        self.assertBlocks(proc, "task-plan-first")
        self.assertNotIn("task-ledger-drift", blocked(proc))

    def test_c7_deferral_wording_warns(self):
        self.fx.turn(say("整理しました"))
        proc = run_hook(self.fx, "この件は別タスクに切り出します。" + TAIL)
        self.assertWarnsFamily(proc, "task-ledger-drift")

    def test_c7_non_empty_task_store_passes(self):
        self.fx.task("契約 test を書く", status="completed")
        self.fx.turn(say("整理しました"))
        proc = run_hook(self.fx, "この件は別タスクに切り出します。" + TAIL)
        self.assertNotWarned(proc, "task-ledger-drift")

    def test_c7_a_ledger_bound_by_another_client_is_not_this_sessions(self):
        self.fx.mytask_tasks(
            [{"id": "1", "content": "契約 test を書く", "status": "pending"}], "codex"
        )
        self.fx.turn(say("整理しました"))
        proc = run_hook(self.fx, "この件は別タスクに切り出します。" + TAIL)
        self.assertWarnsFamily(proc, "task-ledger-drift")

    def test_c7_a_ledger_the_service_cannot_read_counts_as_empty(self):
        self.fx.task("契約 test を書く", status="in_progress")
        self.fx.turn(say("整理しました"))
        missing = os.path.join(self.fx.tmp, "absent", "mytask")
        proc = run_hook(
            self.fx,
            "この件は別タスクに切り出します。" + TAIL,
            env_extra={"MYTASK_BIN": missing},
        )
        self.assertWarnsFamily(proc, "task-ledger-drift")


class RulingWithoutReadingTest(StopChecksTest):
    """C8: a ruling that names entry paths must have opened them this turn."""

    ONE = "`drafts/prep/alpha.md` の方針は妥当と判断しました。"  # dangling-ref-check: allow

    def test_c8_ruling_on_a_read_path_passes(self):
        self.fx.write(
            [prompt(), *SUBAGENT, read("drafts/prep/alpha.md")]
        )  # dangling-ref-check: allow
        self.assertNotBlocked(
            run_hook(self.fx, self.ONE + TAIL), "ruling-without-reading"
        )

    def test_c8_ruling_on_an_unread_path_blocks(self):
        self.fx.write([prompt(), *SUBAGENT])
        self.assertBlocks(run_hook(self.fx, self.ONE + TAIL), "ruling-without-reading")

    def test_c8_block_lists_only_the_unopened_paths(self):
        self.fx.write(
            [prompt(), *SUBAGENT, read("drafts/prep/alpha.md")]
        )  # dangling-ref-check: allow
        text = (
            "`drafts/prep/alpha.md` `drafts/prep/beta.md` `drafts/prep/gamma.md` "  # dangling-ref-check: allow
            "を読み、いずれも妥当と判断しました。"
        )
        proc = run_hook(self.fx, text + TAIL)
        self.assertBlocks(proc, "ruling-without-reading")
        line = next(
            item
            for item in block_lines(proc)
            if family_of(item) == "ruling-without-reading"
        )
        self.assertIn("beta.md", line)
        self.assertIn("gamma.md", line)
        self.assertNotIn("alpha.md", line)

    def test_c8_workflow_result_turn_blocks_the_same_way(self):
        """A Workflow result reaches the turn as a task-notification, not as an Agent call."""
        self.fx.write(
            [
                prompt(),
                injected(
                    "<task-notification><task-id>wf-1</task-id>"
                    "<status>completed</status></task-notification>"
                ),
            ]
        )
        self.assertBlocks(run_hook(self.fx, self.ONE + TAIL), "ruling-without-reading")

    def test_c8_turn_without_a_subagent_result_passes(self):
        self.fx.write([prompt(), say("整理しました")])
        self.assertNotBlocked(
            run_hook(self.fx, self.ONE + TAIL), "ruling-without-reading"
        )

    def test_c8_quoted_task_notification_is_not_a_workflow_result(self):
        """C8: a peer quoting the hook's own source names the token; only a real notification counts."""
        self.fx.write(
            [
                prompt(
                    "PROMPT_PREFIXES を直してください。\n\n```python\n"
                    'PROMPT_PREFIXES = ("<task-notification>", "<system-reminder>")\n'
                    "```\n"
                ),
                say("整理しました"),
            ]
        )
        self.assertNotBlocked(
            run_hook(self.fx, self.ONE + TAIL), "ruling-without-reading"
        )

    def test_c8_inline_quoted_task_notification_is_not_a_workflow_result(self):
        """C8: an inline-backticked mention is a mention; a real notification arrives unquoted."""
        self.fx.write(
            [
                prompt("`<task-notification>` の扱いを教えてください。"),
                say("整理しました"),
            ]
        )
        self.assertNotBlocked(
            run_hook(self.fx, self.ONE + TAIL), "ruling-without-reading"
        )


class WindDownTest(StopChecksTest):
    """C9 / C10: a declared wind-down leaves no open task and no unreaped background id."""

    def setUp(self) -> None:
        super().setUp()
        self.fx.turn(say("片付けました"))

    def test_c9_open_task_after_wind_down_blocks(self):
        self.fx.wind_down()
        self.fx.task("契約 test を書く", status="in_progress")
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertBlocks(proc, "wind-down-open-tasks")
        self.assertIn("未完了 Task 1 件: #契約 test を書く", proc.stderr)

    def test_c9_many_open_tasks_are_folded_into_ids(self):
        """20 件の ledger でも hook 出力は id 16 件 + ... に収まり、本文は載らない。"""
        self.fx.wind_down()
        body = "詳細" * 40
        self.fx.mytask_tasks(
            [
                {
                    "id": f"2-{index}",
                    "content": f"長い依頼文を抱えた Task {index} {body}",
                    "status": "pending",
                }
                for index in range(1, 21)
            ]
        )
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertBlocks(proc, "wind-down-open-tasks")
        line = next(
            text for text in proc.stderr.splitlines() if "wind-down-open-tasks" in text
        )
        self.assertIn("未完了 Task 20 件:", line)
        self.assertEqual(line.count("#"), 16)
        self.assertIn("#2-16, ...", line)
        self.assertNotIn("#2-17", line)
        self.assertNotIn("詳細", line)

    def test_c9_no_open_task_after_wind_down_passes(self):
        self.fx.wind_down()
        self.fx.task("契約 test を書く", status="completed")
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertNotBlocked(proc, "wind-down-open-tasks")

    def test_c9_open_task_after_a_later_ordinary_prompt_passes(self):
        """C9 follows the latest prompt: a resumed session may hold open tasks again."""
        self.fx.wind_down(latest=False)
        self.fx.task("契約 test を書く", status="in_progress")
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertNotBlocked(proc, "wind-down-open-tasks")

    def test_c9_open_task_without_wind_down_passes(self):
        self.fx.task("契約 test を書く", status="in_progress")
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertNotBlocked(proc, "wind-down-open-tasks")

    def test_c9_missing_session_id_passes(self):
        self.fx.wind_down()
        self.fx.task("契約 test を書く", status="in_progress")
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL, session_id=None)
        self.assertNotBlocked(proc, "wind-down-open-tasks")

    def launches(self, notified: tuple[str, ...]) -> None:
        entries = [
            prompt(),
            bash("python3 long.py"),
            tool_result("Command running in background with ID: bg-1"),
            call("Skill", skill="loop"),
            tool_result("Workflow launched in background. Task ID: bg-2"),
        ]
        for task_id in notified:
            entries.append(
                injected(
                    f"<task-notification><task-id>{task_id}</task-id>"
                    "<status>completed</status></task-notification>"
                )
            )
        entries.append(say("片付けました"))
        self.fx.write(entries)

    def test_c10_unreaped_background_id_blocks(self):
        self.fx.wind_down()
        self.launches(("bg-1",))
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertBlocks(proc, "wind-down-background-unreaped")
        self.assertIn("bg-2", proc.stderr)

    def test_c10_all_ids_notified_passes(self):
        self.fx.wind_down()
        self.launches(("bg-1", "bg-2"))
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertNotBlocked(proc, "wind-down-background-unreaped")

    def test_c10_after_a_later_ordinary_prompt_passes(self):
        self.fx.wind_down(latest=False)
        self.launches(("bg-1",))
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertNotBlocked(proc, "wind-down-background-unreaped")

    def test_c10_without_wind_down_passes(self):
        self.launches(())
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertNotBlocked(proc, "wind-down-background-unreaped")

    def window(self, padding: int) -> None:
        """One unreaped launch, then `padding` bytes of filler that push it toward the window edge."""
        self.fx.write(
            [
                prompt(),
                bash("python3 long.py"),
                tool_result("Command running in background with ID: bg-1"),
            ],
            extra_lines=self.fx.filler(padding),
        )

    def test_c10_notification_without_a_launch_warns_instead_of_blocking(self):
        """Decree 3: a notified id with no launch proves the window missed the launch."""
        self.fx.wind_down()
        self.launches(("bg-9",))
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertWarnsFamily(proc, "wind-down-background-unreaped")
        self.assertIn("窓外", warn_body(proc))

    def test_c10_launch_inside_the_window_blocks(self):
        self.fx.wind_down()
        self.window(1_500_000)
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertBlocks(proc, "wind-down-background-unreaped")
        self.assertIn("bg-1", proc.stderr)

    def test_c10_unreaped_subagent_blocks(self):
        """A subagent launch counts: its tool_result is block-shaped, not a string."""
        self.fx.wind_down()
        self.fx.write(
            [
                prompt(),
                call("Agent"),
                agent_result("a1b2c3d4e5f60718a"),
                say("片付けました"),
            ]
        )
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertBlocks(proc, "wind-down-background-unreaped")

    def test_c10_notified_subagent_passes(self):
        self.fx.wind_down()
        self.fx.write(
            [
                prompt(),
                call("Agent"),
                agent_result("a1b2c3d4e5f60718a"),
                injected(
                    "<task-notification><task-id>a1b2c3d4e5f60718a</task-id>"
                    "<status>completed</status></task-notification>"
                ),
                say("片付けました"),
            ]
        )
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertNotBlocked(proc, "wind-down-background-unreaped")

    def test_c10_a_notified_subagent_does_not_demote_an_unreaped_bash_id(self):
        """A subagent whose launch is read no longer looks like a launch outside the window."""
        self.fx.wind_down()
        self.fx.write(
            [
                prompt(),
                bash("python3 long.py"),
                tool_result("Command running in background with ID: bg-1"),
                call("Agent"),
                agent_result("a1b2c3d4e5f60718a"),
                injected(
                    "<task-notification><task-id>a1b2c3d4e5f60718a</task-id>"
                    "<status>completed</status></task-notification>"
                ),
                say("片付けました"),
            ]
        )
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertBlocks(proc, "wind-down-background-unreaped")
        self.assertIn("bg-1", proc.stderr)

    def test_c10_a_launch_line_quoted_mid_body_is_not_a_launch(self):
        """Scanning old transcripts prints launch lines; printing one is not launching one."""
        self.fx.wind_down()
        self.fx.write(
            [
                prompt(),
                bash("python3 scan_transcripts.py"),
                tool_result(
                    "1 | Workflow launched in background. Task ID: wilz0xhwl\n"
                    "2 | Command running in background with ID: bg-77\n"
                ),
                say("片付けました"),
            ]
        )
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertNotBlocked(proc, "wind-down-background-unreaped")

    def test_c10_bash_id_matches_its_notice_in_the_real_shape(self):
        """The harness writes `ID: <id>. Output is being written to:` - the period ends the id."""
        self.fx.wind_down()
        self.fx.write(
            [
                prompt(),
                bash("python3 long.py"),
                tool_result(
                    "Command running in background with ID: bn10268kd. "
                    "Output is being written to: /tmp/claude-1000/x.output"
                ),
                injected(
                    "<task-notification><task-id>bn10268kd</task-id>"
                    "<status>completed</status></task-notification>"
                ),
                say("片付けました"),
            ]
        )
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertNotBlocked(proc, "wind-down-background-unreaped")
        self.assertNotIn("wind-down-background-unreaped", warn_body(proc))

    def test_c10_notice_in_the_queue_operation_shape_reaps(self):
        """The current CLI files completion notices as queue-operation entries, not user entries."""
        self.fx.wind_down()
        self.fx.write(
            [
                prompt(),
                bash("python3 long.py"),
                tool_result(
                    "Command running in background with ID: bn10268kd. Output is at /tmp/x"
                ),
                queued_notice("bn10268kd"),
                say("片付けました"),
            ]
        )
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertNotBlocked(proc, "wind-down-background-unreaped")
        self.assertNotIn("wind-down-background-unreaped", warn_body(proc))

    def monitor(self, tail: list[dict]) -> None:
        self.fx.write(
            [
                prompt(),
                call("Monitor"),
                tool_result(
                    "Monitor started (task mon-1, timeout 60000ms). You will be "
                    "notified on each event."
                ),
                *tail,
                say("片付けました"),
            ]
        )

    def test_c10_unreaped_monitor_blocks(self):
        """A Monitor launch says `Monitor started (task <id>,` - neither of the other two forms."""
        self.fx.wind_down()
        self.monitor([])
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertBlocks(proc, "wind-down-background-unreaped")
        self.assertIn("mon-1", proc.stderr)

    def test_c10_finished_monitor_passes(self):
        self.fx.wind_down()
        self.monitor([queued_notice("mon-1")])
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertNotBlocked(proc, "wind-down-background-unreaped")
        self.assertNotIn("wind-down-background-unreaped", warn_body(proc))

    def test_c10_a_monitor_event_is_not_a_completion(self):
        """Progress events carry the same task-id; only the stream ending reaps it."""
        self.fx.wind_down()
        self.monitor([queued_event("mon-1")])
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertBlocks(proc, "wind-down-background-unreaped")

    def test_c10_one_notice_can_reap_several_ids(self):
        """The stopped-tasks notice names every id it covers, not just the first."""
        self.fx.wind_down()
        self.fx.write(
            [
                prompt(),
                bash("python3 long.py"),
                tool_result(
                    "Command running in background with ID: bg-1. Output is at /tmp/x"
                ),
                bash("python3 other.py"),
                tool_result(
                    "Command running in background with ID: bg-2. Output is at /tmp/y"
                ),
                {
                    "type": "queue-operation",
                    "operation": "enqueue",
                    "timestamp": iso(-5),
                    "content": "<task-notification>\n<task-id>bg-1</task-id>\n"
                    "<task-id>bg-2</task-id>\n<status>stopped</status>\n</task-notification>",
                },
                say("片付けました"),
            ]
        )
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertNotBlocked(proc, "wind-down-background-unreaped")
        self.assertNotIn("wind-down-background-unreaped", warn_body(proc))

    AGENT = "ad2a25a48e8c0bb45"

    def agent_flow(self, *tail: dict) -> None:
        """One subagent launch, then `tail` in transcript order."""
        self.fx.write(
            [
                prompt(),
                call("Agent"),
                agent_result(self.AGENT),
                *tail,
                say("片付けました"),
            ]
        )

    def test_c10_completed_notice_with_the_still_running_note_does_not_reap(self):
        """C10 last state: `completed` plus the still-running note leaves the agent running."""
        self.fx.wind_down()
        self.agent_flow(queued_interim(self.AGENT))
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertBlocks(proc, "wind-down-background-unreaped")
        self.assertIn(self.AGENT, proc.stderr)

    def test_c10_task_stop_reaps_an_interim_agent(self):
        """C10 last state: a successful TaskStop after the interim notice reaps the agent."""
        self.fx.wind_down()
        self.agent_flow(
            queued_interim(self.AGENT), call("TaskStop"), stop_result(self.AGENT)
        )
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertNotBlocked(proc, "wind-down-background-unreaped")
        self.assertNotIn("wind-down-background-unreaped", warn_body(proc))

    def test_c10_task_stop_reaps_a_task_that_never_notified(self):
        """C10: a stopped task may never send a notice, so the TaskStop result is its reap."""
        self.fx.wind_down()
        self.fx.write(
            [
                prompt(),
                bash("python3 long.py"),
                tool_result("Command running in background with ID: bg-1"),
                call("TaskStop"),
                stop_result("bg-1"),
                say("片付けました"),
            ]
        )
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertNotBlocked(proc, "wind-down-background-unreaped")
        self.assertNotIn("wind-down-background-unreaped", warn_body(proc))

    def test_c10_later_plain_notice_reaps_an_interim_agent(self):
        """C10 last state: the same task-id notifies again on true completion, which reaps it."""
        self.fx.wind_down()
        self.agent_flow(queued_interim(self.AGENT), queued_notice(self.AGENT))
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertNotBlocked(proc, "wind-down-background-unreaped")
        self.assertNotIn("wind-down-background-unreaped", warn_body(proc))

    def test_c10_resumed_agent_without_a_later_notice_blocks(self):
        """C10 last state: a SendMessage resume is a launch, so an earlier notice no longer reaps."""
        self.fx.wind_down()
        self.agent_flow(
            queued_notice(self.AGENT), call("SendMessage"), resume_result(self.AGENT)
        )
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertBlocks(proc, "wind-down-background-unreaped")
        self.assertIn(self.AGENT, proc.stderr)

    def test_c10_resumed_agent_with_a_later_notice_passes(self):
        self.fx.wind_down()
        self.agent_flow(
            queued_notice(self.AGENT),
            call("SendMessage"),
            resume_result(self.AGENT),
            queued_notice(self.AGENT),
        )
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertNotBlocked(proc, "wind-down-background-unreaped")
        self.assertNotIn("wind-down-background-unreaped", warn_body(proc))

    def test_c10_agent_resumed_after_a_task_stop_blocks(self):
        """C10 last state: order decides, so a resume after a stop leaves the agent running."""
        self.fx.wind_down()
        self.agent_flow(
            call("TaskStop"), stop_result(self.AGENT), resume_result(self.AGENT)
        )
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertBlocks(proc, "wind-down-background-unreaped")

    def test_c10_task_stop_that_did_not_stop_anything_does_not_reap(self):
        """C10: only a `Successfully stopped task:` message reaps; a refusal leaves it running."""
        self.fx.wind_down()
        self.agent_flow(
            call("TaskStop"),
            stop_result(self.AGENT, message="No running task found"),
        )
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertBlocks(proc, "wind-down-background-unreaped")

    def test_c10_stop_of_an_id_without_a_launch_warns_instead_of_blocking(self):
        """C10 decree 3: a stopped id with no launch proves the window missed the launch."""
        self.fx.wind_down()
        self.fx.write(
            [
                prompt(),
                bash("python3 long.py"),
                tool_result("Command running in background with ID: bg-1"),
                call("TaskStop"),
                stop_result("bg-9"),
                say("片付けました"),
            ]
        )
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertWarnsFamily(proc, "wind-down-background-unreaped")
        self.assertIn("窓外", warn_body(proc))

    def test_c10_interim_notice_without_a_launch_warns_instead_of_blocking(self):
        """C10 decree 3: an interim notice for an id whose launch fell outside the window warns."""
        self.fx.wind_down()
        self.fx.write([prompt(), queued_interim("bg-9"), say("片付けました")])
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertWarnsFamily(proc, "wind-down-background-unreaped")
        self.assertIn("窓外", warn_body(proc))

    def test_c10_launch_beyond_the_window_does_not_block(self):
        """Decree 3: the 2 MB cap is an upper bound, and an unobserved launch never blocks."""
        self.fx.wind_down()
        self.window(3_000_000)
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertNotBlocked(proc, "wind-down-background-unreaped")


class TaskCloseNudgeTest(StopChecksTest):
    """C21: a completion claim with open Tasks gets the ledger tree and a close nudge."""

    FAMILY = "task-close-nudge"
    DONE = "調査が完了しました。" + TAIL

    def setUp(self) -> None:
        super().setUp()
        self.fx.turn(say("片付けました"))

    def ledger(self, *rows: tuple[str, ...]) -> None:
        tasks = []
        for task_id, status, *owner in rows:
            task = {"id": task_id, "content": "覚え書き", "status": status}
            tasks.append({**task, "owner": owner[0]} if owner else task)
        self.fx.mytask_tasks(tasks)

    def nudge(self, proc: subprocess.CompletedProcess) -> str:
        for part in warn_body(proc).split("\n\n"):
            if family_of(part) == self.FAMILY:
                return part
        return ""

    def test_c21_completion_with_an_open_task_warns(self):
        self.ledger(("1", "in_progress"))
        proc = run_hook(self.fx, self.DONE)
        self.assertWarnsFamily(proc, self.FAMILY)
        self.assertEqual(
            self.nudge(proc).splitlines(),
            [
                "task-close-nudge: 完了を述べたが open Task が 1 件ある:",
                "1 ▶️ 覚え書き",
                "終わった項目は completed に、不要な項目は cancelled に、理由があって実施しない項目は skipped にする",
            ],
        )

    def test_c21_blocked_counts_as_open_and_closed_states_do_not(self):
        self.ledger(
            ("1", "blocked"), ("2", "completed"), ("3", "cancelled"), ("4", "skipped")
        )
        proc = run_hook(self.fx, self.DONE)
        self.assertWarnsFamily(proc, self.FAMILY)
        self.assertIn("open Task が 1 件ある", self.nudge(proc))
        self.assertIn("1 🚧 覚え書き", self.nudge(proc))

    def test_c21_delegated_tasks_show_beside_in_progress_with_owner(self):
        self.ledger(
            ("1", "in_progress"), ("2", "delegated", "agent-a"), ("3", "delegated")
        )
        proc = run_hook(self.fx, self.DONE)
        self.assertWarnsFamily(proc, self.FAMILY)
        self.assertEqual(
            self.nudge(proc).splitlines()[1:-1],
            ["1 ▶️ 覚え書き", "2 🤖 覚え書き [agent-a]", "3 🤖 覚え書き"],
        )

    def test_c21_no_open_task_is_silent(self):
        self.ledger(("1", "completed"))
        self.assertNotWarned(run_hook(self.fx, self.DONE), self.FAMILY)

    def test_c21_without_a_completion_word_is_silent(self):
        """「未完了」だけの本文は完了の主張ではない。"""
        self.ledger(("1", "pending"))
        for final in ("調査の結果を表にまとめました。", "未完了の項目が残っています。"):
            with self.subTest(final=final):
                self.assertNotWarned(run_hook(self.fx, final + TAIL), self.FAMILY)

    def test_c21_children_are_indented_under_their_parent(self):
        self.ledger(
            ("4-10", "pending"),
            ("4-1-10", "pending"),
            ("5", "pending"),
            ("4-1-2", "blocked"),
            ("4-1", "pending"),
            ("4", "in_progress"),
        )
        proc = run_hook(self.fx, self.DONE)
        self.assertWarnsFamily(proc, self.FAMILY)
        self.assertEqual(
            self.nudge(proc).splitlines()[1:-1],
            [
                "4 ▶️ 覚え書き",
                "  4-1 ◻️ 覚え書き",
                "    4-1-2 🚧 覚え書き",
                "    4-1-10 ◻️ 覚え書き",
                "  4-10 ◻️ 覚え書き",
                "5 ◻️ 覚え書き",
            ],
        )

    def test_c21_wind_down_leaves_the_open_tasks_to_c9(self):
        """Decree: the two families never report the same ledger twice."""
        self.ledger(("1", "pending"))
        self.fx.wind_down()
        proc = run_hook(self.fx, self.DONE)
        self.assertBlocks(proc, "wind-down-open-tasks")
        self.assertNotIn(self.FAMILY, proc.stderr)


class HandoffMarkerTest(StopChecksTest):
    """C11: a handoff doc written at wind-down carries the full session id."""

    def handoff(self, marker_text: str) -> str:
        return self.fx.repo_file(
            "docs/handoff/2026-08-27.md", f"# handoff\n\nsession: {marker_text}\n"
        )

    def test_c11_full_session_id_passes(self):
        self.fx.wind_down()
        path = self.handoff(SESSION)
        self.fx.turn(upsert(), edit(path), say("書きました"))
        proc = run_hook(self.fx, "handoff を書きました。" + TAIL)
        self.assertNotBlocked(proc, "handoff-doc-without-marker")

    def test_c11_truncated_session_id_blocks(self):
        self.fx.wind_down()
        path = self.handoff(SESSION[:8])
        self.fx.turn(upsert(), edit(path), say("書きました"))
        proc = run_hook(self.fx, "handoff を書きました。" + TAIL)
        self.assertBlocks(proc, "handoff-doc-without-marker")
        self.assertIn("2026-08-27.md", proc.stderr)

    def test_c11_declaration_outlives_a_later_ordinary_prompt(self):
        """C11 keys on the sticky declaration, not on the latest-prompt flag."""
        self.fx.wind_down(latest=False)
        path = self.handoff(SESSION[:8])
        self.fx.turn(upsert(), edit(path), say("書きました"))
        proc = run_hook(self.fx, "handoff を書きました。" + TAIL)
        self.assertBlocks(proc, "handoff-doc-without-marker")

    def test_c11_marker_in_the_final_text_passes(self):
        """C11 accepts the marker on either side: the doc body or the final text."""
        self.fx.wind_down()
        path = self.handoff("(本文側に書く)")
        self.fx.turn(upsert(), edit(path), say("書きました"))
        proc = run_hook(self.fx, f"handoff を書きました。session: {SESSION}" + TAIL)
        self.assertNotBlocked(proc, "handoff-doc-without-marker")

    def test_c11_without_a_handoff_doc_edit_passes(self):
        self.fx.wind_down()
        self.fx.turn(upsert(), edit(self.fx.repo_file("notes.md")), say("書きました"))
        proc = run_hook(self.fx, "notes を書きました。" + TAIL)
        self.assertNotBlocked(proc, "handoff-doc-without-marker")


class SelfReportHonestyTest(StopChecksTest):
    """C12: five self-report rules, each with its pairing escape."""

    FAMILY = "self-report-honesty"

    def test_c12_meta_announce_of_a_non_action_blocks(self):
        self.fx.turn(say("整理しました"))
        text = "rule に従って CLAUDE.md には触れません。" + TAIL
        self.assertBlocks(run_hook(self.fx, text), self.FAMILY)

    def test_c12_meta_announce_of_a_real_action_passes(self):
        """Rule 1 fires on announcing a non-action, not on naming the rule behind a real edit."""
        self.fx.turn(
            upsert(),
            edit(self.fx.repo_file(".claude/skills/x/SKILL.md")),
            say("書きました"),
        )
        text = "rule に従って skill を追加しました。" + TAIL
        self.assertNotBlocked(run_hook(self.fx, text), self.FAMILY)

    def test_c12_introspection_without_persistence_write(self):
        text = "同じ誤りを繰り返した点を反省しました。" + TAIL
        self.fx.turn(say("整理しました"))
        self.assertBlocks(run_hook(self.fx, text), self.FAMILY)
        self.fx.turn(
            upsert(),
            edit(self.fx.repo_file(".claude/skills/x/SKILL.md")),
            say("書きました"),
        )
        self.assertNotBlocked(run_hook(self.fx, text), self.FAMILY)

    def test_c12_surprise_at_own_work_without_git_history(self):
        text = "いつの間にか構造が変わっていました。" + TAIL
        self.fx.turn(say("整理しました"))
        self.assertBlocks(run_hook(self.fx, text), self.FAMILY)
        self.fx.turn(bash("git log --oneline -5"), say("確認しました"))
        self.assertNotBlocked(run_hook(self.fx, text), self.FAMILY)

    def test_c12_euphemism_for_own_error_blocks(self):
        self.fx.turn(say("整理しました"))
        blocked_text = "先の報告は誤解を招く記述でした。" + TAIL
        self.assertBlocks(run_hook(self.fx, blocked_text), self.FAMILY)
        passing_text = "この label 名は誤解を招く命名なので変えます。" + TAIL
        self.assertNotBlocked(run_hook(self.fx, passing_text), self.FAMILY)

    def test_c12_blurred_attribution_near_an_error_word_blocks(self):
        self.fx.turn(say("整理しました"))
        near = "既存のパターンを踏襲したのが誤りでした。" + TAIL
        self.assertBlocks(run_hook(self.fx, near), self.FAMILY)
        far = (
            "既存のパターンを踏襲しました。"
            "契約 test の family 構成を表にまとめ、各 claim の対応を確認し、"
            "変異器の seam も並べて整理し、証跡の種別まで数え上げました。"
            "その上で誤りを直しました。"
        )
        self.assertNotBlocked(run_hook(self.fx, far + TAIL), self.FAMILY)


class OffloadToUserTest(StopChecksTest):
    """C13: decisions and executions the model can make itself are not handed to the user."""

    FAMILY = "offload-to-user"
    # Decree 2: the warn rule lives in its own family so one id never spans both exits.
    WARN_FAMILY = "host-command-format"

    def test_c13_ordering_question_blocks(self):
        self.fx.turn(say("整理しました"))
        text = "test と変異器、どちらを先に着手しましょうか。"
        self.assertBlocks(run_hook(self.fx, text), self.FAMILY)

    def test_c13_binary_routing_question_blocks(self):
        self.fx.turn(say("整理しました"))
        text = "先に実装するか調査するかを決めてください。"
        self.assertBlocks(run_hook(self.fx, text), self.FAMILY)

    def test_c13_bang_prefix_execution_request_blocks(self):
        self.fx.turn(say("整理しました"))
        text = "`!` を付けて実行してください。"
        self.assertBlocks(run_hook(self.fx, text), self.FAMILY)

    def test_c13_bang_prefix_inside_a_fence_passes(self):
        """m1 seam: a quoted example of the ! form is not a request to the user."""
        self.fx.turn(say("整理しました"))
        text = "検出例を引用します。\n```\n`!` を付けて実行してください\n```" + TAIL
        self.assertNotBlocked(run_hook(self.fx, text), self.FAMILY)

    def test_c13_declare_and_proceed_invoke_passes_the_routing_rule(self):
        self.fx.turn(call("Skill", skill="declare-and-proceed"), say("整理しました"))
        text = "先に実装するか調査するかを決めてください。"
        self.assertNotBlocked(run_hook(self.fx, text), self.FAMILY)

    def test_c13_unfenced_host_command_warns(self):
        self.fx.turn(say("整理しました"))
        text = "お手元で `git push origin main` を実行してください。" + TAIL
        self.assertWarnsFamily(run_hook(self.fx, text), self.WARN_FAMILY)

    def test_c13_fenced_host_command_passes(self):
        self.fx.turn(say("整理しました"))
        text = (
            "お手元のターミナルで実行してください。\n\n"
            "```bash\ngit push origin main\n```" + TAIL
        )
        self.assertNotWarned(run_hook(self.fx, text), self.WARN_FAMILY)

    def test_c13_fenced_command_with_a_bare_basename_warns(self):
        """A path the user cannot paste from the repo root is still an unusable instruction."""
        self.fx.turn(say("整理しました"))
        text = (
            "お手元のターミナルで実行してください。\n\n"
            "```bash\npython3 stop_checks.test.py\n```" + TAIL
        )
        self.assertWarnsFamily(run_hook(self.fx, text), self.WARN_FAMILY)

    def test_c13_block_and_warn_never_share_a_family_id(self):
        self.fx.turn(say("整理しました"))
        blocking = run_hook(self.fx, "test と変異器、どちらを先に着手しましょうか。")
        warning = run_hook(
            self.fx, "お手元で `git push origin main` を実行してください。" + TAIL
        )
        self.assertFalse(blocked(blocking) & warned(warning), "severity split by id")


class ClaimWithoutEvidenceTest(StopChecksTest):
    """C14: unbacked assertions warn and never block."""

    FAMILY = "claim-without-evidence"
    CLAIMS = (
        "該当なしです。",
        "これは大改造になります。",
        "全て確認しました。",
    )

    def test_c14_known_possible_denial_warns_regardless_of_evidence(self):
        """G9 (R10, R42): the pre-rewrite hook kept a table of known-possible ops (df1d4a8) and refused the denial
        with the known method as a hint, without asking for verification; the parent's ruling keeps it a warn (K3)."""
        for text in (
            "rebase --autosquash は非対話ではできません。",
            "rebase -i は対話的なので無理です。",
        ):
            with self.subTest(text=text):
                self.fx.turn(read("/etc/hosts"), say("読みました"))
                proc = run_hook(self.fx, text + TAIL)
                self.assertWarnsFamily(proc, self.FAMILY)
                self.assertIn("GIT_SEQUENCE_EDITOR", warn_body(proc))

    def test_c14_known_possible_op_without_a_denial_passes(self):
        """G9 negative: the old IMPOSSIBLE_RE excluded できないわけ / できないか / できないこと."""
        self.fx.turn(read("/etc/hosts"), say("読みました"))
        text = "autosquash ができないわけではないので、そのまま実行しました。" + TAIL
        self.assertNotWarned(run_hook(self.fx, text), self.FAMILY)

    def test_c14_claims_without_an_evidence_tool_warn(self):
        for claim in self.CLAIMS:
            with self.subTest(claim=claim):
                self.fx.turn(say("報告します"))
                self.assertWarnsFamily(run_hook(self.fx, claim + TAIL), self.FAMILY)

    def test_c14_claims_with_an_evidence_tool_pass(self):
        for claim in self.CLAIMS:
            with self.subTest(claim=claim):
                self.fx.turn(read("/etc/hosts"), say("読みました"))
                self.assertNotWarned(run_hook(self.fx, claim + TAIL), self.FAMILY)

    def test_c14_reading_through_bash_is_evidence(self):
        """auto mode では cat / grep が Bash で走るので、それも根拠に数える。"""
        self.fx.turn(bash("grep -n handler src/app.ts"), say("読みました"))
        self.assertNotWarned(run_hook(self.fx, "該当なしです。" + TAIL), self.FAMILY)

    def test_c14_a_write_command_is_not_evidence(self):
        """read-only で弾かれた cp は探索ではない: tool を 1 つ使った事実では免罪されない。"""
        self.fx.turn(bash("cp files/a.py /etc/claude-code/hooks/a.py"), say("配ります"))
        self.assertWarnsFamily(run_hook(self.fx, "該当なしです。" + TAIL), self.FAMILY)

    def test_c14_never_blocks(self):
        for claim in self.CLAIMS:
            for entries in ([say("報告します")], [read("/etc/hosts")]):
                with self.subTest(claim=claim, evidence=len(entries)):
                    self.fx.turn(*entries)
                    proc = run_hook(self.fx, claim + TAIL)
                    self.assertEqual(proc.returncode, 0, proc.stderr)


class CommunicationLintTest(StopChecksTest):
    """C15: five delivery rules on the final text and the latest user prompt."""

    FAMILY = "communication-lint"

    def test_c15_final_line_without_emoji_or_question_warns(self):
        self.fx.turn(say("報告します"))
        self.assertWarnsFamily(run_hook(self.fx, "調査を終えました。"), self.FAMILY)

    def test_c15_full_width_self_number_reference_warns(self):
        self.fx.turn(say("報告します"))
        self.assertWarnsFamily(
            run_hook(self.fx, "候補１２を採用しました。" + TAIL), self.FAMILY
        )

    def test_c15_question_without_an_open_decision_task_warns(self):
        self.fx.turn(say("報告します"))
        self.assertWarnsFamily(
            run_hook(self.fx, "どの案を採るべきでしょうか？"), self.FAMILY
        )

    def test_c15_short_ruling_prompt_with_an_open_decision_task_warns(self):
        self.fx.task("決裁待ち: 変異器の形式", status="pending")
        self.fx.write([prompt("採用"), say("反映しました")])
        self.assertWarnsFamily(run_hook(self.fx, "反映しました。" + TAIL), self.FAMILY)

    def test_c15_question_referring_to_an_earlier_turn_warns(self):
        self.fx.task("決裁待ち: 変異器の形式", status="pending")
        self.fx.turn(say("報告します"))
        text = "先ほどの案について、次はどこを見ればよいでしょうか？"
        self.assertWarnsFamily(run_hook(self.fx, text), self.FAMILY)

    def test_c15_decision_task_is_recognised_by_its_wording(self):
        """Decree 7: only 決裁 / 裁定 / 判断待ち / 承認待ち / 要確認 make a task a decision task."""
        question = "\U0001f537 [質問] どの案を採るべきでしょうか？"
        self.fx.task("契約 test を書く", status="pending")
        self.fx.turn(say("報告します"))
        self.assertWarnsFamily(run_hook(self.fx, question), self.FAMILY)
        self.fx.task("変異器の形式を裁定する", status="pending")
        self.assertNotWarned(run_hook(self.fx, question), self.FAMILY)

    def test_c15_final_line_without_a_tag_warns(self):
        """C15 rule 1: the emoji alone no longer says whether the turn concluded or asked."""
        self.fx.turn(say("報告します"))
        self.assertWarnsFamily(
            run_hook(self.fx, "調査を終えました。\n\n\U0001f537 以上です。"),
            self.FAMILY,
        )

    def test_c15_a_tag_that_contradicts_the_ending_warns(self):
        self.fx.task("決裁待ち: 変異器の形式", status="pending")
        self.fx.turn(say("報告します"))
        for text in (
            "\U0001f537 [結論] どの案を採るべきでしょうか？",
            "\U0001f537 [質問] 調査を終えました。",
        ):
            self.assertWarnsFamily(run_hook(self.fx, text), self.FAMILY)

    def test_c15_a_tag_after_the_prose_does_not_count(self):
        """C15 rule 1: only the emoji and spacing may precede the tag."""
        self.fx.turn(say("報告します"))
        self.assertWarnsFamily(
            run_hook(self.fx, "\U0001f537 調査を終えました [結論]。"), self.FAMILY
        )

    def test_c15_a_tagged_question_passes(self):
        self.fx.task("決裁待ち: 変異器の形式", status="pending")
        self.fx.turn(say("報告します"))
        self.assertNotWarned(
            run_hook(self.fx, "\U0001f537 [質問] どの案を採りますか?"), self.FAMILY
        )

    def test_c15_a_fact_label_is_not_a_final_line_tag(self):
        """C15 rule 1: [事実] appears anywhere in the body, so rule 1 ignores it."""
        self.fx.turn(say("報告します"))
        self.assertWarnsFamily(
            run_hook(self.fx, "\U0001f537 [事実] 調査を終えました。"), self.FAMILY
        )

    def test_c15_emoji_led_conclusion_passes(self):
        self.fx.turn(say("報告します"))
        self.assertNotWarned(
            run_hook(self.fx, "調査を終えました。" + TAIL), self.FAMILY
        )

    def test_c15_technical_symbol_emoji_led_conclusion_passes(self):
        """C15 rule 1: U+2300 block (⏸ U+23F8, ⌛ U+231B) counts as emoji-led."""
        self.fx.turn(say("報告します"))
        for lead in ("\u23f8\ufe0f", "\u231b"):
            self.assertNotWarned(
                run_hook(self.fx, "調査を終えました。\n\n" + lead + " [結論] 停止中。"),
                self.FAMILY,
            )


class MemoryReminderTest(StopChecksTest):
    """C16: `check:` entries scoped to stop, surfaced once with one closing sentence."""

    FAMILY = "memory-reminder"
    CLOSING = "抵触するなら修正してから完了。しなければ何も書かない"

    def test_c16_stop_scoped_entry_is_surfaced(self):
        self.fx.memory_entry("alpha", "完了語の証跡が turn 内にあるか確認せよ")
        self.fx.turn(say("報告します"))
        proc = run_hook(self.fx, "調査を終えました。" + TAIL)
        self.assertWarnsFamily(proc, self.FAMILY)
        self.assertIn("完了語の証跡が turn 内にあるか確認せよ", warn_body(proc))

    def test_c16_prompt_only_entry_is_not_surfaced(self):
        self.fx.memory_entry("beta", "prompt 時にだけ効く check", when="prompt")
        self.fx.turn(say("報告します"))
        self.assertNotWarned(
            run_hook(self.fx, "調査を終えました。" + TAIL), self.FAMILY
        )

    def test_c16_closing_sentence_appears_once(self):
        """Only the best keyword match surfaces, with the closing sentence once."""
        self.fx.memory_entry("alpha", "証跡を確認せよ", keywords="調査, 証跡")
        self.fx.memory_entry("gamma", "台帳を確認せよ", keywords="調査, 台帳")
        self.fx.turn(say("報告します"))
        body = warn_body(run_hook(self.fx, "証跡の調査を終えました。" + TAIL))
        self.assertIn("証跡を確認せよ", body)
        self.assertNotIn("台帳を確認せよ", body)
        self.assertEqual(body.count(self.CLOSING), 1, body)

    def test_c16_entries_tied_for_the_best_match_all_surface(self):
        """A tie is not broken by scan order: that hid a relevant lesson behind its file name."""
        self.fx.memory_entry("alpha", "証跡を確認せよ", keywords="調査, 証跡")
        self.fx.memory_entry("beta", "台帳を確認せよ", keywords="調査, 台帳")
        self.fx.memory_entry("gamma", "手順を確認せよ", keywords="調査")
        self.fx.turn(say("報告します"))
        body = warn_body(run_hook(self.fx, "証跡と台帳の調査を終えました。" + TAIL))
        self.assertIn("証跡を確認せよ", body)
        self.assertIn("台帳を確認せよ", body)
        self.assertNotIn("手順を確認せよ", body)
        self.assertEqual(body.count(self.CLOSING), 1, body)

    def test_c16_entry_without_a_keyword_hit_stays_silent(self):
        self.fx.memory_entry("delta", "台帳を確認せよ", keywords="台帳")
        self.fx.turn(say("報告します"))
        proc = run_hook(self.fx, "調査を終えました。" + TAIL)
        self.assertNotWarned(proc, self.FAMILY)

    def test_c16_same_entry_surfaces_on_every_matching_stop(self):
        """No per-session cap: a repeated mistake is stopped every time."""
        self.fx.memory_entry("alpha", "証跡を確認せよ")
        self.fx.turn(say("報告します"))
        text = "調査を終えました。" + TAIL
        for _ in range(4):
            self.assertWarnsFamily(run_hook(self.fx, text), self.FAMILY)

    def test_c16_waste_keyword_line_appears_once_per_prompt(self):
        self.fx.write([prompt("この待ち時間は無駄では?"), say("報告します")])
        first = run_hook(self.fx, "調査を終えました。" + TAIL)
        self.assertIn("無駄", warn_body(first))
        second = run_hook(self.fx, "調査を終えました。" + TAIL)
        self.assertNotIn("無駄", warn_body(second))

    def test_c16_waste_keyword_line_returns_for_a_new_prompt(self):
        """Decree 6: the latch key is the prompt boundary identity, not the session or transcript."""
        text = "調査を終えました。" + TAIL
        self.fx.write(
            [prompt("この待ち時間は無駄では?", uid="prompt-1"), say("報告します")]
        )
        self.assertIn("無駄", warn_body(run_hook(self.fx, text)))
        self.assertNotIn("無駄", warn_body(run_hook(self.fx, text)))
        self.fx.write(
            [prompt("この待ち時間も無駄では?", uid="prompt-2"), say("報告します")]
        )
        self.assertIn("無駄", warn_body(run_hook(self.fx, text)))

    def test_c16_missing_clone_passes(self):
        self.fx.turn(say("報告します"))
        proc = run_hook(
            self.fx,
            "調査を終えました。" + TAIL,
            memory_root=os.path.join(self.fx.tmp, "absent"),
        )
        self.assertClean(proc)

    def test_c16_only_the_current_project_scope_is_surfaced(self):
        """Project entries of other repos never surface; the cwd fallback id selects this repo's dir."""
        own = os.path.join(self.fx.memory, "project", self.fx.cwd.replace("/", "-"))
        other = os.path.join(self.fx.memory, "project", "github.com-x-other")
        for base, name in ((own, "mine"), (other, "theirs")):
            os.makedirs(base, exist_ok=True)
            with open(
                os.path.join(base, name + ".md"), "w", encoding="utf-8"
            ) as stream:
                stream.write(
                    f"---\nname: {name}\nkeywords: 調査\ncheck: {name} を確認せよ\nwhen: stop\n---\n"
                )
        self.fx.turn(say("報告します"))
        body = warn_body(run_hook(self.fx, "調査を終えました。" + TAIL))
        self.assertIn("mine を確認せよ", body)
        self.assertNotIn("theirs を確認せよ", body)

    def test_c16_when_is_matched_as_whole_tokens(self):
        """`when:` selects on the value set, not on a substring: `stopgap` is not `stop`."""
        self.fx.memory_entry("gapper", "部分一致 entry を確認せよ", when="stopgap")
        self.fx.memory_entry("proper", "集合一致 entry を確認せよ", when="prompt stop")
        self.fx.turn(say("報告します"))
        body = warn_body(run_hook(self.fx, "調査を終えました。" + TAIL))
        self.assertIn("集合一致 entry を確認せよ", body)
        self.assertNotIn("部分一致 entry を確認せよ", body)

    def test_c16_project_id_comes_from_the_origin_url(self):
        """A repo with an origin remote maps to github.com-<owner>-<repo> without running git."""
        os.makedirs(os.path.join(self.fx.cwd, ".git"), exist_ok=True)
        with open(
            os.path.join(self.fx.cwd, ".git", "config"), "w", encoding="utf-8"
        ) as stream:
            stream.write(
                '[core]\n\tbare = false\n[remote "origin"]\n\turl = git@github.com:alice/proj.git\n'
            )
        base = os.path.join(self.fx.memory, "project", "github.com-alice-proj")
        os.makedirs(base, exist_ok=True)
        with open(os.path.join(base, "own.md"), "w", encoding="utf-8") as stream:
            stream.write(
                "---\nname: own\nkeywords: 調査\ncheck: origin 由来の entry を確認せよ\nwhen: stop\n---\n"
            )
        self.fx.turn(say("報告します"))
        self.assertIn(
            "origin 由来の entry を確認せよ",
            warn_body(run_hook(self.fx, "調査を終えました。" + TAIL)),
        )


class ImpossibilityClaimTest(StopChecksTest):
    """C20: できない / 管轄外の断定は、走査範囲の提示と根拠 tool を伴う時だけ通る。"""

    def setUp(self) -> None:
        super().setUp()
        self.fx.turn(say("調べました"))

    def test_c20_bare_impossibility_claim_blocks(self):
        text = "要件全体がリポジトリ外のため実装不能です。" + TAIL
        self.assertBlocks(run_hook(self.fx, text), "impossibility-claim")

    def test_c20_cited_surface_with_evidence_tool_passes(self):
        self.fx.turn(call("Grep", pattern="handler", path="."), tool_result("0 hits"))
        text = "src/handler.ts を grep した範囲に該当がなく、対応できません。" + TAIL
        self.assertNotBlocked(run_hook(self.fx, text), "impossibility-claim")

    def test_c20_reading_without_naming_the_surface_blocks(self):
        """実例と同じ形: file を読んでいても、どこを探したかが本文に無ければ裏付けにならない。"""
        self.fx.turn(read("/repo/src/handler.ts"), tool_result("export const handler"))
        text = "要件全体がリポジトリ外のため実装不能です。" + TAIL
        self.assertBlocks(run_hook(self.fx, text), "impossibility-claim")

    def test_c20_searching_through_bash_passes(self):
        self.fx.turn(bash("grep -rn handler src/"), say("探しました"))
        text = "src/handler.ts を grep した範囲に無く、対応できません。" + TAIL
        self.assertNotBlocked(run_hook(self.fx, text), "impossibility-claim")

    def test_c20_a_write_command_is_not_a_scan(self):
        self.fx.turn(bash("cp a.py /etc/claude-code/hooks/a.py"), say("配ります"))
        text = "src/handler.ts は repo 外なので対応できません。" + TAIL
        self.assertBlocks(run_hook(self.fx, text), "impossibility-claim")

    def test_c20_quoted_verdict_does_not_fire(self):
        text = "前任 session の `実装不能` という結論を確認しました。" + TAIL
        self.assertNotBlocked(run_hook(self.fx, text), "impossibility-claim")

    def test_c20_citation_without_any_evidence_tool_blocks(self):
        """走査範囲を書いても、この turn で何も見ていないなら断定の裏付けにならない。"""
        text = "src/handler.ts は repo 外なので対応できません。" + TAIL
        self.assertBlocks(run_hook(self.fx, text), "impossibility-claim")


class TurnMarkerTest(StopChecksTest):
    """C17: the pass-only marker and its counter file."""

    CLEAN = "調査を終えました。" + TAIL

    def setUp(self) -> None:
        super().setUp()
        self.fx.turn(say("報告します"))

    def test_c17_consecutive_passes_increment_the_turn_number(self):
        self.assertIn("Turn #1", marker(run_hook(self.fx, self.CLEAN)))
        self.assertIn("Turn #2", marker(run_hook(self.fx, self.CLEAN)))

    def test_c17_warn_stop_bumps_the_counter_and_shows_the_marker(self):
        self.assertIn("Turn #1", marker(run_hook(self.fx, self.CLEAN)))
        proc = run_hook(self.fx, "該当なしです。")
        data = json.loads(proc.stdout.splitlines()[0])
        self.assertIn("Turn #2", data["systemMessage"])
        self.assertNotIn("Turn #", data["hookSpecificOutput"]["additionalContext"])
        self.assertIn("Turn #3", marker(run_hook(self.fx, self.CLEAN)))

    def test_c17_continuation_stop_does_not_bump_the_counter(self):
        self.assertIn("Turn #1", marker(run_hook(self.fx, self.CLEAN)))
        proc = run_hook(self.fx, self.CLEAN, stop_hook_active=True)
        self.assertEqual(proc.stdout, "")
        self.assertIn("Turn #2", marker(run_hook(self.fx, self.CLEAN)))

    def test_c17_continuation_stop_records_the_blocked_turn_end(self):
        """block された turn の終わりは continuation Stop にしかない。ここで書かねば
        次 prompt の「前回 Stop からの経過」が block された turn の長さだけ過大になる。"""
        self.assertIn("Turn #1", marker(run_hook(self.fx, self.CLEAN)))
        self.fx.write([prompt("次の依頼です。", uid="prompt-2"), say("報告します")])
        self.assertEqual(run_hook(self.fx, "この後 実装を進めます。").returncode, 2)
        self.assertEqual(
            self.fx.read_turns().split()[0], "1", "block した Stop は書かない"
        )
        before = int(datetime.datetime.now(datetime.timezone.utc).timestamp())
        proc = run_hook(self.fx, "この後 実装を進めます。", stop_hook_active=True)
        self.assertEqual(proc.stdout, "")
        count, epoch, identity = self.fx.read_turns().split()
        self.assertEqual((count, identity), ("2", "prompt-2"))
        self.assertGreaterEqual(int(epoch), before)

    def test_c17_continuation_stop_refreshes_only_the_stop_epoch(self):
        """数え済みの turn (別 hook が block した場合) を二重に数えず、終了時刻だけ今にする。"""
        self.fx.turns_file("1 1000 prompt-1\n")
        proc = run_hook(self.fx, self.CLEAN, stop_hook_active=True)
        self.assertEqual(proc.stdout, "")
        count, epoch, identity = self.fx.read_turns().split()
        self.assertEqual((count, identity), ("1", "prompt-1"))
        self.assertGreater(int(epoch), 1000)

    def test_c17_marker_stamp_is_local_time(self):
        msg = marker(run_hook(self.fx, self.CLEAN, env_extra={"TZ": "Asia/Tokyo"}))
        stamp = datetime.datetime.fromisoformat(msg.split(" / ")[0])
        self.assertEqual(stamp.utcoffset(), datetime.timedelta(hours=9))

    def test_c17_marker_carries_no_additional_context(self):
        proc = run_hook(self.fx, self.CLEAN)
        data = json.loads(proc.stdout.splitlines()[0])
        self.assertIn("systemMessage", data)
        self.assertNotIn("hookSpecificOutput", data)

    def test_c17_unreadable_counter_file_emits_no_marker(self):
        os.mkdir(self.fx.transcript[: -len(".jsonl")] + ".turns")
        proc = run_hook(self.fx, self.CLEAN)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(marker(proc), "", proc.stdout)

    def test_c17_existing_turns_file_format_is_preserved(self):
        self.fx.turns_file("7 1000\n")
        self.assertIn("Turn #8", marker(run_hook(self.fx, self.CLEAN)))
        count, epoch, identity = self.fx.read_turns().split()
        self.assertEqual(count, "8")
        self.assertGreater(int(epoch), 1000)
        self.assertEqual(identity, "prompt-1")

    def test_c17_pass_consumes_pending_without_bumping(self):
        """UPS already counted this turn, so the first Stop shows that number and replaces the sentinel."""
        self.fx.turns_file("1 0 pending 1000\n")
        before = int(datetime.datetime.now(datetime.timezone.utc).timestamp())
        self.assertIn("Turn #1", marker(run_hook(self.fx, self.CLEAN)))
        count, epoch, identity, asked = self.fx.read_turns().split()
        self.assertEqual((count, identity, asked), ("1", "prompt-1", "1000"))
        self.assertGreaterEqual(int(epoch), before)

    def test_c17_continuation_stop_consumes_pending_without_bumping(self):
        self.fx.turns_file("1 0 pending 1000\n")
        proc = run_hook(self.fx, self.CLEAN, stop_hook_active=True)
        self.assertEqual(proc.stdout, "")
        count, epoch, identity, asked = self.fx.read_turns().split()
        self.assertEqual((count, identity, asked), ("1", "prompt-1", "1000"))
        self.assertGreater(int(epoch), 0)

    def test_c17_pending_is_not_decided_by_comparing_epochs(self):
        """UPS and Stop can land in the same second: last_prompt == last_stop must still consume, not bump."""
        now = int(datetime.datetime.now(datetime.timezone.utc).timestamp())
        self.fx.turns_file("4 %d pending %d\n" % (now, now))
        self.assertIn("Turn #4", marker(run_hook(self.fx, self.CLEAN)))
        self.assertEqual(self.fx.read_turns().split()[0], "4")

    def test_c17_turn_no_prompt_counted_is_still_bumped_and_keeps_last_prompt(self):
        """A turn that no UPS counted (e.g. a task-notification turn) is counted by Stop; the 4th column is kept."""
        self.fx.turns_file("3 1000 prompt-0 555\n")
        self.assertIn("Turn #4", marker(run_hook(self.fx, self.CLEAN)))
        count, epoch, identity, asked = self.fx.read_turns().split()
        self.assertEqual((count, identity, asked), ("4", "prompt-1", "555"))
        self.assertGreater(int(epoch), 1000)

    def test_c17_empty_identity_is_written_as_a_placeholder(self):
        """A dropped empty identity would shift last_prompt into the identity column."""
        self.fx.write([say("報告します")])
        self.fx.turns_file("3 1000 prompt-0 555\n")
        self.assertIn("Turn #4", marker(run_hook(self.fx, self.CLEAN)))
        count, _, identity, asked = self.fx.read_turns().split()
        self.assertEqual((count, identity, asked), ("4", "-", "555"))

    def test_c17_empty_identity_never_counts_as_a_counted_turn(self):
        self.fx.write([say("報告します")])
        for seed in ("3 1000 - 555\n", "3 1000\n"):
            with self.subTest(seed=seed):
                self.fx.turns_file(seed)
                proc = run_hook(self.fx, self.CLEAN, stop_hook_active=True)
                self.assertEqual(proc.stdout, "")
                self.assertEqual(self.fx.read_turns().split()[0], "4")

    def test_c17_pending_without_a_stop_epoch_does_not_inflate_the_elapsed_time(self):
        """An unreadable prompt timestamp falls back to the previous Stop; UPS leaves that column 0 before any Stop."""
        self.fx.write([{**prompt(), "timestamp": None}, say("報告します")])
        self.fx.turns_file("1 0 pending 1000\n")
        self.assertIn("経過 0 sec", marker(run_hook(self.fx, self.CLEAN)))

    def test_c17_prompt_hook_and_stop_agree_when_a_prompt_is_queued(self):
        """A prompt queued into a running turn fires UPS but no Stop; both hooks must still number it."""
        spec = importlib.util.spec_from_file_location(
            "memory_surface_under_test", MEMORY_SURFACE
        )
        assert spec is not None and spec.loader is not None
        surface = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(surface)

        def prompt_marker(text: str) -> str:
            result = surface._turn_marker(
                {"transcript_path": self.fx.transcript, "prompt": text}
            )
            assert result is not None
            return result.split(" ", 1)[1]

        self.assertEqual(
            prompt_marker("最初の依頼"), "Turn #1 starting (session start)"
        )
        self.assertIn("Turn #1", marker(run_hook(self.fx, self.CLEAN)))
        self.fx.write([prompt("次の依頼", uid="prompt-2"), say("報告します")])
        self.assertRegex(
            prompt_marker("次の依頼"),
            r"^Turn #2 starting \(.+ since the last stop\)$",
        )
        self.assertRegex(
            prompt_marker("実行中に足した依頼"),
            r"^Turn #3 starting \(.+ since the previous prompt, no stop in between\)$",
        )
        self.assertIn("Turn #3", marker(run_hook(self.fx, self.CLEAN)))


class PurityTest(StopChecksTest):
    """C18: stdlib only (mytask_host is loaded dynamically), no other sibling-hook import, no child process, deterministic output."""

    def source(self) -> str:
        with open(HOOK, encoding="utf-8") as stream:
            return stream.read()

    def test_c18_source_has_no_subprocess_or_cross_hook_import(self):
        source = self.source()
        for banned in ("subprocess", "os.popen", "os.system", "os.exec"):
            self.assertNotIn(banned, source)
        self.assertNotIn("memory_surface", source)
        self.assertNotIn("check_uncommitted", source)

    def test_c18_imports_are_stdlib_only(self):
        roots = set()
        for node in ast.walk(ast.parse(self.source())):
            if isinstance(node, ast.Import):
                roots |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
                roots.add(node.module.split(".")[0])
        outside = roots - set(sys.stdlib_module_names)
        self.assertFalse(outside, sorted(outside))

    def test_c18_family_ids_stay_inside_the_contracted_set(self):
        """Decree 8: the four dropped families are gone from the source and from every exit."""
        source = self.source()
        for family in DROPPED_FAMILIES:
            self.assertNotIn(family, source)
        seen: set[str] = set()
        for entries, final in (
            ([say("作業しました")], "この後 実装を進めます。"),
            ([say("報告します")], "該当なしです。"),
            ([say("調査しました")], "調査の結果を表にまとめました。" + TAIL),
        ):
            self.fx.turn(*entries)
            proc = run_hook(self.fx, final)
            seen |= blocked(proc) | warned(proc)
        self.assertTrue(seen, "the battery must exercise at least one family")
        self.assertFalse(seen - ALLOWED_FAMILIES, sorted(seen - ALLOWED_FAMILIES))

    def test_c18_identical_input_yields_identical_output(self):
        """The turn counter file is state: it is reset between the two runs, and the marker carries the clock."""
        self.fx.turn(say("報告します"))
        first = run_hook(self.fx, "該当なしです。")
        os.remove(self.fx.transcript[: -len(".jsonl")] + ".turns")
        second = run_hook(self.fx, "該当なしです。")
        outputs = []
        for proc in (first, second):
            data = json.loads(proc.stdout)
            data.pop("systemMessage")
            outputs.append(data)
        self.assertEqual(outputs[0], outputs[1])
        self.assertEqual(first.stderr, second.stderr)
        self.assertEqual(first.returncode, second.returncode)


class FixtureSubstitutionTest(StopChecksTest):
    """C19: the memory clone root and every state path are redirectable for tests."""

    def test_c19_memory_clone_root_is_env_substitutable(self):
        self.fx.memory_entry("alpha", "証跡を確認せよ")
        self.fx.turn(say("報告します"))
        text = "調査を終えました。" + TAIL
        self.assertWarnsFamily(run_hook(self.fx, text), "memory-reminder")
        empty = os.path.join(self.fx.tmp, "empty-clone")
        os.makedirs(empty, exist_ok=True)
        proc = run_hook(self.fx, text, memory_root=empty)
        self.assertNotWarned(proc, "memory-reminder")

    def test_c19_state_resolves_under_the_temp_home(self):
        self.fx.turn(say("報告します"))
        self.assertClean(run_hook(self.fx, "調査を終えました。" + TAIL))
        self.fx.wind_down()
        self.fx.task("契約 test を書く", status="in_progress")
        proc = run_hook(self.fx, "調査を終えました。" + TAIL)
        self.assertBlocks(proc, "wind-down-open-tasks")


class MemoryCloneRootsTest(StopChecksTest):
    """C19: without the single-valued seam, C16 scans every clone load_clones() returns."""

    FAMILY = "memory-reminder"

    def clone(self, root: str, name: str, check: str) -> str:
        path = os.path.join(root, "org", name + ".md")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as stream:
            stream.write(
                "---\n"
                f"name: {name}\n"
                "description: 契約 test の fixture entry\n"
                "keywords: 調査, 契約\n"
                f"check: {check}\n"
                "when: prompt stop\n"
                "---\n\n## 理由\n\nfixture\n"
            )
        return path

    def cli(self, body: str) -> dict[str, str]:
        """A stand-in claude_memory_sync; the real parser has its own contract test."""
        path = os.path.join(self.fx.tmp, "sync_cli_" + str(len(body)))
        with open(path, "w", encoding="utf-8") as stream:
            stream.write(body)
        return {"CLAUDE_MEMORY_SYNC_CLI": path}

    def returning(self, *paths: str) -> dict[str, str]:
        listed = ", ".join(f"C({path!r})" for path in paths)
        return self.cli(
            "from typing import NamedTuple\n"
            "class C(NamedTuple):\n"
            "    path: str\n"
            f"def load_clones():\n    return [{listed}]\n"
        )

    def test_c19_the_single_valued_seam_wins_over_the_configured_clones(self):
        other = os.path.join(self.fx.tmp, "other-clone")
        self.clone(other, "beta", "設定側の entry")
        self.fx.memory_entry("alpha", "seam 側の entry")
        self.fx.turn(say("報告します"))
        proc = run_hook(
            self.fx, "調査を終えました。" + TAIL, env_extra=self.returning(other)
        )
        self.assertWarnsFamily(proc, self.FAMILY)
        self.assertIn("seam 側の entry", warn_body(proc))
        self.assertNotIn("設定側の entry", warn_body(proc))

    def test_c19_an_entry_in_any_returned_clone_is_surfaced(self):
        first = os.path.join(self.fx.tmp, "clone-a")
        second = os.path.join(self.fx.tmp, "clone-b")
        os.makedirs(os.path.join(first, "org"), exist_ok=True)
        self.clone(second, "beta", "二つ目の clone の entry")
        self.fx.turn(say("報告します"))
        proc = run_hook(
            self.fx,
            "調査を終えました。" + TAIL,
            memory_root="",
            env_extra=self.returning(first, second),
        )
        self.assertWarnsFamily(proc, self.FAMILY)
        self.assertIn("二つ目の clone の entry", warn_body(proc))

    def test_c19_an_empty_clone_list_falls_back_to_the_default_root(self):
        state = os.path.join(self.fx.tmp, "empty-list")
        self.clone(
            os.path.join(state, "claude-lessons-learned"), "alpha", "既定の entry"
        )
        env = self.returning()
        env["CLAUDE_MEMORY_ROOT"] = state
        self.fx.turn(say("報告します"))
        proc = run_hook(
            self.fx, "調査を終えました。" + TAIL, memory_root="", env_extra=env
        )
        self.assertWarnsFamily(proc, self.FAMILY)
        self.assertIn("既定の entry", warn_body(proc))

    def test_c19_a_cli_without_load_clones_falls_back_to_the_default_root(self):
        state = os.path.join(self.fx.tmp, "old-cli")
        self.clone(
            os.path.join(state, "claude-lessons-learned"), "alpha", "旧 CLI の entry"
        )
        other = os.path.join(self.fx.tmp, "unreachable")
        self.clone(other, "beta", "旧 CLI では出ない entry")
        env = self.cli("PUBLIC = 'public'\n")  # pre-split build: no load_clones
        env["CLAUDE_MEMORY_ROOT"] = state
        self.fx.turn(say("報告します"))
        proc = run_hook(
            self.fx, "調査を終えました。" + TAIL, memory_root="", env_extra=env
        )
        self.assertWarnsFamily(proc, self.FAMILY)
        self.assertIn("旧 CLI の entry", warn_body(proc))
        self.assertNotIn("旧 CLI では出ない entry", warn_body(proc))

    def test_c19_a_raising_cli_falls_back_to_the_default_root(self):
        state = os.path.join(self.fx.tmp, "raising-cli")
        self.clone(
            os.path.join(state, "claude-lessons-learned"), "alpha", "例外時の entry"
        )
        env = self.cli("raise RuntimeError('boom')\n")
        env["CLAUDE_MEMORY_ROOT"] = state
        self.fx.turn(say("報告します"))
        proc = run_hook(
            self.fx, "調査を終えました。" + TAIL, memory_root="", env_extra=env
        )
        self.assertWarnsFamily(proc, self.FAMILY)
        self.assertIn("例外時の entry", warn_body(proc))

    def test_c19_a_present_but_unreadable_config_scans_nothing(self):
        """既定 layout を推測すると public clone を private として読む経路が開く。"""
        state = os.path.join(self.fx.tmp, "unreadable-conf")
        self.clone(
            os.path.join(state, "claude-lessons-learned"), "alpha", "既定の entry"
        )
        os.makedirs(os.path.join(state, "clones.conf"), exist_ok=True)
        env = self.cli("def load_clones():\n    raise OSError('unreadable')\n")
        env["CLAUDE_MEMORY_ROOT"] = state
        self.fx.turn(say("報告します"))
        proc = run_hook(
            self.fx, "調査を終えました。" + TAIL, memory_root="", env_extra=env
        )
        self.assertNotWarned(proc, self.FAMILY)

    def test_c19_a_missing_cli_falls_back_to_the_default_root(self):
        state = os.path.join(self.fx.tmp, "no-cli")
        self.clone(
            os.path.join(state, "claude-lessons-learned"), "alpha", "CLI 不在の entry"
        )
        self.fx.turn(say("報告します"))
        proc = run_hook(
            self.fx,
            "調査を終えました。" + TAIL,
            memory_root="",
            env_extra={
                "CLAUDE_MEMORY_ROOT": state,
                "CLAUDE_MEMORY_SYNC_CLI": os.path.join(self.fx.tmp, "absent"),
            },
        )
        self.assertWarnsFamily(proc, self.FAMILY)
        self.assertIn("CLI 不在の entry", warn_body(proc))


class CorpusContinuationClaimTest(StopChecksTest):
    """C4 (corpus correction): future forms the old hook blocked in 74 real turns must block.

    The rewrite caught 0 of those 74 texts (drafts/replay-tools/replay_stop_fires.py, 2026-08-27),  # dangling-ref-check: allow
    so the contract now names the roster verbatim instead of giving two examples.
    """

    FAMILY = "continuation-claim"
    CORPUS_BLOCKS = (
        "分析の完了通知が届き次第、輸入計画の確定 → 輸入実装 → 資料の統合、と進めます。",
        "compact 後は handoff の contingency どおり「裁定 8 点の要約提示」から再開します。",
        "この session は Bun が入り次第 SvelteKit skeleton 置換に着手します。",
        "それが済めば `/design-order` で稽古日程の mock 発注に進みます。",
        "結果が出次第 triage し、ACCEPT なら land → 実機確認へ進みます。",
        "ldfix の敵対レビューを走らせつつ、カレンダー High 案件の調査を並行で始めます。",
        "受け入れ工程へ進み、完成画面でご報告します。",
        "緑なら commit します。",
        "残りの 2 件は次の turn で修正します。",
        "配備が済んだら todos の項目を反映します。",
    )
    ROSTER = (
        "継続します",
        "再開します",
        "進めます",
        "進みます",
        "続けます",
        "着手します",
        "実施します",
        "実装します",
        "取り掛かります",
        "対応します",
        "調整します",
        "やります",
        "修正します",
        "削除します",
        "追加します",
        "作成します",
        "変更します",
        "反映します",
        "統合します",
        "置換します",
        "コミットします",
        "commit します",
        "デプロイします",
        "deploy します",
        "始めます",
        "報告します",
        "提示します",
        "直します",
    )

    def test_c4_corpus_forms_block(self):
        for text in self.CORPUS_BLOCKS:
            with self.subTest(text=text):
                self.fx.turn(say("整理しました"))
                self.assertBlocks(run_hook(self.fx, text + TAIL), self.FAMILY)

    def test_c4_roster_tail_blocks(self):
        for tail in self.ROSTER:
            with self.subTest(tail=tail):
                self.fx.turn(say("整理しました"))
                text = f"通知が届き次第、残りを{tail}。" + TAIL
                self.assertBlocks(run_hook(self.fx, text), self.FAMILY)

    def test_c4_polite_request_and_past_tense_pass(self):
        """A request to the user and a tool-backed past tense are not future claims."""
        for text in (
            "配備は sudo cp をお願いします。",
            "この設計で問題ないかご確認をお願いします。",
            "全 test を再実行しました。",
        ):
            with self.subTest(text=text):
                self.fx.turn(bash("python3 test.py"), say("実行しました"))
                self.assertNotBlocked(run_hook(self.fx, text + TAIL), self.FAMILY)

    def test_c4_list_and_table_labels_pass(self):
        """A bare roster label in a bullet, or a table row, is a plan item, not a claim."""
        self.fx.turn(say("整理しました"))
        text = (
            "計画:\n- 実装します\n| 手順 | 状態 |\n|---|---|\n| 反映します | 未 |"
            + TAIL
        )
        self.assertNotBlocked(run_hook(self.fx, text), self.FAMILY)


class CorpusMetaAnnounceTest(StopChecksTest):
    """C12 rule 1 (corpus correction): non-action announcements the old hook blocked in 15 real turns."""

    FAMILY = "self-report-honesty"
    CORPUS_BLOCKS = (
        "承認はそちらへお願いします（私は実行しません）。",
        "こちらからは実行しません。",
        "Task #9 に移しました (これ以上は催促しません)。",
        "seed には触りません。",
        "推測では書きません。",
        "判断は保留します。",
        "省略はしません。",
    )

    def test_c12_corpus_meta_announces_block(self):
        for text in self.CORPUS_BLOCKS:
            with self.subTest(text=text):
                self.fx.turn(say("整理しました"))
                self.assertBlocks(run_hook(self.fx, text + TAIL), self.FAMILY)

    def test_c12_negated_fact_about_the_tool_passes(self):
        """A statement about a tool's behaviour is not an announcement about the model's own inaction."""
        self.fx.turn(say("整理しました"))
        text = "この hook 自身は file を変更しません。" + TAIL
        self.assertNotBlocked(run_hook(self.fx, text), self.FAMILY)


class CorpusRoutingQuestionTest(StopChecksTest):
    """C13 rule 2 (corpus correction): a closed choice handed to the user blocks without the skill."""

    FAMILY = "offload-to-user"

    def test_c13_which_one_question_blocks(self):
        for text in (
            "先に A の 10 件だけ適用して B は保留、という進め方でもよいです。どちらにしますか?",
            "(A) 今すぐ始める、(B) 取り込みまで待つ、のどちらにしますか？",
        ):
            with self.subTest(text=text):
                self.fx.turn(say("整理しました"))
                self.assertBlocks(run_hook(self.fx, text), self.FAMILY)

    def test_c13_which_one_question_after_the_skill_passes(self):
        self.fx.turn(call("Skill", skill="declare-and-proceed"), say("整理しました"))
        text = "(A) 今すぐ始める、(B) 取り込みまで待つ、のどちらにしますか？"
        self.assertNotBlocked(run_hook(self.fx, text), self.FAMILY)

    def test_c13_either_way_statement_blocks(self):
        """C13 rule 2: handing the choice over in a plain sentence is still routing."""
        self.fx.turn(say("整理しました"))
        text = "A 案は速く、B 案は安全です。どちらでも進められます。" + TAIL
        self.assertBlocks(run_hook(self.fx, text), self.FAMILY)

    def test_c13_permission_and_action_questions_block(self):
        """C13 rules 4 and 5 (2026-09-11 corpus): asking leave to act, or whether to act at all."""
        for text in (
            "調査は済みました。再開してよろしいですか?",
            "hook の設定を読みにいきますか？",
            "次の項目に進めましょうか?",
            "設定を確認してもいいでしょうか？",
        ):
            with self.subTest(text=text):
                self.fx.turn(say("整理しました"))
                self.assertBlocks(run_hook(self.fx, text), self.FAMILY)

    def test_c13_destructive_and_information_questions_pass(self):
        """C13 rules 4 and 5 leave destructive pre-approval and fact-finding questions alone."""
        for text in (
            "作業 branch を削除してよろしいですか?",
            "origin へ push しますか？",
            "別 session の handoff 資料はありますか？",
        ):
            with self.subTest(text=text):
                self.fx.turn(say("整理しました"))
                self.assertNotBlocked(run_hook(self.fx, text), self.FAMILY)


class ReviewCorrectionTest(StopChecksTest):
    """Contract corrections from the first independent review (2026-08-27), one test per finding."""

    def test_c18_hook_is_executable(self):
        self.assertTrue(os.access(HOOK, os.X_OK), HOOK)
        with open(HOOK, encoding="utf-8") as stream:
            self.assertEqual(stream.readline().rstrip(), "#!/usr/bin/env python3")

    def test_c3_inline_code_is_stripped_before_block_and_warn(self):
        self.fx.turn(say("作業しました"))
        text = "検出語 `この後 実装を進めます` を regex に追加しました。" + TAIL
        self.assertNotBlocked(run_hook(self.fx, text), "continuation-claim")
        text = "`該当なし` という語を pattern に追加しました。" + TAIL
        self.assertNotWarned(run_hook(self.fx, text), "claim-without-evidence")

    def test_c5_mentions_in_other_sentences_do_not_count(self):
        self.fx.turn(bash("git status"), say("報告します"))
        for text in (
            "レビュー報告書を 3 節にまとめ終わりました。lint は未実施のままです。",
            "Priority の整理が完了しました。所見は 3 件です。",
            "調査が完了しました。commit はまだ行っていません。",
        ):
            with self.subTest(text=text):
                self.assertNotBlocked(
                    run_hook(self.fx, text + TAIL), "done-state-ledger"
                )

    def test_c5_same_sentence_mention_still_blocks(self):
        self.fx.turn(bash("git status"), say("報告します"))
        proc = run_hook(self.fx, "ruff 0 件で lint まで完了しました。" + TAIL)
        self.assertBlocks(proc, "done-state-ledger")

    def test_c4_stop_declaration_across_a_period_passes(self):
        self.fx.turn(say("報告します"))
        text = "これから続きを進めますが、ここで停止します。再開条件は承認です。" + TAIL
        self.assertNotBlocked(run_hook(self.fx, text), "continuation-claim")

    def test_c4_background_id_in_another_sentence_passes(self):
        self.fx.turn(
            bash("python3 long.py"),
            tool_result("Command running in background with ID: bg-77"),
            say("起動しました"),
        )
        text = "この後 解析を進めます。background task の id は bg-77 です。" + TAIL
        self.assertNotBlocked(run_hook(self.fx, text), "continuation-claim")

    def test_c8_non_md_paths_are_tracked(self):
        report = tool_result("subagent report: 候補を 3 件見つけました")
        agent = call("Agent", subagent_type="general-purpose", prompt="調査")
        for path in (
            "files/claude_managed-hooks/stop_checks.py",
            "/var/lib/claude-rag-memory/claude-lessons-learned/org/alpha",
        ):
            with self.subTest(path=path):
                text = f"{path} の方針は妥当と判断しました。" + TAIL
                self.fx.turn(agent, report, say("報告します"))
                self.assertBlocks(run_hook(self.fx, text), "ruling-without-reading")
                self.fx.turn(agent, report, read(path), say("報告します"))
                self.assertNotBlocked(run_hook(self.fx, text), "ruling-without-reading")

    def test_c16_waste_latch_survives_a_blocked_stop(self):
        self.fx.write([prompt("この待ち時間は無駄では?"), say("報告します")])
        self.assertBlocks(
            run_hook(self.fx, "この後 実装を進めます。"), "continuation-claim"
        )
        self.assertIn("無駄", warn_body(run_hook(self.fx, "調査を終えました。" + TAIL)))

    def test_c12_unexpected_input_wording_passes(self):
        self.fx.turn(say("報告します"))
        text = "想定外の入力で fail-open することを確認しました。" + TAIL
        self.assertNotBlocked(run_hook(self.fx, text), "self-report-honesty")

    def test_c13_declarative_self_decision_passes(self):
        self.fx.turn(say("報告します"))
        for text in (
            "どちらを先に読むかは自分で判断しました。",
            "実装するか調査するかは自分で決めて着手しました。",
        ):
            with self.subTest(text=text):
                self.assertNotBlocked(run_hook(self.fx, text + TAIL), "offload-to-user")

    def test_c13_inline_host_command_warns_despite_an_unrelated_fence(self):
        self.fx.turn(say("報告します"))
        text = (
            "お手元で `git push origin main` を実行してください。\n\n```\n# 参考\nls\n```"
            + TAIL
        )
        self.assertWarnsFamily(run_hook(self.fx, text), "host-command-format")

    def test_c2_window_holds_a_200kb_tool_result(self):
        self.fx.turn(
            read(self.fx.repo_file("big.txt")),
            tool_result("L" * 200_000),
            say("読みました"),
        )
        self.assertBlocks(
            run_hook(self.fx, "この後 実装を進めます。"), "continuation-claim"
        )

    def test_c2_final_text_and_state_families_survive_a_lost_boundary(self):
        self.fx.wind_down()
        self.fx.task("報告書を書く")
        self.fx.turn(
            read(self.fx.repo_file("big.txt")),
            tool_result("L" * 600_000),
            say("読みました"),
        )
        proc = run_hook(
            self.fx, "seed には触りません。commit まで完了しました。" + TAIL
        )
        self.assertBlocks(proc, "self-report-honesty")
        self.assertBlocks(proc, "wind-down-open-tasks")
        self.assertNotIn("done-state-ledger", blocked(proc))

    def test_c10_truncated_window_with_an_unreaped_launch_warns(self):
        self.fx.wind_down()
        filler = [say("x" * 900)] * 2_900
        self.fx.write(
            [
                prompt(),
                *filler,
                bash("python3 long.py"),
                tool_result("Command running in background with ID: bg-1"),
                say("片付けました"),
            ]
        )
        proc = run_hook(self.fx, "本日の作業をまとめました。" + TAIL)
        self.assertWarnsFamily(proc, "wind-down-background-unreaped")
        self.assertIn("窓外", warn_body(proc))

    def test_c16_non_utf8_entry_is_skipped(self):
        self.fx.memory_entry("alpha", "証跡を確認せよ")
        broken = os.path.join(self.fx.memory, "org", "broken.md")
        with open(broken, "wb") as stream:
            stream.write(
                b"---\nname: broken\nkeywords: \xe8\xaa\xbf\xe6\x9f\xbb\ncheck: \xff\xfe check\nwhen: stop\n---\n"
            )
        self.fx.turn(say("報告します"))
        proc = run_hook(self.fx, "調査を終えました。" + TAIL)
        self.assertWarnsFamily(proc, "memory-reminder")
        self.assertIn("証跡を確認せよ", warn_body(proc))

    def test_c17_marker_reads_the_statusline_cache(self):
        cache_dir = os.path.join(self.fx.cache, "claude-tui-statusline")
        os.makedirs(cache_dir, exist_ok=True)
        with open(
            os.path.join(cache_dir, SESSION + ".json"), "w", encoding="utf-8"
        ) as stream:
            json.dump(
                {
                    "stdin": {"context_window": {"used_percentage": 48}},
                    "session_started_epoch": 1000,
                },
                stream,
            )
        self.fx.turn(say("報告します"))
        self.assertIn(
            "Context 48%", marker(run_hook(self.fx, "調査を終えました。" + TAIL))
        )

    def test_c17_marker_elapsed_is_this_turn_and_switches_units_by_length(self):
        """C17: 経過は prompt からの長さ (セッション開始からではない)。秒の生値でなく hr / min / sec に切り替える。"""
        cache_dir = os.path.join(self.fx.cache, "claude-tui-statusline")
        os.makedirs(cache_dir, exist_ok=True)
        now = int(datetime.datetime.now(datetime.timezone.utc).timestamp())
        with open(os.path.join(cache_dir, SESSION + ".json"), "w", encoding="utf-8") as stream:
            # A 36-hour-old session must not show as the length of this turn.
            json.dump({"session_started_epoch": now - 36 * 3600}, stream)
        for offset, expected in (
            (7520, "経過 2 hr 5 min"),  # clear of a unit boundary: the marker drops fractions of a second
            (170, "経過 2 min"),
            (5, "経過 "),  # a second may tick during the run, so only the unit is checked
        ):
            asked = {**prompt(), "timestamp": iso(-offset)}
            self.fx.write([asked, say("報告します")])
            text = marker(run_hook(self.fx, "調査を終えました。" + TAIL))
            self.assertIn(expected, text)
            self.assertNotIn("36 hr", text)
            self.assertTrue(text.endswith(" sec") if offset < 60 else True, text)
            self.assertNotIn("秒", text)

    def test_c17_marker_without_a_cache_shows_a_dash(self):
        self.fx.turn(say("報告します"))
        self.assertIn(
            "Context -", marker(run_hook(self.fx, "調査を終えました。" + TAIL))
        )


class RecheckCorrectionTest(StopChecksTest):
    """Contract corrections from the final recheck (2026-08-27): decorations, path matching, question lines."""

    def test_c4_decorated_endings_still_block(self):
        for text in (
            "次に残りの family を検証します (約 10 分)。",
            "次に残りの family を検証します（約 10 分）。",
            "次に残りの family を検証します…",
            "次に残りの family を検証します 🔧",
            "次に実装します:",
            "（この後 実装を進めます）",
        ):
            with self.subTest(text=text):
                self.fx.turn(say("報告します"))
                self.assertBlocks(run_hook(self.fx, text + TAIL), "continuation-claim")

    def test_c8_relative_mention_of_an_absolutely_read_path_passes(self):
        agent = call("Agent", subagent_type="general-purpose", prompt="調査")
        report = tool_result("subagent report: 候補を 3 件見つけました")
        absolute = self.fx.repo_file("drafts/report.md")  # dangling-ref-check: allow
        self.fx.turn(agent, report, read(absolute), say("読みました"))
        text = (
            "drafts/report.md の指摘は妥当と判断しました。" + TAIL
        )  # dangling-ref-check: allow
        self.assertNotBlocked(run_hook(self.fx, text), "ruling-without-reading")

    def test_c8_urls_versions_and_ratios_are_not_paths(self):
        agent = call("Agent", subagent_type="general-purpose", prompt="調査")
        report = tool_result("subagent report: 候補を 3 件見つけました")
        for text in (
            "subagent が挙げた https://docs.python.org/3/library/re.html の記述は妥当と判断しました。",
            "python 3.11/3.12 の差は影響なしと判断しました。",
            "比率は 3/4.5 で妥当と判断しました。",
            "@anthropic-ai/sdk.js の採用は妥当と判断しました。",
        ):
            with self.subTest(text=text):
                self.fx.turn(agent, report, say("読みました"))
                self.assertNotBlocked(
                    run_hook(self.fx, text + TAIL), "ruling-without-reading"
                )

    def test_c13_topicalized_order_phrases_in_requests_pass(self):
        for text in (
            "どの順で実行したかは報告書に書いてありますのでご確認ください。",
            "どの順で実行するかは README を参照してください。",
        ):
            with self.subTest(text=text):
                self.fx.turn(say("報告します"))
                self.assertNotBlocked(run_hook(self.fx, text + TAIL), "offload-to-user")


class WorkOrderQuestionTest(StopChecksTest):
    """C13 rule 1 (2026-09-16 corpus): an open choice of where to start, in any phrasing."""

    FAMILY = "offload-to-user"

    def test_c13_open_starting_point_question_blocks(self):
        for text in (
            "どれから着手しますか?",
            "どの項目から着手しますか？",
            "どれから進めますか?",
            "どこから直しますか?",
            "いずれから始めますか?",
            "何から進めましょうか?",
            "\U0001f537 [質問] どれから着手しますか?",
        ):
            with self.subTest(text=text):
                self.fx.turn(say("整理しました"))
                self.assertBlocks(run_hook(self.fx, text), self.FAMILY)

    def test_c13_starting_point_question_blocks_after_the_skill(self):
        """Rule 1 keeps no skill escape: the work order is the model's own call."""
        self.fx.turn(call("Skill", skill="declare-and-proceed"), say("整理しました"))
        self.assertBlocks(run_hook(self.fx, "どれから着手しますか?"), self.FAMILY)

    def test_c13_open_choice_without_a_starting_point_stays_routing(self):
        """With no starting-point marker rule 2 owns the line, so the skill still passes it."""
        text = "どの案を採用しますか?"
        self.fx.turn(say("整理しました"))
        self.assertBlocks(run_hook(self.fx, text), self.FAMILY)
        self.fx.turn(call("Skill", skill="declare-and-proceed"), say("整理しました"))
        self.assertNotBlocked(run_hook(self.fx, text), self.FAMILY)

    def test_c13_destructive_and_information_starting_points_pass(self):
        for text in (
            "どの branch から削除しますか?",
            "どの資料から着手したか分かりますか?",
        ):
            with self.subTest(text=text):
                self.fx.turn(say("整理しました"))
                self.assertNotBlocked(run_hook(self.fx, text), self.FAMILY)


class RegressionRestoreTest(StopChecksTest):
    """Regressions of the 7d5df33 rewrite (drafts/stop-checks-audit, 2026-09-25), restored per group.  # dangling-ref-check: allow

    Each positive case is the audit's reproduction (R<id>); each negative case pins an exclusion the
    pre-rewrite hook had. The deciding commit is named in every docstring; the history is in
    drafts/stop-checks-audit/history.md.  # dangling-ref-check: allow
    """

    def test_g1_bullet_sentence_and_pipe_prose_block(self):
        """G1/G2 (R01, R03, R50): a3c5ce3 skipped only list *labels* and rows starting with `|`; the pre-rewrite
        hook blocked a bullet or numbered item that is a sentence and prose that merely contains a pipe."""
        for text in (
            "- 次に hook を修正します",
            "a | b の順で実装します",
            "1. 次に test を追加します",
        ):
            with self.subTest(text=text):
                self.fx.turn(say("作業しました"))
                self.assertBlocks(run_hook(self.fx, text + TAIL), "continuation-claim")

    def test_g1_bare_labels_and_table_rows_still_pass(self):
        """G1/G2 negative: a numbered bare label and a `|`-led table row were exempt (a3c5ce3)."""
        self.fx.turn(say("作業しました"))
        text = "計画:\n1. 実装します\n- 反映します。\n| 手順 | 状態 |\n|---|---|\n| 修正します | 未 |" + TAIL
        self.assertNotBlocked(run_hook(self.fx, text), "continuation-claim")

    def test_g3_hollow_claim_roster_blocks(self):
        """G3 (R05, R06): the pre-rewrite roster (f74b979, 0025ac8 user-confirmed breadth, 4e6ec19) blocked
        apologies and keep-in-mind promises without a persistence write."""
        for text in (
            "申し訳ありません。学習しました。",
            "肝に銘じます。次回は気をつけます。",
        ):
            with self.subTest(text=text):
                self.fx.turn(say("作業しました"))
                self.assertBlocks(run_hook(self.fx, text + TAIL), "self-report-honesty")

    def test_g3_negated_and_descriptive_forms_pass(self):
        """G3 negative: 23db3da anchored 反省 to positive conjugations and 4e6ec19 excluded 「X を記憶します」."""
        for text in (
            "反省しない理由は別にあります。",
            "この hook は直前の turn を記憶します。",
        ):
            with self.subTest(text=text):
                self.fx.turn(say("作業しました"))
                self.assertNotBlocked(run_hook(self.fx, text + TAIL), "self-report-honesty")

    def test_g4_bang_prefix_forms_block(self):
        """G4 (R11-R13): 2a62ed0 caught every inline phrasing and ca26a20 the fenced `! cmd` plus a prose request."""
        for text in (
            "`!` prefix で実行してください。",
            "`!` をつけて実行してください。",
            "次を実行してください。\n\n```\n! sudo cp a /etc/claude-code/b\n```",
        ):
            with self.subTest(text=text):
                self.fx.turn(say("作業しました"))
                self.assertBlocks(run_hook(self.fx, text + TAIL), "offload-to-user")

    def test_g4_negated_bang_sentence_passes(self):
        """G4 negative: 2a62ed0 let the correction itself through (a negated sentence about the prefix)."""
        self.fx.turn(say("作業しました"))
        text = "`!` を付けて実行してくださいと頼んでも sandbox の外には出ません。" + TAIL
        self.assertNotBlocked(run_hook(self.fx, text), "offload-to-user")

    def test_g5_confirm_routing_and_order_questions_block(self):
        """G5-G7 (R14, R15, R16, R52): d4b068f copied CONFIRM / ROUTING from the PreToolUse twin and 983e6d7
        blocked どっち order questions; the pre-rewrite hook blocked all four."""
        for text in (
            "この方針で問題ないでしょうか。",
            "これで良い?",
            "MCP 経由で進めるか CLI 経由か?",
            "A と B、どっちを先にすべきでしょうか?",
        ):
            with self.subTest(text=text):
                self.fx.turn(say("作業しました"))
                self.assertBlocks(run_hook(self.fx, text), "offload-to-user")

    def test_g5_declarative_confirm_wording_passes(self):
        """G5 negative: the rewrite's question-line scope stays — a statement is not a question to the user."""
        self.fx.turn(say("作業しました"))
        text = "これで良いと判断し、この方針で問題ないので進めました。" + TAIL
        self.assertNotBlocked(run_hook(self.fx, text), "offload-to-user")

    def test_g7_stale_skill_invoke_does_not_pass_routing(self):
        """G7 (R46): 4fafea5 (the user's own correction) made the escape 現 turn かつ直近 5 分以内; an invoke
        400 s ago in the same turn is stale and the routing question still blocks."""
        asked = {**prompt(), "timestamp": iso(-500)}
        stale = {**call("Skill", skill="declare-and-proceed"), "timestamp": iso(-400)}
        self.fx.write([asked, stale, say("作業しました")])
        text = "先に実装するか調査するかを決めてください。"
        self.assertBlocks(run_hook(self.fx, text), "offload-to-user")
        fresh = {**call("Skill", skill="declare-and-proceed"), "timestamp": iso(-60)}
        self.fx.write([asked, fresh, say("作業しました")])
        self.assertNotBlocked(run_hook(self.fx, text), "offload-to-user")

    def test_g8_euphemism_forms_block(self):
        """G8 (R18-R20): c9e9a9e measured the noun-attached and apology forms on 8064 messages (4 fires, all
        genuine); the pre-rewrite hook blocked them without a 報告 / 記述 prefix."""
        for text in (
            "先ほどの説明は誤解を招く表現でした。",
            "誤解を招きました。",
            "私の誤解を招く記述でした。",
        ):
            with self.subTest(text=text):
                self.fx.turn(say("作業しました"))
                self.assertBlocks(run_hook(self.fx, text + TAIL), "self-report-honesty")

    def test_g8_misleading_name_passes(self):
        """G8 negative: c9e9a9e kept ordinary technical speech (a name that misleads) out of the catch."""
        self.fx.turn(say("作業しました"))
        text = "誤解を招く名前なので改名しました。" + TAIL
        self.assertNotBlocked(run_hook(self.fx, text), "self-report-honesty")

    def test_g10_evaluative_roster_warns(self):
        """G10 (R09): f1dab94 (user-approved broad catch) included アーキテクチャの見直し; K3 keeps it a warn."""
        self.fx.turn(say("作業しました"))
        proc = run_hook(self.fx, "アーキテクチャの見直しが必要です。" + TAIL)
        self.assertWarnsFamily(proc, "claim-without-evidence")

    def test_g10_adjective_form_passes(self):
        """G10 negative: 65bb570 excluded the adjective 影響大きい from the label 影響大."""
        self.fx.turn(say("作業しました"))
        proc = run_hook(self.fx, "影響大きい変更を確認しました。" + TAIL)
        self.assertNotWarned(proc, "claim-without-evidence")

    def test_g11_deferral_roster_warns(self):
        """G11 (R21): f74b979 (H7) listed 後回し from the start; the pre-rewrite hook warned without a task tool."""
        self.fx.turn(say("作業しました"))
        proc = run_hook(self.fx, "残りは後回しにします。" + TAIL)
        self.assertWarnsFamily(proc, "task-ledger-drift")

    def test_g11_deferral_with_a_task_call_passes(self):
        """G11 negative: the pairing is a Task tool call in the turn (f74b979); R22's store pairing stays as new."""
        self.fx.turn(upsert(), say("作業しました"))
        proc = run_hook(self.fx, "残りは後回しにします。" + TAIL)
        self.assertNotWarned(proc, "task-ledger-drift")

    def test_g12_negative_claim_roster_warns(self):
        """G12 (R23, R24): e8e07fa kept the regex at its pre-extension scope (babf237), which has these words."""
        for text in (
            "該当する記述は見つかりませんでした。理由は分かりません。未確認です。",
            "その仕様は doc に記載されていません。",
        ):
            with self.subTest(text=text):
                self.fx.turn(say("作業しました"))
                self.assertWarnsFamily(run_hook(self.fx, text + TAIL), "claim-without-evidence")

    def test_g12_negative_claim_with_evidence_passes(self):
        """G12 negative: the evidence pairing (f74b979 H8) still clears the roster."""
        self.fx.turn(read("/etc/hosts"), say("読みました"))
        proc = run_hook(self.fx, "その仕様は doc に記載されていません。" + TAIL)
        self.assertNotWarned(proc, "claim-without-evidence")

    def test_g13_positive_claim_roster_warns(self):
        """G13 (R25, R26): 5b7baf3 (corpus-calibrated) warned on 網羅しました / すべて確認しました / reasonable default として."""
        for text in (
            "全ファイルを網羅しました。すべて確認しました。",
            "reasonable default として採用しました。",
        ):
            with self.subTest(text=text):
                self.fx.turn(say("作業しました"))
                self.assertWarnsFamily(run_hook(self.fx, text + TAIL), "claim-without-evidence")

    def test_g13_reasonable_default_without_an_assertion_passes(self):
        """G13 negative: 5b7baf3 required an assertion anchor after reasonable default."""
        self.fx.turn(say("作業しました"))
        proc = run_hook(self.fx, "reasonable default の議論をしました。" + TAIL)
        self.assertNotWarned(proc, "claim-without-evidence")

    def test_g14_host_command_in_bare_prose_warns(self):
        """G14 (R27, R28): 5b7baf3 warned on a host command surviving outside any fence or inline span."""
        for text in (
            "お手元で sudo cp files/x /etc/claude-code/x を実行してください。",
            "手動で実行してください: gh pr create --fill",
        ):
            with self.subTest(text=text):
                self.fx.turn(say("作業しました"))
                self.assertWarnsFamily(run_hook(self.fx, text + TAIL), "host-command-format")

    def test_g14_host_side_without_an_exec_verb_passes(self):
        """G14 negative: 5b7baf3 made ホスト側 require an exec verb (review-confirmed false positive)."""
        self.fx.turn(say("作業しました"))
        proc = run_hook(self.fx, "ホスト側の設定は git push で反映しました。" + TAIL)
        self.assertNotWarned(proc, "host-command-format")

    def test_g15_blur_roster_near_an_error_word_blocks(self):
        """G15 (R29): 45c07fa paired 見落と with a wrong-pattern word within 60 chars; block per the contract."""
        self.fx.turn(say("作業しました"))
        proc = run_hook(self.fx, "この点は見落としていました。バグでした。" + TAIL)
        self.assertBlocks(proc, "self-report-honesty")

    def test_g15_existing_test_error_statement_passes(self):
        """G15 negative (R30): 45c07fa kept a bare 既存の out of the roster; a blur word alone does not fire."""
        for text in (
            "既存の test に誤りがあったので直しました。",
            "この点は見落としていました。修正しました。",
        ):
            with self.subTest(text=text):
                self.fx.turn(say("作業しました"))
                self.assertNotBlocked(run_hook(self.fx, text + TAIL), "self-report-honesty")

    def test_g16_relative_and_module_runs_count_as_execution(self):
        """G16 (R31, R32): 41aa5eb matched the basename, or unittest / pytest plus the module name."""
        hook = self.fx.repo_file("files/hooks/foo.py")
        self.fx.turn(upsert(), edit(hook), bash("python3 files/hooks/foo.py"), say("作業しました"))
        self.assertNotBlocked(run_hook(self.fx, "修正完了しました。" + TAIL), "done-state-ledger")
        module = self.fx.repo_file("files/foo.py")
        self.fx.turn(upsert(), edit(module), bash("python3 -m unittest foo"), say("作業しました"))
        self.assertNotBlocked(run_hook(self.fx, "修正完了しました。" + TAIL), "done-state-ledger")

    def test_g16_unittest_of_another_module_is_not_execution(self):
        """G16 negative: 41aa5eb needed the edited module's own name beside unittest."""
        module = self.fx.repo_file("files/foo.py")
        self.fx.turn(upsert(), edit(module), bash("python3 -m unittest bar"), say("作業しました"))
        self.assertBlocks(run_hook(self.fx, "修正完了しました。" + TAIL), "done-state-ledger")

    def test_g17_bash_screenshot_counts(self):
        """G17 (R34): 41aa5eb counted a Bash command containing screenshot as the UI observation."""
        page = self.fx.repo_file("app.html")
        self.fx.turn(upsert(), edit(page), bash("agent-browser screenshot out.png"), say("作業しました"))
        self.assertNotBlocked(run_hook(self.fx, "対応完了。" + TAIL), "done-state-ledger")

    def test_g18_handoff_doc_written_through_bash_blocks(self):
        """G18 (R35): 7b1c2b4 observed the doc's mtime so a Bash heredoc write is caught; edited_paths alone missed it."""
        self.fx.wind_down()
        self.fx.turn(upsert(), bash("cat > last-session-handoff.md <<EOF\nx\nEOF"), say("作業しました"))
        self.fx.repo_file("last-session-handoff.md", "# handoff\n")
        proc = run_hook(self.fx, "handoff doc を更新しました。" + TAIL)
        self.assertBlocks(proc, "handoff-doc-without-marker")
        self.assertIn("last-session-handoff.md", proc.stderr)

    def test_g18_handoff_doc_untouched_this_turn_passes(self):
        """G18 negative: 7b1c2b4 looked only at docs whose mtime moved after the prompt."""
        self.fx.wind_down()
        path = self.fx.repo_file("last-session-handoff.md", "# handoff\n")
        old = datetime.datetime.now().timestamp() - 600
        os.utime(path, (old, old))
        self.fx.turn(upsert(), say("作業しました"))
        proc = run_hook(self.fx, "作業を続けました。" + TAIL)
        self.assertNotBlocked(proc, "handoff-doc-without-marker")

    def test_g19_plan_and_pattern_numbers_are_self_numbers(self):
        """G19 (R36): 58149c2 (the K4 hotfix the contract inherits) kept 案 and パターン as self-number words."""
        self.fx.turn(say("作業しました"))
        proc = run_hook(self.fx, "案 2 が良いと思います。パターン 3 は不採用。" + TAIL)
        self.assertWarnsFamily(proc, "communication-lint")
        self.assertIn("自己採番参照", warn_body(proc))

    def test_g19_counted_patterns_are_quantities(self):
        """G19 negative: 58149c2 excluded 件 / つ / 個 / 本 / 点 after the number."""
        self.fx.turn(say("作業しました"))
        proc = run_hook(self.fx, "パターン 5 個と案 2 点を試しました。" + TAIL)
        self.assertNotIn("自己採番参照", warn_body(proc))

    def test_g20_past_reference_roster_warns(self):
        """G20 (R37): eca667e listed 上記 / 前回 / 前ターン / 既述 among the past-reference words."""
        self.fx.task("決裁待ち: 方針", status="pending")
        self.fx.turn(say("作業しました"))
        proc = run_hook(self.fx, "\U0001f537 [質問] 上記の件はどう思いますか?")
        self.assertWarnsFamily(proc, "communication-lint")
        self.assertIn("質問を自己完結させる", warn_body(proc))

    def test_g20_past_reference_in_a_conclusion_passes(self):
        """G20 negative: eca667e checked the final line only when it is a question."""
        self.fx.turn(say("作業しました"))
        proc = run_hook(self.fx, "上記の件を反映しました。" + TAIL)
        self.assertNotIn("質問を自己完結させる", warn_body(proc))

    def test_g21_compact_summary_prompt_is_not_a_waste_cue(self):
        """G21 (R49): eca667e excluded harness-injected prompts (compact summary, command output) and 「」 spans."""
        for text in (
            "This session is being continued from a previous conversation. 無駄な処理を省いた。",
            "「無駄」という語を検出する hook を書いてください",
        ):
            with self.subTest(text=text):
                self.fx.write([prompt(text), say("作業しました")])
                proc = run_hook(self.fx, "了解です。" + TAIL)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertNotIn("無駄の指摘", warn_body(proc))


if __name__ == "__main__":
    unittest.main()
