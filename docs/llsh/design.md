# llsh 設計案（Landlock shell）

この文書は、Claude Code などのエージェントが実行するシェルコマンドを kernel の制限の中で走らせる汎用コマンド llsh の、リポジトリ構成・インストール構成・内部構造・設定ファイルの案である。llsh は terminal-configs から独立したリポジトリとし、terminal-configs は llsh を使う側として依存する（逆依存はしない）。設定ファイルの項目は議論を進めるための叩き台で、実装とともに変わる前提である。背景と原因分析は同じディレクトリの `sandbox-analysis.md` にある。

## 1. 目的と前提

llsh が守る相手は、エージェント自身が打つコマンドである。目的は、標準の bubblewrap sandbox が生んでいた摩擦（実行場所が見えない、書き方で実行場所が変わる、失敗が原因を名乗らない、痕跡が漏れる）をなくしつつ、すべてのコマンドを kernel の制限の中で走らせることである。

2026-12-21 の議論で決まった前提は次のとおり。

| 項目 | 決定 |
|---|---|
| 形態 | 新しいリポジトリの汎用コマンド。terminal-configs に逆依存しない |
| 言語 | C（起動の速さと小ささを優先）。依存は libc と同梱の TOML パーサーのみ |
| インストール | root 権限を使ってよい。`make && sudo make install` を基本とし、複雑にしない |
| ホスト実行の判定 | ツールごとに引数を解析する。共通処理はライブラリにし、ツール固有の検査を個別に持つ |
| docker | rootless だけを許可する。rootful docker、`--privileged` は閉じる |
| sudo | 閉じる |
| 方針の置き場所 | llsh の設定ファイル |
| 最初のターゲット | Ubuntu 24.04 と 26.04（WSL2 を含む） |

先行事例として、Landlock でコマンドを実行する landrun（Go、MIT。Ubuntu 26.04 の archive にある）と sandlock（Rust）がある。どちらも「1 つのコマンドに Landlock をかける」道具で、llsh が必要とする、シェルとしての統合、shim と broker による呼び分け、ツールごとの引数検査、名前空間の helper、失敗の帰属は持たない。Landlock の適用自体は syscall 3 つで書けるので、呼び出しごとの起動コストを抑えるため llsh の中に C で持つ。

## 2. 構成要素

llsh は 4 つの実行ファイルと 1 つのライブラリからなる。

| 構成要素 | 権限 | 役割 |
|---|---|---|
| `llsh` | 一般 | シェルとして起動される入口。policy を読み、呼び出しごとの broker を fork し、`llsh-ns` を経て bash を起動する。stderr を中継し、末尾に帰属と host 実行の要約を付ける。`llsh explain`・`llsh status`・`llsh doctor` などの補助コマンドも持つ |
| `llsh-ns` | setuid root（最小限） | Claude Code の session ごとに名前空間を作るか、既存のものに入る。マウント（書込許可外をすべて読み取り専用、守るパスを読み取り専用、socket を隠す）、PID、ネットワーク（loopback の分離）を設定し、capability を全廃し、実 uid に戻り、no_new_privs を立てて次へ exec する |
| broker（`llsh` の一部） | 一般 | Bash 呼び出しごとに 1 つ動く。shim から argv・cwd の fd・許可した環境変数・stdio の fd を受け、ツールの検査器で判定し、ツールごとの kernel 制限（Landlock プロファイル）の下で実体を実行する |
| `llsh-shim` | 一般 | 1 つのバイナリを、許可したツールの名前（git、gh、docker など）のリンクとして置く。判定はせず、broker に渡すだけ。拒否するツール（sudo など）のリンクは、理由を出して 126 で終わる |
| `libllsh` | ― | 共通処理。policy の読み込みと検証、Landlock の ABI 交渉と規則の組み立て、shim と broker のやり取り、引数文法の表による解析、パスの所属判定、環境変数の絞り込み、失敗の帰属、判定の記録 |

検査器（ツール固有の検査）は broker の側に置く。shim は sandbox の内側で動くので、そこで検査しても迂回できる。shim は運び役に徹し、判定は信頼できる broker の側で行う。

## 3. 1 回の Bash 呼び出しの流れ

1. Claude Code が `llsh -c "source <snapshot> && eval '<command>' ..."` を起動する。
2. `llsh` は `/etc/llsh` の policy を読み、呼び出し専用ディレクトリに socket を作って broker を fork する。broker は host の名前空間に残る。
3. `llsh` は `llsh-ns` を exec 付きで起動する。`llsh-ns` は session の名前空間に入り（初回は作り）、マウントを整え、capability を落として実 uid に戻り、no_new_privs を立てる。
4. 子が Landlock を適用し（読み取りの許可リスト、書込許可範囲）、環境変数を許可リストに絞り、PATH の先頭に session の shim ディレクトリを置いて bash を exec する。
5. bash の中で `git` などが呼ばれると、shim が broker に argv・cwd の fd・環境変数・stdio を渡す。
6. broker は検査器で argv を解析して判定し、許可ならツールの Landlock プロファイルの下で実体を実行する。拒否なら理由を stderr に書く。
7. 終了コードが shim を経て呼び出し元に戻る。bash が終わると、`llsh` は帰属（sandbox による拒否か、そうでないか）と host 実行の要約を付け、判定の記録を書いて終わる。

## 4. 名前空間の session

`llsh-ns` は、Claude Code の 1 session に 1 組の名前空間（マウント、PID、ネットワーク）を作り、以後の Bash 呼び出しはそこに入る。これで、前の呼び出しで起動したサーバーが見え、止められる。session の識別には、`llsh` の親プロセス（Claude Code）の pid と起動時刻を使う（Claude Code が session id を環境変数で渡すなら、そちらを優先する。WSL2 で確認する）。

書込許可の起点になる project root は、session の最初の呼び出しの cwd で固定し、policy の `project_roots` の中にあることを確かめる。後の呼び出しで `cd /etc` しても、書込許可は広がらない。

root で動く session では、`llsh-ns` は uid 0 のまま capability をすべて落とす。名前空間の中で再マウントできず、書込許可外は読み取り専用のマウントで守られる。

## 5. インストール構成

`make && sudo make install`（`PREFIX=/usr/local` が既定）で次を置く。ビルドは C11 と make だけで、外部ライブラリは使わない。uv での配布は、C のバイナリと setuid helper を含むため採らない（後で .deb を足す余地は残す）。

| パス | 所有・mode | 内容 |
|---|---|---|
| `/usr/local/bin/llsh` | root 0755 | 入口 |
| `/usr/local/libexec/llsh/bash` | root 0755 | `llsh` へのリンク。Claude Code の `CLAUDE_CODE_SHELL` が名前で bash を要求する場合に使う（WSL2 で確認） |
| `/usr/local/libexec/llsh/llsh-ns` | root 4755 | setuid helper |
| `/usr/local/libexec/llsh/llsh-shim` | root 0755 | shim 本体。リンクは session ごとに `$XDG_RUNTIME_DIR/llsh/<session>/bin/` に policy から作る |
| `/etc/llsh/llsh.toml` | root 0644 | 基本の policy |
| `/etc/llsh/llsh.d/*.toml` | root 0644 | 追加の policy（例: terminal-configs が置く `50-terminal-configs.toml`） |
| `/usr/local/share/llsh/` | root 0644 | 既定の policy 例、Claude Code 向けの例 |
| `/usr/local/share/man/man1/llsh.1`, `man5/llsh.toml.5` | root 0644 | man |
| `$XDG_RUNTIME_DIR/llsh/<session>/` | user 0700 | socket、shim のリンク、名前空間の参照 |
| `$XDG_STATE_HOME/llsh/decisions.jsonl` | user 0600 | 判定と帰属の記録（Stop hook が読む） |

policy は root 所有のファイルだけを正とする。`llsh` と `llsh-ns` は、policy ファイルが root 以外に書き込める場合は起動を拒否する（fail-closed）。ユーザー側の設定は、許可を狭める方向にだけ効く。Claude Code の Edit・Write ツールは sandbox の外で動くので、ユーザーの書ける場所の設定で許可を広げられると、sandbox を自分で緩められてしまう。

## 6. 設定ファイル（叩き台）

```toml
# /etc/llsh/llsh.toml
[session]
project_roots = ["~/src", "~/worktrees"]   # project root はこの中に限る
shell = "/bin/bash"

[fs]
read  = ["/usr", "/etc", "/opt", "/lib", "/lib64", "/bin", "/sbin",
         "~/.gitconfig", "~/.cache", "~/.npm", "~/.nvm", "~/.local/share/uv"]
write = ["{project}", "/tmp", "~/.cache"]
protect = [".git", ".claude", ".mcp.json"]   # 書込許可の中でも読み取り専用
hide = ["/run/docker.sock", "{runtime}/bus"]

[env]
allow = ["HOME", "USER", "LANG", "LC_*", "TERM", "PATH", "TZ", "NO_COLOR"]

[net]
mode = "loopback-isolated"     # host | loopback-isolated | proxy
forward = []                    # host の localhost へ通すポート（明示した時だけ）
# proxy.allow = ["github.com", "*.npmjs.org"]   # 第二段階

[deny]
tools = ["sudo", "su", "pkexec"]   # 理由を出して 126 で終わる shim を置く

[tool.git]
profile.read  = ["{project}", "~/.gitconfig", "~/.config/git", "~/.ssh/known_hosts"]
profile.write = ["{project}"]
credential = "ssh-agent"            # 鍵ファイルは読ませない
deny_config_keys = ["core.hooksPath", "core.fsmonitor", "core.sshCommand", "alias.*", "filter.*", "include.path"]

[tool.gh]
profile.read  = ["{project}", "~/.config/gh"]
profile.write = ["{project}", "/tmp"]
deny_subcommands = ["extension", "alias set --shell"]

[tool.docker]
endpoint = "rootless"               # rootless の socket 以外へは繋がない
deny_flags = ["--privileged", "--cap-add", "--device", "--pid=host", "--ipc=host",
              "--uts=host", "--userns=host", "--network=host", "--cgroupns=host"]
volumes_within = "{fs.write}"       # bind mount の元は書込許可の範囲に限る

[tool.codex]
profile = "own-sandbox"             # 自前の kernel sandbox に任せる
deny_flags = ["--dangerously-bypass-approvals-and-sandbox", "--sandbox=danger-full-access"]
```

## 7. 検査器（ツール固有の検査）

検査器は C の関数で、共通ライブラリの引数解析と判定の部品を使う。新しいツールは、文法表と関数を 1 つ足して登録する。

```c
struct llsh_req {
    int argc; char *const *argv;
    int cwd_fd; const char *cwd;            /* cwd は fd で受け、パス文字列は表示用 */
    const struct llsh_env *env;
    const struct llsh_session *session;     /* project root、書込許可など */
};
struct llsh_decision {
    bool allow;
    const char *rule;                       /* 例: "git.config.exec-key" */
    char reason[512];                       /* そのまま利用者に見せる文 */
    struct llsh_profile profile;            /* 実行時の Landlock と環境変数 */
};
typedef void (*llsh_checker)(const struct llsh_req *, const struct llsh_tool_policy *,
                             struct llsh_decision *);
LLSH_REGISTER_CHECKER("git", check_git);
```

共通ライブラリが持つ部品は次のとおり。

| 部品 | 内容 |
|---|---|
| 引数文法の表 | 短い option、長い option、`--opt=value`、短い option の連結、`--` 以降の扱い、引数を取る option の一覧を表で宣言し、解析結果を返す |
| パスの所属判定 | cwd の fd から `openat2`（`RESOLVE_BENEATH` など）で辿り、symlink で外へ出ないことを確かめてから、許可範囲に入るかを判定する |
| 判定の部品 | 拒否理由の書式（`[llsh] 拒否: … 理由: …`）、規則名、判定の記録 |
| プロファイル | 許可範囲を Landlock の規則と環境変数の組に変換する |

ツールごとの主な検査は次のとおり。

| ツール | 主な検査 |
|---|---|
| git | global option（`-C`、`-c`、`--git-dir`、`--work-tree`、`--exec-path`、`--config-env`）を解析する。作業ディレクトリが project root の中にあるか。`-c` のキーと `config` で書くキーのうち、コードを実行し得るもの（hooksPath、fsmonitor、sshCommand、alias、filter など）を拒否する。`--upload-pack`、`ext::` の transport を拒否する。`diff --no-index` などで任意のファイルを読む経路は、検査ではなく git のプロファイル（読めるのは project と git の設定だけ）で塞ぐ |
| gh | subcommand を解析し、`extension`、shell 実行の alias を拒否する。token は gh のプロファイルからだけ読める |
| docker | 接続先を rootless の socket に固定し、`-H`、`--context`、`context use` を拒否する。最初の利用時に `docker info` で rootless であることを確かめる。run・create・compose について、上の拒否 flag と、bind mount・volume の元が書込許可の範囲にあることを検査する。compose は `docker compose config --format json` の結果を同じ規則で検査する |
| agent-browser | 全 session を巻き込む `close-all` などを拒否する |
| codex・agy・claude | 自前の sandbox を外す flag を拒否し、プロファイルは各自の sandbox に任せる（Landlock の下では mount ができず、各自の sandbox が動かないため） |

## 8. 失敗の帰属と Stop の検査

`llsh` は bash の stderr を中継し、`Permission denied`・`Read-only file system`・`Operation not permitted`・`Invalid cross-device link` の行からパスを取り出す。パスごとに、policy と `access(2)` の結果で次のどれかを付記する。

| 判定 | 付記の例 |
|---|---|
| Landlock の読み取り範囲外 | `[llsh] ~/.foo: 読み取り範囲外。必要なら /etc/llsh の fs.read への追加を依頼する` |
| credential（範囲外で、かつ既知の秘密） | `[llsh] ~/.ssh/id_ed25519: credential は sandbox から読めない（仕様。迂回しない）` |
| 書込許可外（マウントの読み取り専用） | `[llsh] /etc/x: 書込許可外。許可: <project>, /tmp` |
| sandbox と無関係 | `[llsh] /etc/sudoers.d/x: sandbox の拒否ではない（通常の権限 0440 root）` |

付記と broker の拒否は `decisions.jsonl` に記録する。Claude Code 向けの例（`contrib/claude-code/`）として、最終回答が sandbox や権限のせいにしているのに、その turn の記録が 0 件なら差し戻す Stop hook を同梱する。この hook は llsh の記録だけを読み、terminal-configs には依存しない。

## 9. リポジトリ構成

```
llsh/
├── Makefile                 # C11、外部依存なし。make / make test / make install
├── README.md
├── LICENSE
├── include/llsh/            # libllsh の公開ヘッダー（検査器が使う）
├── lib/                     # libllsh: policy, landlock, proto, argv, path, env, attrib, log
├── src/
│   ├── llsh.c               # 入口と補助コマンド
│   ├── broker.c             # 呼び出しごとの broker
│   ├── llsh-ns.c            # setuid helper（小さく保ち、監査しやすくする）
│   └── shim.c               # multi-call の shim
├── checkers/                # git.c gh.c docker.c agent_browser.c codex.c agy.c claude.c
├── third_party/tomlc17/     # TOML パーサー（MIT、単一ファイル）
├── policy/                  # default.toml と例
├── contrib/claude-code/     # CLAUDE_CODE_SHELL の設定例、attest と Stop の hook 例
├── tests/
│   ├── unit/                # 検査器の表駆動テスト（argv → 判定）
│   ├── invariance/          # 同じ argv はどの書き方でも同じ判定
│   ├── attack/              # confused deputy、迂回、chmod、/proc、socket、docker の bind mount
│   └── integration/         # 実 kernel と名前空間が要るテスト（root で実行）
└── docs/                    # design.md、threat-model.md、policy.md
```

規模の見込み（行数）は、libllsh 約 1,500、`llsh` と broker 約 800、`llsh-ns` 約 500、検査器は git 約 400・docker 約 400・その他各 100 前後である。

## 10. terminal-configs との関係

terminal-configs は llsh の利用者として次を行う。llsh 側からは terminal-configs を参照しない。

- llsh を clone または release から取得し、`make && sudo make install` する
- `/etc/llsh/llsh.d/50-terminal-configs.toml` に、自分の環境の project root、許可するツール（jev、claude_memory_sync、agent_coord など）、read の追加を置く
- managed settings で `sandbox.enabled: false` とし、`CLAUDE_CODE_SHELL` を llsh に向ける
- llsh の `contrib/claude-code/` の hook を参考に、attest と Stop の検査を managed hook として配備する
- excludedCommands に由来する hook（sandbox_exclusion_guard など）を撤去する

## 11. 未確定事項

次の項目は WSL2 での実測（HANDOFF）で決める。

- `CLAUDE_CODE_SHELL` の受理条件（名前が bash である必要があるか）と、shell snapshot の後の PATH
- Claude Code の session を識別する手段
- WSL2 の kernel で Landlock が有効か、ABI
- setuid helper の代わりに、root で起動した bubblewrap や nsjail を部品として使えるか（使えるなら自作部分を減らす）
- rootless docker が使える状態か（`docker info` の SecurityOptions）
- loopback を分けた時の外向き通信の方式（srt の proxy を全許可で使うか、pasta か）
