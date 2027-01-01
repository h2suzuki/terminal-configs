---
name: writing-skills
description: Meta-skill for writing or editing skills and hooks consistently — frontmatter format, section structure, language convention, deploy locations.
when_to_use: TRIGGER when about to Write / Edit a skill SKILL.md or hook script, design a new skill / hook, or review format consistency. SKIP for one-off scripts not registered as a Claude Code skill / hook.
---

# Skill Writing

skill SKILL.md / hook script を書く時の format 統一・writing convention のメタ skill。 template と既存 skill を参照し、 user に「format 合ってる?」 と毎回確認する冗長性を排する。

## Process

1. **Read the templates first** — `template-skill.md` (skill 用) と `template-hook.md` (hook 用) を SKILL.md の隣 (本 skill dir 内) から Read で読む。 frontmatter field 全列挙と writing convention の inline reminder が入っている。
2. **Cross-reference an existing skill** — 同じ project 内の既存 skill を 1-2 個 sample で Read する (例: `verify-before-claim`, `tool-role-delegation`, `writing-code`)。 frontmatter pattern と section 構成が template 通りか実例で確認。
3. **Apply writing convention** — frontmatter description / when_to_use / headers は **英語**、 body は **日本語可**。 trigger keyword だけ quoted 日本語 OK。 詳細は `template-skill.md` の commented cheatsheet (本 skill dir 内) を参照。
4. **Verify the deploy path** — managed (org-wide) vs user (個人) を意識:
   - managed: `files/claude_managed-skills/<name>/` → `/etc/claude-code/skills/<name>/` + symlink to `~/.claude/skills/<name>`
   - user: `files/claude_user-skills/<name>/` → `~/.claude/skills/<name>/` (実 dir、 install script で copy)
5. **Sync both source and deploy target** — deploy 先だけ編集して repo の source を放置すると、 次に repo から再 deploy した時点で改造が静かに消える regression を抱える。 source 編集と deploy 先への `cp` を同 session 内で完結させる

## Rules

- **不明な Claude Code 仕様は feature cache で delta 確認**: skill / hook 設計時に frontmatter field (`context: fork` / `disable-model-invocation` 等) / hook event / `claude --bg` 等の flag が cutoff 以降に変わったかを `${XDG_CACHE_HOME:-~/.cache}/claude-code-feature-research/findings.md` を Read して check する。 最上位 `## v<X.Y.Z>` section が current CLI delta を覆っているかを最初に判定 (`claude --version` と heading 突き合わせ)。 file 未生成 / outdated なら `feature_findings_build.py` SessionStart hook が version 変化時に決定的 rebuild する (detached・高速) ので、 そのまま既存知識で進めて良いが negation / positive 断定は後追い verify。 同 cache の末尾には Claude Developer Platform release notes (`ant` CLI 等の公式ツール) delta も日付順で追記される
- **`context: fork` の skill は background 実行が既定 (v2.1.218+)**: fork skill の結果を呼び出し元が同 turn 内で使う設計 (編集 summary を受けて commit 前 diff 検証する等) なら、 frontmatter に `background: false` を明示して同期実行に固定する。 明示しない fork skill は結果が task notification で非同期に届く
- **`paths` frontmatter は skill を path-scoped 化する (副作用注意)**: `paths` を付けると skill は matching file を編集中の時だけ auto-load される (公式 doc v2.1.84+)。 副作用として **常時の skill 一覧から description が外れ、 Skill tool / `/name` から不可視**になる (writing-tests が `paths` 設定で Unknown 化した実例)。 常に invocable であるべき skill (writing-* add-on 等) には `paths` を付けない — file kind 限定は当該 skill の `when_to_use` + 編集 gate に委ね、 `paths` は真に path 限定が要る時のみ使う。 同様に `disable-model-invocation: true` は model 不可視・`user-invocable: false` は user 不可視 (意図しない限り付けない)
- **frontmatter は英語、 body は日本語可**: 中途半端な日英 mix は禁止 (例: `description: Rules for X (categories 日本語).` は NG)
- **when_to_use は TRIGGER 必須・SKIP は任意**: skip すべき条件が実在するなら SKIP を明示する。 常に適用される skill (universal 等) で skip 条件が無ければ SKIP は省略してよい
- **`##` headers は Process / Rules / Output / Related 優先**: 内容に合わない場合のみ他の英語名 (Sources / Examples / Definitions / Red flags 等)
- **Related section で隣接 skill を citation**: skill 名 symbolic (例: `writing-code`) で。 重複や orthogonal scope の明示で family 化。 repo deploy 範囲外 path / skill dir 外 file / ephemeral tag は **citation しない** (詳細は `writing-code` Rules)
- **description tighten 時**: 削った詳細を body に明文化 (frontmatter 短縮 ≠ 情報削除)
- **trigger 列挙の精度**: specific phrase を quote する。 一般化しすぎると trigger 不発火
- **No dangling-prone references**: SKILL.md / hook / template にrepo deploy 範囲外 path / skill dir 外 file への file path citation / ephemeral tag / 会話文脈依存 reference を残さない。 詳細: `writing-code` Rules

### Hook deny reason wording

PreToolUse hook の `permissionDecisionReason` (deny 文面) を書くときの 3 方針:

1. **誤読防止**: 「mtime 変化」 「他 process による変更」 のような hook を変更主体に読ませかねない技術用語を裸で出さない。 必要なら 「hook 自身はファイルを変更しません」 と明示する
2. **Corrective 行動を内面化させる**: 「〜してください」 だけでは Claude の行動則になりにくい。 deny 解除条件と、 次回 deny を回避するために取るべき行動 (例: Edit 後に編集範囲を Read で読み直す → 反映確認 + cache refresh) を deny reason 自体に書き下す
3. **Trim 抑止**: 上のため意図的に冗長になる。 inline コメントで 「文面は意図的に冗長 / trim せず維持」 と意図を残す

**Why:** `read_before_edit.py` で旧文面 (「disk 側 mtime が変化 (... 他 process による変更)」) が 「hook 自身がファイルを更新している」 と Claude に誤読される事例が複数 session で発生。 「再 Read してください」 だけでは verify-after-edit が定着せず連続 deny loop を Claude が抜けられなかった。 2026-05-26 user 明示指摘で起票。

## Output

新規 / 編集後の skill は:

- syntax: YAML frontmatter が valid (`---` で挟まれ、 colon の前後に space)
- deploy: source と deploy 先で `diff -q` 一致
- registration: 新 skill 追加時は Claude Code が自動 discover (session 中の skill 一覧に出現)

## Related

- `template-skill.md` (本 skill dir 内) — skill SKILL.md の commented template
- `template-hook.md` (本 skill dir 内) — hook script + settings.json entry の template
- `feature_findings_build.py` hook → `${XDG_CACHE_HOME:-~/.cache}/claude-code-feature-research/findings.md` — Claude Code ＋ Claude Developer Platform (`ant` CLI 等の公式ツール) 仕様 delta を SessionStart で公式 changelog / release notes から決定的に build (no LLM)。 不明 spec 点に当たった時 Read で参照
- `writing-code` — Rules に「No dangling-prone references in persistent files」 (新規環境 deploy で参照解決できない reference を永続 file に入れない: repo 範囲外 path / skill dir 外 file path / ephemeral tag / 会話文脈依存)
