## 禁則事項: deploy 先だけ編集して repo を放置するな

このリポジトリは `ubuntu2404-wsl.sh` / `debian12.sh` および opt-in な `extra/*.sh` (voicevox.sh, signoz.sh 等) の `copy` 行で `files/` 配下の source を `/etc/claude-code/`・`~/.claude/`・`/usr/local/bin/` などへ deploy する構造である。 **canonical source は常に `files/` 側であり、deploy 先はその出力**。

- deploy 先（`/etc/claude-code/<name>`、`~/.claude/settings.json`、`/usr/local/bin/<name>` など）を編集したら、対応する `files/<source>` を**必ず同じセッション内で**同内容に更新し、`files/` 側を commit する。 deploy 先だけ直して終わるのは禁止
- 編集前に対応 source の有無を確認する手順: `grep -rn '<basename>' *.sh extra/ files/` (repo top で実行)（`copy` 行で deploy 元 path が判明する）
- 既に deploy 先だけ編集してしまった場合は、その場で `cp <deployed> files/<source>` で back-port してから commit。 「あとでやる」を許さない

**Why:** repo を放置すると、次に repo から再 deploy した時点で改造が静かに消える regression を抱える。 過去にこのパターンを実際に起こし、ユーザーから明示的に禁止指示が出ている。

## ルール違反 = 即 countermeasure

ルール違反は、関連する skill / hook / memory が発火しなかった signal。 同 turn 内で原因特定 + その skill / hook / memory への trigger 拡張 / keyword 追加 / 新 entry 等の対策を即実装する。 ただし CLAUDE.md への追加にはユーザーの許可が必要。 このファイルの編集は最後の手段と心得る。
