"""Debian/Ubuntu: install one restricted authorized key. No changes to sshd or existing login accounts."""

import base64
import os
import pwd
import stat
import subprocess
import sys
import tempfile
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


def main(action):
    if os.getuid() != 0 or action not in ("pair", "revoke"):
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
        sys.exit("配对失败。请核对 Ed25519 公钥、系统 SSH 服务、专用账号及目录权限。")
