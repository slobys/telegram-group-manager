"""Isolated transport, route authorization and fail-closed tests."""

import base64
import json
import os
import runpy
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.ai_guard import ollama, providers, transport
from app.ai_guard.config import AIConfig, home_profile
from tests.test_ai_guard import AIGuardFixture

ROOT = Path(__file__).resolve().parents[1]
CID = -1001


class RouteTests(AIGuardFixture):
    def setUp(self):
        super().setUp()
        self.ai = self.bot.ai
        self.ai.config.profiles.update(
            home=home_profile("ssh,m,vision"),
            **{"home-tailscale": home_profile("100.88.0.9,m", "home-tailscale")},
        )
        self.changes(profile="home", qa=True, digest=True)

    def test_switch_confirmed_per_group_invalidates_previous_jobs(self):
        self.group("/ask hello?")
        self.group("暂存本群消息", mid=9)
        old = self.ai.repo.config(CID)
        self.assertTrue(self.ai.assistant.history)
        body, keyboard = self.bot.ai_ui.page(1, CID, "routes")
        self.assertIn("SSH", body)
        self.assertNotIn("100.88", str(keyboard) + body)
        data = next(b["callback_data"] for row in keyboard for b in row if "Tailscale" in b["text"])

        def click(data):
            self.bot.handle_update(
                {
                    "callback_query": {
                        "id": "q",
                        "data": data,
                        "from": {"id": 1},
                        "message": {"message_id": 42, "chat": {"id": 1, "type": "private"}},
                    }
                }
            )

        click(data)
        self.assertEqual(old, self.ai.repo.config(CID))
        draft = self.bot.ai_ui.drafts[1]
        click(f"ag:{CID}:confirm:" + draft["nonce"])
        now = self.ai.repo.config(CID)
        self.assertEqual("home-tailscale", now["profile"])
        self.assertTrue(now["qa"] and now["digest"])
        self.assertFalse(self.ai.assistant.history)
        self.assertEqual("default", self.ai.repo.config(-1002)["profile"])
        with patch.object(self.ai.assistant, "execute") as worker:
            self.drain()
            worker.assert_not_called()

    def test_shared_concurrency_and_quota(self):
        profiles = self.ai.config.profiles
        self.ai.flights["test"] = {"profile": profiles["home"], "kind": "model"}
        self.assertFalse(self.ai._slots(profiles["home-tailscale"]))
        self.ai.flights.clear()
        self.assertTrue(self.ai.repo.reserve("first", CID, profiles["home"], 490000, 500000))
        self.assertFalse(
            self.ai.repo.reserve("second", -1002, profiles["home-tailscale"], 10001, 500000)
        )

    def test_route_disabled_with_owner_revocation(self):
        self.store.db.execute("UPDATE bot_access SET models=0 WHERE chat_id=?", (CID,))
        data = self.ai.control(1, CID, "status")["data"]
        self.assertFalse(data["profiles"])
        with self.assertRaisesRegex(ValueError, "model_access_denied"):
            self.ai.control(
                1,
                CID,
                "configure",
                {"revision": data["config"]["revision"], "changes": {"profile": "home-tailscale"}},
            )
        self.assertNotIn("Tailscale", str(self.bot.ai_ui.page(1, CID, "routes")))


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux service account")
class LinkRemovalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "link"
        self.home.mkdir()
        self.bridge = self.home / "bridge.py"
        self.bridge.write_bytes((ROOT / "scripts/ollama-bridge.py").read_bytes())
        self.keys = self.home / ".ssh" / "authorized_keys"
        self.keys.parent.mkdir()
        blob = base64.b64encode(b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + bytes(32)).decode()
        self.keys.write_text(f'restrict,command="/usr/bin/python3 -I {self.bridge}" ssh-ed25519 {blob}\n')
        self.run_dir = self.home / "run"
        self.run_dir.mkdir()
        (self.run_dir / "session.lock").touch()
        self.api = runpy.run_path(str(ROOT / "scripts/ollama-pair.py"))["uninstall"].__globals__
        self.acct = SimpleNamespace(pw_uid=990, pw_gid=990, pw_name="gg-ollama",
                                    pw_gecos=self.api["MARK"], pw_dir=str(self.home), pw_shell="/bin/sh")
        self.api.update(HOME=self.home, BRIDGE=self.bridge)
        self.api["pwd"] = SimpleNamespace(getpwnam=self.lookup, getpwall=lambda: [self.acct])
        self.api["grp"] = SimpleNamespace(getgrnam=lambda _: SimpleNamespace(gr_gid=990, gr_mem=[]))
        self.api["stop_bridge"] = lambda uid: self.assertEqual(uid, 990)
        self.api["subprocess"] = SimpleNamespace(run=self.userdel)
        self.api["os"] = SimpleNamespace(chown=lambda p, *args: self.assertEqual(p, self.run_dir))
        original = Path.lstat

        def fake_owner(path):
            meta = original(path)
            if path == self.home or self.home in path.parents:
                return SimpleNamespace(st_uid=990 if path.parent == self.run_dir else 0,
                                       st_mode=meta.st_mode, st_nlink=meta.st_nlink, st_size=meta.st_size)
            return meta

        self.enterContext(patch.object(Path, "lstat", fake_owner))

    def lookup(self, name):
        self.assertEqual(name, "gg-ollama")
        if self.acct is None:
            raise KeyError
        return self.acct

    def userdel(self, args, check):
        self.assertEqual(args, ["/usr/sbin/userdel", "gg-ollama"])
        self.assertTrue(check)
        self.acct = None
        self.api["grp"].getgrnam = self.lookup

    def test_remove_and_retry(self):
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(self.run_dir / "model.sock"))
        self.api["uninstall"](True)
        self.assertTrue(self.keys.is_file())
        self.api["uninstall"](False)
        self.assertIsNone(self.acct)
        self.assertFalse(self.home.exists())
        self.api["uninstall"](False)
        self.assertFalse(self.home.exists())

    def test_foreign_account_or_authorization(self):
        self.acct.pw_gecos = "Other"
        with self.assertRaises(ValueError):
            self.api["uninstall"](False)
        self.assertTrue(self.keys.exists())
        self.acct.pw_gecos = self.api["MARK"]
        self.keys.write_text(self.keys.read_text() + "another key\n")
        with self.assertRaises(ValueError):
            self.api["uninstall"](False)
        self.assertIn("another key", self.keys.read_text())

    def test_link_unknown_files_and_bind_mount(self):
        outside = self.home.parent / "outside"
        outside.write_text("keep")
        foreign = self.run_dir / "foreign"
        foreign.touch()
        with self.assertRaises(ValueError):
            self.api["uninstall"](False)
        self.assertTrue(foreign.exists())
        foreign.unlink()
        self.bridge.unlink()
        self.bridge.symlink_to(outside)
        with self.assertRaises(ValueError):
            self.api["uninstall"](False)
        self.assertTrue(self.keys.exists())
        self.assertEqual(outside.read_text(), "keep")
        with patch.object(Path, "read_text", return_value=f"1 2 3 / {self.run_dir} rw - ext4 /dev/fake"):
            with self.assertRaises(ValueError):
                self.api["inspect_link"]()


class TransportTests(unittest.TestCase):
    def test_profiles_and_disabled(self):
        routes = {
            "GROUPGUARD_OLLAMA": "ssh,m",
            "GROUPGUARD_OLLAMA_SSH": "ssh,m",
            "GROUPGUARD_OLLAMA_HTTPS": "https://model.example:8443,m",
            "GROUPGUARD_OLLAMA_WG": "wg:10.9.0.3,m",
            "GROUPGUARD_OLLAMA_TAILSCALE": "100.77.2.3,m",
            "GROUPGUARD_OLLAMA_KEY": "secret",
        }
        with patch.dict(os.environ, routes, clear=True):
            config = AIConfig.load()
            self.assertEqual(
                set(config.profiles), {"home", "home-ssh", "home-wg", "home-tailscale", "home-https"}
            )
            self.assertNotIn("secret", str(config.profiles["home-https"].public()))
            del os.environ["GROUPGUARD_OLLAMA_SSH"]
            os.environ["GROUPGUARD_OLLAMA"] = "fixed"
            self.assertEqual(set(AIConfig.load().profiles), {"home-https", "home-tailscale", "home-wg"})
            os.environ["GROUPGUARD_OLLAMA"] = ""
            self.assertFalse(AIConfig.load().profiles)
        for spec in (
            "ssh:22,m",
            "ssh,cloud",
            "wg:8.8.8.8,m",
            "wg:127.0.0.1,m",
            "http://public.test,m",
            "https://user@foo.test,m",
            "https://foo.test/path,m",
            "https://foo.test:0,m",
            "https://127.0.0.1,m",
        ):
            with self.assertRaises(ValueError):
                home_profile(spec)

    def test_pair_accepts_only_one_public_key(self):
        if sys.platform != "linux":
            self.skipTest("Linux host")
        parse = runpy.run_path(str(ROOT / "scripts/ollama-pair.py"))["key"]
        b64 = base64.b64encode(b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + bytes(32)).decode()
        text = "ssh-ed25519 " + b64
        self.assertEqual(parse(text + " ignored"), text)
        for invalid in ("command=bad " + text, "ssh-ed25519 abc", "ssh-rsa " + b64):
            with self.assertRaises(ValueError):
                parse(invalid)

    def test_authenticated_https_rejects_redirects_and_missing_key(self):
        p = home_profile("https://model.example,m")
        captured = []

        @contextmanager
        def session(profile):
            class Client:
                def post(self, url, **kwargs):
                    captured.append((url, kwargs))
                    return self

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    pass

                status_code = 302

            yield Client()

        with (
            patch.object(transport, "session", session),
            patch.object(socket, "getaddrinfo", return_value=[(0, 0, 0, 0, ("8.8.8.8", 443))]),
        ):
            for token, reason in (("", "unconfigured"), ("Z" * 32, "302")):
                with (
                    patch.dict(os.environ, {"GROUPGUARD_OLLAMA_KEY": token}),
                    self.assertRaisesRegex(providers.ProviderError, reason),
                ):
                    ollama.inspect_model(p)
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0][1]["headers"]["Authorization"], "Bearer " + "Z" * 32)
        self.assertFalse(captured[0][1]["allow_redirects"])

    def test_pool_reuse_cookie_clear_and_isolation(self):
        p = home_profile("100.77.2.3,m")
        with transport.session(p) as first:
            first.cookies.set("demo", "cookie")
        with transport.session(p) as second:
            self.assertIs(first, second)
            self.assertFalse(second.cookies or second.trust_env)
        with transport.session(home_profile("wg:10.1.1.1,m")) as third:
            self.assertIsNot(first, third)

    @unittest.skipUnless(sys.platform == "linux", "Requires Linux peer credentials")
    def test_live_unix_bridge_heartbeat_and_model_probe(self):
        script = ROOT / "scripts/ollama-bridge.py"
        with tempfile.TemporaryDirectory(dir="/tmp") as folder:
            path = Path(folder) / "model.sock"
            code = "import runpy,sys,pathlib; runpy.run_path(sys.argv[1])['serve'](pathlib.Path(sys.argv[2]),sys.stdin.buffer,sys.stdout.buffer)"
            for attempt in range(2):
                with subprocess.Popen(
                    [sys.executable, "-B", "-c", code, str(script), folder],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                ) as child:
                    try:
                        self.assertEqual(json.loads(child.stdout.readline()), {"ready": 1})
                        received = []

                        def respond(child=child, received=received):
                            for reply in (
                                b"pong",
                                b'{"capabilities":["vision"]}',
                                json.dumps(
                                    {
                                        "message": {"content": '{"text":"OK"}'},
                                        "done": True,
                                        "eval_duration": 200000000,
                                        "eval_count": 2,
                                        "prompt_eval_count": 5,
                                    }
                                ).encode(),
                            ):
                                received.append(json.loads(child.stdout.readline()))
                                child.stdin.write(reply + b"\n")
                                child.stdin.flush()

                        helper = threading.Thread(target=respond, daemon=True)
                        helper.start()
                        with (
                            patch.object(transport, "SOCKET_PATH", str(path)),
                            patch("requests.Session.post", side_effect=AssertionError),
                        ):
                            value, usage = ollama.run(home_profile("ssh,m"), "probe", {})
                        helper.join(2)
                        self.assertEqual(received[0], {"ping": 1})
                        self.assertIn("SSH RTT", value["timing"])
                        self.assertIn("0.20s", value["timing"])
                        self.assertTrue(value["vision"])
                        self.assertEqual(usage["total"], 7)
                        self.assertEqual(received[2]["body"]["keep_alive"], "15m")
                    finally:
                        child.stdin.close()
                        child.wait(timeout=5)
            with (
                patch.object(transport, "SOCKET_PATH", str(path)),
                patch("requests.Session.post", side_effect=AssertionError),
                self.assertRaises(providers.ProviderError),
            ):
                ollama.inspect_model(home_profile("ssh,m"))
