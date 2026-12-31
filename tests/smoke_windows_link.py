"""Windows-only, offline SSH client + stub Ollama test. Run with uv run --with paramiko==4.0.0."""

import base64
import io
import json
import os
import socket
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import paramiko
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
)

ROOT = Path(__file__).resolve().parents[1]


def identity():
    data = Ed25519PrivateKey.generate().private_bytes(
        Encoding.PEM, PrivateFormat.OpenSSH, NoEncryption()
    )
    return data, paramiko.Ed25519Key.from_private_key(io.StringIO(data.decode()))


class Demo(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        assert self.path == "/api/tags"
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"models":[{"name":"local"}]}')

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert body["model"] == "local"
        if self.path == "/api/show":
            value = {"capabilities": ["completion", "vision"], "sensitive": "omit"}
        elif self.path == "/api/chat":
            assert body["keep_alive"] == "15m" and body["messages"][1]["content"] == "你好"
            assert "tools" not in body
            value = {"done": True, "message": {"content": "测试成功"}}
        else:
            raise AssertionError
        encoded = json.dumps(value, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


class Pair(paramiko.ServerInterface):
    def __init__(self, expected):
        self.expected = expected
        self.started = threading.Event()

    def check_auth_publickey(self, username, key):
        if key == self.expected and username == "gg-ollama":
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def get_allowed_auths(self, username):
        return "publickey"

    def check_channel_request(self, kind, chanid):
        return (
            paramiko.OPEN_SUCCEEDED
            if kind == "session"
            else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED
        )

    def check_channel_exec_request(self, channel, command):
        self.started.set()
        return command == b"groupguard"


def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Demo)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory(prefix="GroupGuard SSH ") as work, socket.socket() as listener:
        hostkey = identity()[1]
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        listener.listen(1)
        listener.settimeout(20)
        # Run first-use setup in an isolated profile, simulating user input and OS startup hooks.
        setup = r"""
$ErrorActionPreference='Stop'
$env:LOCALAPPDATA=$env:TEST_ROOT
$path=(Resolve-Path 'docs/public/GroupGuard-Link.cmd').Path
$s=[IO.File]::ReadAllText($path)
$program=$s.Substring($s.IndexOf('# GroupGuard Link for Windows')).Replace('127.0.0.1:11434','127.0.0.1:PORT')
$hooks=@'
$startupKey=Join-Path $env:TEST_ROOT "unused-test-run-key"
$answers=New-Object Collections.Queue
foreach($v in @('127.0.0.1',$env:SSH_PORT,'',$env:HOST_PUBLIC,'n')){$answers.Enqueue($v)}
function Read-Host {return $answers.Dequeue()}
function Start-LinkWorker {if($answers.Count){throw 'incomplete setup'}}
function New-ItemProperty {throw 'unexpected registry write'}
function Remove-ItemProperty {}
'@
$program=$program.Insert($program.IndexOf("if("+[char]36+"Mode -eq 'SelfTest')"),$hooks+[Environment]::NewLine)
& ([scriptblock]::Create($program)) -Launcher $path
""".replace(":PORT", ":" + str(server.server_port))
        pin = "ssh-ed25519 " + hostkey.get_base64()
        result = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-EncodedCommand",
                base64.b64encode(setup.encode("utf-16le")).decode(),
            ],
            env=dict(os.environ, TEST_ROOT=work, SSH_PORT=str(port), HOST_PUBLIC=pin),
            cwd=ROOT,
            check=False,
            capture_output=True,
            timeout=25,
        )
        assert result.returncode == 0, result.stderr.decode(errors="replace")[-1500:]
        work = Path(work) / "GroupGuardLink"
        assert (work / "known_hosts").read_text().strip() == f"[127.0.0.1]:{port} {pin}"
        assert json.loads((work / "link.json").read_text())["model"] == "local"
        assert (work / "GroupGuard-Link.ps1").read_text("utf-8-sig").startswith("# GroupGuard")
        public = paramiko.Ed25519Key(
            data=base64.b64decode((work / "id_ed25519.pub").read_text().split()[1])
        )
        print("first-run setup OK", flush=True)
        ps = r"""
$program=[IO.File]::ReadAllText((Join-Path $env:TEST_LINK_HOME 'GroupGuard-Link.ps1')).Replace('127.0.0.1:11434','127.0.0.1:PORT')
. ([scriptblock]::Create($program)) -Mode SelfTest
$folder=$env:TEST_LINK_HOME
$key=Join-Path $folder 'id_ed25519'
$pins=Join-Path $folder 'known_hosts'
$statusFile=Join-Path $folder 'test.txt'
$result=Start-LinkChannel @{server='127.0.0.1';port=SSHPORT;model='local'}
if($result -ne $env:TEST_RESULT){throw "unexpected tunnel result $result"}
""".replace("SSHPORT", str(port)).replace(":PORT", ":" + str(server.server_port))
        command = [
            "powershell.exe",
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-EncodedCommand",
            base64.b64encode(ps.encode("utf-16le")).decode(),
        ]
        for attempt in ("first", "reconnect", "pin"):
            expected = "pin" if attempt == "pin" else "retry"
            process = subprocess.Popen(
                command,
                cwd=ROOT,
                env={**os.environ, "TEST_LINK_HOME": str(work), "TEST_RESULT": expected},
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            try:
                ssh = paramiko.Transport(listener.accept()[0])
                ssh.add_server_key(hostkey if attempt != "pin" else identity()[1])
                auth = Pair(public)
                try:
                    ssh.start_server(server=auth)
                    channel = ssh.accept(8)
                    if attempt == "pin":
                        assert channel is None
                    else:
                        assert channel and auth.started.wait(3), "SSH session unavailable"
                        channel.settimeout(8)
                        reader = channel.makefile("rb")

                        def ask(value, channel=channel, reader=reader):
                            channel.sendall(json.dumps(value, ensure_ascii=False).encode() + b"\n")
                            return reader.readline().strip()

                        channel.sendall(b'{"ready":1}\n')
                        assert ask({"ping": 1}) == b"pong"
                        show = {"path": "/api/show", "body": {"model": "local"}}
                        assert json.loads(ask(show)) == {"capabilities": ["completion", "vision"]}
                        body = {
                            "model": "local",
                            "messages": [
                                {"role": "system", "content": "safe"},
                                {"role": "user", "content": "你好"},
                            ],
                            "format": {"type": "object"},
                            "stream": False,
                        }
                        reply = json.loads(ask({"path": "/api/chat", "body": body}))
                        assert reply["message"]["content"] == "测试成功", reply
                        for bad in (
                            {"path": "/api/pull", "body": body},
                            {"path": "/api/chat", "body": dict(body, model="other")},
                            {"path": "/api/chat", "body": dict(body, tools=[{}])},
                        ):
                            assert "error" in json.loads(ask(bad))
                        channel.send_exit_status(0)
                        channel.close()
                except (EOFError, ConnectionResetError, paramiko.SSHException):
                    if attempt != "pin":
                        raise
                finally:
                    ssh.close()
            finally:
                try:
                    _out, err = process.communicate(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    raise
                if process.returncode:
                    raise RuntimeError(err.decode(errors="replace")[-1220:])
            print(attempt, "OK", flush=True)
    server.shutdown()
    server.server_close()


if __name__ == "__main__":
    main()
