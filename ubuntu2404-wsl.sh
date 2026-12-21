#!/bin/bash

# This script sets up a Ubuntu 24.04 on WSL2 environment


command -v grep     >/dev/null || { echo "Cannot find grep";        exit 1; }
command -v tty      >/dev/null || { echo "Cannot find tty";         exit 1; }
command -v cmp      >/dev/null || { echo "Cannot find cmp";         exit 1; }
command -v stat     >/dev/null || { echo "Cannot find stat";        exit 1; }

grep -Fqs WSL /proc/version || {
    echo "This environment does not look like WSL"
    exit 1
}
grep -Fqs "Ubuntu 24.04" /etc/lsb-release || {
    echo "This environment does not look like Ubuntu 24.04"
    exit 1
}
[ "$EUID" = 0 ] || {
    echo "Please run as root"
    exit 1
}


if tty -s >/dev/null; then
    COLOR_CLEAR="\033[0m"
    COLOR_RED="\033[31m"
    COLOR_GREEN="\033[32m"
    COLOR_YELLOW="\033[33m"
else
    COLOR_CLEAR=
    COLOR_RED=
    COLOR_GREEN=
    COLOR_YELLOW=
fi

run()
{
    local RETVAL

    echo -e "=> ${COLOR_YELLOW}${@}${COLOR_CLEAR}"
    eval "${@}"
    RETVAL=$?

    if [ $RETVAL -eq 0 ]; then
        echo -e "[ ${COLOR_GREEN}OK${COLOR_CLEAR} ]\n"
    else
        echo -e "[ ${COLOR_RED}ERROR($RETVAL)${COLOR_CLEAR} ]\n"
        exit $RETVAL
    fi
}


TOP_DIR=$(dirname "$(realpath "${BASH_SOURCE[0]}")")

copy()
{
    FNAME="files/$1"
    DST="$2"
    shift 2

    MODE_SET=0
    case " $* " in
        *" -m "*) MODE_SET=1 ;;
    esac

    # Sanity check
    [ -e "$TOP_DIR/$FNAME" ] || { echo "Does not exist: $FNAME"; exit 1; }

    if ! cmp -s "$TOP_DIR/$FNAME" "$DST" 2>/dev/null; then
        # $DST is either missing or different
        if [ $MODE_SET -eq 0 ]; then
            # The default mode by install command is 0755; set the mode of the original file as better choice
            run install -D "$@" "$TOP_DIR/$FNAME" "$DST" '&&' chmod --reference "$TOP_DIR/$FNAME" "$DST"
        else
            run install -D "$@" "$TOP_DIR/$FNAME" "$DST"
        fi
        return
    fi

    if [ $MODE_SET -eq 0 ]; then
        if [ $(stat -c %a "$TOP_DIR/$FNAME" 2>/dev/null) = $(stat -c %a "$DST" 2>/dev/null) ]; then
            echo -e "=> ${COLOR_YELLOW}$FNAME is already installed${COLOR_CLEAR}\n"
        else
            run chmod --reference "$TOP_DIR/$FNAME" "$DST"
        fi
    else
        # Let install command to reset the owner/group and the mode
        run install -D "$@" "$TOP_DIR/$FNAME" "$DST"
    fi
}


copy_dir()
{
    DNAME=files/${1%%/}
    DST=${2%%/}
    shift 2

    # Sanity check
    [ -e "$TOP_DIR/$DNAME" ] || { echo "Does not exist: $DNAME"; exit 1; }

    # Clean up
    rm -rf "$DST"
    run install --directory "$@" "$DST"
    for child in "$TOP_DIR/$DNAME"/*; do
        [ -e "$child" ] || continue   # empty source dir: glob stays literal
        [ "${child##*/}" = __pycache__ ] && continue
        run cp -r --preserve=mode "$child" "$DST/"
    done
}

merge_dir()
{
    local source_dir="${1%/}" target_dir="${2%/}" item relative
    while IFS= read -r -d '' item; do
        relative="${item#"$TOP_DIR/files/$source_dir/"}"
        copy "$source_dir/$relative" "$target_dir/$relative"
    done < <(find "$TOP_DIR/files/$source_dir" -type f ! -path '*/__pycache__/*' ! -path '*/.ruff_cache/*' -print0)
}


copy_tree()
{
    # Like copy_dir, but dot entries come too (plugin manifests live in dot dirs)
    DNAME=files/${1%%/}
    DST=${2%%/}
    shift 2

    [ -e "$TOP_DIR/$DNAME" ] || { echo "Does not exist: $DNAME"; exit 1; }

    rm -rf "$DST"
    run install --directory "$@" "$DST"
    for child in "$TOP_DIR/$DNAME"/* "$TOP_DIR/$DNAME"/.[!.]*; do
        [ -e "$child" ] || continue   # empty source dir: glob stays literal
        # -L: agy plugin install rejects a symlink that points outside the plugin
        run cp -rL --preserve=mode "$child" "$DST/"
    done
}




# Install basic utilities
run apt update

run apt -y full-upgrade

run apt install -y --no-install-recommends \
curl gpg \
neovim git git-lfs tree ripgrep shellcheck htop \
libsixel-bin \
xauth jq x11-apps mesa-utils vulkan-tools wayland-utils \
pulseaudio pulseaudio-utils alsa-utils \
avahi-utils avahi-daemon avahi-autoipd libnss-mdns \
openssh-server openssh-client

run apt remove -y vim

run apt -y auto-remove

copy sudoers                        /etc/sudoers.d/terminal-config -m 0440
copy gitconfig                      /etc/gitconfig
copy sysinit.vim                    /etc/xdg/nvim/sysinit.vim
copy htoprc                         /etc/htoprc
copy inputrc                        /etc/skel/.inputrc


# SSH keepalive so idle sessions survive the WSL2/Hyper-V NAT idle timeout
copy ssh_keepalive_wtsess.conf      /etc/ssh/ssh_config.d/10-keepalive_wtsess.conf
copy sshd_keepalive_wtsess.conf     /etc/ssh/sshd_config.d/10-keepalive_wtsess.conf

run systemctl restart ssh.service


# PulseAudio server to proxy audio streaming from 24713/tcp to WSLg's PulseAudio server
copy pulseaudio-proxy.pa            /etc/pulse/proxy.pa
copy pulseaudio-proxy.service       /etc/systemd/system/pulseaudio-proxy.service

run usermod -d /var/run/pulse pulse     # A workaround for warning messages; HomeDir is hard-coded in PulseAudio

run systemctl daemon-reload
run systemctl start pulseaudio-proxy.service
run systemctl enable pulseaudio-proxy.service

# How to test the audio facility
#
# set either
#   PULSE_SERVER=unix:/mnt/wslg/PulseServer   for WSLg
# or
#   PULSE_SERVER=tcp:localhost:24713          for 24713/tcp
#
# then
#   paplay /usr/share/sounds/alsa/Front_Center.wav



# Python package manager: uv
[ -s /tmp/uv_install.sh ] ||
run curl -o /tmp/uv_install.sh \
  -fsSL https://astral.sh/uv/install.sh
chmod u-s,o+r /tmp/uv_install.sh

export UV_INSTALL_DIR=/usr/local/bin
export UV_NO_PROGRESS=true
run bash /tmp/uv_install.sh
run uv self update


# Python linter / formatter: ruff
[ -s /tmp/ruff_install.sh ] ||
run curl -o /tmp/ruff_install.sh \
  -fsSL https://astral.sh/ruff/install.sh
chmod u-s,o+r /tmp/ruff_install.sh

export RUFF_INSTALL_DIR=/usr/local/bin
export RUFF_NO_MODIFY_PATH=1
run bash /tmp/ruff_install.sh


# Python type checker: ty
[ -s /tmp/ty_install.sh ] ||
run curl -o /tmp/ty_install.sh \
  -fsSL https://astral.sh/ty/install.sh
chmod u-s,o+r /tmp/ty_install.sh

export TY_INSTALL_DIR=/usr/local/bin
export TY_NO_MODIFY_PATH=1
run bash /tmp/ty_install.sh


# Chrome; the .deb registers Google's apt repo, so the full-upgrade above keeps it current
if [ "$(dpkg-query -W -f='${db:Status-Status}' google-chrome-stable 2>/dev/null)" != installed ]; then
    run curl -o /tmp/google-chrome.deb \
      -fsSL https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb
    run apt install -y /tmp/google-chrome.deb
fi
run apt install -y upower 'fonts-ipafont*' 'fonts-ipaexfont*' 'fonts-noto-color-emoji'

run systemctl enable upower
run systemctl start upower
run fc-cache -fv


# GitHub CLI
if [ ! -s /etc/apt/keyrings/githubcli.gpg ]; then
    [ -s /tmp/githubcli.gpg ] ||
    run curl -o /tmp/githubcli.gpg \
      -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg

    [ -d /etc/apt/keyrings ] ||
    run install --mode 0755 --directory /etc/apt/keyrings/
    run install --mode 0644 /tmp/githubcli.gpg /etc/apt/keyrings/
fi

if [ ! -s /etc/apt/sources.list.d/githubcli.list ]; then
    cat > /etc/apt/sources.list.d/githubcli.list <<EOF
deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli.gpg] \
https://cli.github.com/packages stable main
EOF
    run apt update
fi

run apt install -y gh


# Google Cloud CLI
if [ ! -s /etc/apt/keyrings/cloud.google.gpg ]; then
    [ -s /tmp/cloud.google.apt-key.gpg ] ||
    run curl -o /tmp/cloud.google.apt-key.gpg \
      -fsSL https://packages.cloud.google.com/apt/doc/apt-key.gpg

    run gpg --yes --dearmor -o /tmp/cloud.google.gpg /tmp/cloud.google.apt-key.gpg
    [ -d /etc/apt/keyrings ] ||
    run install --mode 0755 --directory /etc/apt/keyrings/
    run install --mode 0644 /tmp/cloud.google.gpg /etc/apt/keyrings/
fi

if [ ! -s /etc/apt/sources.list.d/google-cloud-sdk.list ]; then
    cat > /etc/apt/sources.list.d/google-cloud-sdk.list <<EOF
deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/cloud.google.gpg] \
https://packages.cloud.google.com/apt cloud-sdk main
EOF
    run apt update
fi

run apt install -y google-cloud-cli



# Claude Code
if [ ! -s /etc/apt/keyrings/claude-code.gpg ]; then
    [ -s /tmp/claude-code.gpg ] ||
    run curl -o /tmp/claude-code.asc \
      -fsSL https://downloads.claude.ai/keys/claude-code.asc

    run gpg --yes --dearmor -o /tmp/claude-code.gpg /tmp/claude-code.asc
    [ -d /etc/apt/keyrings ] ||
    run install --mode 0755 --directory /etc/apt/keyrings/
    run install --mode 0644 /tmp/claude-code.gpg /etc/apt/keyrings/
fi

if [ ! -s /etc/apt/sources.list.d/claude-code.list ]; then
    cat > /etc/apt/sources.list.d/claude-code.list <<EOF
deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/claude-code.gpg] \
https://downloads.claude.ai/claude-code/apt/latest latest main
EOF
    run apt update
fi

run apt install -y --no-install-recommends \
claude-code \
bubblewrap socat poppler-utils clangd   # Sandbox: bubblewrap/socat, PDF reading: poppler-utilsl, LSP: clangd


USERNS_FLAG=/proc/sys/kernel/apparmor_restrict_unprivileged_userns
if [ -r "$USERNS_FLAG" ] && [ "$(< "$USERNS_FLAG")" = "1" ]; then
    # AppArmor blocks unprivileged userns; grant bwrap that cap for the Sandbox
    copy claude_apparmor-bwrap /etc/apparmor.d/bwrap
    run systemctl reload apparmor
fi


# Update owned files without deleting peer hooks, skills, or project drop-ins.
copy claude_statusline.sh                       /etc/claude-code/statusline.sh
copy claude_managed-CLAUDE.md                   /etc/claude-code/CLAUDE.md
copy claude_managed-settings.json               /etc/claude-code/managed-settings.json

merge_dir claude_managed-skills/                 /etc/claude-code/skills/
copy shared_skills/memory-routing/SKILL.md      /etc/claude-code/skills/memory-routing/SKILL.md
copy shared_skills/sandbox-host-recovery/SKILL.md /etc/claude-code/skills/sandbox-host-recovery/SKILL.md
merge_dir claude_managed-hooks/                  /etc/claude-code/hooks/
merge_dir shared_hooks/                          /etc/claude-code/hooks/
merge_dir claude_managed-agents/                 /etc/claude-code/.claude/agents/
copy claude_managed-extensions.json             /etc/claude-code/managed-settings.d/extensions.json

# Per-user template
copy claude_user-CLAUDE.md                      /etc/claude-code/skel/CLAUDE.md
copy claude_user-settings.json                  /etc/claude-code/skel/settings.json

merge_dir claude_user-skills                     /etc/claude-code/skel/skills/
copy shared_skills/mytask/SKILL.md             /etc/claude-code/skel/skills/mytask/SKILL.md
merge_dir claude_user-hooks                      /etc/claude-code/skel/hooks/
copy claude_user-extensions.json                /etc/claude-code/skel/extensions.json   # To be installed by claude_user_hooks
copy claude_user-extensions.legacy.json         /etc/claude-code/skel/extensions-legacy.json


#  Codex configs; setup_user_environment installs CLI
# Preserve unrelated admin skills, hooks, and rules.
copy codex_config.toml                          /etc/codex/config.toml
copy codex_user-AGENTS.md                       /etc/codex/skel/AGENTS.md
merge_dir shared_hooks/                          /etc/codex/hooks/
copy shared_skills/memory-routing/SKILL.md      /etc/codex/skills/memory-routing/SKILL.md
copy shared_skills/mytask/SKILL.md             /etc/codex/skills/mytask/SKILL.md
copy shared_skills/sandbox-host-recovery/SKILL.md /etc/codex/skills/sandbox-host-recovery/SKILL.md
copy codex_sandbox_exclusions.rules             /etc/codex/rules/terminal-configs-sandbox-exclusions.rules
run python3 "$TOP_DIR/files/install_scratch_file_management.py"


# Antigravity CLI
copy setup_agy_permissions /usr/local/bin/setup_agy_permissions -m 0755
copy antigravity_user-permissions.json /etc/antigravity-cli/skel/permissions.json -m 0644

[ -s /tmp/antigravity_cli_install.sh ] ||
run curl -o /tmp/antigravity_cli_install.sh \
  -fsSL https://antigravity.google/cli/install.sh
chmod u-s,o+r /tmp/antigravity_cli_install.sh

sed -i /tmp/antigravity_cli_install.sh -e '/BINARY_PATH.*CUSTOM_DIR/s#DIR\".*#DIR\" --skip-aliases --skip-path || true#'

rm -f "/usr/local/bin/agy"
run bash /tmp/antigravity_cli_install.sh --dir /usr/local/bin


# TypeSafe / Jev: shared SDK runtime; plugins and MCP registration are per user.
[ -x /usr/local/lib/jev/bin/python ] ||
run uv venv --python /usr/bin/python3 /usr/local/lib/jev
copy jev_requirements.txt /usr/local/lib/jev/requirements.txt -m 0644
run uv pip install --python /usr/local/lib/jev/bin/python -r /usr/local/lib/jev/requirements.txt
copy jev                        /usr/local/bin/jev
copy jev_context_gate.py         /usr/local/lib/jev/jev_context_gate.py -m 0644
copy install_typesafe_extensions /usr/local/bin/install_typesafe_extensions



# git-delta   ref. https://github.com/dandavison/delta/releases
[ -s /tmp/git-delta.deb ] ||
run curl -o /tmp/git-delta.deb \
  -fsSL https://github.com/dandavison/delta/releases/download/0.18.2/git-delta_0.18.2_amd64.deb
run apt install -y /tmp/git-delta.deb



# markdown-reader (markdown-tui-explorer)   ref. https://github.com/leboiko/markdown-reader/releases
MDR_VER=1.34.70
if [ "$(markdown-reader --version 2>/dev/null)" != "markdown-reader ${MDR_VER}" ]; then
    [ -s /tmp/markdown-reader-${MDR_VER}.tar.gz ] ||
    run curl -o /tmp/markdown-reader-${MDR_VER}.tar.gz \
      -fsSL https://github.com/leboiko/markdown-reader/releases/download/v${MDR_VER}/markdown-reader-x86_64-unknown-linux-gnu.tar.gz
    run tar -xzf /tmp/markdown-reader-${MDR_VER}.tar.gz -C /tmp
    run install -m 0755 /tmp/markdown-reader-${MDR_VER}-x86_64-unknown-linux-gnu/markdown-reader /usr/local/bin/markdown-reader
fi


# Node.js 26+ official binaries link libatomic.so.1 dynamically (nodejs/node#60790)
run apt install -y --no-install-recommends libatomic1



# Per-user settings
copy nodejs_clean_installer         /usr/local/bin/nodejs_clean_installer
copy setup_user_environment         /usr/local/bin/setup_user_environment
copy install_claude_extensions      /usr/local/bin/install_claude_extensions
copy claude_user_hooks              /usr/local/bin/claude_user_hooks
copy claude_rag_memory_builder      /usr/local/bin/claude_rag_memory_builder
copy claude_memory_sync             /usr/local/bin/claude_memory_sync
copy claude_memory_surface_analyzer /usr/local/bin/claude_memory_surface_analyzer
copy claude_unverified_claims       /usr/local/bin/claude_unverified_claims
copy toolbox_bigquery_mcp           /usr/local/bin/toolbox_bigquery_mcp
copy chrome_devtools_mcp            /usr/local/bin/chrome_devtools_mcp
copy codex_prune_user_mcp           /usr/local/bin/codex_prune_user_mcp
copy claude_court_guard             /usr/local/bin/claude_court_guard
copy claude_hook_bundle             /usr/local/bin/claude_hook_bundle
copy shared_cli/mytask             /usr/local/bin/mytask
run rm -f /usr/local/bin/claude_mytask_mcp
copy agent_coord                    /usr/local/bin/agent_coord
copy_tree shared_plugins             /usr/local/share/agent_plugins/
copy claude_lang_lint               /usr/local/bin/claude_lang_lint
copy codex_task_sentinel            /usr/local/bin/codex_task_sentinel
copy bg_watch                       /usr/local/bin/bg_watch
copy codex_order_lint               /usr/local/bin/codex_order_lint
copy codex_broker_reap              /usr/local/bin/codex_broker_reap
copy claude_keepawake               /usr/local/bin/claude_keepawake

# Remove the pre-rename commands so an upgraded host keeps one implementation
run rm -f /usr/local/bin/claude_codex_watch /usr/local/bin/claude_memory_rag_builder /usr/local/bin/claude_user_settings

# Initialize our RAG memory
run claude_rag_memory_builder /var/lib/claude-rag-memory

# Self-heal shared clone perms broken by root-run git ops (only root can chmod files of any owner)
if [ -d /var/lib/claude-rag-memory/claude-lessons-learned/.git ]; then
    run chmod -R a+rwX /var/lib/claude-rag-memory/claude-lessons-learned
    run chmod 0755 /var/lib/claude-rag-memory/claude-lessons-learned
fi



echo -e "${COLOR_GREEN}"
echo "----------------------------------------------------------------------------------------------------------------"
echo "        Setup the user environment: root"
echo "----------------------------------------------------------------------------------------------------------------"
echo -e "${COLOR_CLEAR}"

run sed -i ~/.bashrc \
    -e '/export\ LS_OPTIONS/s/^\ *#*\ *//' \
    -e 's/xterm-color[^\)]*/xterm-color\|\*-256color/' \
    -e '/eval\ \"\`dircolor/s/^\ *#*\ *//' \
    -e '/share_ssh_x11forwarding/d'

run setup_user_environment

copy share_ssh_x11forwarding        ~/.share_ssh_x11forwarding
run echo "~/.share_ssh_x11forwarding" '>>' ~/.bashrc



LOGIN_USER="$(logname 2>/dev/null)"
[ -n "$LOGIN_USER" ] || LOGIN_USER="$SUDO_USER"     # Alternative way to find the name

if [ -n "$LOGIN_USER" ]; then
    echo -e "${COLOR_GREEN}"
    echo "----------------------------------------------------------------------------------------------------------------"
    echo "        Setup the user environment: ${LOGIN_USER}"
    echo "----------------------------------------------------------------------------------------------------------------"
    echo -e "${COLOR_CLEAR}"

    run sudo -i -u $LOGIN_USER setup_user_environment
fi



echo -e "${COLOR_GREEN}"
echo '----------------------------------------------------------------------------------------------------------------'
echo '        WSL2 specific tweaking'
echo '----------------------------------------------------------------------------------------------------------------'
echo -e "${COLOR_CLEAR}"

# Resolve mDNS .local addresses by Windows host's DNS
# Note that this is required for networkingMode=NAT
NSSWITCH="/etc/nsswitch.conf"
[ -s "${NSSWITCH}.org" ] ||
run install "${NSSWITCH}" "${NSSWITCH}.org"

run "sed -i -e '/^hosts:/s/mdns4_minimal .*dns/dns mdns4_minimal/' $NSSWITCH"


# Set the hostname and enable systemd
cat > /etc/wsl.conf <<EOF
# See Also:
#  https://learn.microsoft.com/en-us/windows/wsl/wsl-config
#  On Windows, %UserProfile%\.wslconfig

[boot]
systemd = true

[network]
hostname = ubuntu2404-wsl
EOF

# Without this, WSL logs in as root whenever the Windows-side DefaultUid is unset
if [ -n "$LOGIN_USER" ]; then
    cat >> /etc/wsl.conf <<EOF

[user]
default = ${LOGIN_USER}
EOF
fi

echo ''
echo "*** $(basename "$0") finished: every step completed ***"
echo '*** Please execute "wsl -t <this-machine>" on Windows to reflect /etc/wsl.conf ***'
echo ''

# END
