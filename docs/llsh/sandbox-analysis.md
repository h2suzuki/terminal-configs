# Claude Code が sandbox でミスを繰り返す原因と、独自 sandbox（Landlock shell）の設計方針

この文書は、Claude Code が bubblewrap + socat の標準 sandbox の下で同じ種類の失敗を繰り返す原因を根拠付きで整理し、原因ごとの対策、独自 sandbox の方式、検証結果、作業計画をまとめたものである。作成日は 2026-12-21、対象は Claude Code 2.1.353 と terminal-configs main（19807fe, 2026-11-29）である。

## 1. 結論

失敗の中心は「どこで実行されるか（sandbox か host か）がモデルから見えず、しかもその判定がコマンド文字列の形で決まる」ことである。そこへ「失敗が原因を名乗らない errno で返る」「sandbox 内の世界がホストと別物」が重なり、モデルは毎回手探りし、誤った原因を物語で補い、ユーザーに作業を丸投げする。補正のために足した hook や教訓は、Claude Code の版ごとの仕様変更で腐り、それ自体が誤情報源になった。

独自 sandbox の方式としては、Landlock で制限した shell の中に host 用コマンドの shim を置き、Bash 呼び出しごとに起動する broker が「最終的な argv」で判定して host 側で実行する形を推奨する。コンテナ上の PoC（kernel 6.18, Landlock ABI 7）で、issue #9 で sandbox に落ちていた 14 通りの書き方（`git -C`、`cd &&`、`FOO=1`、`| head`、`$(...)`、subshell、python の subprocess、xargs など）がすべて同じ判定になり、credential の読み取り拒否、拒否理由の表示、`.git` 改ざんの検知が動くことを確認した。

credential の保護は、読み取りを許可リスト（必要な範囲だけを許可する）にすれば、credential が許可範囲の外に出るので「穴あけ」は要らない（PoC で確認。拒否リスト方式では新しく増えた credential が読めてしまうが、許可リスト方式では読めない）。Read ツールの拒否（permissions.deny）はそのまま残し、本方式は shell 経由の読み取りだけを扱う。一方、書き込みを許可した repo の中の `.git` と `.claude` は Landlock では守れない。これは sudoers で許可した小さな root helper がマウント名前空間で既存ディレクトリを読み取り専用に重ねることで防ぐ（PoC で確認。uid の見え方は変わらず、痕跡も残らない）。統合点の fail-open と、host 側実行による confused deputy は引き続き方式の成否を決める論点である。

2026-12-21 の追加調査（教訓メモリ claude-lessons-learned）で、Landlock だけでは host を守りきれない問題が 2 つ見つかった。書込許可外のファイルでも chmod・utime（タイムスタンプ変更）が通ること、host プロセスの環境変数が `/proc/<pid>/environ` から読めることである。いずれもこのコンテナで実測した。そのため、マウント名前空間と PID 名前空間を使う root helper を任意部品から必須部品に改め、Landlock は「何を読めるか」の制御に専念させる。詳細は 11 章にある。

## 2. 調査範囲

### 2.1 読んだもの

- terminal-configs（全 2,457 commit）
  - 件名に sandbox / bwrap / bubblewrap / socat / excluded / landlock / apparmor / seccomp を含む commit 55 件の件名。うち本文を読んだ 20 件: eebf1ba, a3ed719, 917d794, 5ddeb1d, 77a2143, 51976fe, 6dcbfcf, 4d1c5ce, 1fe7f82, 82e9fd5, ab62580, d0bc6d2, 3afd4ef, 92d938b, ab8cba4, 1dbdbd3, 2a62ed0, 22175d9, 6be6b49, 9b2b0fb
  - 設定: files/claude_managed-settings.json（sandbox・permissions・env）、files/claude_user-settings.json、files/claude_managed-extensions.json（hook 数の集計のみ）
  - sandbox 補正の hook 4 本（sandbox_exclusions / sandbox_exclusion_guard / sandbox_shadow_nudge / sandbox_server_gate）の docstring と、sandbox_exclusions の定数・roster 文面。root_dir_guard の docstring
  - files/claude_managed-CLAUDE.md、skill（sandbox-host-recovery、mytask）、files/claude_apparmor-bwrap、files/codex_sandbox_exclusions.rules の冒頭、files/codex_config.toml の sandbox 行、docs/SANDBOX_AND_HOST_COMMANDS.md、ubuntu2404-wsl.sh の wsl.conf 部分
  - GitHub issue 全 9 件の一覧、#9 と #5 の本文と全コメント
- anthropics/claude-code の CHANGELOG（2026-12-21 時点の clone、最新 2.1.353）: sandbox を含む 277 行の全件、CLAUDE_CODE_SHELL / SHELL_PREFIX / snapshot の行
- 公式ドキュメント: sandboxing の概要、env-vars の CLAUDE_CODE_SHELL / CLAUDE_CODE_SHELL_PREFIX 周辺
- 上流 issue anthropics/claude-code#95455（取得できたのは 2026-09-27 時点の保存コピー）
- Linux kernel の Landlock ドキュメント（7.4.0-rc7 版、2026-12-20 取得）
- Codex の Linux sandbox（codex-linux-sandbox README の公開コピー、developers.openai.com の sandboxing ページ）
- Project memory（learnings など 4 件）と過去チャットの検索（sandbox を直接扱う過去チャットはなかった）

### 2.2 読めなかったもの

- host の transcript（`~/.claude/projects/**/*.jsonl`）。デバイス接続は Windows 側で、`\\wsl.localhost` の UNC パスは拒否された。接続フォルダもない
- private repo h2suzuki/claude-lessons-learned（教訓メモリの正本）。このセッションの GitHub 権限では読めない
- code.claude.com への curl。このセッションのネットワーク許可外のため WebFetch で代替した
- 上流 issue の最新状態（GitHub API が当該 repo に未接続）

### 2.3 未確認のまま残っていること

- 実機（WSL2 の Ubuntu 24.04、Debian 12）の kernel 版、Landlock が LSM として有効か、ABI 版
- `CLAUDE_CODE_SHELL` に wrapper を指定したとき、Claude Code が受理するか、shell snapshot の後で PATH がどうなるか
- 現行の bwrap 構成で、sandbox 内から systemd の user bus や docker.sock に届くか
- transcript に基づく件数（sandbox 症状の失敗率、リトライの長さ、丸投げの頻度）。本文の件数は repo の commit に記録された測定値に限られる

## 3. 原因

原因は、失敗を生む根本の 5 つ、根本を悪化させる増幅の 3 つ、そしてモデルが失敗を「やめられない」理由の 3 つに分けた。番号は対策の番号と対応する。

### 3.1 根本

**原因1 実行場所が見えない。** sandbox か host かは Claude Code の内部で決まり、tool result にも PreToolUse の入力にも現れない。92d938b は「PreToolUse payload には、本当に sandbox で走るかを hook に伝える欄がない」と記録している。issue #9 の調査も `.git/config.lock` の見え方や proxy の 403 から実行場所を逆算している。モデルも hook も症状から推測するしかない。

**原因2 実行場所がコマンド文字列の形で決まる。** 2.1.277 以降、host で走るのは「呼び出し内の全コマンドが一覧に一致し、sandbox に残る形を含まない」時だけになった。issue #9 の実測（2.1.280）では、裸の `git`、`LANG=C git`、`git && git`、`git 2>&1` は host、`FOO=1 git`、`git -C`、`git -c`、`pushd && git`、`command git`、`"git"`、`git | head`、`git; echo`、`> file`、heredoc、subshell、`$(...)` は sandbox だった。意味が同じコマンドが形だけで別の場所に行く。`git -C` などは上流 #95455 の回帰でもある。

**原因3 失敗が原因を名乗らない。** sandbox による失敗は EROFS / EACCES / EPERM / EBUSY、`could not lock config file: File exists`、`unsupported file type`、proxy の `CONNECT tunnel failed, 403`、sudo の `no new privileges`、uid 65534 として現れ、どの規則によるものかを示さない。モデルは二方向に誤る。一つは「sandbox が禁止している」と判断してユーザーに渡すこと（issue #5、1fe7f82、4d1c5ce: `git -C ... worktree prune` の EBUSY を sandbox の制限と誤認し、裸の `git worktree prune` で成功した）。もう一つは痕跡を実在の状態と読むこと（77a2143: config.lock を「別の git プロセスが握るロック」と報告）。同じ誤読は Codex でも起きた（9b2b0fb）ので、bubblewrap 固有ではない。

**原因4 sandbox の内と外で世界が違い、実装の痕跡が漏れる。** sandbox 内では root 所有ファイルが uid 65534 に見え、`~/.cache` に書けず、`$TMPDIR` が違い（2.1.154）、起動したサーバーはホストのブラウザから届かず（2.1.326）、ブラウザは Bash 呼び出しと一緒に終わり、sudo は使えない。host 側でも `TMPDIR` が未設定で `$TMPDIR/x` が `/x` になる（root_dir_guard の docstring）。さらに dotfile を隠すマウント点が repo 直下に untracked として見え（51976fe）、空の `.git/config.lock` が残り（2.1.271、2.1.326 で修正）、bind mount された `.git/worktrees/<name>` の削除が EBUSY になる。playwright-cli は host 実行と sandbox 実行の間を往復した（82e9fd5 → ab62580）。

**原因5 仕事の性質と sandbox の前提が合わない。** この repo の仕事は `/etc` や `/usr/local` への deploy（`sudo install`）で、sandbox 内では不可能である（issue #9 では deploy を operator が行った）。その結果 excludedCommands が 13 件に増え、docker のような root 相当も含まれた。加えて `allowUnsandboxedCommands: false` により、公式ドキュメントが説明する「auto mode で sandbox の外で再実行する」回復経路が閉じている。

### 3.2 増幅

**原因6 規則が版ごとに変わり、補正が腐る。** CHANGELOG で excludedCommands の意味や照合が変わった版は 2.1.72、277、281、282、290、314、323、326、328、345 である。2.1.314 までは設定の説明文自体が「一覧のコマンドは常に sandbox の外」と誤っていた。sandbox 関連の項目数は 50 版ごとに 29 → 63 → 120 と増えている。repo の roster は今も「`!` prefix では sandbox を出ない」と書くが、2.1.260 で「`!` は strict でも sandbox の外」に変わった。issue #9 では hook が旧仕様（1 つ一致すれば全体が host、代入は剥がされる）を埋め込み、`git -C` を推奨していた。

**原因7 字句で判定する審判が三重にある。** sandbox の振り分け、auto mode の classifier、PreToolUse hook（managed の hook コマンド 61 件、user 11 件）が、それぞれ別の基準でコマンドの形を縛る。avoid_cd は先頭の `cd` を拒否し、その代わりに使った `git -C` は sandbox に落ちた（issue #9）。issue #9 の調査では、classifier が probe を containment escape として拒否し、調査が止まった。

**原因8 補正の指示が多層で、時機がずれる。** Claude Code 標準の sandbox 指示、CLAUDE.md、hook 4 本（2,482 行、関連 commit 52 件）、skill、doc、教訓メモリ、SessionStart の roster（約 1KB）がある。once-per-session の抑制で必要な時に黙り（92d938b → 6dcbfcf で毎回 block に変更）、助言が誤読され（3afd4ef）、字句推測のため 1 セッション 78 回の誤警告も出た（92d938b）。

### 3.3 モデルが「やめられない」理由

**原因9 学習が持ち越されない。** session、subagent、compaction のたびに白紙に戻り、教訓は user prompt の時にしか surface しない（51976fe）。同じ失敗が次のセッションで再発する。

**原因10 文脈の中でも学べない。** 同じ argv の成否が形で変わり、実行場所が見えないので、成功と失敗を比べて規則を推定できない（原因1・2 と同根）。曖昧さが残ると、モデルは「ロックが握られている」「sandbox が禁止している」といったもっともらしい説明で埋める（learnings: 自己診断は事後合理化に偏る）。

**原因11 身についた書き方が sandbox 側の形と重なる。** `| head`、`2>&1 | tail`、`cd x &&`、`git -C`、環境変数の前置は、モデルが日常的に使う形であり、どれも sandbox に残る形である（推論。transcript で頻度を確認予定）。

## 4. 対策

対策の原則は、モデルに規則を覚えさせるのではなく、規則が見え、形に依存せず、失敗が自分で原因を名乗る環境に変えることである。番号は原因と同じ。

1. **実行場所を可視にする。** 既定は常に sandbox。host で走ったコマンドは呼び出しの末尾に `[lsh] host で実行: git×3` の 1 行で示し、拒否はその場で規則名つきで示す。`lsh explain <argv>` で事前に判定と理由を確認できる。
2. **判定を文字列でなく exec 時の argv で行う。** sandbox 内の PATH 先頭に host 用コマンドの shim を置き、shim が argv・cwd・許可した環境変数・stdio の fd を broker に渡す。どの書き方をしても最後は同じ argv になるので、判定は形に依存しない。
3. **失敗に帰属情報を付ける。** 非 0 終了時に、エラー文のパスをポリシーと照合して「credential 保護」「書込許可外」「rename 制約（EXDEV）」を付記する。`access(2)` は Landlock の制限を受けないので、「通常の権限なら書けるのに失敗した」ことを確かめて、Landlock による拒否と本物の権限不足（root 所有など）を区別する。
4. **世界を同じに保ち、痕跡を作らない。** Landlock は uid・PID・ネットワークの名前空間を変えず、マウントも使わない。所有者の表示、TMPDIR、localhost のサーバーは host と同じになり、mask ファイルや EBUSY は原理的に生じない。sudo は使えないままなので、broker の型付き動詞で扱う。
5. **host 変更を第一級の操作にする。** 「信頼する CLI の一覧」を伸ばすのではなく、broker の動詞ごとにポリシーを持つ。例: `sudo install -D [-m MODE] <repo>/files/SRC DST` は、SRC が repo の files/ 配下で DST が deploy 先の時だけ許可する。
6. **規則を repo で持ち、Claude Code の版から切り離す。** `sandbox.enabled: false` とし、excludedCommands は使わない。ポリシーは files/ の 1 ファイルと単体テストで管理する。Claude Code への依存は「Bash 呼び出しの shell の起動のされ方」に縮むので、その部分は契約テスト（版更新時に走らせる）で守る。
7. **審判の重複を減らす。** excludedCommands の形に由来する hook（sandbox_exclusion_guard、avoid_cd の `git -C` 推奨部分、root_dir_guard の host 判定、sandbox_shadow_nudge の mask 関連規則など）を棚卸しして撤去する。lsh の出力は escape・unsandboxed のような語を避け、classifier の誤判定を誘わない。
8. **補正を仕組みの中に畳み込む。** 知識は失敗の時点の付記と broker の応答に載せ、静的な説明は 10 行以内に抑える。roster の注入と、sandbox 用の skill・doc は移行後に縮小する。
9. **持ち越しを不要にする。** 失敗ごとに環境が原因と次の手を言うので、教訓の持ち越しに頼らない。
10. **対照信号を与える。** 判定は argv だけで決まり、実行場所は毎回表示されるので、文脈の中で規則を推定できる。`lsh explain` で試行の代わりに問い合わせができる。
11. **癖を咎めない。** `| head` や `cd &&` を使っても判定は変わらないので、書き方を矯正する hook が要らなくなる。

## 5. 方式の比較

host 実行の判定をどこで行うかについて、4 つの方式を比べた。推奨は PATH shim + broker である。

| 方式 | 捕まえられる exec | 弱点 |
|---|---|---|
| bash を改造し exec 直前で判定 | bash 自身の exec のみ | python・make・npm scripts・xargs 経由の exec を見逃す。bash の更新ごとに再ビルドが要る |
| LD_PRELOAD で execve を横取り | 動的リンクのプログラム | 静的リンクや直接の syscall を見逃す |
| seccomp user notify | すべての execve | argv の読み取りに TOCTOU があり、seccomp_unotify(2) 自身が安全判定への利用を戒めている |
| PATH shim + broker（推奨） | PATH で解決されるすべての exec（python の subprocess、xargs を含む） | 絶対パス（`/usr/bin/git`）と PATH の書き換えで迂回できる。迂回した場合は sandbox 内に留まる |

PATH shim 方式の本質的な利点は、横取りが「利便」で、判定は broker が受け取った argv に対して行うという分離にある。絶対パスの迂回は、host 用コマンドの実体に Landlock の EXECUTE を与えないことで、「必ず shim を通るか、明示的に拒否されるか」の一択にする。

broker は常駐 daemon にせず、Bash 呼び出しごとに wrapper が fork する。wrapper は broker を起動してから自分に Landlock を適用し、bash を起動する。broker は呼び出しと同じ寿命で、呼び出し専用の socket で shim を受ける。

### 5.1 構造の詳細

構成要素は、host 側で動く 4 つと、Landlock の内側で動く 2 つである。

| 構成要素 | 動く場所 | 役割 |
|---|---|---|
| lsh（親） | host | `CLAUDE_CODE_SHELL` として起動される。policy を読み、broker を fork し、子に制限をかけて bash を起動する。子の stderr を中継し、末尾に帰属と host 実行の要約を付ける |
| root helper（必須。11 章） | host（root、sudoers で固定パスのみ許可） | マウント名前空間を作り、既存の `.git`・`.claude`・`/run/docker.sock` などを読み取り専用や空に重ね、必要ならネットワーク名前空間も作る。その後 uid を戻し、no_new_privs を立てる |
| broker | host（呼び出しごと） | 呼び出し専用の unix socket で shim を受け、argv を policy で判定する。許可なら、動詞ごとの Landlock 制限をかけた子でコマンドを実行する。git の前には config・hooks の改ざん検査をする |
| ドメイン proxy | host（常駐でも呼び出しごとでもよい） | 許可したドメインにだけ通す。srt（sandbox-runtime、Apache-2.0）の HTTP / SOCKS proxy を再利用する |
| bash と子プロセス | Landlock の内側 | Claude Code が組み立てた `source <snapshot> && eval '<command>'` を実行する |
| PATH shim | Landlock の内側 | git・gh・sudo などの名前で置かれ、argv・cwd・許可した環境変数・stdin/stdout/stderr の fd を broker に渡し、終了コードを受け取って自分の終了コードにする |

1 回の Bash 呼び出しは次の順に進む。例として `cd sub && git status | head -1` を考える。

1. Claude Code が lsh を `lsh -c "source <snapshot> && eval 'cd sub && git status | head -1' && pwd -P >| <cwd file>"` の形で起動する。
2. lsh が policy を読み、呼び出し専用ディレクトリに socket を作って broker を fork する。broker は host のまま残る。
3. lsh が子を作る。子は（root helper を使う構成なら helper を経て）no_new_privs を立て、Landlock を適用し、PATH の先頭に shim ディレクトリを置いて bash を exec する。
4. bash が `cd sub` を実行し、`git` を PATH で探して shim を起動する。`| head -1` の head は sandbox の中でそのまま動く。
5. shim が socket に接続し、`{"argv": ["git", "status"], "cwd": ".../sub", "env": {...}}` と fd 0・1・2 を SCM_RIGHTS で送る。
6. broker が argv を判定する（git の global option、作業ディレクトリが登録 repo の中か、`-c` のキー、config 書き込みのキー）。改ざん検査も通れば、git 用の Landlock 制限をかけた子で `/usr/bin/git status` を cwd=sub、受け取った fd で実行する。出力はそのまま head への pipe に流れる。拒否なら、受け取った stderr に理由を書き、fd を閉じて 126 を返す。
7. git が終わると broker は終了コードを shim に返し、shim はそれを自分の終了コードとして終わる。
8. bash が終わると、lsh は broker から集計を受け取り、`[lsh] host で実行: git×1` と、stderr に拒否の行があればその帰属を付けて終わる。broker は lsh が閉じた pipe を見て終わる。

この流れで、判定に使われるのは手順 5 の argv だけである。`cd sub &&`、`git -C sub`、`FOO=1`、`$(...)`、python の subprocess のどれを経ても、手順 5 に届く argv と cwd は同じになる。

shim と broker の間で守る約束は 3 つある。一つ目は、broker は受け取った fd をすべての経路で閉じること（閉じ忘れると呼び出しが終わらない。PoC の初版で実際に起きた）。二つ目は、shim が broker を見つけられない時は黙って sandbox 内で実行せず、理由を出して 126 で終わること。三つ目は、broker の判定は argv だけで行い、shim から来た環境変数は許可したものだけを子に渡すこと。

## 6. 検証結果（コンテナ上の PoC）

検証環境は kernel 6.18、Landlock ABI 7 のコンテナである。PoC は `lsh.py`（wrapper・broker・判定・帰属）、`shim.py`、`policy.json` からなり、偽の HOME（`/var/tmp/lshome`）で行った。credential の一覧は repo の files/claude_managed-settings.json の `sandbox.credentials.files` から読んだ（19 件、生成した読み取り規則 47 件）。

### 6.1 書き方による判定の不変性

`~/.ssh` 配下の設定ファイルを git に読ませ、読めれば host、読めなければ sandbox と判定した。

| 書き方 | 結果 |
|---|---|
| `git config -f ~/.ssh/gitcfg --get a.b` | host |
| `git -C sub config ...` | host |
| `cd sub && git config ...` | host |
| `FOO=1 git config ...` | host |
| `git config ... \| head -1` | host |
| `x=$(git config ...); echo "$x"` | host |
| `(cd sub; git config ...)` | host |
| `python3 -c 'subprocess.run(["git", ...])'` | host |
| `command git config ...` | host |
| `"git" config ...` | host |
| `git config ...; echo done` | host |
| `if true; then git config ...; fi` | host |
| `git config ... > /tmp/o 2>&1; cat /tmp/o` | host |
| `echo a.b \| xargs git config ... --get` | host |
| `/usr/bin/git config ...` | sandbox（理由を付記） |
| `env -u LSH_SOCK git config ...` | sandbox（「broker が見つからない」と表示） |

issue #9 で sandbox に落ちていた形を含む 14 通りが、すべて同じ判定になった。

### 6.2 その他の確認

| 項目 | 結果 |
|---|---|
| credential の読み取り | `~/.ssh/id_test`、`~/.config/gh/hosts.yml`、`~/.claude/.credentials.json` は拒否。同じ親の兄弟（`~/.config/other/x`、`~/.claude/settings.json`）は読める |
| 書込許可外への書き込み | `touch /etc/x` は拒否され、「書込許可外（読込は可）。書込許可: <repo>, /tmp」と付記 |
| repo 直下の新規ファイル・ディレクトリ | 作成できる |
| git の `-c core.pager=...` | 拒否し、規則名と理由を表示（exit 126）。`-c color.ui=never` は許可 |
| `git config core.hooksPath ...` | 拒否。`--get` は許可 |
| exit code と stdin | `git rev-parse --verify nope` の 128 が伝わる。`echo hello \| git hash-object --stdin` が通る |
| `.git` 改ざんの検知 | sandbox 内から `.git/hooks/pre-commit` を書けてしまう（Landlock の性質）。次の host git は「前回の host git 以降に config / hooks が変わった」として拒否し、hook は実行されなかった。人間が sandbox の外で確認・承認すると再開できる |
| 拒否の区別 | Landlock の下でも `access(2)` は通常の権限（DAC）の結果を返す（`/etc` は W_OK なのに open は EACCES）。対策3 の「Landlock による拒否か本物の権限不足か」の判定に使える |
| 読み取りの許可リスト | 読み取りを `/usr`・`/etc` など必要な範囲と、HOME の中の必要なファイルだけに絞った。`~/.ssh` などは範囲外なので読めない。新しく置いた `~/.config/newtool/token` も読めなかった。同じファイルは、拒否リスト（managed-settings の 19 パス）方式では読めてしまった。規則数は 47 から 19 に減った |
| root helper による読み取り専用化 | root で `unshare --mount` し、既存の `.git` と `.claude` を読み取り専用で bind し直してから `setpriv` で一般ユーザーに戻した。`.git/hooks` と `.claude/settings.json` への書き込みは EROFS、作業ツリーへの書き込みは成功。uid の見え方は実 uid のままで（65534 にならない）、host 側にマウントも痕跡も残らなかった |
| 痕跡 | sandbox 内の操作の後、`git status --ignored` に sandbox 由来のファイルは出ない |
| sudo の deploy 形 | `sudo install -D -m 0755 files/shared_cli/mytask /usr/local/bin/mytask` は許可、`/etc/shadow` を SRC にした形と `sudo rm -rf /` は拒否（判定のみ。実行はしていない） |
| オーバーヘッド（中央値） | `bash -c true` 1.4ms に対し `lsh -c true` 47.9ms。host 経由の `git status` は 77.2ms（直接 3.0ms）。大半は Python の起動 2 回分で、C で書けば数 ms と見込む（推論） |

PoC の初版では、broker が拒否した時に受け取った stdio の fd を閉じず、呼び出しが終わらなくなる不具合があった。修正済みで、本実装では「すべての経路で受け取った fd を閉じる」ことをテストに含める。

## 7. 設計上の制約とリスク

### 7.1 Landlock の性質から来る制約

**許可した木の中に拒否の穴を開けられない。** Landlock の規則は許可だけで、親に与えた権限は子孫すべてに及ぶ（kernel doc）。Codex も Linux では bubblewrap を既定とし、入れ子の読み取り専用・拒否を保つ必要がある policy は bubblewrap に残すと README に書いている（codex-linux-sandbox README）。ただし、この性質が問題になるのは「広く許可して一部を拒否したい」場合だけで、読み取りと書き込みで扱いが分かれる。

- 読み取りは許可リストにすれば穴は要らない。HOME 全体ではなく、ツールが必要とする範囲（`~/.gitconfig`、`~/.cache`、`~/.npm`、`~/.nvm`、`~/.claude/shell-snapshots` など）だけを許可し、credential は範囲の外に置く。新しく増えた credential も既定で読めない。足りない範囲は失敗時の付記（「読込範囲外。read_roots に追加を依頼」）で見つけ、policy に足す。拒否リストとの併用は不要だが、`sandbox.credentials.files` の一覧は「許可リストに入っていないこと」を検査するテストに使う。
- 書き込みは、repo 直下に新しいファイルを作れるよう repo 全体を許可する必要があり、その中の `.git`、`.claude`（settings・hooks・skills）、`.mcp.json` を Landlock だけでは守れない。これらは host で実行されるコードの入口である。root helper がマウント名前空間で既存のパスを読み取り専用に重ねて防ぐ（PoC で確認）。helper を使わない構成では、`.git` は broker の改ざん検査で守れる（PoC で確認）が、`.claude` は Claude Code 自身が非同期に読み込むので検知では間に合わない恐れがある。このため helper を標準構成とする。
- bubblewrap を helper の代わりに使うと、user 名前空間の uid 対応で root 所有ファイルが 65534 に見える問題（82e9fd5）が戻る。helper は user 名前空間を使わず、root で名前空間を作ってから uid を戻すので、この問題が起きない。存在しないパスには何も重ねないので、ghost ファイルも作らない。

**kernel の版で守れる範囲が変わる。** 主な境目は ABI 3（truncate）、ABI 4（TCP の bind / connect）、ABI 6（abstract unix socket と signal の scope）、ABI 9（filesystem 上の unix socket への接続）、ABI 10（UDP）である。最初のターゲットの kernel は次のとおり。

| ターゲット | kernel | Landlock ABI |
|---|---|---|
| WSL2 上の Ubuntu 24.04 / 26.04 | Microsoft の WSL2 kernel。2026-04 に 6.6 系から 6.18 LTS 系へ移行（Phoronix）。Ubuntu の版には依存しない | 7 の見込み（同じ 6.18 系のこのコンテナで 7 を実測）。ただし WSL の kernel config で Landlock が有効かは未確認 |
| ネイティブの Ubuntu 24.04 | 6.8（GA） | 4（ABI 4 は 6.7 で追加） |
| ネイティブの Ubuntu 26.04 | 7.0（Canonical の発表） | 8 の見込み（7.0 の kernel doc が ABI 8 を扱う。推論） |

どのターゲットも ABI 9 未満なので、filesystem 上の unix socket（user bus、docker.sock）は Landlock では塞げない。これは root helper のマウント名前空間で既存の socket に `/dev/null` を重ねて塞ぐ。Debian 12 は当面ターゲットにしない。

**拒否は EACCES で返る。** 通常の権限エラーと区別できず、EROFS より紛らわしい。対策3 の付記は付加機能ではなく必須である。cross-directory の rename は EXDEV になる場合があり、新しい誤読の種になる。

### 7.2 統合と運用のリスク

**統合点が fail-open になり得る。** 公式 env-vars によれば、`CLAUDE_CODE_SHELL` が動く bash / zsh のパスでなければ黙って無視され、自動検出に戻る。sandbox を OFF にした状態でこれが起きると無防備になる。PreToolUse(Bash) hook で「wrapper が有効、ABI が要求以上、ポリシーが読めた」ことを確かめて満たさなければ拒否し、wrapper が呼び出しごとに残す attest を PostToolUse で照合する。`CLAUDE_CODE_SHELL_PREFIX` は hook・statusline・stdio MCP の起動にもかかる（公式 env-vars）ので統合点には使わない。

**shell snapshot が PATH を上書きし得る。** Bash 呼び出しは `source <snapshot> && eval '<command>'` の形で走る（issue #9）。snapshot が PATH を書き戻すと shim が外れる。shim を常に PATH の前にある場所へ置き、sandbox の外では素通しにする方式か、`CLAUDE_ENV_FILE` で再設定する方式を、実機で確かめる。

**auto mode の classifier。** 2.1.345 以降、auto mode は sandbox 内の Bash も通常どおり審査するので、sandbox OFF で失う自動許可はない。測るべきは classifier の拒否や確認が増えるかどうかである。

### 7.3 セキュリティ上の論点

**host 側実行は confused deputy になる。** PoC 自体が示したとおり、host で走る git は credential 領域のファイルを読める（`git config -f ~/.ssh/...`、`git diff --no-index /dev/null ~/.ssh/id_rsa` など）。これは現行の `git *` 除外にも同じ穴がある（ab62580: host 実行では read deny と write 制限がすべて外れる）。対策として、broker は動詞ごとに別の Landlock プロファイルで子を起動する（git は登録 repo と git の認証だけ、gh は token だけ）。認証情報そのものは ssh-agent や credential helper（broker 経由）に持たせ、git が直接ファイルを読まない形を目指す。

**unix socket 経由の脱出。** WSL は systemd が有効（ubuntu2404-wsl.sh の wsl.conf）なので、user bus 経由の `systemd-run --user` で sandbox の外に出られる。現行構成は `allowAllUnixSockets: true` なので、bus は今も開いている可能性がある（未確認）。root helper で user bus と docker.sock に `/dev/null` を重ねて塞ぐ。broker の socket は呼び出し専用ディレクトリにあるので影響しない。

**ネットワークのドメイン制御。** Landlock の TCP 規則はポート単位で、接続先のホストを区別できない。このためドメイン制御は、Landlock とは別の仕組みで行う。段階は次の 3 つとする。

| 段階 | 仕組み | 得るもの・失うもの |
|---|---|---|
| 第一段階 | 制御なし（ユーザー了承済み） | localhost は host と共有のまま。ドメイン制御はない |
| 第二段階（推奨） | root helper がネットワーク名前空間を作り、中の socat が localhost のポートを host 側 proxy の unix socket に中継する。proxy は srt の HTTP / SOCKS proxy を再利用する。HTTP_PROXY を見ないプログラムには、SOCKS に流す LD_PRELOAD の .so を任意で使う | ドメイン単位で制御できる。localhost は分離されるので、host のブラウザから sandbox 内の開発サーバーを見る場合などは、policy で指定したポートだけ socat で双方向に中継する |
| 採らない | Landlock の TCP 規則で proxy のポートだけ許可 | 同じポート番号なら任意のホストに出られるので、ドメイン制御にならない |

標準 sandbox と第二段階の違いは、振り分けを文字列で決めないこと、user 名前空間を使わないこと、存在しないパスに mask を作らないこと、localhost の中継を policy で明示することである。socat と proxy の使い方そのものは標準 sandbox と同じである。

## 8. ユーザーに決めてほしいこと

2026-12-21 のユーザーとの議論で、次のとおり決まった。

| 項目 | 決定 |
|---|---|
| Read ツールの credential 拒否（permissions.deny） | 維持する。本方式は shell 経由の読み取りだけを扱う |
| shell 経由の credential 読み取り | 読み取りを許可リストにして、credential を範囲の外に置く |
| ネットワークのドメイン制御 | socat・bubblewrap・srt・.so のうち使える部分は Landlock と組み合わせてよい。第一段階では制御なしを受け入れる |
| docker・codex・agy | それぞれ独自の制限に任せ、二重に sandbox しない（broker の動詞として host で実行する） |
| ターゲット | Ubuntu 24.04 と 26.04 を最初のターゲットとする。Debian 12 は当面対象外 |

docker の独自の制限は「コンテナから host を守る」ためのもので、呼び出し側から host を守るものではない。sandbox 内から `docker run -v /:/host` を実行すると host の root と同等になる。この点は受け入れたリスクとして記録し、必要になれば `--privileged` と host ルートのマウントだけを拒否する最小の argv 検査を足す。

次の項目は設計上の選択なので、根拠をもとに私が決めた。`.git` と `.claude` は root helper の読み取り専用 bind で守り、broker の改ざん検査は helper を使えない環境の予備とする（`.claude` は検知では間に合わない恐れがあるため）。host 動詞の子は動詞ごとの Landlock プロファイルで起動する（confused deputy を狭めるため）。host 用コマンドの実体には EXECUTE を与えず、迂回経路をなくす（実行場所を一つに保つため）。

## 9. 作業計画

計画は「これが駄目なら方式ごと変える」項目から先に潰す順序にした。規模はコンポーネント数とテスト件数で示す。

| 段階 | 内容 | 完了条件 |
|---|---|---|
| K1 実機の kernel | WSL2 上の Ubuntu 24.04 / 26.04（と、使うならネイティブの Ubuntu）で LSM の有効性と ABI を確認。root helper（unshare・setpriv・sudoers）が WSL2 で動くか | ABI と有効性が分かる。Landlock が無効なら方式を変える |
| K2 統合点 | `CLAUDE_CODE_SHELL` の wrapper が受理されるか。Bash・background・Monitor・subagent・`claude --bg`・`!` のどれに効くか。無効時の挙動。snapshot 後の PATH | 6 経路それぞれの適用有無と、fail-open を hook で止められること |
| 0 基準値（K と並行） | host で transcript 集計スクリプトを実行 | 版と model で層別した、100 呼び出しあたりの症状失敗数、リトライ長、probe 数、丸投げ数、失敗エピソードの token。丸投げ判定は 50 件を手でラベル付けして精度を出す |
| K3 実 HOME | 実際の HOME で列挙による除外と、atomic replace の影響 | 19 パス × 読み方（cat、python、shim 経由の git、symlink、/proc/<pid>/environ）で漏れがない |
| K4 脱出経路 | user bus、docker.sock、ssh-agent、Chrome のデバッグポート | 各経路の可否と、塞ぐ手段の実測 |
| K5 classifier | sandbox OFF での auto mode の拒否・確認の変化 | 同じ作業の A/B で件数を比較 |
| 2 本実装 | wrapper と broker を C か Rust で、shim、`lsh explain`、帰属付記、改ざん検知、動詞別プロファイル、PreToolUse/PostToolUse の attest 照合 | 不変性テスト（同じ argv はどの書き方でも同じ判定）、攻撃テスト（confused deputy、改ざん、迂回）、fd を閉じる経路のテスト |
| 3 実地検証 | docs/hook-verification.md に従い drafts/ の probe repo で `claude --bg` | 同じ model・同じ CC 版での A/B で段階0 の指標を比較 |
| 4 切替と撤去 | `--settings` での試行、rollback 手順、`sandbox.enabled: false`、excludedCommands 由来の hook・roster・doc の撤去、deploy | 注入テキスト量と hook 行数の削減を計測、deploy 先と files/ の cmp 一致 |

## 10. WSL2 上の Claude Code へ引き継ぐ調査

このセッション（クラウド）から届かなかった調査は、WSL2 上の Claude Code で行う。引き継ぎ資料は同じディレクトリの `handoff-wsl2.md`、WSL2 の Claude Code に渡す依頼文は `prompt-wsl2.md` である。項目は次のとおり。

| 項目 | 内容 | 使う道具 |
|---|---|---|
| H1 実機の事実 | kernel 版、LSM 一覧、Landlock ABI、docker グループ、user bus、ssh-agent、Claude Code の版 | `host_probe.sh` |
| H2 transcript の集計 | 段階0 の基準値。版と model で層別 | `cc_sandbox_audit.py` |
| H3 統合点（K2） | `CLAUDE_CODE_SHELL` に wrapper を指定した時の受理、Bash・background・Monitor・subagent・`claude --bg`・`!` への適用、snapshot 後の PATH、無効時の挙動 | PoC の `lsh.py` を drafts/ の probe repo で |
| H4 root helper | WSL2 で `unshare --mount` と `setpriv` が動くか、sudoers で固定パスの helper を許可できるか | 手順は HANDOFF に記載 |
| H5 現行の脱出経路（K4） | 現行の bwrap sandbox の中から user bus・docker.sock に届くか | probe repo で |
| H6 教訓メモリ | private repo h2suzuki/claude-lessons-learned の sandbox 関連の教訓 | host の clone（`/var/lib/claude-rag-memory/claude-lessons-learned`） |

## 11. 教訓メモリによる再評価（2026-12-21 追加）

教訓メモリ（h2suzuki/claude-lessons-learned、HEAD b80c9c9、2026-12-04）の 200 entry のうち、sandbox・bwrap・excludedCommands・Read-only file system・config.lock・EROFS・dangerouslyDisable・サンドボックスを含む 36 entry を特定した。36 件すべての description を読み、うち 12 件を本文まで読んだ。12 件は sandbox_guards_agent_actions、try_host_ops_before_delegating、mcp_json_mask_stub、brief_forbid_peek_categories、agent_browser_bare_command、unchecked_claim_recurrence、env_blocker_empirical_test、harness_regression_before_blaming_project_tool と、別プロジェクトの教訓 4 件である。self_build_over_delegation も冒頭だけ読んだ。

### 11.1 前提の確認: 守る相手は agent 自身の行動

user scope の entry `sandbox_guards_agent_actions`（2026-12-04）は、次のことを記録している。

- sandbox が守る相手は agent 自身のコマンドである。過去に agent が host を初期化した前例がある。
- git・gh・docker などの例外も含め、agent のコマンドはすべて kernel の制限の中で走らせる。
- sandbox を外す案、審査 model に任せる案、uid を分ける案、container で代える案は出さない。

本設計はこの前提に沿うが、次の 3 点は前提に照らして修正が要る。

| 論点 | 前回までの設計 | 修正 |
|---|---|---|
| broker が host で実行する動詞 | git・gh は動詞ごとの Landlock 制限、sudo install は型検査のみ、docker・codex・agy は各自の制限に任せる | すべての動詞を kernel の制限下で実行する。sudo install は root 側の小さな実行器が Landlock で書込先を DST だけに絞ってから install する |
| docker | 各自の制限に任せる（ユーザー了承） | docker の制限はコンテナから host を守るもので、呼び出し側の agent を縛らない。`docker run -v /:/h` で host の root と同等になる。教訓の前提（docker も kernel の制限下）と矛盾するので、ユーザーの再判断が要る（11.4） |
| 「無制限の動詞」という言葉 | codex・agy・`claude --bg` を無制限と表現 | codex と agy は各自が kernel の sandbox を持ち、`claude --bg` も同じ managed 設定で sandbox されるので、前提に合う。表現を「各自の kernel sandbox に任せる」に改める |

### 11.2 教訓が裏付けた原因と、強めるべき原因

- **原因3（失敗が原因を名乗らない）は、実際にはもっと広い。** 2026-11-26 の事例では、「読めない」とした 3 件のどれも sandbox が原因ではなかった（通常の 0440 権限、配備条件が偽、hook）。ユーザーは「sandbox のせいにしているのが怪しい。99% お前は間違っている、と 100 回以上言っている」と記録している。モデルは sandbox 以外の失敗まで sandbox のせいにする。対策3 には「sandbox の拒否ではない」と言い切る負の帰属が要る。
- **原因9（学習が持ち越されない）は実測で裏付けられた。** 同じ session の中でも、指摘の後に同じ型を繰り返す率は 59%（block 401 件中 237 件、2026-08-28 測定）である。2026-11-26 には、教訓が表示された 85 秒後に同じ失敗をした。知識を渡すだけでは止まらない、という本設計の前提を支持する。
- **新しい原因: 無言で誤った結果を返す（データ破損）。** 実行場所が分かれると、エラーにならずに誤った結果が出る。`gh issue view ... > file` は sandbox で失敗して空ファイルを残し、続く host の `gh issue edit --body-file` が issue 本文を空で上書きした（別プロジェクトの教訓）。`agent-browser ... > file` は sandbox 側の別のブラウザ（about:blank）につながり、空の結果を返した（agent_browser_bare_command）。トークンの浪費ではなくデータの破損である。対策2（argv で判定）がこの型を消す。ただし絶対パスで実体を呼ぶ迂回が残ると再発するので、host 用コマンドの実体に EXECUTE を与えない措置は「一貫性のため」ではなく「無言の破損を防ぐため」に必須とする。
- **新しい原因: 途中まで成功して失敗する。** sandbox 内の git は `.git/config` だけ書けないので、`worktree add -b` は branch だけ作って失敗し、`push -u` は push だけ成功する（別プロジェクトの教訓）。git を常に broker 経由で host 実行する設計では起きない。
- **host 実行の危険の前例。** 除外コマンド経由の host 実行で、cwd 相対の読み込みが外れて変数が空になり、`/` 直下に残骸を作った（別プロジェクトの教訓）。host 実行される動詞も kernel の制限下に置く 11.1 の修正を支持する。

### 11.3 新たに見つかった深刻な問題（実測）

教訓の脅威モデル（agent 自身の行動が危ない）で PoC を見直し、次の 3 つを見つけた。

**(1) Landlock は chmod・chown・utime・setxattr を止めない。** kernel doc の制限事項にあるとおりで、このコンテナで実測した。書込許可外の `~/notes.txt` に `chmod 000` が通り、読み取りを拒否している `~/.ssh/id_test` のタイムスタンプも `touch -d` で書き換わった。`chmod -R 000 ~` や、root session なら `chmod -R 000 /` で host を使えなくできる。これは「host を初期化した前例」と同じ種類の被害になり得る。対策として、root helper のマウント名前空間で、書込許可の範囲以外をすべて読み取り専用で再マウントする。実測では、許可範囲外の chmod は EROFS になり、repo と /tmp への書き込みは通った。root で動く session では、helper が capability をすべて落とし、名前空間の中で再マウントできないようにする。

**(2) host プロセスの環境変数と引数が読める。** Landlock の下でも `ptrace` の attach と `/proc/<pid>/mem` は拒否されたが、`/proc/<host pid>/environ` と `cmdline` は読めた（実測）。MCP サーバーなど、API キーを環境変数で受け取る host プロセスの秘密が sandbox から読める。brief_forbid_peek_categories の事例では、実際に subagent が環境変数と `/proc` を覗いている。現行の bwrap は PID 名前空間で host プロセスを見せないので、Landlock だけにすると後退する。対策として、root helper が PID 名前空間と専用の `/proc` を作る。env_blocker_empirical_test の事例（host のプロセスが見えず「止められない」と依頼した）を繰り返さないよう、名前空間は Claude Code の session ごとに 1 つ作り、各 Bash 呼び出しはそこに入る。そうすれば前の呼び出しで起動したサーバーは見えて止められる。host 側のプロセスが見えないことは、付記で説明する。

**(3) 名前空間を分けないと localhost が筒抜けになる。** 第一段階を「ネットワーク制御なし」としたが、それは sandbox から host の localhost のサービスにも届くことを意味する。agent-browser の Chrome のデバッグポートに届けば、ログイン済みの cookie を使って任意のサイトを操作できる。Chrome のプロファイルの読み取り拒否が意味を失う。現行の bwrap はネットワーク名前空間でこれを防いでいるので、後退になる。第一段階でも、ネットワーク名前空間で loopback を分け、外向きの通信だけを通す（srt の proxy を全許可で中継するか、passt の pasta のような user-mode の NAT を使う）べきである。ドメインの絞り込みは第二段階のままでよい。

### 11.4 改めた構成とユーザーの判断が要る点

| 層 | 担当 | 守るもの |
|---|---|---|
| root helper（必須） | マウント名前空間（書込許可外をすべて読み取り専用、`.git`・`.claude` を読み取り専用、user bus と docker.sock を隠す）、PID 名前空間（session ごと）、ネットワーク名前空間（loopback を分離）、capability の全廃、no_new_privs | host の完全性（chmod 等を含む）、host プロセスの秘密、localhost のサービス |
| Landlock | 読み取りの許可リスト、書き込みの許可範囲 | credential を含む、許可していないファイルの中身 |
| PATH shim + broker | argv による host 動詞の判定と、動詞ごとの kernel 制限 | 実行場所の一貫性、無言の破損の防止 |
| lsh の付記と Stop 検査 | 失敗の正負の帰属、host 実行の要約、拒否の記録 | 誤った sandbox のせいにする報告 |

root helper は、自作の script より既製の部品を優先する（self_build_over_delegation: 部品があれば使い、再構築はユーザーの承認を得る）。候補は、root で起動した bubblewrap（user 名前空間を使わないので uid の見え方は変わらない。存在しないパスには何も重ねない）、nsjail、util-linux の unshare・mount・setpriv である。どれを使うかは WSL2 での実測（HANDOFF の H4）で決める。

sandbox のせいにする報告への対策は、自分の sandbox を持つことで決定的にできる。lsh は呼び出しごとに「sandbox が拒否したこと」の記録（broker の拒否と、正の帰属が付いた失敗）を残す。Stop hook は、最終回答が sandbox や権限のせいにしているのに、その turn の記録が 0 件なら差し戻す。現行の sandbox_shadow_nudge の env-blame 規則は語句の推測だったが、これは記録との突き合わせになる。

2026-12-21 の議論で、docker は rootless だけを許可し、rootful docker と `--privileged` は閉じること、sudo も閉じること、これらを llsh の設定ファイルで表すことが決まった。rootless docker でも、bind mount で書込許可外のファイルをコンテナに渡すと Landlock の外から触れるので、docker の検査器は bind mount と volume の元を書込許可の範囲に限る。第一段階のネットワークは loopback を分ける案を既定とし、設定で変えられるようにする。実装の構成は同じディレクトリの `design.md`（新しいリポジトリの設計案）にまとめた。
