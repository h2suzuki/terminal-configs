---
name: security-risk-assessment
description: Assess security risk with established methods (NIST SP 800-30, OWASP Risk Rating and IPA guides) before a security decision rests on a risk claim — whether something needs protection, which threat matters most, or which measure to take.
when_to_use: TRIGGER when the user asks how dangerous or safe something is ("どのぐらい危険" / "安全なの" / "守る必要があるの"), or when about to rank threats, or recommend or reject a security measure, sandbox setting or isolation scheme because of its risk. SKIP for a passing "リスク" / "危険" / "安全" that no security decision rests on (regression or schedule risk), for correctness bugs with no adversary or loss, and for routine code security review (use security-review).
---

# Security risk assessment

リスクは「脅威が、どれくらい起こりやすく、起きたらどれだけの被害を与えるか」で決まる。設定や機能を並べただけでは、どれほど危険かにも、守る必要があるかにも答えていない。手順は NIST SP 800-30 Rev.1 に従い、要因の洗い出しに OWASP Risk Rating Methodology を使う。分析の起点と対応の選び方は、IPA (情報処理推進機構) の「制御システムのセキュリティリスク分析ガイド」と「中小企業の情報セキュリティ対策ガイドライン」にも合わせる。

## Process

1. **準備する** (NIST Task 1-1〜1-5)。決めたい判断 (何を採るか・やめるか)、範囲、守る資産、リスクの持ち主 (受け入れを決める人)、評価の期間、前提を書く。資産は推測で並べず、設定や構成の実物から拾う。
2. **脅威源を挙げる** (Task 2-1)。NIST の 4 型で漏れを確かめる: 敵対的 (能力・意図・狙い)、偶発的 (自分や利用者の誤操作)、構造的 (機器やソフトの故障)、環境的。AI エージェントでは、外部の文章による指示の注入 (OWASP LLM01 の indirect prompt injection)、悪意あるリポジトリや依存、悪意あるページ、エージェント自身の誤操作を必ず確かめる。
3. **脅威事象を経路として書く** (Task 2-2)。1 行に、主体 → 経路 (前提条件の連鎖) → 資産 → 被害を書く。経路が分かれるときは攻撃ツリーで考える: OR は選択肢、AND は全部が要る手順。
4. **弱点と既存の防御を確かめる** (Task 2-3)。防御ごとに、版と根拠 (実測・コード・文書) を書く。確かめていない防御は「未確認」と書き、防御に数えない。
5. **起こりやすさを決める** (Task 2-4)。総合の起こりやすさは「始まる (試みられる) 起こりやすさ」と「始まったら被害に至る起こりやすさ」の組み合わせ (NIST Table G-5)。要因は OWASP の 8 つを使う: 脅威の主体 (技能、動機、機会、規模) と弱点 (見つけやすさ、突きやすさ、知られている度合い、検知)。
6. **被害の大きさを決める** (Task 2-5)。技術面 (機密性・完全性・可用性・説明責任) と業務面 (金銭、信用、規則違反、プライバシー) を見る。
7. **リスクを決める** (Task 2-6)。下の Table I-2 で段階を出す。同じ段階に複数並んだら、持ち主の目的と資源で順位を付け直す (NIST Appendix J)。
8. **同じ資産へ届く別の経路と比べる**。対策を勧める前に、その資産へ届く経路をすべて並べる。攻撃ツリーの OR は、いちばん安い枝の値になる (Schneier)。1 本だけ塞いでも、もっと安い枝が残れば全体はほとんど下がらない。
9. **対応を選ぶ**。受容・回避・低減・共有・移転 (NIST SP 800-39) から、シナリオごとに選ぶ。IPA の中小企業ガイドラインでは低減・保有・回避・移転の 4 つで、保有は「事故が発生しても受容できる、あるいは対策にかかる費用が損害額を上回る場合などは対策を講じず、現状を維持」すること、回避は「仕事のやりかたを変える、情報システムの利用方法を変えるなどして、想定されるリスクそのものをなく」すこと。費用、下がるもの、残る危険を並べる。直す価値のないリスクもある (OWASP Step 5)。残る危険を受け入れるかは持ち主が決める。
10. **伝える** (Task 3-1)。最初に平易な要約 (Output 1 の 3 文)。次に表。前提と主観的な判断を含めた不確かさを明示する (Task 2-6)。

### Scales (NIST SP 800-30 Rev.1)

各段階の定義 (Table G-2、G-3、G-4、H-3 の要約)。段階を付けるときは、この行のどれに当たるかを理由に書く。

| 段階 | 始まる (敵対的、G-2) | 起きる (誤操作や故障、G-3) | 始まったら被害に至る (G-4) | 被害の大きさ (H-3) |
|---|---|---|---|---|
| Very High | ほぼ確実に試みる (almost certain) | ほぼ確実、または年 100 回超 | ほぼ確実に被害になる | 深刻または壊滅的な悪影響が複数 |
| High | 試みる見込みが高い (highly likely) | 見込みが高い、または年 10〜100 回 | 被害になる見込みが高い | 深刻または壊滅的 (主要な機能を果たせない、資産の大きな損害、大きな金銭の損失) |
| Moderate | ある程度ありうる (somewhat likely) | ある程度ありうる、または年 1〜10 回 | ある程度ありうる | 重大 (機能は果たせるが効果が大きく落ちる、資産や金銭に大きな損失) |
| Low | 見込みが低い (unlikely) | 見込みが低い、または年 1 回未満で 10 年に 1 回超 | 見込みが低い | 限定的 (効果が目に見えて落ちる、小さな損害や損失) |
| Very Low | まずない (highly unlikely) | まずない、または 10 年に 1 回未満 | まずない | ごくわずか (negligible) |

Table G-5 総合の起こりやすさ (行: 始まる起こりやすさ、列: 被害に至る起こりやすさ)

| | Very Low | Low | Moderate | High | Very High |
|---|---|---|---|---|---|
| Very High | Low | Moderate | High | Very High | Very High |
| High | Low | Moderate | Moderate | High | Very High |
| Moderate | Low | Low | Moderate | Moderate | High |
| Low | Very Low | Low | Low | Moderate | Moderate |
| Very Low | Very Low | Very Low | Low | Low | Low |

Table I-2 リスクの段階 (行: 総合の起こりやすさ、列: 被害の大きさ)

| | Very Low | Low | Moderate | High | Very High |
|---|---|---|---|---|---|
| Very High | Very Low | Low | Moderate | High | Very High |
| High | Very Low | Low | Moderate | High | Very High |
| Moderate | Very Low | Low | Moderate | Moderate | High |
| Low | Very Low | Low | Low | Low | Moderate |
| Very Low | Very Low | Very Low | Very Low | Low | Low |

## Rules

### From the sources

- **値には理由を添える**。定性の値は、意味がはっきり定義されるか具体例が付かないと、評価者ごとに大きく食い違う (NIST §2.3.2)。各セルに 1 つの段階と「この値が High なのは次の理由」を書き、不確かさは別に書く。
- **評価の起点を 2 つ使う**。脅威起点・資産起点・弱点起点のうち 2 つ目からも洗うと漏れが減る (NIST §2.3.3)。IPA の制御システムガイドも、資産ベース (各資産の重要度・脅威・脆弱性) と事業被害ベース (避けたい事業被害から攻撃シナリオと攻撃ツリーを描く) の「2 種類のリスク分析を相互補完的に用いる」と書く。資産ベースだけでは「攻撃の連鎖で生じうる」事業被害の回避を検証しにくい (§2.1)。
- **迷ったら高い方に付ける**。「脅威レベルの評価に悩んだ場合は、原則として高い方向に評価することが望ましい」(IPA 制御システムガイド §6.8)。OWASP も最悪の場合を採るよう勧める (Step 1)。迷った理由は不確かさとして書く。
- **マトリクスの限界を知る**。量的に大きく違うリスクに同じ段階を付けることがあり、使う人で逆の段階になることもある (Cox 2008 の抄録)。同じセルに並んだシナリオは、直接比べ直す。
- **AI エージェントは組み合わせで見る**。「私的なデータへのアクセス」「信頼できない内容への接触」「外への送信」の 3 つがそろうと、攻撃者は容易にデータを盗ませられる (Willison の lethal trifecta)。1 セッションで「信頼できない入力の処理」「機密への接近」「状態変更か外部送信」のうち 2 つまで、3 つ要るなら人の監督が要る (Meta の Agents Rule of Two)。
- **注入は防ぎ切れない前提で考える**。確実な防止策があるかは不明 (OWASP LLM01)。IPA の情報セキュリティ 10 大脅威 2026 (組織編 3 位「AIの利用をめぐるサイバーリスク」) も、間接プロンプトインジェクションについて「技術的対策で完璧なものは知られていません」と書く。権限を最小にし、影響の大きい操作には人の承認を置く (OWASP LLM01、LLM06)。
- **エージェントは攻撃される場所が多い**。LLM、RAG、メモリ、利用するツールなどが汚染されうるので、「従来のLLMシステムと比べて攻撃対象が増える可能性がある」(J-AISI「AIセーフティに関する評価観点ガイド」第1.20版)。ツールの出力や読んだ文書も、注入の入口として数える。

### Local rules for this environment

- 設定や機能の一覧を「リスク」と呼ばない。脅威・起こりやすさ・被害・対応がそろって、初めてリスクの話になる。
- 被害を示すために、資格情報のファイルや sandbox が覆った場所を覗かない。影響は設定と文書から判断し、実物の有無が判断を変えるなら持ち主に尋ねる。
- 深さは判断の重さに合わせる。確定済みの事実は出典ごと再利用し、調べ直さない。
- 親エージェントだけの規則: 判断を左右する評価は `risk-assessor` エージェントに任せる。依頼文には、決めたい判断、範囲、確定済みの事実とその出典を書く。返ってきた評価は、この Rules と Output で点検してから提示する。

## Output

1. 要約は 3 文まで (「。」が 3 つ以下)。1 文目にいちばん重いシナリオとそのリスクの段階、2 文目に次に重いシナリオ、3 文目に勧める対応を書く。段階の理由と不確かさは表に書き、要約には入れない。出す前に「。」を数える。
2. 前提: 判断、範囲、資産、持ち主、期間。
3. シナリオ表: 起きること (主体 → 経路 → 資産) | 総合の起こりやすさ (「始まる Low × 被害に至る High → Moderate」の形で表を引いた跡と理由) | 被害 (理由) | リスク (「Moderate × Very High → High」の形で Table I-2 を引いた跡) | 段階を変える事実。
4. 既存の防御表: 防御 | 版と根拠 | このシナリオを止めるか (止める / 止めない / 未確認)。
5. 別の経路との比較。
6. 対応表: 対応 | 中身 | 費用 | 下がるもの | 残る危険。当てはまらない対応 (回避・共有・移転など) は、理由を 1 行で書く。
7. 勧めと、持ち主が決めること。

## Related

- `report-by-evidence` — 判定や影響評価に根拠を添える規則
- `verify-before-claim` — 断定の前に一次ソースで裏を取る規則
- `design-and-advice` — 案を退ける理由を実際の費用で述べる規則 (Rules の Rejecting an alternative)

## Sources

- NIST SP 800-30 Rev.1, Guide for Conducting Risk Assessments (2012): https://nvlpubs.nist.gov/nistpubs/Legacy/SP/nistspecialpublication800-30r1.pdf
- NIST SP 800-39, Managing Information Security Risk (2011): https://nvlpubs.nist.gov/nistpubs/Legacy/SP/nistspecialpublication800-39.pdf
- OWASP Risk Rating Methodology: https://owasp.org/www-community/OWASP_Risk_Rating_Methodology
- Schneier, Attack Trees (1999): https://www.schneier.com/academic/archives/1999/12/attack_trees.html
- Cox, What's Wrong with Risk Matrices? Risk Analysis 28(2), 2008, doi:10.1111/j.1539-6924.2008.01030.x
- OWASP Top 10 for LLM Applications 2025, LLM01 and LLM06: https://genai.owasp.org/llmrisk/llm01-prompt-injection/
- Willison, The lethal trifecta for AI agents (2025-06-16): https://simonwillison.net/2025/Jun/16/the-lethal-trifecta/
- Meta, Agents Rule of Two (2025-10-31): https://ai.meta.com/blog/practical-ai-agent-security/
- IPA, 制御システムのセキュリティリスク分析ガイド 第2版 (2026年4月版): https://www.ipa.go.jp/security/controlsystem/riskanalysis.html
- IPA, 中小企業の情報セキュリティ対策ガイドライン 第4.0版: https://www.ipa.go.jp/security/guide/sme/ug65p90000019cbk-att/sme_guideline_v4.0.pdf
- IPA, 情報セキュリティ10大脅威 2026 組織編 解説書: https://www.ipa.go.jp/security/10threats/omgdg50000008fi8-att/kaisetsu_2026_soshiki.pdf
- J-AISI (IPA), AIセーフティに関する評価観点ガイド 第1.20版: https://aisi.go.jp/assets/pdf/ai_safety_eval_v1.20_ja.pdf
