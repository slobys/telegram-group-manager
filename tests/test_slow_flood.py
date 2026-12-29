"""Group update, callback and retry regressions using an isolated Telegram API."""

from datetime import datetime
import time
import unittest
from unittest.mock import patch

from app.api import TelegramAPIError
from app.service import GroupBot
from app.slow_flood import promotional
from app.store import Store
from tests import test_flood_cleanup as base


ADS = ("宅家轻松赚零花，点我头像", "日结兼职，任务入口在简介", "新手做任务领佣金，私聊我")
VIDEO = "看·这·就能铮！·唰/斗/音"
CID = -1001


class SlowTests(unittest.TestCase):
    calls = base.CleanupTests.calls
    batches = base.CleanupTests.batches
    click = base.CleanupTests.click
    set = base.CleanupTests.set

    def setUp(self):
        base.CleanupTests.setUp(self)
        # Keep simulated multi-hour scenarios on the same local statistics
        # day even when the suite runs near midnight.
        self.epoch = int(datetime.now(self.store.tz).replace(hour=9, minute=0, second=0).timestamp())
        self.minute = 0
        for name in ("time.time", "time.monotonic"):
            clock = patch(name, side_effect=lambda: self.epoch + self.minute * 60)
            clock.start()
            self.addCleanup(clock.stop)
        self.set(slow_mode="enforce")

    def post(self, mid, minute, text=None, **extras):
        self.minute = minute
        extras.setdefault("date", int(time.time()))
        base.CleanupTests.send(self, mid, ADS[(mid - 1) % 3] if text is None else text, **extras)

    def deleted(self):
        return [p["message_id"] for p in self.calls("deleteMessage")]

    def candidates(self):
        return [dict(r) for r in self.store.db.execute("SELECT * FROM slow_promotions ORDER BY mid")]

    def test_rotating_copy_preserves_conversation_and_does_not_punish(self):
        self.set(
            spam_guard_enabled=True,
            promotion_mode="enforce",
            cross_flood_mode="enforce",
            auto_mute_enabled=True,
            auto_mute_after=2,
            flood_cleanup="wave",
        )
        self.post(1, 0, ADS[0])
        self.post(2, 12, "OpenWrt 怎么配置？")
        self.post(3, 40, ADS[1])
        self.post(4, 60, "今天兼职日结了")
        self.assertEqual([r["mid"] for r in self.candidates()], [1, 3])
        self.assertFalse(self.deleted())
        self.post(5, 80, ADS[2])
        self.post(5, 80, ADS[2])
        self.post(6, 120, "特价会员，联系客服")
        self.assertEqual(self.deleted(), [5, 6])
        self.assertEqual(self.batches(), [[1, 3]])
        self.assertEqual(self.store.stats(CID)["flood_cleanup_requested"], 2)
        self.assertEqual(
            {r["message_id"]: r["outcome"] for r in self.store.audit_page(CID)[0]},
            {1: "cleared", 3: "cleared", 5: "deleted", 6: "deleted"},
        )
        self.assertFalse(self.calls("restrictChatMember") or self.calls("banChatMember"))

    def test_classifier_boundaries(self):
        for text in (
            *ADS,
            VIDEO,
            "特价机场套餐，私聊购买",
            "刷·抖音·就能赚米",
            "动动手指，轻松赚米，点·我·头像",
            "限时优惠 https://example.org/a",
            "视频点赞，日赚百元，详情点头像",
            "日结兼职，详情见个人简介",
            "做任务领红包，点我头像",
            "动动手，刷抖音就能赚钱",
            "每天 10 分钟，看视频赚佣金",
            "轻松赚零花，刷抖音",
            "短视频点赞，日赚300",
        ):
            self.assertTrue(promotional({"text": text}), text)
        for text in (
            "求低价 VPS，15 元以内",
            "VPS 低价 10 元一年",
            "免费领取资料",
            "看抖音赚钱真不靠谱",
            "这两天刷抖音赚了几块",
            "短视频点赞，日赚300 是假的",
            '"短视频点赞，日赚300"',
            "我这边可以免费领取",
            "推荐这个低价 VPS 讨论 https://foo.com",
            "哪里能买到低价节点 https://abc.com",
            "今天兼职日结了",
            "我在做兼职，下班私聊我",
            "我昨天刷视频赚钱了",
            "我试过这个特价机场，10元",
            "请问这个日结兼职靠谱吗？私聊我",
            "别信这种广告：日结兼职，点我头像",
            "有人又在发‘日结兼职，私聊我’",
            "我是做兼职的",
            "https://example.com/日结/兼职",
            "看看我主页",
            "联系我",
            "了解一下",
            "测速特价套餐 私聊我",
            "OpenWrt 低价出售 联系我",
            "/help 日结兼职 私聊",
            "看下我的项目 https://github.com/owner/project",
        ):
            self.assertFalse(promotional({"text": text}), text)
        for kwargs in (
            {"forward_origin": {"type": "user"}},
            {"quote": {"text": "xxx"}},
            {"entities": [{"type": "code", "length": 4, "offset": 0}]},
            {"reply_to_message": {"message_id": 7}},
            {"sender_chat": {"id": -3}},
        ):
            self.assertFalse(promotional({"text": ADS[1], **kwargs}), kwargs)

    def test_no_cadence_only_even_if_identical(self):
        self.set(repeat_limit=3)
        for i in range(1, 6):
            self.post(i, i * 40, "每天打卡，大家好！")
        self.assertFalse(self.deleted() or self.batches() or self.candidates())

    def test_short_burst_and_topic_or_sender_boundaries(self):
        self.store.set(-1002, "slow_mode", "enforce")
        self.post(1, 0)
        self.post(2, 1)
        self.post(3, 20, uid=1)
        self.post(4, 22, uid=3)
        self.post(5, 23, cid=-1002)
        self.post(6, 25, message_thread_id=13)
        self.post(7, 40)
        self.post(7, 40)
        self.assertFalse(self.deleted() or self.batches())
        self.post(8, 80, "", caption=ADS[1], photo=[{"file_id": "img"}])
        self.assertEqual(self.deleted(), [8])
        self.assertEqual(self.batches(), [[1, 2, 7]])

    def test_edit_expires_even_if_another_ad(self):
        self.post(1, 0)
        self.post(1, 1, "已经改成技术聊天", edit=True)
        self.post(1, 2, date=self.epoch)
        self.post(2, 40)
        self.post(3, 80)
        self.assertFalse(self.deleted())
        self.post(4, 120)
        self.assertEqual(self.batches(), [[2, 3]])

    def test_expiry_and_no_backlog_or_bad_date(self):
        self.set(slow_hours=1)
        self.post(1, 0)
        self.post(2, 40)
        self.post(3, 80)
        self.post(4, 90, date=self.epoch)
        self.post(5, 95, date=self.epoch + 999999)
        self.assertFalse(self.deleted())
        self.bot.slow.retry()
        self.assertEqual([r["mid"] for r in self.candidates()], [2, 3])
        self.post(6, 100)
        self.assertEqual(self.batches(), [[2, 3]])
        self.minute = 161
        self.bot.slow.retry()
        self.assertFalse(self.candidates())

    def test_disable_observation_and_window_reset(self):
        self.set(anti_flood=False)
        self.post(1, 0)
        self.assertFalse(self.candidates())
        self.set(anti_flood=True, slow_mode="observe")
        for i in range(2, 5):
            self.post(i, i * 40)
        self.assertEqual(self.store.audit_page(CID)[0][0]["outcome"], "observed")
        self.set(slow_mode="enforce", observe_only=True)
        for i in range(5, 8):
            self.post(i, i * 40)
        self.assertEqual(self.store.audit_page(CID)[0][0]["message_id"], 7)
        self.set(observe_only=False)
        self.post(8, 320)
        self.set(slow_limit=2)
        self.post(9, 360)
        self.assertFalse(self.deleted() or self.batches())
        self.post(10, 400)
        self.assertEqual(self.batches(), [[9]])

    def test_restart_and_privacy(self):
        self.post(1, 0)
        self.post(2, 40)
        self.assertNotIn(ADS[0], str(self.candidates()))
        restarted = Store()
        self.addCleanup(restarted.close)
        self.store.db.backup(restarted.db)
        self.bot = GroupBot(self.api, restarted, 999, "MyBot")
        self.addCleanup(self.bot.ocr.shutdown)
        self.addCleanup(self.bot.ai.shutdown)
        self.post(3, 80)
        self.assertEqual(self.batches(), [[1, 2]])

    def test_trigger_already_deleted_by_existing_filter(self):
        self.set(spam_guard_enabled=True, promotion_mode="enforce")
        self.post(1, 0)
        self.post(2, 40)
        self.post(3, 80, VIDEO)
        self.assertEqual(self.deleted(), [3])
        self.assertEqual(self.batches(), [[1, 2]])

    def test_existing_deletions_count_but_are_not_resubmitted(self):
        self.set(spam_guard_enabled=True, promotion_mode="enforce")
        self.post(1, 0, VIDEO)
        self.post(2, 40)
        self.post(3, 80)
        self.assertEqual(self.deleted(), [1, 3])
        self.assertEqual(self.batches(), [[2]])

    def test_exempt_and_corrected_records(self):
        self.bot.ai.repo.list_change(CID, "user_white", 2, 1)
        self.post(1, 0)
        self.assertFalse(self.candidates())
        self.bot.ai.repo.list_change(CID, "user_white", 2, 1, remove=True)
        self.post(2, 40)
        fp = self.candidates()[0]["fingerprint"]
        self.store.db.execute(
            "INSERT INTO ai_lists VALUES(?,?,?,?,?)",
            (CID, "normal_fingerprint", fp, 1, int(time.time())),
        )
        self.post(3, 80)
        self.post(4, 120)
        self.assertFalse(self.deleted() or self.batches())
        self.post(5, 155, "特价会员，联系客服")
        self.assertEqual(self.batches(), [[3, 4]])

    def simulate_retry(self, method="deleteMessages"):
        self.post(1, 0)
        self.post(2, 40)
        original = self.api.call

        def fail(name, **kw):
            if name == method:
                raise TelegramAPIError(name, retry_after=3, error_code=429)
            return original(name, **kw)

        with patch.object(self.api, "call", side_effect=fail):
            self.post(3, 80)
        self.assertTrue(self.bot.slow.pending)
        self.assertFalse(self.batches())
        self.minute = 81

    def test_batch_retry_once(self):
        self.simulate_retry()
        self.bot.slow.retry()
        self.bot.slow.retry()
        self.assertEqual(self.deleted(), [3])
        self.assertEqual(self.batches(), [[1, 2]])

    def test_current_must_succeed_first(self):
        self.simulate_retry("deleteMessage")
        self.assertFalse(self.deleted())
        self.bot.slow.retry()
        self.assertEqual(self.deleted(), [3])
        self.assertEqual(self.batches(), [[1, 2]])

    def test_retry_rechecks_edit(self):
        self.simulate_retry()
        self.post(1, 81, "改回正常聊天", edit=True)
        self.bot.slow.retry()
        self.assertFalse(self.batches())

    def test_retry_rechecks_admin(self):
        self.simulate_retry()
        with patch.object(self.bot, "can_target", return_value=False):
            self.bot.slow.retry()
        self.assertFalse(self.batches())

    def test_retry_rechecks_whitelist(self):
        self.simulate_retry()
        self.bot.ai.repo.list_change(CID, "user_white", 2, 1)
        self.bot.slow.retry()
        self.assertFalse(self.batches())

    def test_retry_rechecks_reconfigured_scope(self):
        self.simulate_retry()
        self.set(slow_mode="off")
        self.set(slow_mode="enforce")
        self.bot.slow.retry()
        self.assertFalse(self.batches())

    def test_visual_mode_help_and_limits(self):
        self.set(slow_mode="off")
        self.click("v:-1001:slowflood")
        self.assertIn("低频刷屏", self.calls("editMessageText")[-1]["text"])
        self.click("fh:-1001:slowflood")
        self.assertIn("至少间隔 5", self.calls("editMessageText")[-1]["text"])
        self.click("n:-1001:slow_limit:+1:slowflood")
        self.click("n:-1001:slow_hours:-1:slowflood")
        self.assertEqual(self.store.settings(CID)["slow_limit"], 4)
        self.assertEqual(self.store.settings(CID)["slow_hours"], 2)
        self.click("ad:-1001:slowmode:enforce")
        confirm = self.calls("editMessageText")[-1]["reply_markup"]["inline_keyboard"][0][0][
            "callback_data"
        ]
        self.assertEqual(self.store.settings(CID)["slow_mode"], "off")
        self.click(confirm)
        self.assertEqual(self.store.settings(CID)["slow_mode"], "enforce")
        self.assertIn("低频刷屏 → 自动清理", self.calls("editMessageText")[-1]["text"])
        for key, value in (("slow_limit", 1), ("slow_hours", 25), ("slow_mode", "ban")):
            with self.assertRaises(ValueError):
                self.store.set(CID, key, value)

    def test_default_off_stale_confirmation_and_language(self):
        self.assertEqual(self.store.settings(-1002)["slow_mode"], "off")
        for i in range(1, 4):
            self.post(i, i * 40, cid=-1002)
        self.assertFalse(self.candidates() or self.deleted())
        self.store.set_ui_language(1, "en")
        self.click("v:-1001:slowflood")
        self.assertIn("Low-frequency spam", self.calls("editMessageText")[-1]["text"])
        self.click("ad:-1001:slowmode:observe")
        confirm = self.calls("editMessageText")[-1]["reply_markup"]["inline_keyboard"][0][0][
            "callback_data"
        ]
        self.set(slow_hours=5)
        self.click(confirm)
        self.assertEqual(self.store.settings(CID)["slow_mode"], "enforce")

    def test_denied_trigger_never_sweeps_earlier_messages(self):
        self.post(1, 0)
        self.post(2, 40)
        original = self.api.call

        def denied(method, **params):
            if method == "deleteMessage":
                raise TelegramAPIError(method, error_code=403)
            return original(method, **params)

        with patch.object(self.api, "call", side_effect=denied):
            self.post(3, 80)
        self.assertFalse(self.batches() or self.bot.slow.pending)
        self.assertEqual(self.store.audit_page(CID)[0][0]["outcome"], "failed")

    def test_no_bot_permission(self):
        self.set(slow_mode="off")
        self.click("ad:-1001:slowmode:enforce")
        confirm = self.calls("editMessageText")[-1]["reply_markup"]["inline_keyboard"][0][0][
            "callback_data"
        ]
        with patch.object(self.bot, "bot_can", return_value=False):
            self.click(confirm)
            self.assertEqual(self.store.settings(CID)["slow_mode"], "off")
            self.set(slow_mode="enforce")
            for i in range(1, 4):
                self.post(i, i * 40)
        self.assertFalse(self.deleted() or self.batches())
