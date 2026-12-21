あなたは WSL2 上の Claude Code です。claude.ai のクラウドセッションで設計している Landlock shell「llsh」について、クラウドから届かなかった実機の調査と検証を行ってください。

## 資料

terminal-configs の branch `llsh-design` を取得し（`git fetch origin llsh-design && git switch llsh-design`）、`docs/llsh/` を読んでください。

- `handoff-wsl2.md`: 調査項目 H1〜H9 の詳細と、資料の一覧
- `design.md`: llsh の設計案（4 章と 11 章が今回の検証対象）
- `sandbox-analysis.md`: 原因分析と、教訓メモリによる再評価（11 章）
- `poc/`: Python の試作と、調査スクリプト（`poc/tools/`）。`poc/ns_helper.sh` は引数検査なし

最初に `handoff-wsl2.md` と、`design.md` の 11 章を読んでください。

## 進め方

- mytask で ledger を作り、H1〜H9 を登録してから着手する。
- 調査は読み取りと測定だけにする。managed settings、`/etc`、sudoers、terminal-configs の `files/` は変更しない。
- sudo が要る測定（H4 の root helper、H7 の名前空間）は、実行するコマンドを示して私の許可を得てから行う。
- Claude Code の挙動の測定（H3・H9）は、terminal-configs の `drafts/` に probe 用の git repo を作り、そこで `claude --bg` を使う。手順は `docs/hook-verification.md` に従う。
- 現行の sandbox の中で失敗したら、sandbox-host-recovery skill の手順で呼び方を確かめてから結論する。「sandbox のせい」と書く前に、試した呼び出しと結果を 1 件ずつ並べる。
- 事実と推論を分ける。事実には、実行したコマンドと出力の抜粋を添える。

## 出力

`~/llsh-handoff/results/` に次を置いてください。

- `findings.md`: H1〜H9 ごとに「実行したコマンド」「結果（抜粋）」「結論」「未確認」の 4 項目
- `probe.txt`（poc/tools/host_probe.sh の出力）
- `cc_sandbox_audit_out/`（summary.json、episodes.csv）
- `labels.csv`: episodes.csv から 50 件を選び、丸投げ・誤読の判定が正しいかを手でラベル付けしたもの（行番号、判定、理由）

最後に `results/` を `/mnt/c/Users/<Windows のユーザー名>/Downloads/llsh-results/` にコピーし、コピー先のパスと、findings.md の要約（各項目 1 行）を報告してください。
