"""Cross-account waves, confirmed penalties, preview routing and migrations."""
import os
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch
from contextlib import closing

from app.api import TelegramAPIError
from app.cross_flood import CrossAccountGuard, REASON, SIMILAR, fingerprint
from app.flood_penalty import apply_penalty
from app.service import GroupBot
from app.store import DEFAULTS, Store
from tests.test_service import FakeTelegramAPI

AD = "限时优惠，进群领取活动福利，联系 @ExampleBot"
TAILS = (" 102", "＃９３８", " ⭐", " 476🔥", "!!!")


def message(uid, mid, text="这是重复推广消息请联系我", cid=-1001, **extra):
    return {"message_id": mid, "text": text, "from": {"id": uid},
            "chat": {"id": cid, "type": "supergroup"}, **extra}


class CrossGuardTests(unittest.TestCase):
    def setUp(self):
        self.guard = CrossAccountGuard()
        self.conf = {**DEFAULTS, "cross_flood_mode": "enforce"}

    def check(self, uid, mid, text="这是重复推广消息请联系我", tick=10, **extra):
        return self.guard.check(message(uid, mid, text, **extra), self.conf, now=tick)

    def test_both_total_and_distinct_accounts_required(self):
        for mid in range(1, 7):
            self.assertIsNone(self.check(2, mid))
        self.assertIsNone(self.check(3, 7))
        event = self.check(4, 8)
        self.assertEqual(len(event["rows"]), 8)
        self.assertEqual({r["uid"] for r in event["rows"]}, {2, 3, 4})
        for row in event["rows"]:
            self.assertEqual(set(row), {"key","cid","mid","uid","time","processed","promotion","fingerprint"})
            self.assertIsInstance(row["promotion"], bool)
            self.assertRegex(row["fingerprint"], r"^[a-f0-9]{64}$")
        self.assertNotIn("重复推广",repr(vars(self.guard)))

    def test_default_off_and_main_switch_gate(self):
        for conf in (DEFAULTS, {**self.conf, "anti_flood": False}):
            guard = CrossAccountGuard()
            for mid in range(1, 10):
                self.assertIsNone(guard.check(message(mid, mid), conf, now=10))
            self.assertFalse(guard.records)

    def test_duplicate_updates_edits_topics_and_chat_are_isolated(self):
        for _ in range(10):
            self.assertIsNone(self.check(2, 1))
        self.assertEqual(len(self.guard.records), 1)
        self.guard.check(message(2, 1, "编辑后正常内容"), self.conf, is_edit=True, now=11)
        self.assertFalse(self.guard.records)
        self.assertIsNone(self.check(2, 1))
        for mid in range(2, 6):
            self.assertIsNone(self.check(mid, mid, message_thread_id=mid))
        for mid in range(2, 6):
            self.assertIsNone(self.check(mid, mid, cid=-2000-mid))

    def test_window_reset_and_settings_changes_clear_evidence(self):
        for mid in range(1, 5):
            self.assertIsNone(self.check(mid+1, mid, tick=10))
        self.assertIsNone(self.check(6, 5, tick=71))
        self.assertEqual(len(self.guard.records), 1)
        self.conf["cross_flood_min_chars"] = 9
        self.assertIsNone(self.check(7, 6, tick=72))
        self.assertEqual(len(self.guard.records), 1)
        self.conf["observe_only"] = True
        self.assertIsNone(self.check(8, 7, tick=73))
        self.assertEqual(len(self.guard.records), 1)

    def test_short_chatter_empty_media_and_complete_long_suffixes(self):
        for text in ("收到", "谢谢", "", "a b c"):
            self.assertIsNone(fingerprint(message(2, 1, text), 8))
        first = "相同开头"*100+"结尾甲"
        second = "相同开头"*100+"结尾乙"
        self.assertNotEqual(fingerprint(message(2, 1, first), 8), fingerprint(message(2, 1, second), 8))
        self.assertIsNotNone(fingerprint(message(2, 1, "", photo=[{"file_unique_id": "photo1"}]), 8))
        self.assertIsNone(fingerprint(message(2, 1, "", photo=[{"file_id": "unknown"}]), 8))

    def test_normalization_but_not_punctuation_homophones_or_different_media_links(self):
        self.assertEqual(fingerprint(message(2, 1, "ＡＤ\u200b请联系我领取资源"), 8),
                         fingerprint(message(2, 1, "ad请联系我领取资源"), 8))
        for first, second in (("刷单", "唰单"), ("刷单", "刷⭐单"), ("正常  内容", "正常内容")):
            self.assertNotEqual(fingerprint(message(2, 1, first), 2), fingerprint(message(2, 1, second), 2))
        a = message(2, 1, "相同图片说明文字", photo=[{"file_unique_id": "a"}])
        b = message(2, 1, "相同图片说明文字", photo=[{"file_unique_id": "b"}])
        self.assertNotEqual(fingerprint(a, 8), fingerprint(b, 8))
        a["reply_markup"] = {"inline_keyboard": [[{"text": "联系", "url": "https://a.example"}]]}
        b = {**a, "reply_markup": {"inline_keyboard": [[{"text": "联系", "url": "https://b.example"}]]}}
        self.assertNotEqual(fingerprint(a, 8), fingerprint(b, 8))
        a, b = message(2, 1), message(2, 1)
        a["entities"] = [{"type": "text_link", "offset": 0, "length": 2, "url": "https://a.example"}]
        b["entities"] = [{"type": "text_link", "offset": 0, "length": 2, "url": "https://b.example"}]
        self.assertNotEqual(fingerprint(a, 8), fingerprint(b, 8))

    def test_active_wave_blocks_later_accounts_until_one_quiet_window(self):
        for mid in range(1, 6):
            event = self.check(mid+1, mid)
        self.guard.activate(event, 60, now=10)
        for row in event["rows"]:
            self.guard.mark_processed(-1001, row["mid"])
        later = self.check(9, 6, tick=65)
        self.assertTrue(later["active"])
        self.assertEqual(sum(not r["processed"] for r in later["rows"]), 1)
        self.assertIsNone(self.check(9, 7, tick=126))

    def test_shared_author_limit_stops_more_penalties_but_keeps_cleaning(self):
        self.conf.update(cross_penalty_scope="all", flood_penalty="warn", cross_match="similar")
        for mid in range(1, 6):
            event = self.check(mid + 1, mid, AD)
        exact = event["exact"]
        for group in (event, exact):
            self.guard.activate(group, group["window"], now=10)
        event["handled"].update(range(2, 1001))
        exact["handled"].update((1001, 1002))
        self.guard.merge_penalties(event, exact)
        for mid in range(1, 6):
            self.guard.mark_processed(-1001, mid)
        later = self.check(1003, 6, AD, tick=11)
        for group in (later, later["exact"]):
            self.assertEqual([r["mid"] for r in group["rows"]], [6])
            self.guard.activate(group, group["window"], now=11)
            self.assertEqual(len(group["handled"]), 1000)
            self.assertFalse(self.guard.claim_author(group, 1003))

    def test_per_content_and_global_cache_bounds(self):
        for mid in range(1, 150):
            self.check(mid+1, mid)
        self.assertEqual(len(self.guard.records), 100)
        guard = CrossAccountGuard(max_records=40, max_buckets=10)
        for mid in range(1, 200):
            guard.check(message(2, mid, f"不同消息内容{mid}"), self.conf, now=mid)
        self.assertLessEqual(len(guard.records), 40)
        self.assertLessEqual(len(guard.buckets), 10)
        self.assertLessEqual(len(guard.seen), 41)


class SimilarGuardTests(unittest.TestCase):
    def setUp(self):
        self.guard = CrossAccountGuard()
        self.conf = {**DEFAULTS, "cross_flood_mode": "enforce", "cross_match": "similar"}

    def post(self, mid, text, tick=1, uid=None, **extra):
        return self.guard.check(message(uid or mid + 1, mid, text, **extra), self.conf, now=tick)

    def test_old_groups_exact_by_default_and_separate_minimums(self):
        self.assertEqual(DEFAULTS["cross_match"], "exact")
        self.conf["cross_match"] = "exact"
        for mid, tail in enumerate(TAILS, 1):
            self.assertIsNone(self.post(mid, AD + tail))
        self.conf.update(cross_match="similar", cross_flood_min_chars=100)
        for mid, tail in enumerate(TAILS, 6):
            event = self.post(mid, AD + tail)
        self.assertEqual([r["mid"] for r in event["rows"]], [6, 7, 8, 9, 10])
        self.assertEqual(event["window"], 120)
        self.assertEqual(event["match_kind"], SIMILAR)
        self.assertNotIn("examplebot", repr(vars(self.guard)).lower())
        self.assertNotIn("领取活动", repr(vars(self.guard)))

    def test_same_group_topic_window_and_distinct_senders(self):
        for mid in range(1, 7):
            self.assertIsNone(self.post(mid, AD + f" {mid}", uid=2+mid%2))
        self.assertIsNone(self.post(7, AD, message_thread_id=77))
        self.assertIsNone(self.post(8, AD, cid=-1002))
        self.assertIsNone(self.post(1, AD))
        event = self.post(9, AD, tick=121)
        self.assertEqual(len(event["rows"]), 7)
        self.guard.activate(event, event["window"], now=121)
        self.assertTrue(self.post(10, AD + "🔥", tick=225)["active"])
        self.assertIsNone(self.post(11, AD + "⭐", tick=346))
        self.assertIsNone(self.post(12, AD + "⭐", tick=347))
        self.conf["cross_similarity"] = 99
        self.assertIsNone(self.post(13, AD + "!", tick=348))
        self.assertEqual(len(self.guard.records), 1)

    def test_small_edits_threshold_and_fixed_representative(self):
        original = "限时优惠进群领取活动福利天天惊喜欢迎联系我"
        near = original.replace("天天", "每日")
        distant = near.replace("惊喜", "好礼")
        for mid, text in enumerate((original, near, distant, near, original), 1):
            self.assertIsNone(self.post(mid, text))
        self.assertEqual([r["mid"] for r in self.post(6, near)["rows"]], [1, 2, 4, 5, 6])
        self.conf["cross_similarity"] = 100
        for mid, text in enumerate((original, near, original, near, original), 10):
            self.assertIsNone(self.post(mid, text))
        self.assertIsNone(self.post(15, original+"#456"))
        self.assertEqual(self.post(16, original+"１２３")["match_kind"], SIMILAR)

    def test_no_fuzzy_match_for_discussions_warnings_values_and_short_text(self):
        for pattern in (
                "谢谢大家分享配置，已成功连接节点 {}", "OpenWrt 版本 24.10.{}", "请问机场限时优惠进群领取活动福利 {}",
                "进群领福利 {}", "这是一个技术交流群，欢迎大家分享经验 {}", "警惕诈骗！" + AD + " {}",
                "免费开源的GitHub项目请联系我 {}", "免费分享OpenWrt固件 https://github.com/demo/project {}",
                "这个项目支持立即购买功能 方式一 {}", AD + " 月付 {}", AD + " 年付 {}",
                "有人发" + AD + " {}", "这是广告样本 " + AD + " {}", AD + " 是真的吗？{}",
                AD + " 订单编号 {}", AD + " 端口 80{}", AD + " 版本 24.{}", AD + " IP 192.168.0.{}",
                AD + " 月付 {} 元", AD + " 今日售价 {}", AD + " 价格 12.{}", AD + " 折扣 {}%",
                AD + "{}", AD + " https://example.com/{}", AD + " https://example.com/?id={}",
                "请联系我进群领取活动福利 " + "甲"*300 + "{}号店", "https://github.com/group/project/issues/{}"):
            with self.subTest(pattern=pattern):
                self.guard = CrossAccountGuard()
                for mid in range(1, 7):
                    self.assertIsNone(self.post(mid, pattern.format(mid)))

    def test_active_wave_cannot_swallow_a_warning_or_question(self):
        for mid, tail in enumerate(TAILS, 1):
            event = self.post(mid, AD + tail)
        self.guard.activate(event, 120, now=1)
        for mid, text in enumerate(("别信"+AD, "请问"+AD, "举报"+AD, AD+"吗？", AD+"123", AD+"？"), 6):
            self.assertIsNone(self.post(mid, text))
        self.assertIsNone(self.post(12, AD+"!!!", quote={"text": "example"}))
        self.assertIsNone(self.post(13, AD+" 876", reply_to_message={"message_id": 1}))

    def test_energy_rental_campaign_and_long_ad_require_complete_core(self):
        energy = ("⚡ 转 USDT 别再烧 TRX！旺旺租波场能量，65K 能量 1 小时约 1.98 TRX，每笔省约 4.5 TRX。"
                  "🎁 每天免费 1 次：转 0.01 TRX 领 131K 能量。另售 eSIM 只要 20.9 USDT 👉 @TRXGO_APP")
        for mid, tail in enumerate(TAILS, 1):
            event = self.post(mid, energy + tail)
        self.assertEqual(event["match_kind"], SIMILAR)
        self.assertIsNone(self.post(6, energy.replace("1.98", "2.01") + " 991"))
        for mid, char in enumerate("甲乙丙丁戊", 7):
            self.assertIsNone(self.post(mid, "限时优惠进群领取" + "新款"*200 + char + "福利"))
        for mid in range(12, 16):
            event = self.post(mid, "限时优惠进群领取" + "新款"*200 + "甲福利" + str(mid))
        self.assertEqual([r["mid"] for r in event["rows"]], [7, 12, 13, 14, 15])

    def test_media_hidden_urls_and_buttons_must_match(self):
        for mid in range(1, 7):
            for idx, fields in enumerate((
                    {"photo": [{"file_unique_id": str(mid)}]},
                    {"caption_entities": [{"type": "text_link", "url": f"https://example.org/{mid}",
                                           "offset": 0, "length": 2}]},
                    {"reply_markup": {"inline_keyboard": [[{"text": "点击", "url": f"https://a.example/{mid}"}]]}})):
                self.assertIsNone(self.post(idx*10+mid, "", caption=AD + f" {mid}", **fields))
        for mid, tail in enumerate(TAILS, 30):
            event = self.post(mid, "", caption=AD+tail, photo=[{"file_unique_id": "same"}])
        self.assertEqual([r["mid"] for r in event["rows"]], list(range(30, 35)))

    def test_bounded_indices_and_per_bucket_caps(self):
        for mid in range(1, 130):
            event = self.post(mid, AD+f" {mid}")
        self.assertEqual(len(event["rows"]), 100)
        self.guard = CrossAccountGuard(max_records=12, max_buckets=10)
        for mid in range(1, 250):
            self.post(mid, AD + f" 月付{mid}元")
        self.assertLessEqual(len(self.guard.buckets), 10)
        self.assertLessEqual(sum(map(len, self.guard.anchors.values())), 10)
        self.guard.clear(-1001)
        self.assertFalse(self.guard.records or self.guard.buckets or self.guard.anchors or self.guard.active)


class CrossFlowTests(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.store.ensure_chat(-1001, "甲群")
        self.store.ensure_chat(-1002, "乙群")
        self.api = FakeTelegramAPI()
        self.bot = GroupBot(self.api, self.store, 999, "MyBot")
        self.store.set(-1001, "block_links", False)
        self.store.set(-1001, "repeat_limit", 10)
        self.store.set(-1001, "flood_limit", 30)

    def tearDown(self):
        self.bot.ocr.shutdown()
        self.store.close()

    def group(self, uid, mid, text="这是重复推广消息请联系我", edit=False, **extra):
        self.bot.handle_update({"edited_message" if edit else "message": message(uid, mid, text, **extra)})

    def wave(self, start=1, text="这是重复推广消息请联系我"):
        for uid, mid in zip((2, 3, 4, 2, 5), range(start, start+5)):
            self.group(uid, mid, text)

    def calls(self, method):
        return [p for m, p in self.api.calls if m == method]

    def click(self, data, uid=1, mid=42):
        self.bot.handle_update({"callback_query": {"id": "q", "from": {"id": uid}, "data": data,
            "message": {"message_id": mid, "chat": {"id": uid, "type": "private"}}}})

    def confirm(self):
        d = dict(self.bot.admin_ui.drafts[1])
        self.click(f"ac:{d['cid']}:{d['nonce']}", mid=d["prompt_id"])
        return d

    def private(self, text):
        self.bot.handle_update({"message": {"message_id": 20, "text": text, "from": {"id": 1},
            "chat": {"id": 1, "type": "private"}}})

    def page(self):
        return [p for m, p in self.api.calls if m in ("sendMessage", "editMessageText")][-1]

    def similar_wave(self, start=1):
        for mid, (uid, tail) in enumerate(zip((2, 3, 2, 3, 4), TAILS), start):
            self.group(uid, mid, AD + tail)

    def enable_all(self, penalty="warn", match="similar"):
        for key, value in (("cross_flood_mode", "enforce"), ("cross_penalty_scope", "all"),
                           ("cross_match", match), ("flood_penalty", penalty)):
            self.store.set(-1001, key, value)

    def test_scope_buttons_preview_conflict_rights_and_revert(self):
        self.store.set(-1001, "cross_flood_mode", "enforce")
        self.store.set(-1001, "flood_penalty", "ban")
        self.click("v:-1001:crossflood")
        def scopes():
            return {b["callback_data"]: b["text"] for row in self.page()["reply_markup"]["inline_keyboard"]
                    for b in row if "crossscope" in b.get("callback_data", "")}
        self.assertEqual(scopes()["ad:-1001:crossscope:trigger"], "✅ 只处罚当前触发者")
        self.click("ad:-1001:crossscope:all")
        self.assertIn("原作者", self.page()["text"])
        self.assertIn("其他历史消息", self.page()["text"])
        self.assertEqual(self.store.settings(-1001)["cross_penalty_scope"], "trigger")
        self.store.set(-1001, "flood_penalty", "mute")
        self.confirm()
        self.assertEqual(self.store.settings(-1001)["cross_penalty_scope"], "trigger")
        self.click("ad:-1001:crossscope:all")
        with patch.object(self.bot, "bot_can", side_effect=lambda cid, right: right == "can_delete_messages"):
            self.confirm()
        self.assertEqual(self.store.settings(-1001)["cross_penalty_scope"], "trigger")
        self.click("ad:-1001:crossscope:all")
        self.confirm()
        self.assertEqual(scopes()["ad:-1001:crossscope:all"], "✅ 处罚所有参与账号")
        self.assertEqual(self.store.settings(-1002)["cross_penalty_scope"], "trigger")
        for route in ("v:-1001:flood", "v:-1001:floodpenalty", "fh:-1001:crossflood", "fh:-1001:floodpenalty"):
            self.click(route)
            self.assertIn("处罚所有参与账号", self.page()["text"])
            self.assertNotIn("不追罚", self.page()["text"])
        self.click("ad:-1001:crossscope:trigger")
        with patch.object(self.bot, "bot_can", return_value=False):
            self.confirm()
        self.assertEqual(self.store.settings(-1001)["cross_penalty_scope"], "trigger")
        self.click("ad:-1001:crossscope:everyone")
        self.assertNotIn(1, self.bot.admin_ui.drafts)
        with self.assertRaises(ValueError):
            self.store.set(-1001, "cross_penalty_scope", "everyone")

    def test_all_participants_own_confirmed_delete_and_one_warning_per_wave(self):
        self.enable_all()
        self.group(2, 20, "OpenWrt 24.10 能不能升级？")
        self.group(3, 21, AD + " 112", message_thread_id=8)
        self.group(3, 22, AD + " 113")
        self.group(3, 22, "已改成普通消息", edit=True)
        self.group(1, 23, AD + " 114")
        self.similar_wave()
        self.assertEqual([p["message_id"] for p in self.calls("deleteMessage")], [5, 1, 2])
        self.assertEqual([p["message_ids"] for p in self.calls("deleteMessages")], [[3, 4]])
        entries = self.store.audit_page(-1001)[0]
        self.assertEqual({r["target_id"] for r in entries if r["penalty_result"] == "已警告 1/3"}, {2, 3, 4})
        self.assertTrue(all(r["outcome"] == "deleted" for r in entries if r["penalty"]))
        self.assertEqual(self.store.stats(-1001)["deleted"], 3)
        self.assertEqual(self.store.stats(-1001)["cross_cleanup_requested"], 2)
        self.group(2, 6, AD + " 876")
        self.group(3, 7, AD + "💬")
        self.group(4, 8, AD + " 877")
        self.group(5, 9, AD + " 888")
        self.group(5, 9, AD + " 888")
        self.assertEqual([self.store.warning(-1001, uid, 0) for uid in (1, 2, 3, 4, 5)], [0, 1, 1, 1, 1])
        self.assertEqual(len(self.calls("deleteMessage")), 7)
        self.assertFalse(self.calls("restrictChatMember"))

    def test_exact_and_similar_overlap_all_actions_once_and_new_wave(self):
        self.enable_all("mute")
        self.store.set(-1001, "auto_mute_enabled", True)
        for tick, start in ((100, 1), (230, 10)):
            with patch("app.cross_flood.time.monotonic", return_value=tick):
                self.wave(start=start, text=AD)
                self.group(2, start+5, AD+" 568")
                self.group(3, start+6, AD)
        self.assertCountEqual([p["user_id"] for p in self.calls("restrictChatMember")], [2, 3, 4, 5]*2)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM moderation_events").fetchone()[0], 0)

    def test_exact_all_kick_ban_and_no_penalty(self):
        for n, (mode, method) in enumerate((("kick", "unbanChatMember"), ("ban", "banChatMember"))):
            self.enable_all(mode, "exact")
            self.wave(start=1+10*n, text=f"同一段广告请联系我{n}")
            self.assertCountEqual([p["user_id"] for p in self.calls(method)], [2, 3, 4, 5])
        for idx, mode in enumerate(("none", "delete")):
            self.enable_all(mode, "exact")
            self.wave(start=31+10*idx, text=f"清理消息不追加处罚{idx}")
        self.assertEqual(len(self.calls("banChatMember")), 4)
        self.assertEqual(len(self.calls("unbanChatMember")), 4)
        self.assertFalse(self.calls("restrictChatMember"))
        self.assertEqual([p["message_ids"] for p in self.calls("deleteMessages")][-2:],
                         [[31, 32, 33, 34], [41, 42, 43, 44]])

    def test_all_failed_deletions_only_retry_unconfirmed_users(self):
        self.enable_all("mute")
        original = self.api.safe
        def safe(method, **kw):
            if method == "deleteMessage" and kw["message_id"] in (1, 3):
                return None
            return original(method, **kw)
        with patch.object(self.api, "safe", side_effect=safe):
            self.similar_wave()
        self.assertCountEqual([p["user_id"] for p in self.calls("restrictChatMember")], [3, 4])
        self.assertEqual([p["message_ids"] for p in self.calls("deleteMessages")], [[4]])
        self.group(4, 6, AD + " 99")
        self.assertCountEqual([p["user_id"] for p in self.calls("restrictChatMember")], [2, 3, 4])
        self.assertEqual([p["message_ids"] for p in self.calls("deleteMessages")], [[4], [3]])

    def test_all_abort_on_failed_trigger_or_observe(self):
        self.enable_all("ban")
        with patch.object(self.api, "safe", return_value=None):
            self.similar_wave()
        self.assertEqual(self.store.stats(-1001).get("actions", 0), 0)
        for start, mode, global_observe in ((11, "observe", False), (21, "enforce", True)):
            self.store.set(-1001, "cross_flood_mode", mode)
            self.store.set(-1001, "observe_only", global_observe)
            self.similar_wave(start)
        self.assertFalse(self.calls("banChatMember") or self.calls("deleteMessages") or self.calls("deleteMessage"))
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM auto_flood_actions").fetchone()[0], 0)

    def test_retry_keeps_confirmed_text_evidence_without_deleting_twice(self):
        self.enable_all("warn")
        self.store.add_filter(-1001, "word", "活动福利", "活动福利")
        original = self.api.safe
        def safe(method, **kw):
            if method == "deleteMessage" and kw["message_id"] == 5:
                return None
            return original(method, **kw)
        with patch.object(self.api, "safe", side_effect=safe):
            self.similar_wave()
        self.assertEqual([self.store.warning(-1001, uid, 0) for uid in (2, 3, 4)], [0, 0, 0])
        self.group(5, 6, AD + " 999")
        self.assertEqual([self.store.warning(-1001, uid, 0) for uid in (2, 3, 4, 5)], [1, 1, 1, 1])
        self.assertCountEqual([p["message_id"] for p in self.calls("deleteMessage")], range(1, 7))
        self.assertFalse(self.calls("deleteMessages"))

    def test_all_rechecks_targets_after_deletion_and_handles_partial_failure(self):
        self.enable_all("mute")
        call = self.api.call
        def api(method, **kw):
            if method == "getChatMember" and kw["user_id"] == 2 and len(self.calls("deleteMessage")) >= 2:
                return {"status": "administrator"}
            if method == "restrictChatMember" and kw["user_id"] == 4:
                return None
            return call(method, **kw)
        with patch.object(self.api, "call", side_effect=api):
            self.similar_wave()
        self.assertEqual([p["user_id"] for p in self.calls("restrictChatMember")], [3])
        outcomes = {r["target_id"]:r["penalty_result"] for r in self.store.audit_page(-1001)[0] if r["penalty"]}
        self.assertIn("失败", outcomes[4])
        self.assertIn("失败", outcomes[2])
        self.assertIn("已禁言", outcomes[3])
        self.assertEqual(self.store.stats(-1001)["actions"], 1)

    def test_all_already_deleted_text_can_count_but_not_double_punish(self):
        self.enable_all("warn")
        self.store.add_filter(-1001, "word", "活动福利", "活动福利")
        self.similar_wave()
        self.assertEqual(len(self.calls("deleteMessage")), 5)
        self.assertFalse(self.calls("deleteMessages"))
        self.assertEqual([self.store.warning(-1001, uid, 0) for uid in (2, 3, 4)], [1, 1, 1])
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM auto_flood_actions").fetchone()[0], 3)

    def test_all_no_repunishment_of_already_muted_word_author(self):
        self.enable_all("warn")
        self.store.add_filter(-1001, "word", "活动福利", "活动福利")
        self.store.set(-1001, "word_penalty", "mute")
        self.similar_wave()
        self.assertEqual([self.store.warning(-1001, uid, 0) for uid in (2, 3, 4)], [0, 0, 1])

    def test_similar_multi_account_cleanup_skips_chat_and_never_repeats_penalty(self):
        self.store.set(-1001, "cross_flood_mode", "enforce")
        self.store.set(-1001, "cross_match", "similar")
        self.store.set(-1001, "flood_penalty", "mute")
        self.group(2, 21, "OpenWrt 版本 23.05")
        self.group(1, 22, AD + " 111")
        self.group(2, 23, AD + " 112")
        self.group(2, 23, "正常聊天", edit=True)
        self.group(5, 24, "警惕诈骗：" + AD)
        self.similar_wave()
        self.group(4, 5, AD + "!!!")
        self.assertEqual([p["message_id"] for p in self.calls("deleteMessage")], [5])
        self.assertEqual([p["message_ids"] for p in self.calls("deleteMessages")], [[1, 2, 3, 4]])
        self.assertEqual([p["user_id"] for p in self.calls("restrictChatMember")], [4])
        self.assertEqual({r["match_kind"] for r in self.store.audit_page(-1001)[0]}, {SIMILAR})
        self.click("v:-1001:audit")
        self.assertIn("识别：相似广告", self.page()["text"])
        self.group(6, 6, AD + " 101")
        self.assertEqual(len(self.calls("deleteMessages")), 1)
        self.assertEqual([p["message_id"] for p in self.calls("deleteMessage")], [5, 6])

    def test_similar_observation_and_global_observation_only_log(self):
        self.store.set(-1001, "cross_match", "similar")
        for start, mode, observe in ((1, "observe", False), (10, "enforce", True)):
            self.store.set(-1001, "cross_flood_mode", mode)
            self.store.set(-1001, "observe_only", observe)
            self.similar_wave(start)
            item = self.store.audit_page(-1001)[0][0]
            self.assertEqual((item["outcome"], item["match_kind"]), ("observed", SIMILAR))
        self.assertFalse(self.calls("deleteMessage") or self.calls("deleteMessages") or self.calls("restrictChatMember"))

    def test_overlap_with_shorter_ad_window_cleans_both_sets_once(self):
        self.store.set(-1001, "cross_match", "similar")
        self.store.set(-1001, "cross_flood_mode", "enforce")
        self.store.set(-1001, "cross_sim_window", 5)
        self.store.set(-1001, "flood_penalty", "mute")
        with patch("app.cross_flood.time.monotonic", return_value=100):
            self.group(2, 1, AD)
            self.group(3, 2, AD)
        with patch("app.cross_flood.time.monotonic", return_value=110):
            self.group(2, 3, AD+" 123")
            self.group(3, 4, AD+" 456")
            self.group(2, 5, AD)
            self.group(3, 6, AD)
            self.assertFalse(self.calls("deleteMessage"))
            self.group(4, 7, AD)
        self.assertEqual([p["message_id"] for p in self.calls("deleteMessage")], [7])
        self.assertEqual([p["message_ids"] for p in self.calls("deleteMessages")], [[1, 2, 3, 4, 5, 6]])
        self.assertEqual([p["user_id"] for p in self.calls("restrictChatMember")], [4])

    def test_similar_rechecks_admin_before_cleanup_and_counts_only_remaining_people(self):
        self.store.set(-1001, "cross_match", "similar")
        self.store.set(-1001, "cross_flood_mode", "enforce")
        original = self.api.call
        def status(method, **kw):
            if method == "getChatMember" and kw.get("user_id") == 3:
                return {"status": "administrator"}
            return original(method, **kw)
        with patch.object(self.api, "call", side_effect=status):
            self.similar_wave()
            self.assertFalse(self.calls("deleteMessages") or self.calls("deleteMessage"))
            self.group(5, 6, AD + " 666")
            self.group(6, 7, AD + " 777")
        self.assertEqual([p["message_ids"] for p in self.calls("deleteMessages")], [[1, 3, 5, 6]])

    def test_similar_failed_bulk_retries_only_unprocessed_rows(self):
        self.store.set(-1001, "cross_match", "similar")
        self.store.set(-1001, "cross_flood_mode", "enforce")
        original = self.api.safe
        def safe(method, **kw):
            return None if method == "deleteMessages" else original(method, **kw)
        with patch.object(self.api, "safe", side_effect=safe):
            self.similar_wave()
        self.group(2, 1, "已编辑", edit=True)
        self.group(9, 6, AD + " 991")
        self.assertEqual(self.calls("deleteMessages")[0]["message_ids"], [2, 3, 4])

    def test_similar_controls_confirmation_settings_and_revert(self):
        self.click("ad:-1001:crossmatch:similar")
        self.assertIn("相似广告", self.page()["text"])
        self.assertEqual(self.store.settings(-1001)["cross_match"], "exact")
        self.store.set(-1001, "cross_similarity", 91)
        self.confirm()
        self.assertEqual(self.store.settings(-1001)["cross_match"], "exact")
        self.click("ad:-1001:crossmatch:similar")
        self.confirm()
        self.assertIn("91%", self.page()["text"])
        self.assertEqual(self.store.settings(-1002)["cross_match"], "exact")
        self.click("n:-1001:cross_similarity:+1:crossflood")
        self.assertIn("92%", self.page()["text"])
        self.click("fh:-1001:crossflood")
        self.assertIn("数字尾号", self.page()["text"])
        self.click("ad:-1001:crossmatch:exact")
        self.confirm()
        self.click("n:-1001:cross_similarity:+1:crossflood")
        self.assertEqual(self.store.settings(-1001)["cross_similarity"], 92)
        for key, value in (("cross_match", "unknown"), ("cross_similarity", 89),
                           ("cross_sim_min_chars", 11), ("cross_sim_window", 301)):
            with self.assertRaises(ValueError):
                self.store.set(-1001, key, value)

    def test_wave_clears_backlog_and_only_penalizes_current_sender(self):
        self.store.set(-1001, "cross_flood_mode", "enforce")
        self.store.set(-1001, "flood_penalty", "mute")
        self.wave()
        self.assertEqual([p["message_id"] for p in self.calls("deleteMessage")], [5])
        self.assertEqual(self.calls("deleteMessages")[0]["message_ids"], [1, 2, 3, 4])
        self.assertEqual([p["user_id"] for p in self.calls("restrictChatMember")], [5])
        records = {r["message_id"]: r for r in self.store.audit_page(-1001)[0]}
        self.assertEqual(records[5]["penalty_result"], "已禁言 10 分钟")
        self.assertEqual(records[1]["outcome"], "cleared")
        self.assertEqual(self.store.stats(-1001)["cross_cleanup_requested"], 4)
        self.assertEqual(self.store.stats(-1001)["deleted"], 1)
        self.group(6, 6)
        self.assertEqual(len(self.calls("deleteMessages")), 1)
        self.assertEqual([p["user_id"] for p in self.calls("restrictChatMember")], [5, 6])
        self.click("v:-1001:audit")
        self.assertIn("批量清理已提交", self.page()["text"])
        self.assertIn("处罚：", self.page()["text"])

    def test_observe_and_global_observe_never_clear_or_punish(self):
        for mode, global_observe in (("observe", False), ("enforce", True)):
            self.bot.cross_guard = CrossAccountGuard()
            self.store.set(-1001, "cross_flood_mode", mode)
            self.store.set(-1001, "observe_only", global_observe)
            self.wave(start=100 if global_observe else 1)
            self.assertFalse(self.calls("deleteMessages"))
            self.assertFalse(self.calls("deleteMessage"))
            self.assertFalse(self.calls("restrictChatMember"))
            self.assertEqual(self.store.audit_page(-1001)[0][0]["outcome"], "observed")

    def test_observed_cross_does_not_mask_link_or_enforcing_pack(self):
        self.store.set(-1001, "cross_flood_mode", "observe")
        self.store.set(-1001, "block_links", True)
        self.wave(text="这是同样的广告 https://spam.example.com")
        self.assertEqual(len(self.calls("deleteMessage")), 5)
        self.assertFalse(self.calls("deleteMessages"))
        self.store.set_pack_modes(-1001, {"task_scam": "enforce"})
        self.wave(start=100, text="这是一条刷单返佣推广消息")
        self.assertEqual(len(self.calls("deleteMessage")), 10)
        self.assertFalse(self.calls("deleteMessages"))

    def test_previously_deleted_messages_not_resubmitted(self):
        self.store.set(-1001, "cross_flood_mode", "enforce")
        self.store.add_filter(-1001, "word", "重复推广", "重复推广")
        self.wave()
        self.assertEqual(len(self.calls("deleteMessage")), 5)
        self.assertFalse(self.calls("deleteMessages"))

    def test_received_edit_invalidates_backlog_without_counting(self):
        self.store.set(-1001, "cross_flood_mode", "enforce")
        for uid, mid in ((2, 1), (3, 2), (4, 3), (2, 4)):
            self.group(uid, mid)
        self.group(2, 1, "已改成另一条正常聊天内容", edit=True)
        self.group(5, 5)
        self.assertFalse(self.calls("deleteMessage"))
        self.group(6, 6)
        self.assertEqual(self.calls("deleteMessages")[0]["message_ids"], [2, 3, 4, 5])

    def test_ocr_deleted_media_not_resubmitted_for_bulk_cleanup(self):
        self.store.set(-1001, "cross_flood_mode", "enforce")
        self.store.set(-1001, "ocr_mode", "delete")
        self.store.add_filter(-1001, "word", "刷单返佣", "刷单返佣")
        photo = [{"file_id": "file", "file_unique_id": "same-image"}]
        for uid, mid in ((2, 1), (3, 2), (4, 3), (2, 4)):
            self.group(uid, mid, "", photo=photo)
        event = {"chat_id": -1001, "user_id": 2, "message_id": 1, "created_at": time.time()}
        with patch.object(self.bot.ocr, "results", return_value=[(event, "刷 单 返 佣", 95)]):
            self.bot.drain_ocr()
        self.group(5, 5, "", photo=photo)
        self.assertEqual([p["message_id"] for p in self.calls("deleteMessage")], [1, 5])
        self.assertEqual(self.calls("deleteMessages")[0]["message_ids"], [2, 3, 4])

    def test_admin_bot_sender_channel_and_unknown_identity_protected(self):
        self.store.set(-1001, "cross_flood_mode", "enforce")
        self.group(1, 1)
        self.group(999, 2)
        self.group(7, 3, **{"from": {"id": 7, "is_bot": True}})
        self.group(8, 4, sender_chat={"id": -1001})
        self.assertFalse(self.bot.cross_guard.records)
        original = self.api.call
        def status(method, **kw):
            if method == "getChatMember" and kw.get("user_id") == 3:
                return None
            return original(method, **kw)
        with patch.object(self.api, "call", side_effect=status):
            self.wave(start=10)
        self.assertFalse(self.calls("deleteMessage"))
        self.assertFalse(self.calls("deleteMessages"))

    def test_legitimate_parallel_checkins_and_raffle_commands_are_not_cross_spam(self):
        self.store.set(-1001, "cross_flood_mode", "enforce")
        self.store.set(-1001, "points_enabled", True)
        for uid in range(2, 10):
            self.group(uid, uid, "/checkin")
            self.assertGreater(self.store.point_balance(-1001, uid)["balance"], 0)
        self.assertFalse(self.calls("deleteMessages"))
        self.assertFalse(self.calls("deleteMessage"))
        self.store.set(-1001, "repeat_limit", 2)
        self.group(20, 20, "/checkin")
        self.group(20, 21, "/checkin")
        self.assertEqual(self.calls("deleteMessage")[0]["message_id"], 21)
        self.assertIsNotNone(fingerprint(message(2, 1, "/checkin 附带推广广告内容"), 8))
        self.assertIsNotNone(fingerprint(message(2, 1, "/checkin", reply_markup={"inline_keyboard": [[{"text": "附带广告"}]]}), 8))

    def test_network_membership_error_does_not_classify_cross_wave(self):
        self.store.set(-1001, "cross_flood_mode", "enforce")
        original = self.api.call
        def status(method, **kw):
            if method == "getChatMember" and kw.get("user_id") == 3:
                raise TelegramAPIError(method)
            return original(method, **kw)
        with patch.object(self.api, "call", side_effect=status):
            self.wave()
        self.assertFalse(self.calls("deleteMessage"))
        self.assertFalse(self.calls("deleteMessages"))

    def test_promoted_historical_author_removed_and_threshold_rechecked(self):
        self.store.set(-1001, "cross_flood_mode", "enforce")
        for uid, mid in ((2, 1), (3, 2), (4, 3), (2, 4)):
            self.group(uid, mid)
        original = self.api.call
        def status(method, **kw):
            if method == "getChatMember" and kw.get("user_id") == 3:
                return {"status": "administrator"}
            return original(method, **kw)
        with patch.object(self.api, "call", side_effect=status):
            self.group(5, 5)
            self.assertFalse(self.calls("deleteMessages"))
            self.group(6, 6)
        self.assertEqual(self.calls("deleteMessages")[0]["message_ids"], [1, 3, 4, 5])

    def test_delete_failure_and_missing_permissions_never_punish(self):
        self.store.set(-1001, "cross_flood_mode", "enforce")
        self.store.set(-1001, "flood_penalty", "ban")
        original = self.api.safe
        def safe(method, **kw):
            return None if method == "deleteMessage" else original(method, **kw)
        with patch.object(self.api, "safe", side_effect=safe):
            self.wave()
        self.assertFalse(self.calls("banChatMember"))
        self.assertFalse(self.calls("deleteMessages"))
        with patch.object(self.bot, "bot_can", return_value=False):
            self.group(6, 6)
        self.assertFalse(self.calls("banChatMember"))

    def test_bulk_failure_is_reported_and_retried_on_next_duplicate(self):
        self.store.set(-1001, "cross_flood_mode", "enforce")
        original = self.api.safe
        def safe(method, **kw):
            return None if method == "deleteMessages" else original(method, **kw)
        with patch.object(self.api, "safe", side_effect=safe):
            self.wave()
        records = self.store.audit_page(-1001)[0]
        self.assertEqual(sum(r["outcome"] == "failed" for r in records), 4)
        self.group(6, 6)
        self.assertEqual(self.calls("deleteMessages")[0]["message_ids"], [1, 2, 3, 4])

    def test_new_punishment_buttons_confirmation_binding_expiry_and_replay(self):
        self.click("v:-1001:floodpenalty")
        buttons = [b for row in self.page()["reply_markup"]["inline_keyboard"] for b in row]
        self.assertTrue(all(len(b["callback_data"].encode()) <= 64 for b in buttons))
        for mode in ("warn", "mute", "kick", "ban", "none"):
            self.assertTrue(any(b["callback_data"] == f"ad:-1001:fpenalty:{mode}" for b in buttons))
        self.click("ad:-1001:fpenalty:ban")
        d = dict(self.bot.admin_ui.drafts[1])
        self.assertEqual(self.store.settings(-1001)["flood_penalty"], "delete")
        for uid, cid, mid in ((999, -1001, d["prompt_id"]), (1, -1002, d["prompt_id"]), (1, -1001, d["prompt_id"]+1)):
            self.click(f"ac:{cid}:{d['nonce']}", uid=uid, mid=mid)
            self.assertEqual(self.store.settings(-1001)["flood_penalty"], "delete")
        self.confirm()
        self.assertEqual(self.store.settings(-1001)["flood_penalty"], "ban")
        self.store.set(-1001, "flood_penalty", "delete")
        self.click(f"ac:-1001:{d['nonce']}", mid=d["prompt_id"])
        self.assertEqual(self.store.settings(-1001)["flood_penalty"], "delete")
        self.click("ad:-1001:fpenalty:kick")
        self.bot.admin_ui.drafts[1]["expires"] = time.monotonic()-1
        self.confirm()
        self.assertEqual(self.store.settings(-1001)["flood_penalty"], "delete")

    def test_preview_conflicts_revoked_admin_permissions_and_cross_group(self):
        for reason in ("settings", "admin", "bot", "type"):
            self.click("ad:-1001:fpenalty:ban")
            if reason == "settings":
                self.store.set(-1001, "flood_ban_minutes", 60)
            with patch.object(self.bot, "is_admin", return_value=reason != "admin"), patch.object(
                    self.bot, "bot_can", return_value=reason != "bot"), patch.object(self.bot, "is_supergroup", return_value=reason != "type"):
                self.confirm()
            self.assertEqual(self.store.settings(-1001)["flood_penalty"], "delete")
        self.click("ad:-1001:crossmode:observe")
        self.confirm()
        self.assertEqual(self.store.settings(-1001)["cross_flood_mode"], "observe")
        self.assertEqual(self.store.settings(-1002)["cross_flood_mode"], "off")

    def test_cross_controls_and_custom_duration_and_permanent_preview(self):
        self.click("v:-1001:crossflood")
        self.assertIn("至少3个账号", self.page()["text"])
        self.click("n:-1001:cross_flood_limit:+1:crossflood")
        self.assertEqual(self.store.settings(-1001)["cross_flood_limit"], 6)
        self.click("ad:-1001:begin:flood_ban_time")
        self.private("525601")
        self.assertFalse(self.bot.admin_ui.drafts[1]["confirm"])
        self.private("0")
        self.assertIn("永久", self.page()["text"])
        self.confirm()
        self.assertEqual(self.store.settings(-1001)["flood_ban_minutes"], 0)
        self.click("ad:-1001:fmutetime:525600")
        self.confirm()
        self.assertEqual(self.store.settings(-1001)["flood_mute_minutes"], 525600)
        self.click("ad:-1001:begin:flood_mute_time")
        self.private("0")
        self.assertFalse(self.bot.admin_ui.drafts[1]["confirm"])
        self.private("35")
        self.confirm()
        self.assertEqual(self.store.settings(-1001)["flood_mute_minutes"], 35)

    def test_new_duration_preview_does_not_overwrite_concurrent_settings(self):
        self.click("ad:-1001:begin:flood_ban_time")
        self.store.set(-1001, "flood_ban_minutes", 10)
        self.private("60")
        self.confirm()
        self.assertEqual(self.store.settings(-1001)["flood_ban_minutes"], 10)

    def test_all_penalties_only_after_delete_and_no_cumulative_double_punishment(self):
        self.store.set(-1001, "flood_limit", 3)
        self.store.set(-1001, "auto_mute_enabled", True)
        self.store.set(-1001, "auto_mute_after", 2)
        self.store.set(-1001, "warn_limit", 2)
        for mode, uid in (("none", 2), ("warn", 3), ("mute", 4), ("kick", 5), ("ban", 6)):
            self.store.record_moderation(-1001, uid, uid*100-1, "已有独立违规")
            self.store.set(-1001, "flood_penalty", mode)
            for j in range(4):
                self.group(uid, uid*100+j, f"独立普通消息 {j}")
        self.assertEqual([p["user_id"] for p in self.calls("restrictChatMember")], [4])
        self.assertEqual(self.store.warning(-1001, 3, 0), 1)
        self.assertEqual([p["user_id"] for p in self.calls("unbanChatMember")], [5])
        self.assertFalse(self.calls("unbanChatMember")[0]["only_if_banned"])
        self.assertEqual([p["user_id"] for p in self.calls("banChatMember")], [6])

    def test_warning_threshold_mutes_once_then_resets_and_replay_keeps_result(self):
        self.store.set(-1001, "flood_limit", 3)
        self.store.set(-1001, "flood_penalty", "warn")
        self.store.set(-1001, "warn_limit", 2)
        for mid in range(1, 6):
            self.group(2, mid, f"不同内容消息 {mid}")
        self.assertEqual(self.store.warning(-1001, 2, 0), 0)
        self.assertEqual(len(self.calls("restrictChatMember")), 1)
        settings = self.store.settings(-1001)
        self.assertIsNone(apply_penalty(self.bot, -1001, 2, 5, settings))
        self.assertEqual(self.store.warning(-1001, 2, 0), 0)
        result = self.store.audit_page(-1001)[0][0]
        self.assertEqual(result["penalty_result"], "已禁言 10 分钟")

    def test_finite_ban_and_permanent_omit_until_date(self):
        self.store.set(-1001, "flood_limit", 3)
        self.store.set(-1001, "flood_penalty", "ban")
        self.store.set(-1001, "flood_ban_minutes", 525600)
        for mid in range(1, 5):
            self.group(2, mid, f"不同内容{mid}")
        value = self.calls("banChatMember")[0]["until_date"]
        self.assertAlmostEqual(value-int(time.time()), 525600*60, delta=5)
        self.store.set(-1001, "flood_ban_minutes", 0)
        for mid in range(5, 9):
            self.group(3, mid, f"不同内容{mid}")
        self.assertNotIn("until_date", self.calls("banChatMember")[1])

    def test_failed_member_action_recorded_without_success_statistics(self):
        self.store.set(-1001, "cross_flood_mode", "enforce")
        self.store.set(-1001, "flood_penalty", "ban")
        original = self.api.safe
        def safe(method, **kw):
            return None if method == "banChatMember" else original(method, **kw)
        with patch.object(self.api, "safe", side_effect=safe):
            self.wave()
        result = next(r for r in self.store.audit_page(-1001)[0] if r["message_id"] == 5)
        self.assertEqual(result["outcome"], "deleted")
        self.assertIn("处罚失败", result["penalty_result"])
        self.assertEqual(self.store.stats(-1001).get("actions", 0), 0)

    def test_total_off_and_replayed_update_do_not_clear_more(self):
        self.store.set(-1001, "cross_flood_mode", "enforce")
        self.wave()
        self.group(5, 5)
        self.assertEqual(len(self.calls("deleteMessage")), 1)
        self.assertEqual(len(self.calls("deleteMessages")), 1)
        self.store.set(-1001, "anti_flood", False)
        self.group(6, 6)
        self.assertEqual(len(self.calls("deleteMessage")), 1)


class FloodPersistenceTests(unittest.TestCase):
    def test_older_audit_schema_migrates_without_losing_records_and_cleanup_state(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "legacy.sqlite3")
            store = Store(path)
            store.ensure_chat(-1, "旧群")
            store.audit(-1, 1, 2, "旧记录", "deleted")
            store.close()
            with closing(sqlite3.connect(path)) as db:
                db.execute("ALTER TABLE moderation_audit DROP COLUMN penalty")
                db.execute("ALTER TABLE moderation_audit DROP COLUMN penalty_result")
                db.execute("DROP TABLE auto_flood_actions")
                db.execute("UPDATE chats SET settings=?", ('{"flood_penalty":"mute","flood_mute_minutes":35}',))
                db.commit()
            store = Store(path)
            try:
                row = store.audit_page(-1)[0][0]
                self.assertEqual((row["reason"], row["penalty"], row["penalty_result"]), ("旧记录", "", ""))
                self.assertEqual(store.settings(-1)["flood_mute_minutes"], 35)
                self.assertEqual(store.settings(-1)["cross_penalty_scope"], "trigger")
                self.assertEqual(store.settings(-1)["cross_flood_mode"], "off")
                self.assertTrue(store.claim_flood_penalty(-1, 2, 2, "mute"))
                store.audit(-1, 3, 2, REASON, "cleared")
                store.audit(-1, 3, 2, "重复事件", "observed")
                self.assertEqual(store.audit_page(-1)[0][0]["outcome"], "cleared")
                store.audit(-1, 3, 2, "单条确认", "deleted")
                store.audit_penalty(-1, 3, 2, "mute", "已禁言")
                store.audit(-1, 3, 2, "迟到重试", "failed")
                upgraded = store.audit_page(-1)[0][0]
                self.assertEqual((upgraded["outcome"], upgraded["reason"], upgraded["penalty_result"]),
                                 ("deleted", "单条确认", "已禁言"))
            finally:
                store.close()

    def test_additive_migration_and_idempotency_survive_reopen(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "store.sqlite3")
            store = Store(path)
            store.ensure_chat(-1, "旧群")
            store.add_filter(-1, "word", "旧词", "旧词")
            store.set(-1, "flood_penalty", "delete")
            store.set(-1, "flood_ban_minutes", 525600)
            store.set(-1, "cross_penalty_scope", "all")
            self.assertTrue(store.claim_flood_penalty(-1, 2, 1, "warn"))
            store.close()
            store = Store(path)
            try:
                self.assertFalse(store.claim_flood_penalty(-1, 2, 1, "ban"))
                self.assertEqual(store.settings(-1)["flood_penalty"], "delete")
                self.assertEqual(store.settings(-1)["cross_flood_mode"], "off")
                self.assertEqual(store.settings(-1)["flood_ban_minutes"], 525600)
                self.assertEqual(store.settings(-1)["cross_penalty_scope"], "all")
                self.assertEqual(store.filter_count(-1, "word"), 1)
                snapshot = {"flood_penalty": "delete"}
                with self.assertRaises(ValueError):
                    store.set_flood_settings(-1, {"flood_penalty": "ban", "flood_mute_minutes": 525601}, expected=snapshot)
                self.assertEqual(store.settings(-1)["flood_penalty"], "delete")
                for key, value in (("cross_flood_mode", "bad"), ("cross_flood_limit", 2),
                                   ("cross_flood_users", 1), ("cross_flood_window", 301),
                                   ("flood_ban_minutes", -1), ("flood_mute_minutes", 0)):
                    with self.assertRaises(ValueError):
                        store.set(-1, key, value)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
