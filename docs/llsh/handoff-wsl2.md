# 引き継ぎ: WSL2 上の Claude Code で行う sandbox 調査

この資料は、claude.ai のクラウドセッション（2026-12-21）で届かなかった調査を、WSL2 上の Claude Code で続けるためのものである。背景・原因・対策・設計は `sandbox-analysis.md` と `design.md` にある。最初にそれらを読み、次の H1〜H6 を順に行う。各項目は mytask に登録してから着手する。

## 前提

- 目的は、Claude Code 標準の bubblewrap sandbox を OFF にし、Landlock shell（lsh）+ PATH shim + 呼び出しごとの broker + root helper に置き換える方式の実現性を、実機で確かめること。
- 最初のターゲットは WSL2 上の Ubuntu 24.04 と 26.04。Debian 12 は対象外。
- Read ツールの credential 拒否（managed-settings の permissions.deny）は変えない。
- managed-settings、hook、sudoers の変更は、docs/hook-verification.md に従い drafts/ の probe repo で試してから、ユーザーの同意を得て files/ に入れる。

## 作業場所と、sandbox の外で測る項目

- 作業は branch `llsh-design` の worktree（`~/worktrees/terminal-configs-llsh-design`）で行い、結果はその `drafts/llsh-results/`（gitignore 済み）に置く。現行 sandbox の書込許可（project、/tmp、~/worktrees）の中なので、そのまま書ける。
- H4 と H7 は host を sandbox の外から測る項目である。Claude Code の Bash は現行の bubblewrap sandbox の中で走り、その中で動かした Landlock の実験は PID 名前空間などの条件が host と違う。これらは `drafts/llsh-results/host_measure.sh` にまとめ、ユーザーに通常の端末で実行してもらう（出力は `drafts/llsh-results/host_measure.txt`）。sudo を使う行は、何を実行するかを依頼時に示す。
- H3 と H9 の `claude --bg` は、裸のコマンドで呼ばないと host で動かない。`CLAUDE_CODE_SHELL=... claude --bg` のような環境変数の前置は sandbox に残るので、`--settings <file>` で env を渡す。
- `/mnt/c/Users` は現行 sandbox から読み書きできないので、Windows への結果のコピーはユーザーが行う。

## 資料の場所

terminal-configs の branch `llsh-design` の `docs/llsh/` にある。

| ファイル | 内容 |
|---|---|
| `design.md` | llsh の設計案 |
| `sandbox-analysis.md` | 原因・対策・構造・PoC 結果・教訓による再評価 |
| `prompt-wsl2.md` | WSL2 の Claude Code に渡す依頼文 |
| `poc/tools/host_probe.sh` | 読むだけの実機調査（kernel、LSM、Landlock ABI、docker グループ、user bus など） |
| `poc/tools/cc_sandbox_audit.py` | transcript 集計（`~/.claude/projects` を読み、summary.json と episodes.csv を出す） |
| `poc/lsh.py`, `poc/shim.py`, `poc/shims/` | Python の試作。`lsh.py -c CMD`、`lsh.py explain ARGV...`、`lsh.py trust-git REPO` |
| `poc/policy.json` | 拒否リスト方式（比較用） |
| `poc/policy-allowlist.json` | 許可リスト方式（推奨）。`{home}` は実行時の HOME に展開される |
| `poc/ns_helper.sh` | root helper の試作（引数検査なし。sudoers には入れない） |
| `poc/forms_result.txt` | クラウドでの書き方 16 通りの判定結果 |

## H1 実機の事実

`bash docs/llsh/poc/tools/host_probe.sh` を実行し（sandbox の中で取れる値として。kernel と ABI は host と同じ）、結果を記録する。確認すること: kernel 版（`6.18.x-microsoft-standard-WSL2` の見込み）、`/sys/kernel/security/lsm` に landlock があるか、`landlock_abi`（7 の見込み）、`id` に docker グループがあるか、user bus と ssh-agent の有無、Claude Code の版。Landlock が無効なら、ここで方式を見直す。

## H2 transcript の集計（段階0）

`python3 docs/llsh/poc/tools/cc_sandbox_audit.py --out drafts/llsh-results/cc_sandbox_audit_out` を実行する。Claude Code の Bash ツールから実行する場合、現行 sandbox の中でも `~/.claude/projects` は読める見込みだが、失敗したら通常のターミナルで実行してもらう。summary.json の `by_claude_code_version`、`symptoms`、`forms_in_symptom_failures`、`give_up_samples`、`ddsb_requests` を見て、原因1〜11 のどれが支配的かを量で示す。丸投げ・誤読の判定は keyword によるので、episodes.csv から 50 件を手でラベル付けし、精度を出す。

## H3 統合点（K2）

drafts/ の probe repo で、`CLAUDE_CODE_SHELL` に lsh の wrapper を指定した `claude --bg` を起動し、次を確かめる。

- wrapper が受理されるか。公式 env-vars では「動く bash / zsh のパスでなければ無視して自動検出に戻る」。受理の判定方法（名前か、起動して確かめるか）を実測する。
- Bash、`run_in_background`、Monitor、subagent、`claude --bg`、`!` のどれに適用されるか。
- shell snapshot の `source` の後で PATH の先頭に shim が残るか。残らなければ、shim を PATH の前にある場所に置き sandbox 外では素通しにする案と、`CLAUDE_ENV_FILE` の案を試す。
- wrapper を壊したとき（存在しないパス）に、黙って無防備にならないことを PreToolUse hook で止められるか。

## H4 root helper

`sudo docs/llsh/poc/ns_helper.sh "$USER" sh -c 'echo x > .git/hooks/t; echo rc=$?; id -u'` を probe repo の中で実行する手順を host_measure.sh に入れ、ユーザーに通常の端末で実行してもらい、`.git` への書き込みが EROFS、`id -u` が自分の uid になることを確かめる。続けて、helper を sudoers で固定パスだけ許可する形と、引数検査（repo のパス、守るパスの一覧は helper 側で固定）を設計する。sudoers と helper の配置はユーザーの同意を得てから行う。

## H5 現行の脱出経路（K4）

現行の bubblewrap sandbox の中から、`systemd-run --user --wait true`、`curl --unix-socket /run/docker.sock http://localhost/version`（docker グループの場合）が通るかを確かめる。通れば、現行構成にも同じ穴があることを記録する。実行は probe repo で、ユーザーの同意を得てから行う。

## H6 教訓メモリ（クラウドで実施済み）

クラウドで 2026-12-04 時点の 36 entry を調べ、結果を `sandbox-analysis.md` の 11 章に入れた。WSL2 では、それより新しい sandbox 関連の entry があるかだけを `/var/lib/claude-rag-memory/claude-lessons-learned` で確かめる。

## H7 教訓メモリによる再評価の実測（2026-12-21 追加）

`sandbox-analysis.md` の 11 章で見つけた問題を WSL2 の kernel で確かめる。測定は host_measure.sh にまとめ、sandbox の外でユーザーに実行してもらう。

- Landlock の下で、書込許可外のファイルへの `chmod`・`touch -d` が通るか（クラウドの 6.18 では通った）。
- Landlock の下で、host プロセスの `/proc/<pid>/environ` と `cmdline` が読めるか（クラウドでは読めた。ptrace の attach と `/proc/<pid>/mem` は拒否された）。
- root helper の候補（root で起動した bubblewrap、nsjail、util-linux）それぞれで、書込許可外をすべて読み取り専用にした時に chmod が EROFS になるか、session ごとの PID 名前空間に後続の Bash 呼び出しが入れるか、ネットワーク名前空間で host の localhost に届かず外向き通信だけ通せるか（srt の proxy 全許可、または pasta）。
- docker は rootless だけを許可し、rootful と `--privileged` は閉じると決定済み（`design.md`）。docker の検査器の設計は H8 の結果を見てから行う。

## H8 rootless docker

rootless docker が使える状態かを調べる。`docker context ls`、`docker info --format '{{.SecurityOptions}}'`（`name=rootless` を含むか）、`$XDG_RUNTIME_DIR/docker.sock` の有無、`dockerd-rootless-setuptool.sh` の有無。rootless が無い場合、導入に必要な手順を調べて示す（導入はしない）。

## H9 Claude Code の session と shell の受理

H3 と同じ probe で、Bash ツールのコマンドの環境に session を識別する環境変数（例: `CLAUDE_SESSION_ID` に類するもの）があるか、`CLAUDE_CODE_SHELL` に `/path/to/bash` という名前の wrapper を指定した時と、`llsh` のような別名の時で受理が変わるかを確かめる。`design.md` の 4 章と 11 章が前提にしている点である。

## 報告

H1〜H6 の結果は、読んだもの・実行したもの・未確認のものを分けて報告する。数値は実測値と推論を区別する。
