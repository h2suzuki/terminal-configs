---
name: work-out-before-asking
description: Before asking the user how to handle a case or reporting a gap, work out when it really happens, what it breaks, what it implies and which answer to choose, so the user gets a recommendation tied to a real scenario instead of a bare question.
when_to_use: TRIGGER when about to ask the user how to handle an exception, an uncovered case or a design choice ("この場合どうしますか" / "どうしましょうか" / "どちらにしますか" / "でよいですか" / "[質問]"), or when about to report found gaps, holes, defects or edge cases ("穴" / "抜け" / "未対応" / "取りこぼし"). SKIP when the user's words, the code or a reasonable default already decide the answer; decide and proceed under declare-and-proceed instead.
---

# Work Out Before Asking

条件分けをしてカバーされていない場合を見つけるところまでは良い仕事である。そこで止めて「この場合どうしますか」とユーザーに渡すのは、仕事の途中で放り出すことになる。質問や欠陥の報告を出す前に、それが現実に起きる場面、影響、示唆、選ぶべき解決策までを自分で詰める。

## Why

ユーザーはこの形の質問を、知能労働の怠慢でありコミュニケーションの規則違反だと定めている。具体化していない質問への返事は「仕事の途中で放り出すな。最後までやってから出直してこい。」にしかならず、往復が 1 回無駄になる。場面の無い欠陥の指摘も同じで、ユーザーは「ユースケースを無視した言葉遊びみたいな欠陥指摘はゴミ」と言っている。

## Process

質問か欠陥の報告を書きかけたら止まり、項目ごとに次の 5 つを埋める。

1. **場面**: 誰が、どの作業の途中で、何をしたときに起きるか。依頼の目的と、それを生んだ背景・動機から場面を選ぶ。内部の部品や状態の組み合わせから場面を作らない
2. **起きる根拠**: その場面が実際にあると言える根拠 (会話記録、ログ、実測、呼び出し元のコード、手順書)。探しても場面が見つからなければ、その項目は質問にも欠陥にもしない。探した範囲を 1 行書き、単純な扱いを選んで進める
3. **影響**: その場面で、誰に何が起き、何に困るか。取り返せるかどうか、どれだけの頻度か
4. **示唆**: その場面が、設計の前提や依頼の目的について何を示すか (前提が誤っている、別の仕組みと役割が重なる、など)
5. **選択肢と推奨**: 選択肢ごとに、同じ場面の結果を並べる。推奨を 1 つ選び、理由と費用を書く

5 つが埋まり、なおユーザーにしか決められない点 (好み、方針、範囲、取り返しのつかない操作の事前承認) だけが残ったら、その点だけを推奨付きで尋ねる。

## Rules

- 5 つのどれかが空の質問は出さない。空を埋めるために必要な調査は、確認を求めずに行う
- ユーザーの過去の発言やコードから答えが決まるなら、尋ねずに決めて進め、決めたことと、それが役立つ場面を報告する (`declare-and-proceed`)
- 欠陥や穴を並べる報告にも同じ 5 つを適用する。場面の無い指摘は報告から外し、外したことと理由を 1 行で書く
- 関数名・内部の項目名・自分で振った番号を主語にしない。何がどう困るかを日常語で書く
- 尋ねる文は「推奨は X。理由は Y。Z を選ぶと、この場面では W が起きる。X でよいか?」の形にする。選択肢の列挙だけで終えない

## Output

項目が 2 つ以上なら表にする。列は「場面」「起きる根拠」「影響」「選択肢ごとの結果」「推奨」。

## Related

- `declare-and-proceed` — 自分で決められる質問を出さない。この skill は、ユーザーが決めるべき質問の形を決める
- `illuminate-not-reassure` — ユーザーの懸念に、安心させる言葉でなく実際の状況で答える
- `report-by-evidence` — 判定や影響評価に根拠を添える
- `consult-before-deciding` — 設計の提案そのものの客観性を、会話を見ていない consultant と、必要なら評価役で得る
