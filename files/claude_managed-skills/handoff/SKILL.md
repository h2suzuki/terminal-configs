---
name: handoff
description: Produce a session-boundary handoff document with fixed schema so next-me can resume within 5 minutes.
when_to_use: TRIGGER when user signals session end ("handoff" / "セッションリセット" / "お疲れさま" etc) AND 作業が途中で次 session で再開必要 (= todos.md に未完了の項目を残す)。 SKIP for mid-session mytask updates / 完結し再開不要な session 終了。
---

# Session Handoff

session 境界で context を時間軸越しに伝達し、 next-me が handoff だけで 5 分以内に再開 step を確定できる状態を作る。 設計核 (I-PASS / SITREP / Commander's Intent 等 handover protocol から抽出): 固定 schema・Status 1 文・Action+Contingency・受信側 readback・Intent retention。

## 目的を絞る

handoff は **作業再開** のためにだけ書く。 1 handoff section は **todos.md の 1 項目** に対応 (1-to-1)、 lifecycle 同期。 todos.md には概要 1 項目だけを置き、 詳細はすべて handoff section に書く。 作業再開に役立たない情報は書かない:

- git log で取れる commit list / 履歴記録
- 既に CLAUDE.md / memory entry / commit message body / code comment に書かれた rationale
- 完了済 cleanup の経緯
- 受動的 observation (課金 spike 観察待ち等、 次 session で action しない項目)
- 「念のため書いておく」 系の boilerplate

session 終了時に作業が完結し次 session 再開不要なら、 該当 task の handoff section を書かない / 削除する。 todos.md に対応する項目が無いなら handoff section も持たない。

## Process

### 1. Pre-handoff checks

1. **作業途中判定**: 次 session で再開が必要か? 完了済なら handoff section も todos.md の項目も不要、 commit log で充分
2. `git status` で working tree clean か確認、 未 commit は `commit-discipline` skill で処理
3. **mytask の残処理**: get_ledger で open 項目を列挙し、 ゼロにする。 次 session へ持ち越す項目は、 詳細を handoff section に書き、 todos.md に「未完了」の概要を 1 項目置いて (GitHub issue が使えるなら issue に起こして番号の 1 行でもよい) から `cancelled` で閉じ、 未完了で持ち越したと報告する。 済んだ項目は `completed`、 やめた項目は `cancelled`、 理由があって実施しない項目は `skipped` で閉じる。 次 session は新しい ledger を使うので、 ledger に残しただけの項目は引き継がれない。 open 項目を残した wind-down は stop_checks hook (wind-down-open-tasks) が block する
4. **background 残処理**: 本 session で起動した Agent / Workflow / Monitor / `run_in_background` の Bash が完了通知を返したかを確かめる。 id ごとに**最後の**記録で判定する: SendMessage で再開した agent は再開後の完了通知が要り、 完了通知でも `background work of its own still running` の注記付きは未回収、 TaskStop の成功は回収。 ListAgents の `completed` 表示だけで「動いていない」と判定・報告しない (注記付き通知の後も一覧は `completed` を示したまま agent は動いており、 TaskStop が成功した実例がある)。 判定できない時は「動いていない」と書かず、 止めるか待つかで状態を確定させる。 未回収なら **完了を待ち合わせる** (成果が要る) か **TaskStop で止める** (要らない) のどちらかを選び、 未回収のまま閉じない。 残したまま終了すると harness が「Background work is running」で終了を阻む。 自分で起動していない shell も残る: agent 型 hook が起動した shell や timeout で自動 background 化した command は、 完了通知が無いまま footer の `N shell` に数えられる。 model から実行中の一覧を読む手段は無く、 tasks dir の `b*.output` は停止後も残るので実行中の印にならない。 そのためユーザーに footer か `/tasks` の件数を確かめてもらい、 残っていれば output file 先頭の command で起動元を特定して、 不要なら TaskStop で止める
5. `todos.md` に、 持ち越す作業ごとの 1 項目 (`- <作業名 または #issue 番号> — 再開点: <一言>`、 書式は `writing-todos` skill) があるか確認。 項目が無いまま handoff section だけ書くのは禁止 (lifecycle 紐付けが切れる)
6. 本 session で触れた canonical doc (`.claude/CLAUDE.md` / `~/.claude/CLAUDE.md` / `/etc/claude-code/CLAUDE.md`) に新規 rule が反映済か確認 — rule 追加分は当該 file に書き、 handoff には pointer のみ

### 2. Project-specific extension (optional)

.claude/skills/handoff-extension/SKILL.md があれば Skill tool で invoke、 project-specific pre-check (spec / style guide / chapter index sync) を実行させる。

### 3. Write the document

**書き込み先と方式**:

- 書き込み先は `last-session-handoff.md` (repo top、 `.gitignore` 対象) の 1 file に固定する。 作業ごとの区別は section で行う
- hook 群は規約 path だけを handoff doc として観測するため、 別名・別置き場に書くと enforcement と次 session の中断検出から漏れる
- handoff doc への書込は本 skill 発動下でのみ通る: `skill_reminder_gate` hook が書込経路不問 (Edit / Bash heredoc / python 等) で handoff skill の invoke を要求する
- **section header = todos.md の項目の作業名 (または #issue 番号)** (1-to-1 紐付け、 例 `## feature-cache-rename`)
- **update**: 同名 section が既にあれば該当 section を **overwrite** (最新進捗のみ保持、 history は残さない)、 無ければ **file 冒頭に append**
- 既存の異 task section は触らない (並行 task の handoff section を破壊しない安全策)

**section schema (該当無い節は省略)**:

````markdown
## <作業名> (todos.md の項目と一致)

> 1-2 行 — 今どこで、 次は何をするか

### Status
- Stable / Watcher / Unstable
- blocker (無ければ「なし」)

### 次の action
- 着手 step (1-3 行)
- contingency: `if X happens, do Y` (該当時のみ)

### 必読 (該当時のみ)
- 手動 Read 推奨 file: priority 順、 各 1 行で why

### Caveat (該当時のみ)
- 作業再開に関わる罠 / format dependency / 動かせない uncertainty
- rule / memory 更新の存在 (場所付き pointer のみ、 詳細は当該 file)
````

### 4. Self-audit

handoff を書いた後 1 拍 verbalize:

- next-me が本 section だけで 5 分以内に再開できるか? Read 順は明確か?
- Status (Stable/Watcher/Unstable) が現状を正しく表現しているか?
- Action に Contingency が網羅されているか (単なる todo list で終わっていないか)?
- **削った情報は本当に作業再開に不要か?** 「念のため」 で膨らませていないか?
- todos.md に対応する 1 項目があり、 section header がその作業名と一致しているか?

### 5. Cross-check readback (執筆側)

self-audit 後、 メイン context を持たない fresh subagent に next-me を模擬させ、 収束まで反復する:

1. Agent tool で fresh subagent を spawn する (`general-purpose`、 `model` は次 session と同じ model、 既定は `opus`。 `subagent_type: "fork"` は会話 context を継承するため next-me の模擬にならない)。 prompt は本 skill dir の `crosscheck-prompt.md` を Read し、 placeholder を実値に置換して渡す
2. 返ってきた blocking questions への回答は chat でなく **handoff 本文へ反映** する (subagent への返答は次 session に届かない)
3. 修正後は **新しい fresh subagent** で再 review する (前 round の記憶を持つ agent は next-me の忠実な模擬でない)
4. blocking questions 0 件で収束。 上限 3 round、 未収束の question は該当 section の Caveat に「未解決」と明記する

### 6. Next-me readback (session 開始時)

next-me は handoff の該当 section を read 後 1 拍 verbalize する: Status / 次の action と why / 読むべき前提 file / 動かせない Caveat。 答えられない項目があれば section 自体に gap があるので、 user に質問する前に handoff を update する。

### 7. Consume cleanup (task 完了時)

作業が終わったら、 todos.md の項目を削除する commit と **同時に** handoff の対応 section も削除する (`last-session-handoff.md` は `.gitignore` 対象なので commit には入らない)。 file が空になれば file ごと削除可。 lifecycle が todos.md の項目と handoff section で同期する。

## Rules

- **作業再開に役立たないことは書かない**: git log / 履歴記録 / 完了済 cleanup の経緯 / 受動的 observation / 既に CLAUDE.md・memory・commit body・code comment に書かれた rationale は省く。 詳細は当該 file に書く、 handoff は pointer のみ
- **完結 section は書かない・残さない**: 作業途中じゃない / 次 session 再開不要 = 該当 task が closed なら、 handoff section は持たない。 todos.md の項目削除と同期して section も削除
- **1 task = 1 section の 1-to-1 紐付け**: section header は todos.md の項目の作業名と完全一致。 異なる name で複数 section を持たない。 異 task の section は互いに独立 (並行 task の context が混ざらない)
- **既存 section を破壊しない**: 同名 section があれば該当 section だけ overwrite、 異名 section は触らない。 file 全体上書きは禁止 (並行 task の section が消える regression)
- **lifecycle 同期 (todos.md と handoff)**: todos.md の項目と handoff section は同時に作り、 同時に消す
- **同一 task の並行 session は user 運用で回避**: 同じ task を 2 session で同時進行すると section overwrite で進捗ロスト risk あり。 「1 task 1 active session」 ルールで回避 (skill が race 検出する機構は持たない)
- **Memory / rule 更新は当該 file に書き handoff には pointer のみ**: `~/.claude/CLAUDE.md` や memory entry に rule 追加した場合は当該 file 本体に書き、 handoff Caveat には「rule X 追加 (@<file>)」 形式の参照だけ
- **Intent retention は当該 commit / comment / rule file に**: 「なぜそうしたか」 は commit message body / code comment / rule file に残す (Commander's Intent)。 handoff にダブって書かない
- **resume マーカーを session-end message 冒頭に出す**: handoff を実施する session では、 ユーザーへの最終報告 message の **1 行目** に区切りマーカー `~~~~~~~~ <Weekday>, <YYYY>/<M>/<D> <HH:MM> Handoff (<session-id>) ~~~~~~` を出力する (例: `~~~~~~~~ Monday, 2026/6/8 8:58 Handoff (a1b2c3d4-5e6f-7890-abcd-ef0123456789) ~~~~~~`)。 日時は `date "+%A, %Y/%-m/%-d %H:%M"`、 `<session-id>` は `$CLAUDE_CODE_SESSION_ID` を **省略せず full で**埋める。 次 session 起動時に `session_resume_context` hook が transcript 内の **full sid を含む marker** を「handoff 済み session」の判定に使う (直近 1 日以内に終了 ∧ marker 無し ∧ (open Task 残 ∨ handoff doc 言及) の session だけを中断候補として pointer 提示する) ため、 file でなく **chat 出力** に出すこと。 full sid 必須なのは、 SKILL.md の例・body 抜粋・過去 session の handoff (いずれも短縮 sid) を本物と区別するため — 逆に同 session 内で marker を本文引用する時は短縮形 (`(sid…)` 等) にして本物の anchor と衝突させない。 handoff を skip する (再開不要) session では出さない
- **wind-down 宣言後の handoff doc 更新は marker 出力まで閉じない**: wind-down 宣言済み session で handoff doc を更新した turn は、 protocol 完了 (cross-check readback まで) と full-sid marker の出力が揃うまで `stop_checks` hook (handoff-doc-without-marker) が block する。 宣言前の途中編集に marker は不要 (skill 発動のみ要求される)

## Output

- `last-session-handoff.md` に新 section を append または既存 section を overwrite (作業途中で再開必要な場合のみ、 そうでなければ skip)
- mytask の open 項目 0 件 (持ち越しは handoff section と todos.md の 1 項目へ移してから `cancelled` で閉じ済み)
- cross-check readback を最低 1 round 実施 (section を書いた場合のみ。 blocking questions 0 件、 または残 question を Caveat に明記)
- 持ち越す作業ごとに `todos.md` の 1 項目がある
- session 内の commit 完了 (`commit-discipline`)
- handoff 実施時は session-end message 冒頭に resume マーカー行 (`~~~~ … Handoff (sid) ~~~~`) を出力 (次 session の handoff 済み判定 anchor)

## Related

- `writing-todos` — todos.md の書式 (1 作業 1 項目・再開点を一言) と、 session 内の作業は mytask で管理する振り分け。 handoff section の lifecycle は todos.md の項目と同期
- `commit-discipline` — pre-handoff の commit 整理、 session-end の uncommitted 残禁止
- `writing-skills` — 本 skill や project-local `handoff-extension` を書く時の format reference
- `verify-before-claim` — self-audit / next-me readback の verbalize 義務の基盤 (Process 2)
