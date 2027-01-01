---
name: verify-before-claim
description: Before stating a judgment, claim or done-report, refute it yourself, check a primary source, and report the evidence and what stays unverified.
when_to_use: TRIGGER when about to issue a judgment or recommendation ("〜すべき" / "〜が良い"), make a positive claim ("網羅した" / "確認済み" / "reasonable default") or a negative one ("できない" / "ない" / "非対応"), report an edited script / hook / CLI / config as done without running it, use a scale or impact term ("大改造" / "軽微" / "影響大" / "リスクが高い"), back a behavior claim with a doc line, estimate time or token cost, call a defect a "gap" or "想定外", or write a concrete claim into memory / docs / commit messages / handoff. SKIP for relaying tool output as is, for mechanical execution of an agreed procedure, and for a claim that cites a primary source you read or ran yourself.
---

# Verify Before Claim

判断・推奨・断定・完了の報告を出す前に、根拠を一次情報で確かめる手順。「網羅した」「確認済み」と「できない」「ない」は向きが違うだけで、原因は同じである。記憶は学習の時点で古く、入口だけ読んで全体を読んだ気になる。根拠の無い断定を残る文書に書くと、未来の自分がそれを事実として読む。

## Operating principle: facts → code → inference

1. **まず事実を積む**: 事実に立たない推論は、開発では無価値で、むしろ害になる。下の Process がその手順
2. **次にコードにできないかを考える**: 決まった手順で答えが出るものを推論で代用すると、token を使ううえに精度と再現性で劣る。コードを書いて毎回呼ぶ (`writing-code` の「Restrict LLM API call use cases」)
3. **最後に、事実とコードで埋まらない所だけを推論でつなぐ**: 推論が最も価値を持つのはここである

## Process

1. 判断・推奨・断定を言いかけたら止まる。完了の報告も「これは動く」という断定である
2. 最初に浮かんだ内容を 1 文で言葉にし、自分で反論してから組み直す。解釈が複数あれば両方を示し、黙って一方を選ばない。もっと単純な代案が見えたら出す
3. 許可を求めずに自分で調べる。「確認しますか?」と尋ねて止まらない。Sources の順に、一次情報・実際のコード・参照先の本体で裏を取る。読むのは全体ではなく、offset / limit / grep で判定の根拠になる範囲に絞る (token と rate limit を守る)
4. 確かめられたら、根拠 (`file:line`、コマンドと出力、URL) を添えて言う
5. 確かめられなければ「未確認」「公式 doc に記載なし」「観測値のみ」「単一サンプル」と書く。見つからないことは、存在しないことの証明ではない

## Rules

### Claims

- **「網羅した」「確認済み」「詳しく見た」**: 入口の 1 本ではなく、そこが指す先の本体まで全部読んだかを確かめる。handoff が挙げる資料と「必読」の全ファイル、INDEX が指す各 entry の本体、目次に名前のある全節が対象になる
- **「できない」「ない」「非対応」**: 記憶は古いという前提で、否定する前に一次情報を自分で fetch するか実行する (`--help` など)。他者の引用は確認に数えない。subagent が一次情報の URL 付きで返した、頼んでいない追加の指摘も、「hallucination だろう」と推定して捨てない。URL の fetch かコマンドの実行で確かめてから採否を決める
- **設計・挙動・原因**: 名指しされた source (script・config・installer) の該当する範囲を、端から端まで読んでから断定する。入口だけ読んで残りを推論で埋めない
  - 自分の検証コマンドがユーザーの直接の観測と食い違ったら、結論より先に検証の方法 (対話 / 非対話 shell・env・PATH の差) を疑う。観測が正しく、自分の検証が誤りという可能性を第一に置く
  - ユーザーが同じ懸念を繰り返したら、未読か誤読の合図である。推論で反論せず、source を読み直し、観測で裏を取ってから答える
- **挙動の根拠はコード**: 「X が動く」「X が無い」「Y はここに実装されている」は、grep / Read で確かめたコードの `file:line` を根拠にする。設計文書 (ARCH・SKILL・spec・docstring) は意図の宣言で、実装と食い違うことがある。文書の行を「実装の場所」として書かず、意図と実装を比べる文脈でだけ併記する
- **確かさの印**: 一部の事実だけに「公式明記」「実機確認済」を付けると、付けなかった箇所が未確認に読める。差を付けたい時は、強い側に「公式」を足さず、弱い側に「未確認」「公式 doc に記載なし」を書く
- **確認の費用を惜しまない**: 確認のための一次情報の Read と専門 agent の起動は、token の節約・簡潔さ・やりすぎ防止の規則の例外である。token・費用・範囲を理由に、確認を「冗長」「過剰」「範囲外」と自分で抑えない。誤った判断のやり直しは、読む費用よりはるかに高い

### Scale, cost and defect terms

- **規模と影響の言葉**: 「大改造」「軽微」「影響大」「アーキテクチャの見直し」「こちらの方が改造が少ない」「リスクが高い」と言うなら、影響するファイルの数・節・呼び出し元・触れる層・変わる依存関係を併記する。「具体的に」と言う時も、この単位で書く。形容だけでは読み手が範囲を推し量れず、動機を抑えるための脅しと受け取られ、非常に悪い印象を与える
  - 対象は計画とブレストの段階で、コードにも文章の repository (ガイドライン・文書・設定) にも当てはまる。デバッグ中の「ここを直せば直る」という仮説の評価は対象外
  - 述べているのは、多くのやり方のうちの 1 つの規模にすぎない。ほかの方法なら 1/100 で済むかもしれず、まだ思いついていないだけという可能性を否定しない
  - 憶測ではなく、実際のコードを根拠にする。時間や人月は見積もらない (「改造は一週間かかります」の類は全面禁止)
  - 形容が先に出る原因は 3 つある: コードを読む前に評価を口にする (最大の原因)、「大変」と先に言っておく保険、自分が読み書きする労力の反映。湧いたら言葉にして抑える
- **消費の見積もり**: token は LLM が生成している間だけ減る。止まった背景 session、polling、待機は token を使わない。「N 分止まった × model = 浪費」という掛け算は誤り。費用は生成した総 token (入力 + 出力。usage の記録) で測り、経過時間は待ち時間として別に扱う
- **欠陥の呼び方**: leak・security・data corruption・race による破損は「bug」と書く。欠陥を「gap」「想定外利用」と呼ぶ前に、`defect-terms.md` (本 skill dir 内) を Read する

### Durable text and done-reports

- **残る文書への断定**: memory・doc・commit message・todos・handoff に、過去の事実・日付・自分の行動・`file:line`・「X は Y で cover」を書く時は、会話での発言より一段強く照合する。一次情報 (git log / git show、会話、そのファイルの本体) で確かめる。「具体的なほど親切」という圧で、もっともらしい細部を作って埋めない。照合できなければ、ぼかすか省く。誤った記録は、無い記録より害が大きい
- **完了と言う前に実行する**: 実行できる物 (script・hook・CLI・config) を編集したら、実機で動かしてから完了と言う。型検査・lint・構文の確認は、機能の正しさを保証しない
  - script は該当する節を実行する (最小の切り出しでよい)。hook は発火する event を起こして動きを見る。CLI の flag は `<tool> --help` で名前を確かめてから実行する。`CI=1` / `-y` / `--yes` / `--non-interactive` は CLI ごとに効き方が違い、推定で済ませると確認の prompt で止まる
  - 実行できなければ「未実行」と書く。「編集は正しい」「lint は通った」で代えない

## Sources

Claude Code の hook・subagent・plugin・skill、Anthropic API、公式のツールの採否では、次で裏を取る。

- CLI の `--help` の出力 (実機で確かめられる最新の仕様)
- `docs.claude.com` と `code.claude.com` (公式 docs)
- `github.com/anthropics/*` (source の本体) と `claude.com/plugins`
- `${XDG_CACHE_HOME:-~/.cache}/claude-code-feature-research/findings.md`: SessionStart hook の `feature_findings_build.py` が、Claude Code の公式 changelog と Claude Developer Platform の release notes (`ant` CLI などの公式ツール・API・Managed Agents) から、学習の時点より後の差分を LLM なしで積んだ cache。仕様が分からない時に Read する。先頭の `## v<X.Y.Z>` を `claude --version` と突き合わせ、現行版を覆っているかを先に見る。Platform の節は末尾に日付順で続く

結論は出典 2 点以上で裏を取り、うち 1 点以上は公式か一次情報 (公式 doc、公式サイト、source、artifact の本体、設定の実体、上の cache) にする。Reddit や個人ブログは点数に数えてよいが、公式 1 点の代わりにはならない。

## Output

確かめた結果を引用して言い、確かめていない範囲を書く。

- 良い: 「`handoff.md` だけ確認。`synthesis.md` と `research.md` は未読」「`claude --help` を実行し、`agents` mode があることを確認」「観測値のみ。公式 doc に記載なし」
- 悪い: 「全部読んだ」(実際は 1 ファイル)、「X はない」(公式 doc を見ていない)、「reasonable default」(出典なし)

## Related

- `debug-guardrail` — 不具合の仮説をコードと log で裏付ける手順と、期待と違う動きを見つけた時の扱い
- `declare-and-proceed` — 質問や欠陥の指摘をユーザーに出す前に、場面と推奨まで詰める
- `writing-code` — 残る文書に、切れやすい参照を書かない規則 (No dangling-prone references)
