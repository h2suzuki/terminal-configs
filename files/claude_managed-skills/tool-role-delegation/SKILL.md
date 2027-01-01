---
name: tool-role-delegation
description: Route work to the right executor — quick lookups via codegraph, narrow read-only lookups via the scout subagent (`haiku` alias, max), investigation via the investigator subagent and implementation and tests via the implementer subagent (both on the `sonnet` alias at xhigh), design drafts via the Plan subagent on the `fable` alias, Codex or Antigravity only when the user asks for a cross-model review — while Claude owns the design decision, spec, implementation direction, bug-finding, and review of the result.
when_to_use: TRIGGER when about to search / explore code, investigate a bug or behavior, write or edit source, start a feature, write or run tests, when the user asks for a cross-model review ("クロスモデルレビュー" / "codex でレビュー" / "agy でレビュー"), or say "設計する" / "実装する" / "コードを書く" / "検索" / "探す" / "調査" / "原因を調べる". SKIP for trivial Q&A or doc-only edits.
---

# Tool Role Delegation

codegraph・scout subagent・investigator subagent・Plan subagent・implementer subagent・Codex・Antigravity の役割分担。Codex の発注書・worktree 隔離・監視・受け入れは `codex-delegation` skill が持つので、本 skill は担い手の振り分けと往復手順に絞る。

## Process

1. **検索は codegraph を優先**: コード探索は codegraph を Grep / Read より先に使う。既知の symbol やファイルを1〜2回の問い合わせで確かめるだけなら Claude が直接行う。対象は決まっているが結果が大きい検索・抜き出し・要約は `subagent_type: "scout"` に任せる。定義で `haiku` (現在は Haiku 5.5)・effort max・編集不可に固定しているので `model` は渡さない。渡す入力は 100K token を十分下回る量に絞る。
2. **調査は investigator に任せる (既定)**: 複数ファイルや複数の情報源にまたがる調査、不具合の原因の追跡、使用箇所の洗い出し、公式ドキュメント・upstream issue・配備状況の確認は `subagent_type: "investigator"` で起動する。定義で `sonnet` (Claude Code が指す最新の Sonnet)・effort xhigh・編集不可に固定しているので `model` は渡さない。問いと調べる範囲は Claude が書き、返った所見は根拠の箇所を自分で開いて確かめてから結論に使う。
3. **設計は Fable が起草し、Claude が決めて仕様・指示を書く (既定)**: 仕組み・構成・方針など、案を比べて選ぶ設計は、組み込みの `subagent_type: "Plan"` (編集不可) を `model: "fable"`・`effort: "high"` で起動して起草させる。依頼文にはユーザーの言葉の逐語、確かめた環境の事実、決めたいことを書き、自分の案は書かない。ユーザーが決める設計では、代わりに `independent-design-panel` を使う。ユーザーの言葉・文書・コードで既に決まっている変更や、1 回の確認で決まる選択には起動しない。返った案の事実を確かめて採否を決め、何を作るか・どう直すか・受入基準を Claude が明文化する。依頼文は目的・触ってよい範囲・完了条件・禁止事項 (commit しない等) を含める。
4. **実装とテストは implementer に任せる (既定)**: 仕様が決まったコード変更、テストの作成と実行、lint・型検査の指摘の修正は `subagent_type: "implementer"` で起動する。定義で `sonnet`・effort xhigh に固定しているので `model` は渡さない (渡すと定義の model を上書きする)。数行の自明な修正や文書だけの編集は Claude が直接行ってよい。独立した部分は複数の implementer を並列に起動する。subagent 同士の編集が衝突しそうなら、Rules の「並列 subagent の編集の統合」に従って worktree で隔離し、commit・push・merge・pull で統合する。
5. **Claude がレビュー**: implementer が返した差分を敵対的 / 受け入れレビューし、バグ・仕様逸脱・副作用を検査する。テスト結果は報告を鵜呑みにせず、ログか再実行で確かめる。修正は依頼文に所見を書いて implementer に戻すのが既定。回帰レビューは opus subagent (依頼文のみ渡す・effort 高・実装と別 agent) を milestone (機能完成 / test 成功 / commit・PR 形成 / merge 前) で回し、毎 edit 後には回さない。実装・受け入れ・検証設計・認定を同一 agent が兼務しない (兼務は多巡 loop の再発条件)。
6. **高リスク変更は独立レビューを足す**: auth・認可・data-loss・migration・retry・idempotency・race・rollback・cache 整合性に触れる変更は、規模を問わず opus subagent の独立レビューを追加する。クロスモデルレビューが有益だと考えたら、ユーザーに提案してよい (実行はユーザーが求めた時だけ)。
7. **クロスモデルレビューはユーザーが求めた時だけ**: Codex と Antigravity は既定では使わない。求められたら次のどちらかで行う。
   - Codex: review 雛形 (`codex_order_lint --new review`) の発注書を `/codex:rescue` に渡す task。`--model gpt-6.1-sol --effort high` (GPT-6.1-Sol high)、報告書を書くため `--write`、code 変更は発注書で禁止する。発注から受け入れまでは `codex-delegation` skill に従う。`/codex:review` と `/codex:adversarial-review` はユーザー起動専用で、rescue subagent は review 系 subcommand を呼ばず task に変換する。
   - Antigravity: `agy -p "<発注書の絶対 path を読み、書かれたとおりにレビューして所見を返せ>" --mode plan` を裸名の単独 Bash で実行する (`agy` は sandbox 除外 command)。`--mode plan` で編集させず、所見は標準出力で受け取る。
   どちらを使うかユーザーの指定が無ければ Codex を使う。

## Rules

- **担い手の決裁 (2026-09-29 ユーザー決裁)**: 実装とテストは Sonnet xhigh の subagent が既定。Codex は基本的に使わず、ユーザーがクロスモデルレビューを求めた時だけ使い、その時は Antigravity (`agy`) でもよい。Codex は GPT-6.1-Sol high (`gpt-6.1-sol`、effort `high`) を使う (2026-10-18 ユーザー「codex の既定モデルが GPT-6.1-Sol high になっていない？」)。
- **調査の担い手 (2026-09-30 ユーザー依頼)**: 調査も Sonnet xhigh の subagent (investigator) が既定。
- **設計の担い手 (2027-01-01 ユーザー依頼)**: 設計は Fable の subagent が既定。単価は Opus の 2 倍なので、比べる案の無い変更には使わない。Skill の frontmatter の `model` は Claude が自分で Skill を呼んだ時には効かない (公式 docs の skills) ので、subagent の起動で指定する。
- **小仕事の担い手 (2026-10-08 ユーザー依頼)**: 対象が決まった読み取りだけの小仕事は Haiku の subagent (scout) が既定。Haiku 5.5 は入力が 100K token を超えた要求の単価が 5 倍になるので、収まらない量は investigator に回す。model は版番号でなく alias で指定し、Claude Code の更新に合わせて最新版を使う。
- **codegraph のツール選択**: `codegraph_explore` (自然言語 / symbol 群から関連 source)、`codegraph_search` (symbol の位置)、`codegraph_callers` / `codegraph_callees` / `codegraph_impact` (呼出元 / 呼出先 / 変更の波及)、`codegraph_node` / `codegraph_files` (個別 symbol / file)。intent に合うものを選ぶ。
- **役割境界を守る**: 調査は investigator、設計の起草は Fable の Plan、実装は implementer、問い・設計の採否・仕様・指示・バグ出し・レビュー・結論と完了の認定は Claude。implementer の結果を Claude が書き直して取り込むのは「レビューの反映」の範囲に留め、実装のやり直しは implementer に戻す。
- **並列 subagent の編集の統合 (2026-09-30 ユーザー指示)**: 編集が衝突しそうな subagent には同じ checkout を共有させず、それぞれ `isolation: "worktree"` で隔離する。統合は commit を単位に行う。subagent が自分の worktree のブランチに commit し、親がレビューして統合先へ merge し、まだ動いている worktree には統合結果を取り込ませる。統合の運用 (統合先のブランチ、共有と merge のやり方、ブランチ名) は project の決まりに従い、決まりが読み取れなければユーザーに確認する。この環境の WorktreeCreate hook は worktree を `origin/HEAD` から切るので、基点に入れたい commit は先に共有しておく。 統合できるよう、subagent には成果を commit してから終わらせる。gitignore 下にだけ置いた成果は「変更なし」と判定されて worktree ごと消えることがあり、subagent が終わった後も動く背景作業 (Codex への委譲を含む) は作業場所を失う。Codex への委譲には `isolation` を使わず、`codex-delegation` の手順に従う。
- **統治原則 (2026-08-21 ユーザー明示)**: 実装 token は本当に価値ある部分に使う。既に部品があるならそれを使い、部品の再構築はよほどの理由がある時にユーザー承認を得てから行う (承認なしの再構築は理由の良し悪しに関わらず禁止)。

## Output

小さな確認は codegraph の適切なツール、対象が決まった検索・抜き出し・要約は scout、調査は investigator → Claude が根拠を確認、設計は Fable の Plan が起草 → Claude が採否を決める、実装とテストは implementer → Claude レビュー、数行の自明な修正と文書編集は Claude 直接、高リスクは opus subagent の独立レビュー、クロスモデルレビューはユーザーが求めた時だけ Codex (GPT-6.1-Sol high) か Antigravity。

## Related

- `subagent-gate` — subagent を起動する条件と model・effort の選び方、advisor の費用。investigator は条件 (c)、implementer は条件 (e)。
- `codex-delegation` — Codex を使うと決まった後の lifecycle (発注書・worktree 隔離・監視・受け入れ)。
- `make-plan-before-coding` — implementer に渡す仕様の明文化はこの skill の設計合意に依拠。
- `independent-design-panel` — ユーザーが決める設計で、Fable の設計者 3 体と評価役に案を比べさせる手順。
- `writing-code` — 永続ファイル汎用 rule (「No dangling-prone references in persistent files」 等)。
