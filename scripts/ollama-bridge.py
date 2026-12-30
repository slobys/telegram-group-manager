"""Forced OpenSSH command for one local, sequential model channel. Linux only."""

import fcntl
import json
import os
import select
import socket
import stat
import struct
import sys
from pathlib import Path

HOME = Path("/var/lib/groupguard-link")
LIMIT = 1_048_576


def relay(peer, reader, writer):
    peer.settimeout(175)
    with peer.makefile("rb") as inbound:
        line = inbound.readline(LIMIT + 1)
    if len(line) > LIMIT or not line.endswith(b"\n"):
        return
    try:
        request = json.loads(line)
        if request == {"path": "ping", "body": {}}:
            writer.write(b'{"ping":1}\n')
            writer.flush()
            if not select.select([reader], [], [], 15)[0] or reader.readline(8) != b"pong\n":
                raise EOFError
            peer.sendall(b'{"pong":1}\n')
            return
        if request["path"] not in ("/api/show", "/api/chat") or not isinstance(request["body"], dict):
            return
    except (KeyError, TypeError, ValueError, RecursionError):
        return
    writer.write(line)
    writer.flush()
    if not select.select([reader], [], [], 170)[0]:
        raise TimeoutError
    answer = reader.readline(LIMIT + 1)
    if len(answer) > LIMIT or not answer.endswith(b"\n"):
        raise EOFError
    peer.sendall(answer)


def serve(folder, reader, writer):
    os.umask(0o077)
    path = folder / "model.sock"
    with (folder / "session.lock").open("a") as lock, socket.socket(socket.AF_UNIX) as listener:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if path.is_socket():
            if path.lstat().st_uid != os.getuid() or not stat.S_ISSOCK(path.lstat().st_mode):
                raise PermissionError
            path.unlink()  # stale socket from a disconnected transport, under exclusive lock
        listener.bind(str(path))
        # Debian Docker runs the bot as uid 10001. Authenticate the kernel peer
        # before reading any request, without granting access to a host group.
        path.chmod(0o666)
        listener.listen(4)
        writer.write(b'{"ready":1}\n')
        writer.flush()
        while True:
            ready = select.select([listener, reader], [], [], 25)[0]
            if reader in ready:
                return
            if not ready:
                writer.write(b'{"ping":1}\n')
                writer.flush()
                if not select.select([reader], [], [], 35)[0] or reader.readline(8) != b"pong\n":
                    return
                continue
            with listener.accept()[0] as peer:
                _, uid, _ = struct.unpack(
                    "3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
                )
                if uid not in (10001, os.getuid()):
                    continue
                try:
                    relay(peer, reader, writer)
                except (BrokenPipeError, ConnectionResetError):
                    return


if __name__ == "__main__":
    try:
        serve(HOME / "run", sys.stdin.buffer, sys.stdout.buffer)
    except (OSError, EOFError):
        sys.exit(1)
