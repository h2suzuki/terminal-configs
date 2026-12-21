あなたは WSL2 上の Claude Code です。claude.ai のクラウドセッションで設計している Landlock shell「llsh」について、クラウドから届かなかった実機の調査と検証を行ってください。

## 資料

terminal-configs の branch `llsh-design` を作業用の worktree に取り出し、その `docs/llsh/` を読んでください。今の checkout の branch は切り替えないでください。

```
git fetch origin llsh-design
git worktree add ~/worktrees/terminal-configs-llsh-design llsh-design
```

- `handoff-wsl2.md`: 調査項目 H1〜H9 の詳細、作業場所、sandbox の外で測る項目、資料の一覧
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
- H4 と H7 は host を sandbox の外から測る項目なので、`drafts/llsh-results/host_measure.sh` にまとめ、何を実行するかを示して私に通常の端末での実行を頼む。それ以外の項目は自分で実行する。
- `claude --bg` は裸のコマンドで呼ぶ。環境変数は前置せず、`--settings <file>` で渡す。
- 事実と推論を分ける。事実には、実行したコマンドと出力の抜粋を添える。

## 出力

worktree の `drafts/llsh-results/`（gitignore 済み）に次を置いてください。

- `findings.md`: H1〜H9 ごとに「実行したコマンド」「結果（抜粋）」「結論」「未確認」の 4 項目
- `probe.txt`（poc/tools/host_probe.sh の出力）
- `cc_sandbox_audit_out/`（summary.json、episodes.csv）
- `host_measure.sh` と、私が実行した結果の `host_measure.txt`
- `labels.csv`: episodes.csv から 50 件を選び、丸投げ・誤読の判定が正しいかを手でラベル付けしたもの（行番号、判定、理由）

Windows へのコピーは私が行います（`/mnt/c/Users` は現行 sandbox から書けません）。最後に、`drafts/llsh-results/` を `/mnt/c/Users/<Windows のユーザー名>/Downloads/llsh-results/` へコピーするコマンドと、findings.md の要約（各項目 1 行）を示してください。
