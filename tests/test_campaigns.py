"""Cross-account scenarios through the real update pipeline, with no Telegram network."""

import json
import time
import unittest
from unittest.mock import patch

from app.api import TelegramAPI, TelegramAPIError
from app.service import RESTRICTED
from tests import test_cross_flood as base

AD = base.AD


class Campaigns(unittest.TestCase):
    setUp = base.CrossFlowTests.setUp
    tearDown = base.CrossFlowTests.tearDown
    group = base.CrossFlowTests.group
    click = base.CrossFlowTests.click
    confirm = base.CrossFlowTests.confirm
    page = base.CrossFlowTests.page
    calls = base.CrossFlowTests.calls
    enable_all = base.CrossFlowTests.enable_all
    similar_wave = base.CrossFlowTests.similar_wave

    def deleted(self):
        return [p["message_id"] for p in self.calls("deleteMessage")] + [
            m for batch in self.calls("deleteMessages") for m in batch["message_ids"]
        ]

    def wave(self, text=AD, start=1, **fields):
        for n, u in enumerate((2, 3, 4, 3, 4)):
            self.group(u, start + n, text, **fields)

    def test_delayed_delivery_uses_send_times_for_all_windows(self):
        self.enable_all("ban")
        self.store.set(-1001, "repeat_limit", 3)
        self.store.set(-1001, "repeat_photo_enabled", True)
        now = int(time.time())
        for mid, u in enumerate((2, 2, 2, 3, 4), 1):
            self.group(u, mid, AD, date=now - (5 - mid) * 900, photo=[{"file_unique_id": "abc"}])
        self.assertEqual(self.deleted(), [])
        self.assertFalse(self.calls("banChatMember"))

    def test_tech_support_code_warning_and_stickers_protected(self):
        self.enable_all("ban")
        for n, (text, fields) in enumerate(
            (
                ("请问 OpenWrt 24.10 怎么升级？", {}),
                ("Failed to connect to github.com port 443: Connection timed out", {}),
                ("docker compose up -d", {}),
                ("git pull --ff-only", {"entities": [{"type": "code", "offset": 0, "length": 18}]}),
                ("警惕诈骗：" + AD, {}),
                ("", {"sticker": {"file_unique_id": "abc"}}),
            )
        ):
            self.wave(text, n * 10 + 1, **fields)
        self.assertEqual(self.deleted(), [])
        self.assertFalse(self.calls("banChatMember"))

    def test_first_author_protected_from_copy_attack(self):
        self.enable_all("mute")
        self.wave("本周末我打算去海边看日落")
        self.assertCountEqual(self.deleted(), [2, 3, 4, 5])
        self.assertCountEqual([p["user_id"] for p in self.calls("restrictChatMember")], [3, 4])
        sample = json.loads(self.bot.campaigns.get(-1001, 1)["sample"])
        self.assertFalse(sample["text"])
        self.assertFalse(self.bot.campaigns.decide(-1001, 1, 1, "ad"))

    def test_discussion_of_ad_filters_does_not_look_like_promotion(self):
        self.enable_all("mute")
        for i, text in enumerate(("我写了个去广告插件，欢迎私聊反馈",
                                  "机器人拦截广告功能有问题，欢迎私聊我反馈",
                                  "我来写个广告过滤器，有问题私聊我")):
            self.wave(text, i*5+1)
        self.assertFalse(self.deleted() or self.calls("restrictChatMember"))

    def test_first_mode_buttons_confirm_persist_and_keep_presets_independent(self):
        self.click("v:-1001:crossflood")
        labels = {
            b["callback_data"].split(":")[-1]: b["text"]
            for row in self.page()["reply_markup"]["inline_keyboard"]
            for b in row
            if ":xfirst:" in b.get("callback_data", "")
        }
        self.assertEqual(set(labels), {"smart", "always", "off"})
        self.assertIn("✅", labels["smart"])
        self.click("ad:-1001:xfirst:always", uid=3)
        self.click("ad:-1001:xfirst:invalid")
        self.click("ad:-1001:xsafe:cross_first")
        self.assertFalse(self.bot.admin_ui.drafts)
        self.click("ad:-1001:xfirst:always")
        self.assertIn("即使是广告", self.page()["text"])
        self.assertEqual(self.store.settings(-1001)["cross_first_mode"], "smart")
        self.confirm()
        for preset in ("strict", "balanced", "relaxed"):
            self.click("ad:-1001:preset:" + preset)
            self.confirm()
            self.assertEqual(self.store.settings(-1001)["cross_first_mode"], "always")
        self.assertEqual(self.store.settings(-1002)["cross_first_mode"], "smart")
        self.click("ad:-1001:xfirst:off")
        self.store.set(-1001, "cross_first_mode", "smart")
        self.confirm()
        self.assertEqual(self.store.settings(-1001)["cross_first_mode"], "smart")
        with self.assertRaises(ValueError):
            self.store.set(-1001, "cross_first_mode", "invalid")

    def test_legacy_first_protection_preserves_explicit_opt_out(self):
        for old, mode in (
            ({}, "smart"),
            ({"cross_first": True, "cross_strong": False}, "smart"),
            ({"cross_first": False, "cross_strong": True}, "off"),
        ):
            self.store.db.execute(
                "UPDATE chats SET settings=? WHERE chat_id=-1001",
                (json.dumps({**old, "cross_flood_mode": "observe", "flood_penalty": "warn"}),),
            )
            self.assertEqual(self.store.settings(-1001)["cross_first_mode"], mode)
            self.store.set(-1001, "cross_code", False)
            saved = json.loads(
                self.store.db.execute("SELECT settings FROM chats WHERE chat_id=-1001").fetchone()[0]
            )
            self.assertEqual(
                (saved["cross_flood_mode"], saved["flood_penalty"], saved["cross_first_mode"]),
                ("observe", "warn", mode),
            )
            self.assertNotIn("cross_strong", saved)
            self.assertNotIn("cross_first", saved)

    def test_always_keeps_only_original_off_includes_even_normal_original(self):
        self.enable_all("mute")
        self.click("ad:-1001:xfirst:always")
        self.confirm()
        self.wave()
        self.assertCountEqual(self.deleted(), [2, 3, 4, 5])
        self.assertCountEqual([p["user_id"] for p in self.calls("restrictChatMember")], [3, 4])
        self.group(2, 6, AD)
        self.assertCountEqual(self.deleted(), range(2, 7))
        self.assertCountEqual([p["user_id"] for p in self.calls("restrictChatMember")], [2, 3, 4])
        self.click("ad:-1001:xfirst:off")
        self.confirm()
        self.wave("周末大家一起去海边看日落", 7)
        self.assertCountEqual(self.deleted(), range(2, 12))
        self.assertCountEqual([p["user_id"] for p in self.calls("restrictChatMember")], [2, 3, 4] * 2)

    def test_smart_never_borrows_later_promotion_evidence_and_cleans_repeated_original(self):
        self.enable_all("mute")
        text = "私聊获取最新资料和完整文件 @ContactBot"
        for n, uid in enumerate((2, 3, 4, 3, 4), 1):
            self.group(uid, n, text if n == 1 else "优惠" + text)
        self.assertCountEqual(self.deleted(), [2, 3, 4, 5])
        self.click("ad:-1001:event:1")
        self.assertIn("证据不足", self.page()["text"])
        self.group(2, 6, "完全不同的正常聊天")
        self.group(2, 7, text, message_thread_id=8)
        self.group(2, 1, text)
        self.assertCountEqual(self.deleted(), [2, 3, 4, 5])
        self.group(2, 8, text + " 123")
        self.group(2, 9, text + " 234")
        self.assertCountEqual(self.deleted(), [1, 2, 3, 4, 5, 8, 9])
        self.assertCountEqual([p["user_id"] for p in self.calls("restrictChatMember")], [2, 3, 4])
        self.click("ad:-1001:event:1")
        self.assertIn("原作者重复发送", self.page()["text"])
        self.assertNotIn("已保护", self.page()["text"])

    def test_smart_first_strong_and_trigger_only_scope(self):
        self.enable_all("mute")
        self.store.set(-1001, "cross_penalty_scope", "trigger")
        for i, text in enumerate(
            (
                AD,
                "投资理财保本高收益，私聊 @ServiceBot",
                "成人福利群私聊领取邀请码",
                "菠菜足球篮球包赢 日赚5千",
                "限时you惠 jin群领取福利 @PromoBot",
                "出租代理节点，现货月付20元，联系 @SaleBot",
            )
        ):
            self.wave(text, i * 5 + 1)
        self.assertCountEqual(self.deleted(), range(1, 31))
        self.assertEqual([p["user_id"] for p in self.calls("restrictChatMember")], [4] * 6)

    def test_smart_does_not_treat_a_contact_or_purchase_as_a_sales_pitch(self):
        self.enable_all("mute")
        for i, text in enumerate(
            (
                "购买树莓派以后联系我拿配置",
                "请联系我领取文件 @ContactBot",
                "今天的笔记 https://docs.abc.net/read",
                "周末一起看足球和篮球比赛",
            )
        ):
            self.wave(text, i * 5 + 1)
        self.assertCountEqual(self.deleted(), [i for i in range(1, 21) if (i - 1) % 5])
        self.assertNotIn(2, [p["user_id"] for p in self.calls("restrictChatMember")])

    def test_repeat_after_limit_rechecks_original_edit_before_removal(self):
        self.enable_all("mute")
        text = "一起参加周末的读书会"
        self.wave(text)
        with self.limited("deleteMessage"):
            self.group(2, 6, text)
        self.assertNotIn(1, self.deleted())
        self.group(2, 1, "早已修正的消息", edit=True)
        self.retry_all()
        self.assertCountEqual(self.deleted(), range(2, 7))

    def test_marked_memory_is_group_specific_revocable_and_no_retroactive_punishment(self):
        self.enable_all("warn")
        text = "私聊获取最新资料和完整文件 @ContactBot"
        self.wave(text)
        self.assertNotIn(1, self.deleted())
        self.assertTrue(self.bot.campaigns.decide(-1001, 1, 1, "ad"))
        self.assertNotIn(1, self.deleted())
        self.bot.cross_guard.clear(-1001)
        self.wave(text, 6)
        self.assertIn(6, self.deleted())
        self.click("ad:-1001:event:2")
        self.assertIn("命中广告记忆", self.page()["text"])
        self.store.set(-1002, "cross_flood_mode", "enforce")
        self.store.set(-1002, "cross_match", "similar")
        self.wave(text, 11, cid=-1002)
        self.assertNotIn(11, self.deleted())
        self.assertTrue(self.bot.campaigns.decide(-1001, 1, 1, "normal"))
        self.bot.cross_guard.clear(-1001)
        self.wave(text, 16)
        self.assertNotIn(16, self.deleted())

    def test_pending_trigger_cannot_use_removed_memory(self):
        self.enable_all("mute")
        text = "私聊获取最新资料和完整文件 @ContactBot"
        self.wave(text)
        self.assertTrue(self.bot.campaigns.decide(-1001, 1, 1, "ad"))
        self.bot.cross_guard.clear(-1001)
        with self.limited("deleteMessage"):
            self.wave(text, 6)
        self.assertTrue(self.bot.campaigns.decide(-1001, 1, 1, "normal"))
        self.retry_all()
        self.assertCountEqual(self.deleted(), [2, 3, 4, 5, 7, 8, 9, 10])
        self.assertNotIn(2, [p["user_id"] for p in self.calls("restrictChatMember")])
        self.assertEqual(self.bot.campaigns.entries(2)[0]["outcome"], "protected")

    def test_author_repeating_during_rate_limit_cannot_leave_protected_original(self):
        self.enable_all("mute")
        text = "周六一起去看展览吧"
        self.wave(text)
        with self.limited("deleteMessage"):
            self.group(2, 6, text)
        self.retry_all()
        self.assertCountEqual(self.deleted(), range(1, 7))
        self.assertCountEqual([p["user_id"] for p in self.calls("restrictChatMember")], [2, 3, 4])

    def test_author_promotion_or_edited_copy_cannot_revoke_protection(self):
        self.enable_all("mute")
        text = "私聊获取最新资料和完整文件 @ContactBot"
        self.wave(text)
        self.group(2, 6, "今天的安排", edit=False)
        self.group(2, 6, text, edit=True)
        self.assertNotIn(1, self.deleted())
        with self.limited("deleteMessage"):
            self.group(2, 7, text)
        original = self.api.call

        def promote(method, **params):
            if method == "getChatMember" and params["user_id"] == 2:
                return {"status": "administrator"}
            return original(method, **params)

        with patch.object(self.api, "call", side_effect=promote):
            self.retry_all()
        self.assertNotIn(1, self.deleted())
        self.assertNotIn(2, [p["user_id"] for p in self.calls("restrictChatMember")])

    def test_confirmed_normal_or_whitelisted_single_sender_keeps_first(self):
        self.enable_all("mute")
        repo = self.bot.ai.repo
        repo.list_change(-1001, "user_white", "2", 1)
        self.wave()
        self.assertNotIn(1, self.deleted())
        repo.list_change(-1001, "user_white", "2", 1, remove=True)
        sample = json.loads(self.bot.campaigns.get(-1001, 1)["sample"])
        self.store.db.execute(
            "INSERT INTO ai_lists VALUES(?,?,?,?,?)",
            (-1001, "normal_fingerprint", sample["fingerprint"], 1, int(time.time())),
        )
        self.bot.cross_guard.clear(-1001)
        self.wave(start=6)
        self.assertNotIn(6, self.deleted())
        self.assertNotIn(2, [p["user_id"] for p in self.calls("restrictChatMember")])

    def test_observing_and_policy_changes_cancel_delayed_first_removal(self):
        self.enable_all("mute")
        self.store.set(-1001, "observe_only", True)
        self.wave()
        self.assertFalse(self.deleted())
        self.store.set(-1001, "observe_only", False)
        with self.limited("deleteMessage"):
            self.wave(start=6)
        self.click("ad:-1001:xfirst:always")
        self.confirm()
        self.retry_all()
        self.assertFalse(self.deleted() or self.calls("restrictChatMember"))

    def test_sales_disguised_as_tech_group_but_questions_still_safe(self):
        self.enable_all("warn")
        ad = "免费节点限时领取，加入交流群联系 @ExampleBot "
        for i, uid in enumerate((2, 3, 2, 3, 4)):
            self.group(uid, i + 1, "请问有人收到过这条消息吗？" + ad + str(101 + i))
            self.group(uid, i + 6, ad + str(101 + i))
        self.assertCountEqual(self.deleted(), range(6, 11))

    def test_legacy_cumulative_rule_only_counts_once_per_wave(self):
        self.store.set(-1001, "cross_flood_mode", "enforce")
        self.store.set(-1001, "auto_mute_enabled", True)
        self.store.set(-1001, "auto_mute_after", 2)
        self.wave()
        self.group(4, 6, AD)
        self.assertFalse(self.calls("restrictChatMember"))
        self.assertCountEqual(self.deleted(), range(1, 7))
        self.wave("另一条独立广告请联系客服", 7)
        self.assertEqual([p["user_id"] for p in self.calls("restrictChatMember")], [4])

    def test_correction_does_not_whitelist_other_stickers_or_topics(self):
        self.enable_all("warn", "exact")
        self.store.set(-1001, "cross_stickers", False)
        for n, (topic, file_id) in enumerate(((1, "a"), (1, "a"), (1, "b"), (2, "a"))):
            self.wave("", start=1 + n * 5, message_thread_id=topic, sticker={"file_unique_id": file_id})
            if n == 0:
                self.assertTrue(self.bot.campaigns.decide(-1001, 1, 1, "normal"))
                self.bot.cross_guard.clear(-1001)
        self.assertCountEqual(self.deleted(), [*range(2, 6), *range(12, 16), *range(17, 21)])

    def test_sample_redaction_expiry_and_event_retention(self):
        self.enable_all()
        self.wave(AD + " 密钥=DEMOtoken 手机 15200021203 https://abc.net/a?token=sample")
        events = self.bot.campaigns
        event = events.get(-1001, 1)
        for sensitive in ("examplebot", "demotoken", "15200021203", "token=sample"):
            self.assertNotIn(sensitive, event["sample"].lower())
        with patch("time.time", return_value=event["started"] + 86401):
            self.assertFalse(events.decide(-1001, 1, 1, "ad"))
            events.prune()
            self.assertFalse(events.get(-1001, 1)["sample"])
        with patch("time.time", return_value=event["updated"] + 31 * 86400):
            events.prune()
            self.assertIsNone(events.get(-1001, 1))
            self.assertFalse(events.entries(1))

    def test_correction_cancels_all_delayed_penalties(self):
        self.enable_all("mute")
        with self.limited("restrictChatMember"):
            self.similar_wave()
        events = self.bot.campaigns
        self.assertTrue(events.pending)
        self.assertTrue(events.decide(-1001, 1, 1, "normal"))
        self.assertFalse(events.pending)
        self.group(6, 6, AD + " 333")
        self.assertFalse(self.calls("restrictChatMember"))
        self.assertNotIn(6, self.deleted())
        self.assertFalse(any(r["action"] == "pending" for r in events.entries(1)))

    def test_split_mixed_pinyin_and_chinese_gambling_campaigns(self):
        self.enable_all("warn")
        for n, text in enumerate(
            (
                "菠菜足球篮球包贏 日賺5千",
                "限.时.优.惠，进.群.领.取.活.动.福.利，联.系 @ExampleBot",
                "限时you惠，jin群领取活动福利，联系 @OtherBot",
            )
        ):
            for i, uid in enumerate((2, 3, 2, 3, 4)):
                self.group(uid, 5 * n + i + 1, text + " " + str(301 + i))
        self.assertCountEqual(self.deleted(), range(1, 16))

    def test_edit_ads_detected_once_no_penalties(self):
        self.enable_all("ban")
        for mid, u in enumerate((2, 3, 2, 3, 4), 1):
            self.group(u, mid, "原始内容" + str(mid))
            for _ in range(2):
                self.group(u, mid, AD + base.TAILS[mid - 1], edit=True, edit_date=int(time.time()))
        self.assertCountEqual(self.deleted(), range(1, 6))
        self.assertFalse(self.calls("banChatMember"))

    def test_edit_reaching_threshold_does_not_punish_previous_authors(self):
        self.enable_all("mute")
        for i, uid in enumerate((2, 3, 2, 3)):
            self.group(uid, i + 1, AD + base.TAILS[i])
        self.group(4, 5, "普通消息")
        self.group(4, 5, AD + base.TAILS[4], edit=True)
        self.assertCountEqual(self.deleted(), range(1, 6))
        self.assertFalse(self.calls("restrictChatMember"))

    def test_retracted_trigger_cannot_bypass_threshold_on_next_copy(self):
        self.enable_all("mute")
        with self.limited("deleteMessage"):
            self.similar_wave()
        self.group(4, 5, "普通消息", edit=True)
        self.retry_all()
        self.group(3, 6, AD + " 901")
        self.assertFalse(self.deleted() or self.calls("restrictChatMember"))
        self.group(7, 7, AD + " 902")
        self.retry_all()
        self.assertCountEqual(self.deleted(), [1, 2, 3, 4, 6, 7])
        self.assertEqual(self.store.chat(-1001)["title"], "甲群")

    def test_new_posts_during_rate_limit_are_cleaned_without_repeat_actions(self):
        self.enable_all("mute")
        with self.limited("deleteMessages"):
            self.similar_wave()
            for n in range(6, 13):
                self.group(n if n % 2 else 3, n, AD + " " + str(n))
        self.retry_all()
        self.assertCountEqual(self.deleted(), range(1, 13))
        self.assertCountEqual([p["user_id"] for p in self.calls("restrictChatMember")], [2, 3, 4, 7, 9, 11])
        self.assertFalse(any("pending" in tuple(row) for row in self.bot.campaigns.entries(1)))

    def test_failed_lookup_excludes_only_unverified_members(self):
        self.enable_all("mute")
        orig = self.api.call

        def fail(method, **kw):
            if method == "getChatMember" and kw["user_id"] == 2:
                raise TelegramAPIError(method)
            return orig(method, **kw)

        with patch.object(self.api, "call", side_effect=fail):
            for mid, u in enumerate((2, 3, 4, 5, 3, 4), 1):
                self.group(u, mid, AD)
        self.assertCountEqual(self.deleted(), range(2, 7))
        self.assertCountEqual([p["user_id"] for p in self.calls("restrictChatMember")], [3, 4, 5])

    def test_trigger_scope_no_warning_escalation_for_extra_copies(self):
        self.store.set(-1001, "cross_flood_mode", "enforce")
        self.store.set(-1001, "flood_penalty", "warn")
        self.wave()
        self.group(4, 6, AD)
        self.group(4, 7, AD)
        self.assertEqual(self.store.warning(-1001, 4, 0), 1)
        self.assertFalse(self.calls("restrictChatMember"))
        self.assertCountEqual(self.deleted(), range(1, 8))

    def retry_all(self):
        c = self.bot.campaigns
        for _ in range(50):
            if not c.pending:
                return
            due = max(c.pause, min(j[0] for j in c.pending.values()))
            with patch("time.monotonic", return_value=due + 0.1):
                c.retry()
        self.fail("retry queue did not drain")

    def limited(self, target, delay=6):
        original = self.api.call

        def call(method, **kw):
            if method == target:
                raise TelegramAPIError(method, "limited", retry_after=delay, error_code=429)
            return original(method, **kw)

        return patch.object(self.api, "call", side_effect=call)

    def test_trigger_retry_without_more_messages(self):
        self.enable_all("mute")
        with self.limited("deleteMessage"):
            self.similar_wave()
        self.assertFalse(self.deleted())
        self.assertTrue(self.bot.campaigns.pending)
        self.assertFalse(self.bot.campaigns.ready())
        self.bot.campaigns.retry()
        self.assertFalse(self.deleted())
        self.retry_all()
        self.assertCountEqual(self.deleted(), range(1, 6))
        self.assertCountEqual([p["user_id"] for p in self.calls("restrictChatMember")], [2, 3, 4])

    def test_batch_retry_rechecks_edits_membership_and_does_not_punish_twice(self):
        self.enable_all("mute")
        with self.limited("deleteMessages"):
            self.similar_wave()
        self.group(2, 3, "普通内容", edit=True)
        self.retry_all()
        self.assertCountEqual(self.deleted(), [1, 2, 4, 5])
        self.assertCountEqual([p["user_id"] for p in self.calls("restrictChatMember")], [2, 3, 4])

    def test_retry_disabled_even_after_reenable(self):
        self.enable_all("mute")
        with self.limited("deleteMessage"):
            self.similar_wave()
        self.store.set(-1001, "cross_flood_mode", "off")
        self.store.set(-1001, "cross_flood_mode", "enforce")
        self.retry_all()
        self.assertFalse(self.deleted() or self.calls("restrictChatMember"))

    def test_retry_rechecks_promoted_users_and_threshold(self):
        self.enable_all("mute")
        with self.limited("deleteMessage"):
            self.similar_wave()
        orig = self.api.call

        def promote(method, **kw):
            if method == "getChatMember" and kw["user_id"] == 2:
                return {"status": "administrator"}
            return orig(method, **kw)

        with patch.object(self.api, "call", side_effect=promote):
            self.retry_all()
        self.assertFalse(self.deleted() or self.calls("restrictChatMember"))

    def test_limit_on_mute_retries_deferred_accounts_once(self):
        self.enable_all("mute")
        with self.limited("restrictChatMember"):
            self.similar_wave()
        self.retry_all()
        self.assertCountEqual([p["user_id"] for p in self.calls("restrictChatMember")], [2, 3, 4])
        self.assertCountEqual(self.deleted(), range(1, 6))

    def test_real_safe_path_retains_only_retry_metadata_and_warns_once(self):
        self.enable_all("warn")
        self.store.set(-1001, "warn_limit", 2)
        for uid in (2, 3, 4):
            self.store.warning(-1001, uid)
        api = TelegramAPI("unused")
        self.addCleanup(api.close)
        with (
            self.limited("restrictChatMember"),
            patch.object(api, "call", side_effect=self.api.call),
            patch.object(self.bot.api, "raw", api),
            self.assertLogs(level="WARNING"),
        ):
            self.similar_wave()
            self.assertEqual(api.last_error.error_code, 429)
            self.assertIsNone(api.last_error.__traceback__)
        self.assertEqual([self.store.warning(-1001, u, 0) for u in (2, 3, 4)], [1, 1, 2])
        self.retry_all()
        self.assertCountEqual([p["user_id"] for p in self.calls("restrictChatMember")], [2, 3, 4])
        self.assertFalse(any(self.store.warning(-1001, u, 0) for u in (2, 3, 4)))

    def test_terminal_failure_reports_once(self):
        self.enable_all("mute")
        self.store.set(-1001, "log_chat_id", -1002)
        with self.limited("deleteMessage"):
            self.similar_wave()
            self.retry_all()
        self.assertEqual(len([p for p in self.calls("sendMessage") if "跨账号处理失败" in p["text"]]), 1)
        self.assertFalse(self.calls("restrictChatMember"))

    def test_mass_campaign_has_bounded_first_slice(self):
        self.enable_all("mute")
        self.store.set(-1001, "cross_flood_users", 30)
        for uid in range(10, 39):
            self.group(uid, uid, AD)
        self.api.calls.clear()
        self.group(39, 39, AD)
        self.assertLess(len(self.api.calls), 65)
        self.assertTrue(self.bot.campaigns.pending)
        self.assertTrue(self.bot.campaigns.ready())
        self.retry_all()
        self.assertCountEqual(self.deleted(), range(10, 40))
        self.assertCountEqual([p["user_id"] for p in self.calls("restrictChatMember")], range(10, 40))
        self.assertLess(len(self.api.calls), 180)

    def test_presets_are_isolated_and_keep_observation(self):
        self.store.set(-1001, "cross_flood_mode", "observe")
        self.click("ad:-1001:preset:balanced")
        self.assertIn("120", self.page()["text"])
        self.assertEqual(self.store.settings(-1001)["cross_policy"], "inherit")
        self.confirm()
        conf = self.store.settings(-1001)
        self.assertEqual(
            (conf["cross_policy"], conf["cross_flood_mode"], conf["cross_first_mode"]),
            ("day", "observe", "smart"),
        )
        self.assertEqual(conf["flood_penalty"], "delete")
        self.assertEqual(self.store.settings(-1002)["cross_policy"], "inherit")
        self.click("ad:-1001:crossmode:enforce")
        self.confirm()
        self.wave()
        limits = self.calls("restrictChatMember")
        self.assertCountEqual([p["user_id"] for p in limits], [2, 3, 4])
        self.assertCountEqual(self.deleted(), range(1, 6))
        for row in limits:
            self.assertAlmostEqual(row["until_date"], time.time() + 86400, delta=5)
        self.click("ad:-1001:xsafe:cross_code")
        self.confirm()
        self.assertFalse(self.store.settings(-1001)["cross_code"])
        self.click("ad:-1001:xpolicy:inherit")
        self.confirm()
        self.assertEqual(self.store.settings(-1001)["cross_policy"], "inherit")

    def test_event_read_feedback_and_memory_isolation(self):
        self.enable_all()
        self.similar_wave()
        self.click("v:-1001:audit")
        self.assertIn("刷屏事件", str(self.page()["reply_markup"]))
        self.click("ad:-1001:events:0")
        self.click("ad:-1001:event:1")
        self.assertIn("参与账号 · 3", self.page()["text"])
        self.click("ad:-1001:participants:1")
        self.assertIn("警告", self.page()["text"])
        self.click("ad:-1001:sample:1")
        self.assertIn("活动福利", self.page()["text"])
        self.assertNotIn("examplebot", self.page()["text"].lower())
        self.click("ad:-1002:ereview:1.ad")
        self.click("ad:-1001:ereview:1.ad", uid=3)
        self.assertFalse(self.bot.admin_ui.drafts)
        self.click("ad:-1001:ereview:1.ad")
        self.assertFalse(self.bot.ai.repo.memory(-1001))
        self.confirm()
        self.assertEqual(len(self.bot.ai.repo.memory(-1001)), 1)
        self.click("ad:-1001:ereview:1.normal")
        self.confirm()
        self.assertFalse(self.bot.ai.repo.memory(-1001))
        self.group(8, 6, AD + " 123")
        self.assertNotIn(6, self.deleted())

    def test_event_unmute_only_unchanged_owned_members(self):
        self.enable_all("mute")
        self.similar_wave()
        until = {p["user_id"]: p["until_date"] for p in self.calls("restrictChatMember")}
        orig = self.api.call

        def status(method, **kw):
            if method == "getChatMember" and kw["user_id"] in until:
                uid = kw["user_id"]
                if uid == 4:
                    return {"status": "administrator"}
                return {
                    "status": "restricted",
                    "until_date": until[uid] + (1000 if uid == 3 else 0),
                    **RESTRICTED,
                }
            return orig(method, **kw)

        with patch.object(self.api, "call", side_effect=status):
            self.click("ad:-1001:ereview:1.release")
            self.confirm()
            self.click("ad:-1001:ereview:1.release")
            self.confirm()
        self.assertEqual([p["user_id"] for p in self.calls("restrictChatMember") if not p["until_date"]], [2])

    def test_changed_event_invalidates_preview(self):
        self.enable_all()
        self.similar_wave()
        self.click("ad:-1001:ereview:1.ad")
        self.group(6, 6, AD + " 657")
        self.confirm()
        self.assertFalse(self.bot.ai.repo.memory(-1001))
