#!/usr/bin/env bash
# Read-only probe of the facts the Landlock shell design depends on. Changes nothing.
echo "kernel: $(uname -r)"
echo "lsm: $(cat /sys/kernel/security/lsm 2>/dev/null || echo unreadable)"
python3 - <<'EOF'
import ctypes, os
libc = ctypes.CDLL(None, use_errno=True)
r = libc.syscall(444, None, 0, 1)
print("landlock_abi:", r if r >= 0 else f"unavailable ({os.strerror(ctypes.get_errno())})")
EOF
echo "id: $(id)"
ls -l /run/docker.sock /var/run/docker.sock 2>/dev/null | sed 's/^/docker.sock: /'
echo "user bus: $(ls -l "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/bus" 2>/dev/null || echo none)"
echo "ssh-agent: ${SSH_AUTH_SOCK:-none}"
echo "claude: $(claude --version 2>/dev/null || echo not-found)"
echo "bash: $(command -v bash) $(bash --version | head -1)"
echo "SHELL=$SHELL CLAUDE_CODE_SHELL=${CLAUDE_CODE_SHELL:-unset}"
grep -o '"\(CLAUDE_CODE_SHELL[A-Z_]*\|CLAUDE_ENV_FILE\)"' /etc/claude-code/managed-settings.json ~/.claude/settings.json 2>/dev/null
