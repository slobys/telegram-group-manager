"""Model transports. SSH carries one bounded JSON line per request, no arbitrary URL or command."""

import json
import socket
import threading
import time
from contextlib import contextmanager
from urllib.parse import urlsplit

import requests

SOCKET_PATH = "/run/groupguard-link/model.sock"
LIMIT = 1_048_576
_state = threading.local()


def tunnel(path, body, timeout):
    if path not in ("ping", "/api/show", "/api/chat"):
        raise ValueError("invalid_route")
    data = (
        json.dumps({"path": path, "body": body}, ensure_ascii=False, separators=(",", ":")).encode()
        + b"\n"
    )
    if len(data) > LIMIT:
        raise ValueError("request_too_large")
    deadline = time.monotonic() + timeout
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
        channel.settimeout(min(5, timeout))
        channel.connect(SOCKET_PATH)
        channel.sendall(data)
        packet = bytearray()
        while len(packet) <= LIMIT:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            channel.settimeout(remaining)
            chunk = channel.recv(32768)
            if not chunk:
                raise OSError("disconnected")
            packet.extend(chunk)
            if b"\n" in chunk:
                break
        if len(packet) > LIMIT or not packet.endswith(b"\n"):
            raise ValueError("invalid_frame")
        result = json.loads(packet)
        if not isinstance(result, dict) or "error" in result:
            raise ValueError("tunnel_unavailable")
        return result


def latency(profile):
    """Run only on an explicit probe. Do not send group data or API credentials."""
    start = time.monotonic()
    if profile.route == "ssh":
        if tunnel("ping", {}, 10) != {"pong": 1}:
            raise ValueError("tunnel_unavailable")
        mode = "SSH RTT"
    else:
        profile.check_destination()
        dest = urlsplit(profile.base_url)
        with socket.create_connection(
            (dest.hostname, dest.port or (443 if dest.scheme == "https" else 80)), 5
        ):
            pass
        mode = "TCP"
    return f"{mode} {round((time.monotonic() - start) * 1000)} ms"


@contextmanager
def session(profile):
    if not profile.route:
        with requests.Session() as client:
            client.trust_env = False
            yield client
        return
    # A worker owns at most one session. Never share cookies or credentials across routes.
    key = (profile.route, profile.base_url)
    client = getattr(_state, "client", None)
    if client is None or _state.key != key:
        if client is not None:
            client.close()
        client = requests.Session()
        client.trust_env = False
        _state.client = client
        _state.key = key
    client.cookies.clear()
    try:
        yield client
    except Exception:
        client.close()
        _state.client = None
        raise
