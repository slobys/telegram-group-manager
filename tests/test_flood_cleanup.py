"""Drive real message and private callback routes with an isolated Telegram API."""
import time
import unittest
from unittest.mock import patch

from app.api import TelegramAPIError
from app.service import GroupBot
from app.store import Store
from tests.test_ai_guard import AIGuardFixture, LOCAL
from tests.test_cross_flood import message
from tests.test_service import FakeTelegramAPI


class CleanupTests(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.api = FakeTelegramAPI()
        self.bot = GroupBot(self.api, self.store, 999, "MyBot")
        for cid in (-1001, -1002):
            self.store.ensure_chat(cid, "Tech")
            self.store.set(cid, "flood_penalty", "mute")
            self.store.set(cid, "block_links", False)
        self.addCleanup(self.store.close)
        self.addCleanup(self.bot.ocr.shutdown)
        self.addCleanup(self.bot.ai.shutdown)

    def send(self, mid, text="限时优惠请联系购买", uid=2, edit=False, **kw):
        self.bot.handle_update({"edited_message" if edit else "message": message(uid, mid, text, **kw)})

    def calls(self, method):
        return [params for name, params in self.api.calls if name == method]

    def batches(self):
        return [p["message_ids"] for p in self.calls("deleteMessages")]

    def set(self, **changes):
        for key, value in changes.items():
            self.store.set(-1001, key, value)

    def click(self, data, uid=1):
        self.bot.handle_update({"callback_query": {"id": "q", "from": {"id": uid}, "data": data,
            "message": {"message_id": 42, "chat": {"id": uid, "type": "private"}}}})

    def test_same_content_with_technical_question_in_between(self):
        self.set(flood_cleanup="same")
        self.send(1)
        self.send(2, "OpenWrt 接口怎么配置")
        self.send(3)
        self.send(4)
        self.assertEqual([p["message_id"] for p in self.calls("deleteMessage")], [4])
        self.assertEqual(self.batches(), [[1, 3]])
        self.assertEqual(len(self.calls("restrictChatMember")), 1)
        self.assertEqual(self.store.stats(-1001)["deleted"], 1)
        self.assertEqual(self.store.stats(-1001)["flood_cleanup_requested"], 2)
        self.assertEqual({r["message_id"]:r["outcome"] for r in self.store.audit_page(-1001)[0]},
                         {1:"cleared", 3:"cleared", 4:"deleted"})
        self.send(5)
        self.assertEqual(self.batches(), [[1, 3]])

    def test_legacy_and_observation_do_not_expand_scope(self):
        for i in range(1, 4):
            self.send(i)
        self.assertEqual(len(self.calls("deleteMessage")), 1)
        self.assertFalse(self.batches())
        self.set(flood_cleanup="wave", observe_only=True)
        for i in range(4, 8):
            self.send(i)
        self.set(observe_only=False)
        self.send(8)
        self.assertFalse(self.batches())
        self.assertEqual(len(self.calls("restrictChatMember")), 1)

    def test_edit_topic_forward_target_and_sender_isolation(self):
        self.set(flood_cleanup="same", repeat_limit=5, flood_limit=30)
        self.send(1)
        self.send(1, "已改成正常讨论", edit=True)
        self.send(2, message_thread_id=9)
        self.send(3, uid=3)
        self.send(4, cid=-1002)
        self.send(5, entities=[{"type":"text_link","offset":0,"length":2,"url":"https://example.org"}])
        self.send(6)
        self.send(7)
        self.assertEqual(self.batches(), [[6]])

    def test_wave_frequency_only_within_window_and_topic(self):
        self.set(flood_cleanup="wave", flood_limit=3)
        self.send(1, "早先的问答", date=int(time.time())-3600)
        self.send(2, "另一个话题", message_thread_id=9)
        self.send(3, "引流第一段")
        self.send(4, "引流第二段")
        self.assertFalse(self.calls("deleteMessage") or self.batches())
        self.send(5, "另一个话题的第 4 条新消息", message_thread_id=9)
        self.assertEqual([p["message_id"] for p in self.calls("deleteMessage")], [5])
        self.assertEqual(self.batches(), [[2]])
        self.send(6, "引流第三段")
        self.assertEqual(self.batches(), [[2], [3, 4]])

    def test_fresh_frequency_only_cleans_same_topic(self):
        self.set(flood_cleanup="wave", flood_limit=3)
        self.send(1, "其他话题", message_thread_id=10)
        self.send(2, "另一个话题", message_thread_id=9)
        self.send(3, "引流第一段")
        self.send(4, "引流第二段")
        self.assertEqual(self.batches(), [[3]])

    def test_media_wave_skips_text_and_repeat_wave_skips_other_text(self):
        self.set(flood_cleanup="wave", media_flood_enabled=True, media_flood_limit=2)
        self.send(1, "", photo=[{"file_unique_id":"first"}])
        self.send(2, "技术讨论")
        self.send(3, "", video={"file_unique_id":"second"})
        self.send(4, "", sticker={"file_unique_id":"third"})
        self.send(5, uid=3)
        self.send(6, "保留不同内容", uid=3)
        self.send(7, uid=3)
        self.send(8, uid=3)
        self.assertEqual(self.batches(), [[1,3], [5,7]])

    def test_independent_photo_guard_with_caption_changes(self):
        self.set(flood_cleanup="same", anti_flood=False, repeat_photo_enabled=True)
        for i, caption in enumerate(("正常说明", "推广", "推广"), 1):
            self.send(i, caption, photo=[{"file_unique_id":"same"}])
        self.assertEqual(self.batches(), [[2]])
        self.assertFalse(self.calls("restrictChatMember"))

    def test_trigger_failure_or_lost_permission(self):
        self.set(flood_cleanup="same")
        self.send(1)
        self.send(2)
        with patch.object(self.api, "safe", return_value=False):
            self.send(3)
        self.assertFalse(self.batches())
        self.assertFalse(self.calls("restrictChatMember"))
        with patch.object(self.bot, "bot_can", return_value=False):
            self.send(4)
        self.assertFalse(self.batches())
        self.assertFalse(self.calls("restrictChatMember"))

    def fail_batch(self):
        original = self.api.call
        def limited(method, **params):
            if method == "deleteMessages":
                raise TelegramAPIError(method, "limited", error_code=429, retry_after=8)
            return original(method, **params)
        self.set(flood_cleanup="same")
        with patch.object(self.api, "call", side_effect=limited):
            for i in range(1,4):
                self.send(i)
        self.assertEqual(len(self.bot.cleanup.pending), 1)
        self.assertEqual(len(self.calls("restrictChatMember")), 1)
        return self.bot.cleanup.pending[0][0]

    def test_rate_limit_delays_retry_drops_edited_message_without_second_penalty(self):
        due = self.fail_batch()
        self.send(1, "已改成技术讨论", edit=True)
        with patch("time.monotonic", return_value=due-1):
            self.bot.cleanup.retry(self.bot)
            self.assertFalse(self.batches())
        with patch("time.monotonic", return_value=due+1):
            self.bot.cleanup.retry(self.bot)
        self.assertEqual(self.batches(), [[2]])
        self.assertEqual(len(self.calls("restrictChatMember")), 1)
        self.assertEqual(self.store.stats(-1001)["flood_cleanup_requested"], 1)

    def test_retry_aborts_after_disable_even_if_enabled_again(self):
        due = self.fail_batch()
        self.set(anti_flood=False)
        self.set(anti_flood=True)
        with patch("time.monotonic", return_value=due+1):
            self.bot.cleanup.retry(self.bot)
        self.assertFalse(self.batches())

    def test_retry_aborts_if_author_promoted(self):
        due = self.fail_batch()
        with patch("time.monotonic", return_value=due+1), patch.object(
                self.api, "call", return_value={"status":"administrator","can_delete_messages":True}) as call:
            self.bot.cleanup.retry(self.bot)
        self.assertEqual([c.args[0] for c in call.call_args_list], ["getChatMember"])

    def test_same_skips_different_media_identical_caption_and_member_commands(self):
        self.set(flood_cleanup="same")
        for mid, file_key in enumerate(("A", "B", "B"), 1):
            self.send(mid, photo=[{"file_unique_id":file_key}])
        for i in range(4, 7):
            self.send(i, "/checkin", uid=3)
        self.assertEqual(self.batches(), [[2]])

    def test_failure_and_promotion_during_deletion_do_not_clear_history(self):
        self.set(flood_cleanup="same")
        self.send(1)
        self.send(2)
        original = self.api.call
        def changed(method, **params):
            if method == "getChatMember" and params["user_id"] == 2 and self.calls("deleteMessage"):
                return {"status": "administrator"}
            return original(method, **params)
        with patch.object(self.api, "call", side_effect=changed):
            self.send(3)
        self.assertFalse(self.batches())
        self.assertFalse(self.calls("restrictChatMember"))

    def test_english_preview_and_stale_confirm(self):
        self.store.set_ui_language(1, "en")
        self.click("ad:-1001:fcleanup:same")
        self.assertIn("Matching content", self.calls("editMessageText")[-1]["text"])
        self.set(flood_cleanup="wave")
        self.click("ac:-1001:" + self.bot.admin_ui.drafts[1]["nonce"])
        self.assertEqual(self.store.settings(-1001)["flood_cleanup"], "wave")

    def test_preview_confirm_group_isolation_and_danger_warning(self):
        self.click("v:-1001:floodpenalty")
        page = self.calls("editMessageText")[-1]
        self.assertIn("清理范围", page["text"])
        self.assertIn("ad:-1001:fcleanup:wave",
                      [b["callback_data"] for row in page["reply_markup"]["inline_keyboard"] for b in row])
        self.click("ad:-1001:fcleanup:wave", uid=2)
        self.assertNotIn(2, self.bot.admin_ui.drafts)
        self.click("ad:-1001:fcleanup:wave")
        self.assertIn("正常", self.calls("editMessageText")[-1]["text"])
        self.assertEqual(self.store.settings(-1001)["flood_cleanup"], "trigger")
        self.click("ac:-1001:" + self.bot.admin_ui.drafts[1]["nonce"])
        self.assertEqual(self.store.settings(-1001)["flood_cleanup"], "wave")
        self.assertEqual(self.store.settings(-1002)["flood_cleanup"], "trigger")
        with self.assertRaises(ValueError):
            self.set(flood_cleanup="everything")


class AIOverlapTests(AIGuardFixture):
    def test_participant_already_handled_by_ai_gets_no_second_penalty(self):
        self.changes(observe_only=False)
        for key, value in (("anti_flood", True), ("cross_flood_mode", "enforce"),
                           ("cross_penalty_scope", "all"), ("flood_penalty", "warn")):
            self.store.set(-1001, key, value)
        for mid, uid in enumerate((2, 3, 2, 3, 4), 1):
            self.group(LOCAL, mid=mid, uid=uid)
            if mid == 1:
                self.drain()
        self.drain()
        self.assertEqual([p["user_id"] for p in self.actions("restrictChatMember")], [2])
        self.assertEqual([self.store.warning(-1001, uid, 0) for uid in (2, 3, 4)], [0, 1, 1])
        deleted = [p["message_id"] for p in self.actions("deleteMessage")]
        for batch in self.actions("deleteMessages"):
            deleted.extend(batch["message_ids"])
        self.assertCountEqual(deleted, range(1, 6))

    def test_similar_campaign_cleanup_retires_pending_ai_verdicts(self):
        self.changes(observe_only=False)
        for key, value in (("anti_flood", True), ("cross_match", "similar"),
                           ("cross_flood_mode", "enforce"), ("flood_penalty", "mute")):
            self.store.set(-1001, key, value)
        for mid, uid in enumerate((2, 3, 2, 3, 4), 1):
            self.group(LOCAL + " 进群领取专属福利 " + str(mid), mid=mid, uid=uid)
        self.drain()
        self.assertEqual([p["message_ids"] for p in self.actions("deleteMessages")], [[1, 2, 3, 4]])
        self.assertEqual([p["message_id"] for p in self.actions("deleteMessage")], [5])
        self.assertEqual([p["user_id"] for p in self.actions("restrictChatMember")], [4])
        self.assertFalse(self.bot.ai.repo.cases(-1001))

    def test_later_flood_word_and_auto_mutes_never_shorten_ai_mute(self):
        self.changes(observe_only=False)
        for key,value in (("anti_flood",True), ("flood_cleanup","same"), ("flood_penalty","mute"),
                          ("word_penalty","mute"), ("auto_mute_enabled",True), ("auto_mute_after",2)):
            self.store.set(-1001,key,value)
        for mid in range(1,4):
            self.group(LOCAL,mid=mid)
            self.drain()
        self.store.add_filter(-1001,"word","advert","advert")
        self.group("advert",mid=4)
        self.store.set(-1001,"block_links",True)
        self.group("https://ad.example.com",mid=5)
        self.group("https://ad.example.com",mid=6)
        self.assertEqual(len(self.actions("deleteMessage")), 6)
        self.assertEqual(len(self.actions("restrictChatMember")), 1)
        self.assertGreater(self.api.members[2]["until_date"], time.time()+86000)
        self.assertFalse(self.actions("deleteMessages"))

    def test_ai_burst_deletes_three_but_counts_one_strike_then_new_offense(self):
        self.changes(observe_only=False)
        for mid in (1, 2, 3):
            self.group(LOCAL, mid=mid)
        self.drain()
        self.assertEqual(len(self.actions("deleteMessage")), 3)
        self.assertEqual(len(self.actions("restrictChatMember")), 1)
        cases = self.bot.ai.repo.cases(-1001)
        self.assertEqual([c["strike"] for c in cases], [0, 0, 1])
        self.assertEqual(self.bot.ai.repo.usage(-1001)["deleted"], 3)
        self.bot.ai.control(1, -1001, "unmute", {"case_id": cases[-1]["id"]})
        self.api.members[2]={"status": "member"}
        self.group(LOCAL, mid=4)
        self.drain()
        self.assertEqual(self.bot.ai.repo.cases(-1001)[0]["strike"], 2)

    def test_ai_burst_retry_does_not_escalate_pending_first_strike(self):
        self.changes(observe_only=False)
        self.api.failures["deleteMessage"]=[TelegramAPIError("deleteMessage","limited",error_code=429,retry_after=30)]
        self.group(LOCAL, mid=1)
        self.group(LOCAL, mid=2)
        self.drain()
        self.assertEqual(len(self.actions("deleteMessage")), 1)
        self.assertFalse(self.actions("restrictChatMember"))
        queued = self.bot.ai.repo.cases(-1001)[-1]
        self.bot.ai.repo.update_case(queued["id"],next_at=0)
        self.drain()
        self.assertEqual(len(self.actions("deleteMessage")), 2)
        self.assertEqual(len(self.actions("restrictChatMember")), 1)
        self.assertEqual([c["strike"] for c in self.bot.ai.repo.cases(-1001)], [0, 1])

    def test_observation_verdict_does_not_turn_into_punishment_after_switch(self):
        self.changes(observe_only=False)
        self.store.set(-1001,"observe_only",True)
        self.group(LOCAL)
        self.store.set(-1001,"observe_only",False)
        self.drain()
        self.assertFalse(self.actions("deleteMessage"))
        self.assertFalse(self.actions("restrictChatMember"))

    def test_pending_ai_retry_cancelled_when_local_rule_clears_message(self):
        self.changes(observe_only=False)
        self.store.set(-1001,"anti_flood",True)
        self.store.set(-1001,"flood_cleanup","same")
        self.api.failures["deleteMessage"]=[TelegramAPIError("deleteMessage","limited",error_code=429,retry_after=30)]
        self.group(LOCAL)
        self.drain()
        self.group(LOCAL,mid=2)
        self.group(LOCAL,mid=3)
        self.drain()
        case = self.bot.ai.repo.cases(-1001)[0]
        self.assertEqual((case["stage"],case["strike"],case["status"]), ("none",0,"cancelled"))
        self.assertFalse(self.actions("restrictChatMember"))

    def test_queued_verdict_cannot_repunish_a_cleared_wave(self):
        self.changes(observe_only=False)
        for key,value in (("anti_flood",True), ("flood_cleanup","same"), ("flood_penalty","mute")):
            self.store.set(-1001,key,value)
        for i in range(1,4):
            self.group(LOCAL,mid=i)
        self.drain()
        self.assertEqual([p["message_ids"] for p in self.actions("deleteMessages")], [[1,2]])
        self.assertEqual(len(self.actions("deleteMessage")), 1)
        self.assertEqual(len(self.actions("restrictChatMember")), 1)
        self.assertFalse(self.bot.ai.repo.cases(-1001))
        self.group(LOCAL,mid=1)
        self.group(LOCAL,mid=3)
        self.drain()
        self.assertEqual(len(self.actions("deleteMessage")), 1)
        self.assertEqual(len(self.actions("restrictChatMember")), 1)
        self.assertFalse(self.bot.ai.repo.cases(-1001))
