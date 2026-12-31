"""CI only: pair inside a disposable Debian sshd, use the production read-only bot image."""

import subprocess
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOST = r"""
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends openssh-server openssh-client procps python3 && mkdir -p /run/sshd
COPY scripts/ollama-bridge.py scripts/ollama-pair.py /opt/
RUN mkdir -p /root/.ssh && ssh-keygen -A && ssh-keygen -q -t ed25519 -N '' -f /root/demo
CMD ["/usr/sbin/sshd","-D","-e","-o","UsePAM=yes","-o","PasswordAuthentication=no","-o","ListenAddress=127.0.0.1"]
"""
REPLY = r"""
import json,sys
for line in sys.stdin.buffer:
    value=json.loads(line)
    if 'ready' in value:continue
    if 'ping' in value:
        print('pong',flush=True)
        continue
    assert value['body']['model']=='demo'
    if value['path']=='/api/show':
        out={'capabilities':['completion']}
    else:
        assert value['path']=='/api/chat' and value['body']['stream'] is False
        out={'done':True,'message':{'content':'{"text":"OK"}'},'prompt_eval_count':8,'eval_count':1}
    print(json.dumps(out),flush=True)
"""
RUN = r"""
set -eu
python3 -I /opt/ollama-pair.py pair < /root/demo.pub
awk '{print "127.0.0.1 "$1" "$2}' /etc/ssh/ssh_host_ed25519_key.pub > /root/.ssh/known_hosts
# sshd forces the installed bridge regardless of the client command.
mkfifo /tmp/answer
python3 -u /tmp/model.py < /tmp/answer | ssh -T -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes -i /root/demo gg-ollama@127.0.0.1 groupguard > /tmp/answer
"""


UNINSTALL = r"""
set -eu
base=/var/lib/groupguard-link
helper() { python3 -I /opt/ollama-pair.py "$@"; }
helper preview
test -s "$base/.ssh/authorized_keys"
helper uninstall
test ! -e "$base"
if id gg-ollama 2>/dev/null; then exit 1; fi
helper uninstall
test ! -e "$base"
helper pair < /root/demo.pub
test -s "$base/.ssh/authorized_keys"
helper uninstall
test ! -e "$base"
test -s /root/demo
test -s /root/.ssh/known_hosts
test -s /etc/ssh/ssh_host_ed25519_key
/usr/sbin/sshd -t
ssh-keyscan -T 4 -t ed25519 127.0.0.1 | grep -q ssh-ed25519
echo 'REAL OLLAMA UNINSTALL OK: live bridge, user, retry, re-pair, sshd remains available'
"""


def smoke(tag):
    demo = "groupguard-link-" + uuid.uuid4().hex[:12]

    def docker(*args, **kwargs):
        return subprocess.run(["docker", *args], cwd=ROOT, check=True, timeout=180, **kwargs)

    docker("volume", "create", demo)
    try:
        mount = f"{demo}:/var/lib/groupguard-link/run"
        try:
            docker("build", "-t", demo, "-", input=archive())
            # Run the removal test without a mounted directory. The helper refuses foreign mounts.
            docker("run", "-d", "--network=none", "--name", demo, demo)
            docker("exec", "-i", demo, "sh", "-c", "cat >/tmp/model.py", input=REPLY.encode())
            with subprocess.Popen(["docker", "exec", demo, "bash", "-c", RUN]) as client:
                try:
                    docker("exec", demo, "bash", "-ec",
                           "for i in {1..50}; do test -S /var/lib/groupguard-link/run/model.sock && exit 0; sleep 0.2; done; exit 1")
                    docker("exec", demo, "bash", "-c", UNINSTALL)
                    client.wait(timeout=10)
                finally:
                    if client.poll() is None:
                        client.terminate()
            docker("rm", "-f", demo)
            docker("run", "-d", "--network=none", "--name", demo, "-v", mount, demo)
            docker("exec", "-i", demo, "sh", "-c", "cat >/tmp/model.py", input=REPLY.encode())
            with subprocess.Popen(["docker", "exec", demo, "bash", "-c", RUN]) as client:
                try:
                    docker(
                        "exec",
                        demo,
                        "bash",
                        "-ec",
                        "for i in {1..50}; do test -S /var/lib/groupguard-link/run/model.sock && exit 0; sleep 0.2; done; exit 1",
                    )
                    docker(
                        "run",
                        "--rm",
                        "--network=none",
                        "--read-only",
                        "-v",
                        demo + ":/run/groupguard-link:ro",
                        tag,
                        "python",
                        "-m",
                        "app.ai_guard.ollama",
                        "ssh,demo",
                    )
                    docker("exec", demo, "python3", "-I", "/opt/ollama-pair.py", "revoke")
                    client.wait(timeout=10)
                    print(
                        "REAL OLLAMA SSH OK: forced key, Unix peer, heartbeat, bot uid 10001, model probe and revoke"
                    )
                finally:
                    if client.poll() is None:
                        client.terminate()
        finally:
            subprocess.run(["docker", "rm", "-f", demo], check=False)
            subprocess.run(["docker", "image", "rm", demo], check=False)
    finally:
        subprocess.run(["docker", "volume", "rm", demo], check=False)


def archive():
    import io
    import tarfile

    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as tar:
        info = tarfile.TarInfo("Dockerfile")
        info.size = len(HOST.encode())
        tar.addfile(info, io.BytesIO(HOST.encode()))
        for name in ("scripts/ollama-bridge.py", "scripts/ollama-pair.py"):
            tar.add(ROOT / name, arcname=name)
    return stream.getvalue()
