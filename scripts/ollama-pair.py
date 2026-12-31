"""Debian/Ubuntu: install one restricted authorized key. No changes to sshd or existing login accounts."""

import base64
import grp
import os
import pwd
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HOME = Path("/var/lib/groupguard-link")
USER = "gg-ollama"
MARK = "GroupGuard Ollama transport"
BRIDGE = HOME / "bridge.py"


def key(value):
    fields = value.split()
    if len(fields) < 2 or fields[0] != "ssh-ed25519":
        raise ValueError
    raw = base64.b64decode(fields[1], validate=True)
    if len(raw) != 51 or not raw.startswith(b"\0\0\0\x0bssh-ed25519\0\0\0\x20"):
        raise ValueError
    return "ssh-ed25519 " + fields[1]


def write(path, data, mode):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        out.write(data)
        os.fchmod(out.fileno(), mode)
    os.replace(out.name, path)


def account(create):
    try:
        acct = pwd.getpwnam(USER)
    except KeyError:
        if not create:
            raise ValueError
        subprocess.run(
            [
                "/usr/sbin/useradd",
                "--system",
                "--no-create-home",
                "--home-dir",
                str(HOME),
                "--shell",
                "/bin/sh",
                "--comment",
                MARK,
                USER,
            ],
            check=True,
        )
        acct = pwd.getpwnam(USER)
    if (
        acct.pw_uid == 0
        or acct.pw_dir != str(HOME)
        or acct.pw_gecos != MARK
        or acct.pw_shell != "/bin/sh"
    ):
        raise ValueError
    return acct


def directory(path, owner=0, mode=0o755):
    path.mkdir(exist_ok=True)
    metadata = path.lstat()
    if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid not in (0, owner):
        raise ValueError
    path.chmod(mode)
    os.chown(path, owner, 0)


def inspect_link():
    """Read-only inventory. Never follow links or assume the name alone proves ownership."""
    try:
        pwd.getpwnam(USER)
    except KeyError:
        acct = None
    else:
        acct = account(False)
        if any(p.pw_uid == acct.pw_uid and p.pw_name != USER for p in pwd.getpwall()):
            raise ValueError
        try:
            group = grp.getgrnam(USER)
        except KeyError:
            pass  # Some hosts use a shared primary group for system accounts.
        else:
            if (group.gr_gid != acct.pw_gid or set(group.gr_mem) - {USER}
                or any(p.pw_gid == group.gr_gid and p.pw_name != USER for p in pwd.getpwall())
            ):
                raise ValueError
    # is_mount() alone misses bind mounts on the same filesystem.
    for entry in Path("/proc/self/mountinfo").read_text(errors="replace").splitlines():
        mount = entry.split()[4]
        if mount == str(HOME) or mount.startswith(str(HOME) + "/"):
            raise ValueError
    uid = acct.pw_uid if acct else 0
    ssh, run = HOME / ".ssh", HOME / "run"
    keys = ssh / "authorized_keys"
    files = {BRIDGE: 0, keys: 0, run / "session.lock": uid, run / "model.sock": uid}
    dirs = {HOME: 0, ssh: 0, run: uid}
    size = 0
    for folder, owner in dirs.items():
        try:
            meta = folder.lstat()
        except FileNotFoundError:
            continue
        if (not stat.S_ISDIR(meta.st_mode) or meta.st_uid not in (0, owner)
                or meta.st_mode & 0o022):
            raise ValueError
        for path in folder.iterdir():
            if path in dirs:
                continue
            if path not in files:
                raise ValueError
            meta = path.lstat()
            check = stat.S_ISSOCK if path.name == "model.sock" else stat.S_ISREG
            if (not check(meta.st_mode) or meta.st_uid != files[path]
                    or meta.st_nlink != 1):
                raise ValueError
            size += meta.st_size
            if path == keys and meta.st_size:
                if meta.st_size > 512:
                    raise ValueError
                line = path.read_text()
                prefix = f'restrict,command="/usr/bin/python3 -I {BRIDGE}" '
                if not line.startswith(prefix) or line != prefix + key(line[len(prefix):]) + "\n":
                    raise ValueError
            if path == BRIDGE:
                with path.open("rb") as f:
                    if not f.read(128).startswith(b'"""Forced OpenSSH command for one local, sequential model channel.'):
                        raise ValueError
    return acct, size


def stop_bridge(uid):
    # Only the forced Python command. sshd will close this session on EOF.
    expected = b"/usr/bin/python3\0-I\0" + os.fsencode(BRIDGE) + b"\0"
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            if proc.stat().st_uid != uid:
                continue
            pid = int(proc.name)
            if hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"):
                fd = os.pidfd_open(pid)
                try:
                    if proc.stat().st_uid == uid and (proc / "cmdline").read_bytes() == expected:
                        signal.pidfd_send_signal(fd, signal.SIGTERM)
                finally:
                    os.close(fd)
            elif (proc / "cmdline").read_bytes() == expected:
                os.kill(pid, signal.SIGTERM)
        except (ProcessLookupError, FileNotFoundError):
            continue
    # Allow the login manager to finish the dedicated user session.
    for _ in range(150):
        for proc in Path("/proc").glob("[0-9]*"):
            try:
                if proc.stat().st_uid == uid and (proc / "cmdline").read_bytes():
                    break
            except (ProcessLookupError, FileNotFoundError):
                continue
        else:
            return
        time.sleep(0.1)
    sys.exit("专用账号仍有进程，未强制结束。请先关闭 Windows 连接并检查专用账号，再重新卸载。")


def uninstall(preview):
    acct, size = inspect_link()
    if preview:
        print(f"专用账号 {USER}（{'已核对' if acct else '不存在'}），目录 {HOME}，文件合计 {size} 字节。")
        return
    ssh, run = HOME / ".ssh", HOME / "run"
    (ssh / "authorized_keys").unlink(missing_ok=True)
    if acct:
        stop_bridge(acct.pw_uid)
        if run.exists():
            os.chown(run, 0, 0)
    # Check again after the writer has exited. Do not recurse, even on a partial install.
    if inspect_link()[0] != acct:
        raise ValueError
    for file in (run / "model.sock", run / "session.lock", BRIDGE):
        file.unlink(missing_ok=True)
    for folder in (run, ssh, HOME):
        if folder.exists():
            folder.rmdir()
    if acct:
        if account(False) != acct:
            raise ValueError
        subprocess.run(["/usr/sbin/userdel", USER], check=True)
        # userdel normally removes the private group on Debian. Only remove a
        # surviving group if the exact, previously verified GID is now unused.
        try:
            group = grp.getgrnam(USER)
        except KeyError:
            pass
        else:
            if (group.gr_gid != acct.pw_gid or group.gr_mem
                    or any(p.pw_gid == group.gr_gid for p in pwd.getpwall())):
                raise ValueError
            subprocess.run(["/usr/sbin/groupdel", USER], check=True)
    if inspect_link()[0] or HOME.exists():
        raise ValueError
    print("已核对专用账号和隧道目录均不存在。")


def filter_routes(action):
    """Handle the manager's literal .env syntax. Do not source it or print secrets."""
    lines = sys.stdin.buffer.read().splitlines(keepends=True)
    values = {}
    for line in lines:
        if re.match(rb"\s*(?:export\s+)?GROUPGUARD_OLLAMA(?:_SSH)?(?:\s|=|$)", line):
            field, sep, value = line.rstrip(b"\r\n").partition(b"=")
            if (not sep or field not in (b"GROUPGUARD_OLLAMA", b"GROUPGUARD_OLLAMA_SSH")
                    or field in values or not re.fullmatch(rb"[A-Za-z0-9.:,/_-]*", value)):
                raise ValueError
            values[field] = value
    active = values.get(b"GROUPGUARD_OLLAMA", b"").split(b",")[0] == b"ssh"
    saved = values.get(b"GROUPGUARD_OLLAMA_SSH")
    if action == "routes":
        print("default" if active else "saved" if saved else "clean")
        return
    others = any(re.match(rb"GROUPGUARD_OLLAMA_(?:TAILSCALE|WG|HTTPS)=[^\r\n]+", line) for line in lines)
    for line in lines:
        if line.startswith(b"GROUPGUARD_OLLAMA_SSH="):
            continue
        if active and line.startswith(b"GROUPGUARD_OLLAMA="):
            line = b"GROUPGUARD_OLLAMA=" + (b"fixed" if others else b"") + b"\n"
        sys.stdout.buffer.write(line)


def main(action):
    if action in ("routes", "filter"):
        return filter_routes(action)
    if os.getuid() != 0:
        raise ValueError
    if action in ("preview", "uninstall"):
        return uninstall(action == "preview")
    if action not in ("pair", "revoke"):
        raise ValueError
    if action == "pair":
        client = key(sys.stdin.readline(512))
        host = key(Path("/etc/ssh/ssh_host_ed25519_key.pub").read_text())
        source = Path(__file__).with_name("ollama-bridge.py").read_bytes()
    directory(HOME)
    directory(HOME / ".ssh")
    acct = account(action == "pair")
    keys = HOME / ".ssh" / "authorized_keys"
    if action == "revoke":
        write(keys, b"", 0o644)
        subprocess.run(["/usr/bin/pkill", "-u", USER, "-f", str(BRIDGE)], check=False)
        print("已撤销隧道公钥并停止专用通道。")
        return
    directory(HOME / "run", acct.pw_uid, 0o711)
    write(BRIDGE, source, 0o644)
    entry = f'restrict,command="/usr/bin/python3 -I {BRIDGE}" {client}\n'.encode()
    if keys.exists() and keys.read_bytes() not in (entry, b""):
        sys.exit("已有另一台电脑配对。要更换请先运行 gg ollama revoke。")
    write(keys, entry, 0o644)
    print("请复制下一行服务器公钥到 Windows 窗口，等待连接成功后，再运行 gg ollama ssh")
    print(host)


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except (OSError, subprocess.CalledProcessError, IndexError, ValueError):
        if sys.argv[1:2] in (["filter"], ["routes"]):
            sys.exit("线路配置格式不支持或有重复字段，已停止。")
        if sys.argv[1:2] in (["preview"], ["uninstall"]):
            sys.exit("卸载未完成。请核对专用账号、目录权限、公钥、挂载和未知文件，排除冲突后重试。")
        sys.exit("配对失败。请核对 Ed25519 公钥、系统 SSH 服务、专用账号及目录权限。")
