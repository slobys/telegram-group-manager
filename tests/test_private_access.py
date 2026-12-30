"""Private chat privacy, using the real dispatcher, SQLite and a fake Telegram API."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import owner_lookup
from app.api import TelegramAPIError
from app.store import Store
from tests import test_access


class PrivateAccessTests(unittest.TestCase):
    def setUp(self):
        self.t = t = test_access.BotAccessTests()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.api, self.bot, self.store = t.api, t.bot, t.store
        self.store.ensure_chat(-10, "Alpha")
        self.people = {}
        original = self.api.call

        def call(method, **params):
            if method != "getChatMember" or params.get("user_id") == 999:
                return original(method, **params)
            self.api.calls.append((method, params))
            person = self.people.get((params["chat_id"], params["user_id"]), {"status": "left"})
            if isinstance(person, Exception):
                raise person
            return person

        self.api.call = call

    def silent(self):
        self.assertEqual([], [m for m, _ in self.api.calls if m != "getChatMember"])

    def lookups(self):
        return [p["chat_id"] for m, p in self.api.calls if m == "getChatMember"]

    def message(self, uid=3, **fields):
        return {
            "chat": {"type": "private", "id": uid},
            "message_id": 12,
            "from": {"id": uid, "language_code": "en"},
            **fields,
        }

    def test_stranger_all_entry_points_silent_even_old_buttons_no_writes(self):
        before = self.store.db.total_changes
        for text in (
            "/start",
            "/start@MyBot",
            "/start language",
            "/start member_10",
            "/start admin_10",
            "/groups",
            "/language",
            "/id",
            "/help",
            "/commands",
            "/access",
            "/panel",
            "/health",
            "/cancel",
            "/test",
            "hello",
        ):
            self.bot.handle_update({"message": self.message(text=text)})
        for data in ("groups", "g:-10", "lang:set:3:en", "pc:-10:home:0", "az:home", "unknown"):
            self.t.click(data, 3)
        self.bot.handle_update({"message": self.message(photo=[{"file_id": "test"}], caption="/start")})
        self.bot.handle_update({"edited_message": self.message(text="/id")})
        self.silent()
        self.assertFalse(self.store.has_ui_language(3))
        self.assertEqual(before, self.store.db.total_changes)

    def test_owner_works_even_without_membership(self):
        self.t.private("/access")
        self.assertTrue(any(x.startswith("az:") for x in self.t.buttons()))
        self.t.private("/id")
        self.assertIn("7", self.t.screen()["text"])

    def test_start_member_menu_permissions_and_fresh_exit(self):
        self.people[-10, 3] = {"status": "member"}
        self.t.private("/start", 3)
        self.assertIn("pc:-10:home:0", self.t.buttons(3))
        self.assertIn("Alpha", str(self.t.screen(3)))
        self.assertNotIn("g:-10", self.t.buttons(3))
        self.assertEqual([-10], self.lookups())
        self.api.calls.clear()
        self.t.click("pc:-10:home:0", 3)
        self.assertIn("pc:-10:checkin:0", self.t.buttons(3))
        self.assertEqual([-10], self.lookups())
        self.t.private("/start admin_10", 3)
        self.assertIn("没有权限", self.t.screen(3)["text"])
        for text in ("/help", "/id", "/language", "/start member_10"):
            self.api.calls.clear()
            self.t.private(text, 3)
            self.assertTrue(self.t.screen(3)["text"])
        self.api.calls.clear()
        self.people.clear()
        self.t.click("pc:-10:checkin:0", 3)
        self.t.private("/id", 3)
        self.silent()

    def test_admin_loses_privileges_on_next_click_and_then_leaves(self):
        self.people[-10, 1] = {"status": "administrator"}
        self.t.private("/start", 1)
        self.assertIn("g:-10", self.t.buttons(1))
        self.api.calls.clear()
        self.t.click("g:-10", 1)
        self.assertEqual([-10], self.lookups())
        self.assertTrue(self.t.buttons(1))
        self.people[-10, 1] = {"status": "member"}
        self.t.private("/start", 1)
        self.assertNotIn("g:-10", self.t.buttons(1))
        self.api.calls.clear()
        self.people.clear()
        self.t.click("g:-10", 1)
        self.silent()

    def test_restricted_pending_bad_or_failed_lookups(self):
        for uid, person in enumerate(
            (
                {"status": "kicked"},
                {"status": "restricted", "is_member": False},
                None,
                True,
                {"status": "member", "user": {"id": 900}},
                {},
                TelegramAPIError("getChatMember"),
            ),
            start=30,
        ):
            self.people[-10, uid] = person
            self.t.private("/help", uid)
        self.people[-10, 3] = {"status": "restricted", "is_member": True}
        self.store.put_pending(-10, 3, "q", 1, 9999999999)
        self.t.private("/help", 3)
        self.silent()
        self.store.del_pending(-10, 3)
        self.t.private("/help", 3)
        self.assertTrue(self.t.screen(3)["text"])

    def test_earlier_failed_lookup_does_not_grant_admin_in_another_group(self):
        self.store.ensure_chat(-11, "Beta")
        self.people[-11, 3] = {"status": "administrator", "user": {"id": 4}}
        self.people[-10, 3] = {"status": "member"}
        self.t.private("/start admin_11", 3)
        self.assertIn("没有权限", self.t.screen(3)["text"])

    def test_backoff_is_bounded_and_does_not_silence_another_member(self):
        self.people[-10, 4] = TelegramAPIError("getChatMember", retry_after=3, error_code=429)
        self.t.private("/start", 4)
        self.t.private("/id", 4)
        self.silent()
        self.assertEqual([-10], self.lookups())
        self.people[-10, 3] = {"status": "member"}
        self.t.private("/id", 3)
        self.assertIn("3", self.t.screen(3)["text"])

    def test_target_and_recent_group_prioritized_without_trusting_stale_hint(self):
        self.store.ensure_chat(-11, "Beta")
        self.people[-10, 3] = {"status": "member"}
        self.t.private("/start member_10", 3)
        self.assertEqual([-10], self.lookups())
        self.api.calls.clear()
        self.t.private("/id", 3)
        self.assertEqual([-10], self.lookups())
        self.t.change("block:-10")
        self.api.calls.clear()
        self.t.private("/start member_10", 3)
        self.silent()
        self.assertEqual([-11], self.lookups())

    def test_discovery_is_not_limited_to_visible_groups_and_upgrade_needs_no_owner(self):
        self.bot.owner_ids = frozenset()
        for cid in range(-112, -11):
            self.store.ensure_chat(cid, "Other")
        self.store.db.execute("UPDATE chats SET updated_at=1 WHERE chat_id=-10")
        self.people[-10, 1] = {"status": "creator"}
        self.t.private("/start", 1)
        self.assertEqual(4, len(self.lookups()))
        self.silent()
        for _ in range(30):
            self.bot.private_access.resume()
        self.assertFalse(self.bot.private_access.pending)
        self.assertIn("g:-10", self.t.buttons(1))
        self.assertGreater(len(self.lookups()), 100)
        self.api.calls.clear()
        self.t.private("/start", 5)
        for _ in range(30):
            self.bot.private_access.resume()
        self.assertFalse(self.bot.private_access.pending)
        self.silent()

    def test_discovery_rechecks_grants_expires_and_cancels_on_mode_change(self):
        for cid in range(-16, -11):
            self.store.ensure_chat(cid, "Other")
        self.people[-10, 3] = {"status": "administrator"}
        self.t.private("/start", 3)
        self.assertIn(3, self.bot.private_access.pending)
        self.t.change("block:-10")
        self.api.calls.clear()
        self.bot.private_access.resume()
        self.assertNotIn(-10, self.lookups())
        self.silent()
        self.t.private("/id", 4)
        with patch("app.private_access.time.monotonic", return_value=1e12):
            self.api.calls.clear()
            self.bot.private_access.resume()
            self.assertEqual([], self.api.calls)
        self.t.private("/id", 5)
        self.t.change("mode:public")
        self.api.calls.clear()
        self.bot.private_access.resume()
        self.assertEqual([], self.api.calls)

    def test_repeat_stranger_and_group_activity_after_join(self):
        self.t.private("/start", 3)
        self.t.private("/help", 3)
        self.assertEqual([-10], self.lookups())
        self.silent()
        self.people[-10, 3] = {"status": "member"}
        self.t.group(-10, 3, text="/menu")
        self.api.calls.clear()
        self.t.private("/start member_10", 3)
        self.assertIn("pc:-10:checkin:0", self.t.buttons(3))

    def test_new_direct_link_supersedes_unfinished_discovery(self):
        for cid in range(-16, -11):
            self.store.ensure_chat(cid, "Other")
        self.people[-10, 3] = {"status": "member"}
        self.t.private("/id", 3)
        self.assertIn(3, self.bot.private_access.pending)
        self.t.private("/start member_10", 3)
        self.assertFalse(self.bot.private_access.pending)
        self.assertIn("pc:-10:checkin:0", self.t.buttons(3))

    def test_review_and_public_keep_previous_private_replies(self):
        for mode in ("review", "public"):
            self.t.change("mode:" + mode)
            self.api.calls.clear()
            self.t.private("/id", 3)
            self.assertIn("3", self.t.screen(3)["text"])
            self.assertEqual([], self.lookups())


class OwnerLookupTests(unittest.TestCase):
    def setUp(self):
        self.t = t = test_access.BotAccessTests()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.bot, self.db = t.bot, t.store.db
        self.bot.owner_ids = frozenset()

    def test_single_use_does_not_bind_or_open_other_commands(self):
        old = owner_lookup.issue(self.db)
        code = owner_lookup.issue(self.db)
        self.assertNotIn(
            code.split()[1],
            self.db.execute("SELECT value FROM meta WHERE key=?", (owner_lookup.KEY,)).fetchone()[0],
        )
        for text in (old, "/id", "/id " + "f" * 32):
            self.t.private(text, 3)
        for extra in (
            {"forward_origin": {"type": "user"}},
            {"via_bot": {"id": 999}},
            {"from": {"id": 4}},
            {"sender_chat": {"id": 3}},
        ):
            msg = {"text": code, "chat": {"id": 3, "type": "private"}, "from": {"id": 3}, **extra}
            self.bot.handle_update({"message": msg})
        self.bot.handle_update(
            {"edited_message": {"text": code, "from": {"id": 3}, "chat": {"id": 3, "type": "private"}}}
        )
        self.assertEqual([], self.t.api.calls)
        self.t.private(code, 3)
        self.assertIn("3", self.t.screen(3)["text"])
        self.assertFalse(self.bot.owner_ids)
        self.t.api.calls.clear()
        self.t.private(code, 3)
        self.t.private(code, 4)
        self.t.private("/access", 3)
        self.assertEqual([], self.t.api.calls)

    def test_expiry_and_cli_reads_existing_database(self):
        with patch("app.owner_lookup.time.time", return_value=100):
            code = owner_lookup.issue(self.db)
        with patch("app.owner_lookup.time.time", return_value=400):
            self.t.private(code, 3)
        self.assertEqual([], self.t.api.calls)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "group guard.db"
            args = [sys.executable, "-B", "-m", "app.owner_lookup"]
            env = {**os.environ, "DB_PATH": str(path)}
            result = subprocess.run(args, capture_output=True, env=env, check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(path.exists())
            db = Store(str(path))
            try:
                output = subprocess.check_output(args, text=True, env=env).strip()
                self.assertRegex(output, r"^/id [a-f0-9]{32}$")
                self.assertTrue(owner_lookup.consume(db.db, {"text": output}))
            finally:
                db.close()
