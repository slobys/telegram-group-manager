"""Exercise real update routing and DB upgrade with a fake Telegram transport."""

import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from app.ai_guard.config import AIConfig, Profile
from app.scheduler import process_due_schedules
from app.service import GroupBot
from app.store import Store
from tests.test_ai_guard import SUSPECT
from tests.test_service import FakeTelegramAPI


class BotAccessTests(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.addCleanup(self.store.close)
        self.api = FakeTelegramAPI()
        self.bot = GroupBot(self.api, self.store, 999, "MyBot", frozenset({7, 8}))
        self.addCleanup(self.bot.ai.shutdown)
        self.addCleanup(self.bot.ocr.shutdown)
        self.access = self.bot.access

    def private(self, text, uid=7):
        self.bot.handle_update(
            {
                "message": {
                    "chat": {"type": "private", "id": uid},
                    "from": {"id": uid},
                    "message_id": 25,
                    "text": text,
                }
            }
        )

    def click(self, data, uid=7, chat=None):
        self.bot.handle_update(
            {
                "callback_query": {
                    "id": "q",
                    "data": data,
                    "from": {"id": uid},
                    "message": {"message_id": 24, "chat": chat or {"type": "private", "id": uid}},
                }
            }
        )

    def join(self, cid=-10, uid=2, old="left"):
        self.bot.handle_update(
            {
                "my_chat_member": {
                    "chat": {"type": "supergroup", "id": cid, "title": "Test\n☁"},
                    "from": {"id": uid},
                    "old_chat_member": {"status": old, "user": {"id": 999}},
                    "new_chat_member": {"status": "administrator", "user": {"id": 999}},
                }
            }
        )

    def group(self, cid=-10, uid=1, edit=False, **fields):
        self.bot.handle_update(
            {
                "edited_message" if edit else "message": {
                    "chat": {"type": "supergroup", "id": cid, "title": "Test"},
                    "message_id": 1,
                    "from": {"id": uid},
                    "text": "/panel",
                    **fields,
                }
            }
        )

    def screen(self, uid=7):
        return next(
            k
            for m, k in reversed(self.api.calls)
            if m in ("sendMessage", "editMessageText") and k["chat_id"] == uid
        )

    def buttons(self, uid=7):
        return [
            b["callback_data"]
            for row in self.screen(uid)["reply_markup"]["inline_keyboard"]
            for b in row
            if "callback_data" in b
        ]

    def confirm(self, uid=7):
        return next(b for b in self.buttons(uid) if b.startswith("az:ok:"))

    def change(self, data, uid=7):
        self.click("az:" + data, uid)
        self.click(self.confirm(uid), uid)
        self.assertIn("已保存", self.screen(uid)["text"])

    def test_private_default_rejects_invitations_but_not_owner_invites(self):
        self.assertEqual("private", self.access.policy()["mode"])
        self.join()
        self.group(new_chat_members=[{"id": 999, "is_bot": True}])
        self.assertEqual(1, sum(m == "leaveChat" for m, _ in self.api.calls))
        self.api.calls.clear()
        self.group(uid=7)
        self.group(edit=True, text="spam")
        self.group(photo=[{"file_id": "abc"}])
        self.join(uid=7, old="member")
        self.click("verify:1:2", 1, {"type": "group", "id": -10})
        self.assertFalse(self.api.calls)
        self.assertIsNone(self.store.chat(-10))
        self.assertEqual([], self.store.chats())
        self.join(uid=7)
        self.assertTrue(self.access.allowed(-10))
        self.assertTrue(self.access.models(-10))
        self.assertTrue(self.store.chat(-10))
        self.group(-11, uid=7, new_chat_members=[{"id": 999, "is_bot": True}])
        self.assertTrue(self.access.allowed(-11))
        self.assertFalse(self.bot.is_admin(-11, 7))

    def test_no_owner_keeps_existing_groups_but_never_claims_first_user(self):
        self.store.ensure_chat(-12, "Old")
        self.change("mode:public")
        self.bot.owner_ids = frozenset()
        self.private("/access", 1)
        self.click("az:home", 1)
        self.join(uid=1)
        self.assertFalse(self.access.allowed(-10))
        self.assertTrue(self.access.allowed(-12))
        self.group(-12)
        self.assertIn("@MyBot", self.screen(-12)["text"])

    def test_group_panel_link_still_requires_live_admin_and_grant(self):
        self.join(uid=7)
        self.group()
        self.assertIn("start=admin_10", str(self.screen(-10)["reply_markup"]))
        self.private("/start admin_10", 1)
        self.assertIn("v:-10:flood", self.buttons(1))
        self.private("/start admin_10", 7)
        self.assertIn("没有权限", self.screen()["text"])
        self.change("block:-10")
        self.api.calls.clear()
        self.private("/start admin_10", 1)
        self.assertEqual([], self.api.calls)
        self.join(-20, uid=7)
        self.private("/start admin_10", 1)
        self.assertIn("没有权限", self.screen(1)["text"])

    def test_private_abort_preview_and_never_trust_changed_inviter(self):
        self.click("az:mode:public")
        nonce = self.confirm()
        self.private("/cancel")
        self.click(nonce)
        self.assertEqual("private", self.access.policy()["mode"])
        self.change("mode:review")
        self.join()
        self.click("az:allow:-10")
        nonce = self.confirm()
        self.join(uid=3)
        self.click(nonce)
        self.assertFalse(self.access.allowed(-10))

    def test_owner_only_private_and_tamper_resistance(self):
        self.private("/start")
        self.assertIn("az:home", self.buttons())
        self.private("/access")
        self.assertIn("az:mode:review", self.buttons())
        self.click("az:mode:public")
        token = self.confirm()
        self.click(token, uid=1)
        self.click(token, uid=7, chat={"id": 1, "type": "private"})
        self.click(token, uid=8)
        self.assertEqual("private", self.access.policy()["mode"])
        self.click(token)
        self.assertEqual("public", self.access.policy()["mode"])
        self.change("mode:private")
        self.click(token)
        self.assertEqual("private", self.access.policy()["mode"])
        self.click("az:group:-999999999999999999999999999")
        self.assertIn("操作无效", self.screen()["text"])
        self.api.calls.clear()
        self.private("/access", 1)
        self.private("/start", 1)
        self.assertEqual([], self.api.calls)
        self.join(uid=7)
        self.private("/access", 1)
        self.assertNotIn("reply_markup", self.screen(1))
        self.private("/start", 1)
        self.assertNotIn("az:home", self.buttons(1))

    def test_multi_owner_and_expiry(self):
        self.click("az:mode:public")
        old = self.confirm()
        self.change("mode:review", 8)
        self.click(old)
        self.assertEqual("review", self.access.policy()["mode"])
        self.click("az:mode:public")
        with patch("app.access_ui.time.monotonic", return_value=time.monotonic() + 601):
            self.click(self.confirm())
        self.assertEqual("review", self.access.policy()["mode"])

    def test_review_then_grant_only_after_confirmation(self):
        self.change("mode:review")
        self.api.calls.clear()
        self.join()
        self.join()
        self.assertEqual(1, sum(m == "sendMessage" and k["chat_id"] == 7 for m, k in self.api.calls))
        self.assertIn("az:group:-10", self.buttons())
        self.assertIsNone(self.store.chat(-10))
        self.change("mode:public")
        self.group()
        self.assertIsNone(self.store.chat(-10))
        self.click("az:list:pending:0")
        self.click("az:group:-10")
        self.assertIn("az:allow:-10", self.buttons())
        self.click("az:allow:-10")
        self.assertFalse(self.access.allowed(-10))
        self.click(self.confirm())
        self.assertTrue(self.access.allowed(-10))
        self.assertFalse(self.access.models(-10))
        self.group()
        self.assertIn("@MyBot", self.screen(-10)["text"])

    def test_denial_survives_public_and_owner_reinvite(self):
        self.change("mode:review")
        self.join()
        self.click("az:allow:-10", 8)
        stale = self.confirm(8)
        self.change("block:-10")
        self.click(stale, 8)
        self.change("mode:public")
        self.join(uid=7)
        self.group()
        self.assertFalse(self.access.allowed(-10))
        self.assertIsNone(self.store.chat(-10))
        self.join(-11)
        self.assertTrue(self.access.allowed(-11))
        self.assertFalse(self.access.models(-11))
        self.change("mode:private")
        self.assertTrue(self.access.allowed(-11))

    def test_id_preapproval_and_capacity_even_on_concurrent_previews(self):
        self.click("az:input:capacity")
        self.private("1")
        self.click(self.confirm())
        self.click("az:input:allow")
        self.private("123")
        self.assertEqual(0, self.access.count("allowed"))
        self.click("az:input:allow")
        self.private("-1001234567890")
        first = self.confirm()
        self.change("allow:-20", 8)
        self.click(first)
        self.assertIn("上限", self.screen()["text"])
        self.group(-20)
        self.assertTrue(self.store.chat(-20))
        self.join(-30, uid=7)
        self.assertFalse(self.access.allowed(-30))
        self.change("block:-20")
        self.click("az:input:allow")
        self.private("-1001234567890")
        self.click(self.confirm())
        self.assertTrue(self.access.allowed(-1001234567890))

    def test_upgrade_without_owners_retains_all_groups_and_revoke_survives_restart(self):
        with tempfile.TemporaryDirectory() as temp:
            path = str(Path(temp) / "legacy.sqlite")
            db = sqlite3.connect(path)
            db.execute(
                "CREATE TABLE chats(chat_id INTEGER PRIMARY KEY,title TEXT,settings TEXT,updated_at INTEGER)"
            )
            db.executemany(
                "INSERT INTO chats VALUES(?,?,?,0)",
                [(-i, "Old", json.dumps({"block_links": True})) for i in range(1, 151)],
            )
            db.commit()
            db.close()
            store = Store(path)
            bot = GroupBot(self.api, store, 999, "MyBot")
            try:
                self.assertEqual(150, bot.access.count("allowed"))
                self.assertTrue(bot.access.models(-150))
                self.assertTrue(store.settings(-150)["block_links"])
                store.change_points(-150, 2, 66, 1)
                bot.owner_ids = {7}
                bot.access.change(7, "block", None, -150, (1, 1))
            finally:
                bot.ai.shutdown()
                bot.ocr.shutdown()
                store.close()
            store = Store(path)
            try:
                self.assertEqual(
                    "blocked",
                    store.db.execute("SELECT state FROM bot_access WHERE chat_id=-150").fetchone()[0],
                )
                self.assertEqual(66, store.point_balance(-150, 2)["balance"])
                self.assertTrue(store.settings(-150)["block_links"])
                self.assertEqual(
                    149,
                    store.db.execute("SELECT count(*) FROM bot_access WHERE state='allowed'").fetchone()[
                        0
                    ],
                )
            finally:
                store.close()

    def test_revoke_stops_background_work_old_callbacks_and_private_services(self):
        self.join(uid=7)
        self.store.put_pending(-10, 2, "x", 1, 0, 77)
        self.store.schedule_notice_deletion(-10, 50, 0)
        self.store.add_schedule(-10, 1, "test", "body", "once", "", int(time.time()) - 2)
        self.store.change_points(-10, 3, 80, 1)
        self.change("auto_leave:0")
        self.click("az:block:-10")
        self.assertIn("1 人待入群验证", self.screen()["text"])
        self.click(self.confirm())
        self.assertNotIn("leaveChat", [m for m, k in self.api.calls])
        self.api.calls.clear()
        self.bot.cleanup_expired()
        self.bot.cleanup_word_notices()
        process_due_schedules(self.bot)
        self.group()
        self.assertFalse(self.api.calls)
        self.assertFalse(self.bot.member_ui.member(-10, 3))
        self.assertFalse(self.bot.is_admin(-10, 1))
        self.click("g:-10", 1)
        self.assertFalse(any(m == "getChatMember" for m, k in self.api.calls))
        with self.assertRaisesRegex(ValueError, "not_group_admin"):
            self.bot.ai.control(1, -10, "status")
        self.change("allow:-10")
        self.assertFalse(self.store.due_schedules())
        self.assertEqual(80, self.store.point_balance(-10, 3)["balance"])
        self.assertFalse(self.store.pending(-10, 2))
        self.store.set(-10, "ocr_mode", "delete")
        self.store.add_filter(-10, "word", "测试违规文字", "测试违规文字")
        stale = {
            "chat_id": -10,
            "message_id": 30,
            "user_id": 2,
            "created_at": int(time.time()),
            "access_epoch": 0,
        }
        self.api.calls.clear()
        with patch.object(self.bot.ocr, "results", return_value=[(stale, "测试违规文字", 99)]):
            self.bot.drain_ocr()
        self.assertFalse(self.api.calls)

    @patch.dict(os.environ, {"GROUPGUARD_AI_KEY": "test-placeholder"})
    def test_models_need_explicit_grant_and_recheck_before_dispatch(self):
        self.change("mode:public")
        self.join()
        ai = self.bot.ai
        ai.config = AIConfig(
            {"default": Profile("default", "compatible", "https://model.example/v1", "small")}
        )
        self.store.set(-10, "block_links", False)
        self.store.set(-10, "anti_flood", False)
        self.assertNotIn("model.example", str(self.bot.ai_ui.page(1, -10, "config")))
        self.assertEqual([], ai.control(1, -10, "status")["data"]["profiles"])
        with self.assertRaisesRegex(ValueError, "model_access_denied"):
            ai.control(1, -10, "configure", {"revision": 0, "changes": {"profile": "default"}})
        ai.repo.configure(-10, {"enabled": True})
        self.group(uid=2, text=SUSPECT)
        self.assertFalse(ai.waiting)
        self.assertFalse(ai.flights)
        self.change("models:-10:1")
        self.assertTrue(ai.control(1, -10, "status")["data"]["model_access"])
        self.group(uid=2, text=SUSPECT, message_id=2)
        self.assertTrue(ai.waiting)
        self.change("models:-10:0")
        with patch.object(ai, "_pool", side_effect=AssertionError("unexpected provider call")):
            ai.tick()
        self.assertFalse(ai.waiting)
        self.assertFalse(ai.flights)

    def test_pagination_and_notification_control(self):
        self.store.set_ui_language(7, "en")
        self.private("/access")
        self.assertIn("Private", self.screen()["text"])
        self.click("az:notify:0")
        self.click(self.confirm())
        self.api.calls.clear()
        for cid in range(-1, -11, -1):
            self.join(cid, uid=7)
        self.assertFalse(self.api.calls)
        self.click("az:list:allowed:0")
        self.assertIn("az:list:allowed:1", self.buttons())
        self.click("az:list:allowed:1")
        self.assertIn("az:list:allowed:0", self.buttons())
        self.assertIn("az:group:-1", self.buttons())
