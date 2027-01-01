---
name: tool-role-delegation
description: Route work to the right executor — direct for small lookups and edits, otherwise the scout, investigator or implementer subagent (Haiku for fully specified mechanical changes), then review the result.
when_to_use: TRIGGER when about to spawn an Agent / Task tool, search or explore code, investigate a bug or behavior, write or edit source, start a feature, write or run tests, when the user asks for a cross-model review ("クロスモデルレビュー" / "codex でレビュー" / "agy でレビュー"), or when saying "subagent で" / "並列に分けて" / "設計する" / "実装する" / "コードを書く" / "検索" / "探す" / "調査" / "原因を調べる". SKIP for trivial Q&A, a single-file Read, a single-query grep / find, direct state inspection, or doc-only edits.
---

# Tool Role Delegation

仕事を誰にさせるかを決める手順。直接行うか subagent に出すか、どの subagent か、どの model か、返った結果をどう確かめるかを扱う。Codex の発注から受け入れまでは `codex-delegation`、consultant への相談は `design-and-advice` が持つ。

## Process

1. **直接か subagent かを決める**: subagent の起動には、文脈の切り替え・結果の統合・token の費用がかかる。小さな確認でこれを払わない。コードの探索は、Grep / Read より先に codegraph を使う (`codegraph_explore` に自然文の問いか symbol 名・file 名を渡すと、関連する source、呼出元・呼出先、変更の波及が返る)。次は直接行う。
   - path の分かっている 1 ファイルの Read、1 query で終わる grep、既知の symbol やファイルを codegraph で 1〜2 回確かめること
   - 自分で見てすぐ判断したい途中の状態 (`git status`、`ls -la`、ファイルの先頭 20 行の確認など)

   subagent に出すのは、次の 5 条件のどれかに当たる時だけにする。
   - **(a) 並列に走らせられる独立した作業がある**: 互いに依存しない複数の問いをまとめて出し、待ち時間を縮められる
   - **(b) 出力が大きく、主会話に要るのは結論だけ**: 巨大なログ、大量の検索結果、長い分析
   - **(c) 範囲が分からず、3 query 以上の試行が要る探索・調査**: 既定で investigator
   - **(d) 専門 agent の領域**: Explore・Plan・risk-assessor・consultant・claude-code-guide など
   - **(e) 仕様が決まった実装とテスト**: 既定で implementer
2. **担い手を選ぶ**:

   | 仕事 | 担い手 | ユーザーの決裁・依頼の日 |
   |---|---|---|
   | 対象が決まった読み取りだけの小仕事 (ファイルや symbol の場所の特定、既知の 1〜数ファイル・ページ・ログからの抜き出し、範囲の決まった入力の要約・分類・形式的な review) | `scout` (Haiku・max・編集不可) | 2026-10-08 |
   | 複数のファイルや情報源にまたがる調査、不具合の原因の追跡、使用箇所の洗い出し、公式ドキュメント・upstream issue・配備状況の確認 | `investigator` (Sonnet・xhigh・編集不可) | 2026-09-30 |
   | 仕様が決まったコード変更、テストの作成と実行、lint・型検査の指摘の修正 | `implementer` (Sonnet・xhigh。手順 3 の条件を満たす時は Haiku) | 2026-09-29、2027-01-01 |
   | 仕組み・構成・方針など、案を比べて選ぶ設計の起草と、進め方に迷った時の助言 | `consultant` (Fable・high・編集不可)。起動する場面・体数・依頼書は `design-and-advice` が決め、この skill からは起動しない | 2027-01-01 |
   | レビューや難しい原因の解析など、設計以外で判断が要る仕事 | `model: "opus"` 以上の subagent | |

   scout に渡す入力は、100K token を十分下回る量に絞る (Haiku 5.5 は、入力が 100K token を超えた要求の単価が 5 倍になる)。収まらない量と、判断が要る仕事は investigator に回す。investigator には問いと調べる範囲を Claude が書き、返った所見は、根拠の箇所を自分で開いて確かめてから結論に使う。
3. **実装の担い手は「直接 → Haiku → Sonnet」の順に決める**:
   - **直接**: 直す場所を既に読んでいて、編集だけで終わり、検査して直す往復が要らない数行の修正と、文書だけの編集は、Claude が直接行ってよい
   - **Haiku** (implementer に `model: "haiku"`・`effort: "xhigh"` を渡す): 次の 3 つがすべて当てはまる変更。(a) 触るファイルをすべて path で書け、変更後の姿を、そのままの文字か機械的な規則 (置換・移動・削除・既にある 1 例と同じ形の繰り返し・検査道具が示した直し方) で依頼文に書き切れる。(b) 合否が、既にある命令 (テスト・lint・型検査・grep の件数) の結果だけで決まり、新しいテストを書かない。(c) 手順 6 の高リスクに触れない
   - **Sonnet** (implementer に `model` を渡さない): それ以外のすべて。1 つでも欠けるか、迷う時も Sonnet にする。Haiku が止まるか失敗した時は、Haiku でやり直さず Sonnet に出し直す

   Haiku にできそうかという予想では決めない。間違った変更がレビューを通るのを防ぐため、判断を残さないことと、機械が合否を決められることを条件にしている。
4. **仕様と依頼文は Claude が書く**: 設計の採否を決めた後、何を作るか・どう直すか・受入基準を明文化する。implementer への依頼文には、目的・触ってよい範囲・完了条件・禁止事項 (commit しない等) を入れる。独立した部分は、複数の implementer を並列に起動する。編集が衝突しそうなら、Rules の「並列 subagent の編集の統合」に従う
5. **Claude がレビューする**: implementer が返した差分を、敵対的に、また受け入れの目で読み、バグ・仕様からの逸脱・副作用を検査する。テスト結果は報告を鵜呑みにせず、ログか再実行で確かめる。修正は、所見を依頼文に書いて implementer に戻すのが既定。回帰レビューは opus の subagent (依頼文だけを渡す・effort 高・実装と別の agent) を、節目 (機能の完成、テストの成功、commit・PR の形成、merge の前) で回し、編集のたびには回さない
6. **高リスクの変更には独立レビューを足す**: auth・認可・data-loss・migration・retry・idempotency・race・rollback・cache の整合性に触れる変更は、規模を問わず、opus の subagent の独立レビューを足す。クロスモデルレビューが役に立つと考えたら、ユーザーに提案してよい (実行はユーザーが求めた時だけ)
7. **クロスモデルレビューはユーザーが求めた時だけ行う**: Codex と Antigravity は既定では使わない (2026-09-29 ユーザー決裁)。どちらを使うかの指定が無ければ Codex を使う。
   - Codex (GPT-6.2-Sol high。版はそのつど最新の Sol に上げる): 発注から受け入れまで `codex-delegation` に従う
   - Antigravity: `agy -p "<発注書の絶対 path を読み、書かれたとおりにレビューして所見を返せ>" --mode plan` を、裸名の単独 Bash で実行する (`agy` は sandbox 除外 command)。`--mode plan` で編集させず、所見は標準出力で受け取る

## Rules

- **model を毎回選ぶ**: 定義で model を固定した agent (investigator・implementer・scout・risk-assessor・consultant) と、親 model に固定の fork を除き、起動のたびに `model` を明示する。未指定は親 model を検討なしに引き継ぎ、最も高い model で検索や review を回すことになる。検討の結果、親と同じ model を選ぶのはよい (その時も名前を書く)。model は版番号つきの ID でなく alias (`haiku` / `sonnet` / `opus` / `fable`) で書く。alias は Claude Code の更新に合わせて最新版を指す。built-in の Explore・Plan・general-purpose は定義に model が無く親を継ぐので、使うなら `model` を渡す。検索の fan-out は scout で足りることが多い
- **effort**: 定義に effort を書いた agent (上の 5 つ) には `effort` を渡さない。例外は implementer を `haiku` で起動する時だけ。定義に effort の無い agent には、Agent tool の `effort` を渡してよい (Claude Code v2.1.292 以降)。渡さない場合、主会話と同じ model なら session の effort で動き、別の model には session の effort が効かない (現行の Opus・Sonnet・Haiku・Fable の既定は medium)。Haiku は xhigh か max で使う。high 以下では使い物にならないという利用者の経験に基づく規則で、定義に effort の無い agent を haiku で起動する時も、xhigh か max を渡す
- **役割の境界を守る**: 調査は investigator、設計の起草と助言は consultant、実装は implementer。問い・設計の採否・仕様・指示・バグ出し・レビュー・結論と完了の認定は Claude。implementer の結果を Claude が書き直して取り込むのは「レビューの反映」の範囲に留め、実装のやり直しは implementer に戻す。実装・受け入れ・検証の設計・認定を、同じ agent が兼ねない (兼ねると、何巡もの loop が再発する)
- **並列 subagent の編集の統合 (2026-09-30 ユーザー指示)**: 編集が衝突しそうな subagent には同じ checkout を共有させず、それぞれ `isolation: "worktree"` で隔離する。統合は commit を単位に行う。subagent が自分の worktree のブランチに commit し、親がレビューして統合先へ merge し、まだ動いている worktree には統合結果を取り込ませる。統合の運用 (統合先のブランチ、共有と merge のやり方、ブランチ名) は project の決まりに従い、決まりが読み取れなければユーザーに確認する。この環境の WorktreeCreate hook は worktree を `origin/HEAD` から切るので、基点に入れたい commit は先に共有しておく。統合できるよう、subagent には成果を commit してから終わらせる。gitignore 下にだけ置いた成果は「変更なし」と判定されて worktree ごと消えることがあり、subagent が終わった後も動く背景作業 (Codex への委譲を含む) は作業場所を失う。Codex への委譲には `isolation` を使わず、`codex-delegation` の手順に従う
- **統治原則 (2026-08-21 ユーザー明示)**: 実装 token は、本当に価値ある部分に使う。既に部品があるならそれを使い、部品の再構築は、よほどの理由がある時に、ユーザーの承認を得てから行う (承認なしの再構築は、理由の良し悪しに関わらず禁止)

## Related

- `codex-delegation` — Codex を使うと決まった後の発注書・worktree 隔離・監視・受け入れ
- `design-and-advice` — consultant に相談する場面・規模 (1 体か panel か)・依頼書の書き方・返った案の扱い。implementer に渡す仕様は、その手順 7 の合意に基づく
- `commit-discipline` — 統合の git 操作で、確認が要るものと要らないもの
- hook: `subagent_gate_warn.py` と `subagent_gate_suggest.py` が手順 1 の判定を補助し、`subagent_model_gate.py` が `model` 未指定の起動を deny する。hook の注意を見たら、5 条件 (a)〜(e) のどれに当たるかを言葉にする
