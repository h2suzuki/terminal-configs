#!/usr/bin/env python3
"""lsh PoC: run a bash command inside a Landlock domain, with a per-call host broker.

  lsh.py -c CMD            run CMD (any bash args are passed through)
  lsh.py explain PROG ARG  print the broker's decision for one argv without running it
  lsh.py trust-git REPO    record REPO's .git config/hooks fingerprint (run outside the sandbox)

Shims named after host programs (git, gh, sudo, ...) send argv, cwd and stdio fds to the broker,
so the host/sandbox decision is taken on the final argv, whatever shell syntax produced it.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
POLICY_PATH = Path(os.environ.get("LSH_POLICY", HERE / "policy.json"))
STATE_DIR = Path(os.environ.get("LSH_STATE", Path.home() / ".local/state/lsh"))

# Landlock constants (uapi/linux/landlock.h)
SYS_CREATE, SYS_ADD, SYS_RESTRICT = 444, 445, 446
FS = {n: 1 << i for i, n in enumerate(
    "EXECUTE WRITE_FILE READ_FILE READ_DIR REMOVE_DIR REMOVE_FILE MAKE_CHAR MAKE_DIR MAKE_REG "
    "MAKE_SOCK MAKE_FIFO MAKE_BLOCK MAKE_SYM REFER TRUNCATE IOCTL_DEV".split())}
FILE_ONLY = FS["EXECUTE"] | FS["WRITE_FILE"] | FS["READ_FILE"] | FS["TRUNCATE"] | FS["IOCTL_DEV"]
READ = FS["EXECUTE"] | FS["READ_FILE"] | FS["READ_DIR"]
WRITE = (FS["WRITE_FILE"] | FS["REMOVE_DIR"] | FS["REMOVE_FILE"] | FS["MAKE_CHAR"] | FS["MAKE_DIR"]
         | FS["MAKE_REG"] | FS["MAKE_SOCK"] | FS["MAKE_FIFO"] | FS["MAKE_SYM"] | FS["REFER"]
         | FS["TRUNCATE"] | FS["IOCTL_DEV"])
libc = ctypes.CDLL(None, use_errno=True)


class RulesetAttr(ctypes.Structure):
    _fields_ = [("fs", ctypes.c_uint64), ("net", ctypes.c_uint64), ("scoped", ctypes.c_uint64)]


class PathBeneath(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("allowed", ctypes.c_uint64), ("fd", ctypes.c_int32)]


def abi() -> int:
    return libc.syscall(SYS_CREATE, None, 0, 1)


def handled_mask(version: int) -> int:
    mask = READ | WRITE
    if version < 2:
        mask &= ~FS["REFER"]
    if version < 3:
        mask &= ~FS["TRUNCATE"]
    if version < 5:
        mask &= ~FS["IOCTL_DEV"]
    return mask


def expand(p: str, ctx: dict) -> str:
    return os.path.abspath(os.path.expanduser(p.format(**ctx)))


def load_policy(ctx: dict) -> dict:
    pol = json.loads(POLICY_PATH.read_text())
    creds = [expand(p, ctx) for p in pol.get("credentials", [])]
    src = pol.get("credentials_from")
    if src and os.path.exists(os.path.expanduser(src)):
        files = json.load(open(os.path.expanduser(src))).get("sandbox", {}).get("credentials", {}).get("files", [])
        creds += [expand(f["path"], ctx) for f in files if f.get("mode") == "deny"]
    pol["credentials"] = sorted(set(creds))
    pol["writable"] = [expand(p, ctx) for p in pol.get("writable", [])]
    pol["rw_devices"] = [expand(p, ctx) for p in pol.get("rw_devices", [])]
    pol["read_roots"] = [expand(p, ctx) for p in pol.get("read_roots", [])]
    return pol


def under(path: str, roots) -> bool:
    return any(path == r or path.startswith(r.rstrip("/") + "/") for r in roots)


def read_grants(denied: list[str]) -> list[tuple[str, int]]:
    """Grant READ on '/' minus each denied path, by granting the siblings along each denied path."""
    denied = [d for d in denied if os.path.lexists(d)]
    if not denied:
        return [("/", READ)]
    ancestors = {"/"}
    for d in denied:
        p = Path(d)
        ancestors.update(str(a) for a in p.parents)
    grants: list[tuple[str, int]] = [(a, FS["READ_DIR"]) for a in sorted(ancestors)]
    for a in sorted(ancestors):
        try:
            names = os.listdir(a)
        except OSError:
            continue
        for n in names:
            child = os.path.join(a, n)
            if child in ancestors or child in denied:
                continue
            grants.append((child, READ))
    return grants


def apply_landlock(pol: dict) -> int:
    version = abi()
    if version < 1:
        raise OSError("Landlock unavailable on this kernel")
    mask = handled_mask(version)
    attr = RulesetAttr(mask, 0, 0)
    size = 8 if version < 4 else (16 if version < 6 else 24)
    rfd = libc.syscall(SYS_CREATE, ctypes.byref(attr), size, 0)
    if rfd < 0:
        raise OSError(ctypes.get_errno(), "landlock_create_ruleset")
    if pol.get("read_roots"):  # allowlist: credentials simply lie outside every granted root
        rules = [(r, READ) for r in pol["read_roots"] + [str(HERE)]]
    else:
        rules = read_grants(pol["credentials"])
    rules += [(w, READ | WRITE) for w in pol["writable"]]
    rules += [(d, READ | FS["WRITE_FILE"] | FS["IOCTL_DEV"]) for d in pol["rw_devices"]]
    added = 0
    for path, access in rules:
        if under(path, pol["credentials"]):
            continue
        try:
            fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
        except OSError:
            continue
        if not os.path.isdir(path):
            access &= FILE_ONLY
        rule = PathBeneath(access & mask, fd)
        if libc.syscall(SYS_ADD, rfd, 1, ctypes.byref(rule), 0) == 0:
            added += 1
        os.close(fd)
    if libc.prctl(38, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "PR_SET_NO_NEW_PRIVS")
    if libc.syscall(SYS_RESTRICT, rfd, 0) != 0:
        raise OSError(ctypes.get_errno(), "landlock_restrict_self")
    os.close(rfd)
    return added


# ---------------- broker policy ----------------

GIT_SAFE_C_KEYS = re.compile(r"^(color\..*|user\.(name|email)|advice\..*|core\.quotepath|log\..*|init\.defaultbranch)$", re.I)
GIT_EXEC_KEYS = re.compile(
    r"^(core\.(hookspath|fsmonitor|sshcommand|pager|editor|askpass|gitproxy)|sequence\.editor|diff\.external|"
    r"(diff|merge|filter)\..*\.(textconv|command|driver|clean|smudge|process)|credential\..*helper|"
    r"gpg\.(.*\.)?program|alias\..*|include(if)?\..*path|uploadpack\..*|remote\..*\.(uploadpack|receivepack))$", re.I)


def git_decision(args: list[str], cwd: str, pol: dict) -> tuple[bool, str, str]:
    """Return (allow, rule, workdir) for `git args` run from cwd."""
    i, workdir = 0, cwd
    while i < len(args) and args[i].startswith("-"):
        a = args[i]
        if a == "-C" and i + 1 < len(args):
            workdir = os.path.normpath(os.path.join(workdir, args[i + 1]))
            i += 2
            continue
        if a == "-c" and i + 1 < len(args):
            key = args[i + 1].split("=", 1)[0]
            if not GIT_SAFE_C_KEYS.match(key):
                return False, f"git.-c: `-c {key}` は host で任意コードを実行できる設定になり得るため拒否（許可: color.* user.name/email 等）", workdir
            i += 2
            continue
        if a.startswith(("--exec-path", "--config-env", "--upload-pack", "--receive-pack")):
            return False, f"git.option: `{a}` は host でのコード実行経路になるため拒否", workdir
        i += 1
    if not under(os.path.realpath(workdir), pol["repo_roots"]):
        return False, f"git.root: 作業ディレクトリ {workdir} は許可された repo（{', '.join(pol['repo_roots'])}）の外", workdir
    sub = args[i:] if i < len(args) else []
    if sub[:1] == ["config"]:
        keys = [s for s in sub[1:] if not s.startswith("-")][:1]
        if keys and GIT_EXEC_KEYS.match(keys[0]) and not any(s in ("--get", "--get-all", "-l", "--list") for s in sub):
            return False, f"git.config: `{keys[0]}` の書き込みは host でのコード実行経路になるため拒否（人間がターミナルで設定する）", workdir
    return True, "git: host で実行（hooks/config 改ざん検査済み）", workdir


def git_fingerprint(workdir: str) -> dict | None:
    out = subprocess.run(["git", "-C", workdir, "rev-parse", "--absolute-git-dir", "--git-common-dir"],
                         capture_output=True, text=True, env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1"})
    if out.returncode:
        return None
    gitdir, common = out.stdout.split()[:2]
    common = os.path.normpath(os.path.join(workdir, common)) if not os.path.isabs(common) else common
    h = hashlib.sha256()
    for f in sorted({os.path.join(gitdir, "config"), os.path.join(common, "config")}):
        if os.path.exists(f):
            h.update(f.encode() + Path(f).read_bytes())
    hooks = os.path.join(common, "hooks")
    live = []
    if os.path.isdir(hooks):
        for n in sorted(os.listdir(hooks)):
            p = os.path.join(hooks, n)
            if not n.endswith(".sample") and os.path.isfile(p):
                live.append(n)
                h.update(n.encode() + Path(p).read_bytes())
    return {"key": common, "digest": h.hexdigest(), "hooks": live}


def git_guard(workdir: str) -> str | None:
    fp = git_fingerprint(workdir)
    if fp is None:
        return None
    store = STATE_DIR / "git-trust.json"
    trust = json.loads(store.read_text()) if store.exists() else {}
    known = trust.get(fp["key"])
    if known is None:
        if fp["hooks"]:
            return (f"git.trust: {fp['key']} に未承認の hook {fp['hooks']} がある。"
                    f"人間が内容を確認し、sandbox の外で `lsh.py trust-git {workdir}` を実行するまで host の git は走らせない")
        trust[fp["key"]] = fp["digest"]
        save_trust(trust)
        return None
    if known != fp["digest"]:
        return (f"git.trust: {fp['key']} の config または hooks が、前回 host の git が走った後に（sandbox 内から）変更された。"
                f"人間が確認し `lsh.py trust-git {workdir}` を実行するまで host の git は走らせない")
    return None


def save_trust(trust: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_DIR / "git-trust.json.tmp"
    tmp.write_text(json.dumps(trust, indent=1))
    os.replace(tmp, STATE_DIR / "git-trust.json")


def refresh_trust(workdir: str) -> None:
    fp = git_fingerprint(workdir)
    if fp:
        store = STATE_DIR / "git-trust.json"
        trust = json.loads(store.read_text()) if store.exists() else {}
        trust[fp["key"]] = fp["digest"]
        save_trust(trust)


def sudo_decision(args: list[str], cwd: str, pol: dict) -> tuple[bool, str, str]:
    a = list(args)
    if a[:2] != ["install", "-D"]:
        return False, "sudo.verb: sudo は `sudo install -D [-m MODE] <repo>/files/SRC DST` の deploy 形だけ host で許可", cwd
    rest = a[2:]
    if rest[:1] == ["-m"]:
        rest = rest[2:]
    if len(rest) != 2:
        return False, "sudo.verb: install の引数は SRC と DST の 2 つだけ", cwd
    src, dst = (os.path.realpath(os.path.join(cwd, p)) for p in rest)
    if not any(src.startswith(os.path.join(r, "files") + "/") for r in pol["repo_roots"]):
        return False, f"sudo.src: {src} は repo の files/ の外", cwd
    if not under(dst, pol["deploy_targets"]):
        return False, f"sudo.dst: {dst} は deploy 先（{', '.join(pol['deploy_targets'])}）の外", cwd
    return True, "sudo: deploy 形として host で実行", cwd


def decide(argv: list[str], cwd: str, pol: dict) -> tuple[bool, str, str]:
    prog, args = os.path.basename(argv[0]), argv[1:]
    if prog not in pol["host_programs"]:
        return False, f"{prog}: host 実行の対象外", cwd
    if prog == "git":
        return git_decision(args, cwd, pol)
    if prog == "sudo":
        return sudo_decision(args, cwd, pol)
    return True, f"{prog}: host で実行", cwd


# ---------------- broker server ----------------

def recv_request(conn: socket.socket):
    data, fds, _, _ = socket.recv_fds(conn, 1 << 16, 3)
    while not data.endswith(b"\n"):
        more = conn.recv(1 << 16)
        if not more:
            break
        data += more
    return json.loads(data), fds


def serve(sock_path: str, pol: dict, stop_fd: int, log: list, ready_fd: int) -> None:
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(sock_path)
    srv.listen(16)
    os.write(ready_fd, b"1")
    real_path = os.pathsep.join(p for p in os.environ.get("PATH", "").split(os.pathsep) if p != pol["_shimdir"])

    def handle(conn: socket.socket) -> None:
        with conn:
            req, fds = recv_request(conn)
            if req.get("op") == "summary":
                conn.sendall((json.dumps(log) + "\n").encode())
                return
            argv, cwd = req["argv"], req["cwd"]
            allow, rule, workdir = decide(argv, cwd, pol)
            prog = os.path.basename(argv[0])
            if allow and prog == "git":
                blocked = git_guard(workdir)
                if blocked:
                    allow, rule = False, blocked
            log.append({"argv": argv[:6], "allow": allow, "rule": rule})
            if not allow:
                os.write(fds[2], f"[lsh] host 実行を拒否: {' '.join(argv)[:120]}\n[lsh] 理由: {rule}\n".encode())
                for fd in fds:  # a held stdio fd keeps the caller's pipe open forever
                    os.close(fd)
                conn.sendall(b'{"exit": 126}\n')
                return
            env = {k: v for k, v in req.get("env", {}).items()}
            env["PATH"] = real_path
            exe = shutil.which(prog, path=real_path)
            p = subprocess.Popen([exe, *argv[1:]], cwd=cwd, env=env,
                                 stdin=fds[0], stdout=fds[1], stderr=fds[2])
            for fd in fds:
                os.close(fd)
            code = p.wait()
            if prog == "git":
                refresh_trust(workdir)
            conn.sendall((json.dumps({"exit": code}) + "\n").encode())

    import select
    while True:
        ready, _, _ = select.select([srv, stop_fd], [], [])
        if stop_fd in ready and os.read(stop_fd, 1) == b"":
            break
        if srv in ready:
            conn, _ = srv.accept()
            threading.Thread(target=handle, args=(conn,), daemon=True).start()


# ---------------- failure attribution ----------------

ERR_LINE = re.compile(r"(Permission denied|Operation not permitted|Read-only file system|Invalid cross-device link)")
PATHISH = re.compile(r"'(/[^']+)'|\"(/[^\"]+)\"|(?<![\w.])(/[\w./@+-]+)")


def attribute(stderr_tail: str, pol: dict) -> list[str]:
    notes, seen = [], set()
    for line in stderr_tail.splitlines():
        m = ERR_LINE.search(line)
        if not m or line.startswith("[lsh]"):
            continue
        if "cross-device" in m.group(1):
            notes.append("[lsh] EXDEV は sandbox の rename 制約（Landlock REFER）: 権限の異なる場所の間の mv は cp と rm に分ける")
            continue
        prog = line.split(":", 1)[0]
        for g in PATHISH.findall(line):
            p = next(x for x in g if x)
            ap = os.path.abspath(p)
            if p == prog or ap in seen:  # "bash: /x: Permission denied" names the program first
                continue
            seen.add(ap)
            if under(ap, pol["credentials"]):
                notes.append(f"[lsh] {ap}: credential 保護で sandbox からは読めない（仕様。迂回しない）")
            elif pol.get("read_roots") and not under(ap, pol["read_roots"] + pol["writable"]):
                notes.append(f"[lsh] {ap}: sandbox の読込範囲外。必要なら policy の read_roots に追加を依頼する")
            elif not under(ap, pol["writable"] + pol["rw_devices"]):
                notes.append(f"[lsh] {ap}: sandbox の書込許可外（読込は可）。書込許可: {', '.join(pol['writable'])}。"
                             f"host の変更が必要なら許可済みの host コマンド（{', '.join(sorted(pol['host_programs']))}）を使う")
    return notes


# ---------------- entry points ----------------

def context() -> dict:
    return {"cwd": os.getcwd(), "home": str(Path.home()), "tmpdir": os.environ.get("TMPDIR", "/tmp")}


def run_shell(bash_args: list[str]) -> int:
    ctx = context()
    pol = load_policy(ctx)
    pol["repo_roots"] = [expand(p, ctx) for p in pol.get("repo_roots", ["{cwd}"])]
    pol["deploy_targets"] = [expand(p, ctx) for p in pol.get("deploy_targets", [])]
    shimdir = str(HERE / "shims")
    pol["_shimdir"] = shimdir
    rundir = tempfile.mkdtemp(prefix="lsh-")
    sock_path = os.path.join(rundir, "broker.sock")
    stop_r, stop_w = os.pipe()
    ready_r, ready_w = os.pipe()
    pid = os.fork()
    if pid == 0:  # broker: stays outside the Landlock domain
        os.close(stop_w)
        os.set_blocking(stop_r, False)
        log: list = []
        serve(sock_path, pol, stop_r, log, ready_w)
        os._exit(0)
    os.close(stop_r)
    os.read(ready_r, 1)  # broker has bound its socket
    apply_landlock(pol)
    env = dict(os.environ, PATH=shimdir + os.pathsep + os.environ.get("PATH", ""),
               LSH_SOCK=sock_path, LSH_ACTIVE="1", LSH_SHIMDIR=shimdir)
    proc = subprocess.Popen([pol.get("bash", "/bin/bash"), *bash_args], env=env, stderr=subprocess.PIPE)
    tail = bytearray()
    for chunk in iter(lambda: proc.stderr.read1(4096), b""):
        sys.stderr.buffer.write(chunk)
        sys.stderr.flush()
        tail = (tail + chunk)[-16384:]
    code = proc.wait()
    summary = broker_summary(sock_path)
    os.close(stop_w)
    os.waitpid(pid, 0)
    notes = attribute(tail.decode(errors="replace"), pol)  # a pipe or `; echo` hides the failing exit code
    hosted = [s for s in summary if s["allow"]]
    if hosted:
        names = sorted({os.path.basename(s["argv"][0]) for s in hosted})
        notes.append(f"[lsh] host で実行: {', '.join(f'{n}×{sum(os.path.basename(s['argv'][0]) == n for s in hosted)}' for n in names)}")
    for n in notes:
        sys.stderr.write(n + "\n")
    shutil.rmtree(rundir, ignore_errors=True)
    return code


def broker_summary(sock_path: str) -> list:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.connect(sock_path)
            s.sendall(b'{"op": "summary"}\n')
            data = b""
            while not data.endswith(b"\n"):
                chunk = s.recv(65536)
                if not chunk:
                    break
                data += chunk
            return json.loads(data or b"[]")
    except OSError:
        return []


def main() -> int:
    args = sys.argv[1:]
    if args[:1] == ["explain"]:
        ctx = context()
        pol = load_policy(ctx)
        pol["repo_roots"] = [expand(p, ctx) for p in pol.get("repo_roots", ["{cwd}"])]
        pol["deploy_targets"] = [expand(p, ctx) for p in pol.get("deploy_targets", [])]
        allow, rule, _ = decide(args[1:], os.getcwd(), pol)
        print(("host" if allow else "sandbox/拒否") + ": " + rule)
        return 0
    if args[:1] == ["trust-git"]:
        if os.environ.get("LSH_ACTIVE"):
            print("trust-git は sandbox の外で人間が実行する", file=sys.stderr)
            return 1
        refresh_trust(os.path.abspath(args[1]))
        return 0
    return run_shell(args)


if __name__ == "__main__":
    sys.exit(main())
