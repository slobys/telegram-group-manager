"""End-to-end private menu, Telegram updates and AI queue with isolated storage."""

import time
import unittest
from unittest.mock import patch

from app.api import TelegramAPIError
from app.rotation import classify, REASON
from app.service import GroupBot
from app.store import Store
from tests import test_ai_guard as ai, test_slow_flood as slow

CID = slow.CID
ADS = (
    "刷抖音，每天轻松赚300。",
    "手机兼职，日结佣金，详情看主页。",
    "空闲时间做任务，动动手指赚零花钱。",
)
MAYBE = "私聊了解副业"


class RotationTests(unittest.TestCase):
    calls = slow.SlowTests.calls
    batches = slow.SlowTests.batches
    click = slow.SlowTests.click
    set = slow.SlowTests.set
    deleted = slow.SlowTests.deleted
    post = slow.SlowTests.post

    def setUp(self):
        slow.SlowTests.setUp(self)
        self.set(slow_mode="off", rotation_mode="enforce")

    def send(self, mid, minute, uid=None, text=None, **kw):
        self.post(
            mid,
            minute,
            text if text is not None else ADS[(mid - 1) % 3],
            uid=mid + 1 if uid is None else uid,
            **kw,
        )

    def run_three(self):
        for i in range(1, 4):
            self.send(i, (i - 1) * 40)

    def mutes(self):
        return [call["user_id"] for call in self.calls("restrictChatMember")]

    def entries(self):
        return [dict(r) for r in self.bot.store.db.execute("SELECT * FROM rotation_ads ORDER BY mid")]

    def test_original_example_preserves_normal_and_unrelated_content(self):
        self.set(
            slow_mode="enforce",
            cross_flood_mode="enforce",
            cross_ad_enabled=True,
            cross_tpl_enabled=True,
            auto_mute_enabled=True,
            auto_mute_after=2,
            flood_penalty="ban",
        )
        self.send(1, 0)
        self.send(2, 10, uid=2, text="刚买了特价机场 https://foo.org")
        self.send(3, 22, uid=3, text="OpenWrt 接口怎么配置")
        self.send(4, 42, uid=3, text=ADS[1])
        self.send(5, 60, uid=7, text="机场节点低价出售，私聊我")
        self.assertFalse(self.deleted() or self.batches())
        self.send(6, 83, uid=4, text=ADS[2])
        self.assertEqual(self.deleted(), [6, 4, 1])
        self.assertEqual([r["mid"] for r in self.entries()], [1, 4, 5, 6])
        self.assertNotIn(ADS[0], str(self.entries()))
        self.send(6, 83, uid=4, text=ADS[2])
        self.send(7, 122, uid=5, text=slow.VIDEO)
        self.assertEqual(self.deleted(), [6, 4, 1, 7])
        self.assertFalse(self.mutes() or self.calls("banChatMember"))
        self.assertEqual(self.store.stats(CID)["deleted"], 4)
        self.assertTrue(
            all(
                r["reason"] == REASON and r["outcome"] == "deleted"
                for r in self.store.audit_page(CID)[0]
            )
        )

    def test_off_by_default_and_independent_of_slow(self):
        self.assertEqual(self.store.settings(-1002)["rotation_mode"], "off")
        self.set(
            rotation_mode="off", slow_mode="enforce", cross_flood_mode="enforce", cross_ad_enabled=True
        )
        for i, s in enumerate(slow.ADS, 1):
            self.send(i, (i - 1) * 40, text=s)
        self.assertFalse(self.deleted() or self.entries())
        self.set(rotation_mode="enforce")
        for i, s in enumerate(slow.ADS, 4):
            self.send(i, (i - 1) * 40, text=s)
        self.assertEqual(self.deleted(), [6, 5, 4])

    def test_cadence_ignores_a_stray_ad_without_sweeping_it(self):
        self.send(1, 0)
        self.send(2, 40)
        self.send(3, 70)
        self.send(4, 80)
        self.assertEqual(self.deleted(), [4, 2, 1])

    def test_retry_cannot_substitute_another_author(self):
        self.send(1, 0)
        self.send(2, 39)
        self.send(3, 40)
        original = self.api.call

        def fail(name, **p):
            if name == "deleteMessage":
                raise TelegramAPIError(name, error_code=429, retry_after=2)
            return original(name, **p)

        with patch.object(self.api, "call", side_effect=fail):
            self.send(4, 80)
        self.assertTrue(self.bot.rotation.pending)
        self.send(3, 81, text="已经改成日常聊天", edit=True)
        self.bot.rotation.retry()
        self.assertFalse(self.deleted())

    def test_noncommercial_salary_or_gift_references_do_not_count(self):
        for text in (
            "我现在的薪资，私聊你说",
            "下午有空找我领红包",
            "今晚有领红包活动，进群",
            "我们这边也有佣金，私聊我",
            "这份工作薪资，私聊我",
            "今天兼职日结了",
        ):
            self.assertIsNone(classify({"text": text}), text)

    def test_visual_history_mode_and_english(self):
        self.store.set_ui_language(1, "en")
        self.click("v:-1001:rotation")
        self.assertIn("Low-frequency ads across accounts", self.calls("editMessageText")[-1]["text"])
        self.click("ad:-1001:rotopt:history")
        self.confirm()
        self.assertFalse(self.store.settings(CID)["rotation_history"])
        self.assertNotIn("rotfirst", str(self.calls("editMessageText")[-1]["reply_markup"]))

    def test_regular_chat_reports_and_technical_questions_never_count(self):
        for i, text in enumerate(
            (
                "今天兼职日结了",
                "大家早上好",
                "账号已签到",
                "我在做兼职，下班私聊我",
                "曝光骗子，日结兼职，点我头像",
                "有人发这个：日结兼职，点我头像",
                "我朋友兼职日结，私聊他",
                "我找到一份兼职，工资日结，有问题私聊我",
                "我家兼职日结，私聊",
                "我用的低价机场 https://foo.org",
                "国内有低价机场么 https://foo.org",
                "推荐一个低价机场 https://foo.org",
                "低价机场 https://foo.org",
                "这个 VPN 节点可以用吗？",
                "低价机场推荐 https://t.me/ad123",
                "OpenWrt 兼职日结私聊",
                "GitHub 开源项目请联系我",
                "刚买了特价机场 https://foo.org",
                "怎么拦截看视频赚钱这种广告",
                "VPS 代理节点讨论",
                "看视频赚钱是骗局",
                "https://foo.org/兼职日结/私聊",
                "“日结兼职，私聊我”",
                "测速完成，延迟正常",
                "做任务领佣金，私聊我，这就是诈骗",
                "私聊我",
                "看看主页",
            ),
            1,
        ):
            self.assertIsNone(classify({"text": text}), text)
            self.send(i, i * 40, text=text)
        self.assertFalse(self.entries() or self.deleted())

    def test_protected_entities_admin_forward_and_exemptions(self):
        self.send(1, 0, uid=1)
        self.send(2, 40, quote={"text": ADS[1]})
        self.send(3, 80, reply_to_message={"message_id": 17})
        self.send(4, 120, forward_origin={"type": "user"})
        self.send(5, 160, entities=[{"type": "code", "offset": 0, "length": 3}])
        self.send(6, 200, media_group_id="album")
        self.send(7, 240, **{"from": {"id": 7, "is_bot": True}})
        self.bot.ai.repo.list_change(CID, "user_white", 8, 1)
        self.send(8, 280, uid=8)
        self.assertFalse(self.entries() or self.deleted())

    def test_spacing_and_independent_switches(self):
        self.send(1, 0)
        self.send(2, 40)
        self.send(3, 140)
        self.assertFalse(self.deleted())
        self.set(rotation_cadence=False)
        self.send(4, 150)
        self.send(5, 170)
        self.send(6, 270)
        self.assertEqual(self.deleted(), [6, 5, 4])
        self.set(rotation_semantic=False)
        self.send(7, 310)
        self.send(8, 350)
        self.send(9, 390)
        self.assertEqual(self.deleted(), [6, 5, 4])
        self.send(10, 430, text=ADS[2])
        self.send(11, 470, text=ADS[2])
        self.assertEqual(self.deleted(), [6, 5, 4, 11, 10, 9])

    def test_a_burst_or_only_two_users_cannot_trigger(self):
        for i in range(1, 6):
            self.send(i, i)
        self.assertFalse(self.deleted())
        self.set(rotation_limit=4)
        for i in range(6, 10):
            self.send(i, 40 * i, uid=2 + i % 2)
        self.assertFalse(self.deleted())
        self.send(10, 400, uid=7)
        self.assertEqual(self.deleted(), [10, 9, 8, 7, 6])

    def test_distinct_threshold_separate_from_count(self):
        self.set(rotation_users=4)
        self.run_three()
        self.assertFalse(self.deleted())
        self.send(4, 120, uid=5)
        self.assertEqual(self.deleted(), [4, 3, 2, 1])

    def test_only_matching_topic_chat_and_category(self):
        self.store.set(-1002, "rotation_mode", "enforce")
        self.send(1, 0, message_thread_id=9)
        self.send(2, 40, message_thread_id=10)
        self.send(3, 80, cid=-1002, message_thread_id=9)
        self.send(4, 120, message_thread_id=9, text="足球篮球包赢 日赚5千")
        self.assertFalse(self.deleted())
        self.send(5, 160, message_thread_id=9)
        self.send(6, 320, message_thread_id=9, text="", caption=ADS[2], photo=[{"file_id": "img"}])
        self.assertEqual(self.deleted(), [6, 5, 1])

    def test_discard_edit_replay_and_restart(self):
        self.send(1, 0)
        self.send(1, 1, text="改成正常消息", edit=True)
        self.send(1, 2, date=self.epoch)
        self.send(2, 40)
        self.send(3, 80)
        self.assertFalse(self.deleted())
        restarted = Store()
        self.addCleanup(restarted.close)
        self.store.db.backup(restarted.db)
        self.bot = GroupBot(self.api, restarted, 999, "MyBot")
        self.addCleanup(self.bot.ocr.shutdown)
        self.addCleanup(self.bot.ai.shutdown)
        self.send(4, 120)
        self.assertEqual(self.deleted(), [4, 3, 2])

    def test_expiry_stale_and_observe_reset(self):
        self.set(rotation_hours=1)
        self.run_three()
        self.assertFalse(self.deleted())
        self.send(4, 81, date=self.epoch)
        self.minute = 141
        self.bot.rotation.retry()
        self.assertFalse(self.entries())
        self.set(rotation_hours=6, rotation_mode="observe")
        for i in range(5, 8):
            self.send(i, 40 * i)
        self.assertEqual(self.store.audit_page(CID)[0][0]["outcome"], "observed")
        self.set(rotation_mode="enforce", observe_only=True)
        for i in range(8, 11):
            self.send(i, 40 * i)
        self.assertFalse(self.deleted())
        self.set(observe_only=False)
        self.send(11, 440)
        self.assertEqual([r["mid"] for r in self.entries()], [11])
        self.set(anti_flood=False)
        self.send(12, 480)
        self.assertFalse(self.entries() or self.deleted())

    def test_no_weak_candidates_in_local_enforcement(self):
        self.send(1, 0)
        self.send(2, 40, text=MAYBE)
        self.send(3, 80)
        self.assertFalse(self.deleted())
        self.assertEqual(self.store.audit_page(CID)[0][0]["outcome"], "observed")

    def test_first_protected_and_trigger_only_mute(self):
        self.set(rotation_first="always", rotation_mode="mute", rotation_minutes=30)
        self.run_three()
        self.assertEqual(self.deleted(), [3, 2])
        self.assertEqual(self.mutes(), [4])
        self.assertEqual(self.calls("restrictChatMember")[0]["until_date"], int(time.time()) + 1800)
        self.assertFalse(self.calls("banChatMember"))

    def test_all_mute_once_including_first_and_repeated_user(self):
        self.set(rotation_mode="mute", rotation_scope="all")
        self.run_three()
        self.assertEqual(self.mutes(), [4, 3, 2])
        self.send(4, 120, uid=2)
        self.assertEqual(self.deleted(), [3, 2, 1, 4])
        self.assertEqual(self.mutes(), [4, 3, 2])
        self.assertEqual(self.store.stats(CID)["actions"], 3)

    def test_history_off_never_mutes_or_removes_prior_authors(self):
        self.set(rotation_mode="mute", rotation_scope="all", rotation_history=False)
        self.run_three()
        self.assertEqual(self.deleted(), [3])
        self.assertEqual(self.mutes(), [4])

    def test_same_message_and_split_promotion_in_captions(self):
        for i, text in enumerate(
            (
                "动动手指，轻松赚米，点·我·头像",
                "做任务领红包，点我头像",
                "视频点赞，日赚百元，详情点头像",
            ),
            1,
        ):
            self.send(i, i * 40, text="", caption=text, photo=[{"file_id": str(i)}])
        self.assertEqual(self.deleted(), [3, 2, 1])

    def test_missing_middle_ad_does_not_prevent_older_deletion(self):
        original = self.api.call

        def missing(name, **p):
            if name == "deleteMessage" and p["message_id"] == 2:
                raise TelegramAPIError(name, error_code=400)
            return original(name, **p)

        self.set(rotation_mode="mute", rotation_scope="all")
        with patch.object(self.api, "call", side_effect=missing):
            self.run_three()
        self.assertEqual(self.deleted(), [3, 1])
        self.assertEqual(self.mutes(), [4, 2])

    def test_previous_rule_has_priority_without_double_action(self):
        self.set(
            rotation_mode="mute", rotation_scope="all", promotion_mode="enforce", spam_guard_enabled=True
        )
        self.send(1, 0, text=slow.VIDEO)
        self.send(2, 40)
        self.send(3, 80, text=slow.VIDEO)
        self.assertEqual(self.deleted(), [1, 3, 2])
        self.assertEqual(self.mutes(), [3])

    def test_promoted_member_is_not_evidence(self):
        self.send(1, 0)
        self.send(2, 40)
        original = self.api.call

        def admin(name, **p):
            if name == "getChatMember" and p["user_id"] == 2:
                return {"status": "administrator"}
            return original(name, **p)

        with patch.object(self.api, "call", side_effect=admin):
            self.send(3, 80)
        self.assertFalse(self.deleted() or self.mutes())

    def test_missing_rights_or_trigger_failure_aborts_sweep(self):
        with patch.object(self.bot, "bot_can", return_value=False):
            self.run_three()
        self.assertFalse(self.deleted())
        original = self.api.call

        def fail(name, **p):
            if name == "deleteMessage":
                raise TelegramAPIError(name, error_code=403)
            return original(name, **p)

        with patch.object(self.api, "call", side_effect=fail):
            self.send(4, 120)
        self.assertFalse(self.deleted() or self.bot.rotation.pending)

    def fail_once(self, mid):
        original = self.api.call

        def fail(name, **p):
            if name == "deleteMessage" and p["message_id"] == mid:
                raise TelegramAPIError(name, error_code=429, retry_after=3)
            return original(name, **p)

        with patch.object(self.api, "call", side_effect=fail):
            self.run_three()
        self.assertTrue(self.bot.rotation.pending)
        self.minute = 81

    def test_retry_only_remaining_after_trigger_success(self):
        self.set(rotation_mode="mute", rotation_scope="all")
        self.fail_once(2)
        self.assertEqual(self.deleted(), [3])
        self.bot.rotation.retry()
        self.bot.rotation.retry()
        self.assertEqual(self.deleted(), [3, 2, 1])
        self.assertEqual(self.mutes(), [4, 3, 2])

    def test_retry_correction_revokes_evidence(self):
        self.fail_once(3)
        fp = self.entries()[0]["fingerprint"]
        self.store.db.execute(
            "INSERT INTO ai_lists VALUES(?,?,?,?,?)",
            (CID, "normal_fingerprint", fp, 1, int(time.time())),
        )
        self.bot.rotation.retry()
        self.assertFalse(self.deleted())

    def test_retry_whitelist_or_settings_change(self):
        self.fail_once(2)
        self.bot.ai.repo.list_change(CID, "user_white", 2, 1)
        self.bot.rotation.retry()
        self.assertEqual(self.deleted(), [3])

    def test_retry_edited_content(self):
        self.fail_once(3)
        self.send(1, 81, text="已改成正常文字", edit=True)
        self.bot.rotation.retry()
        self.assertFalse(self.deleted())

    def test_retry_mode_change(self):
        self.fail_once(3)
        self.set(rotation_mode="off")
        self.set(rotation_mode="enforce")
        self.bot.rotation.retry()
        self.assertFalse(self.deleted())

    def confirm(self):
        self.click(
            self.calls("editMessageText")[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        )

    def test_visual_controls_preview_and_permissions(self):
        self.set(rotation_mode="off")
        self.click("v:-1001:rotation")
        self.assertIn(REASON, self.calls("editMessageText")[-1]["text"])
        self.click("fh:-1001:rotation")
        self.assertIn("25%", self.calls("editMessageText")[-1]["text"])
        self.click("ad:-1001:rotmode:mute")
        with patch.object(self.bot, "bot_can", return_value=False):
            self.confirm()
        self.assertEqual(self.store.settings(CID)["rotation_mode"], "off")
        for key, value in (
            ("mode", "mute"),
            ("scope", "all"),
            ("first", "always"),
            ("opt", "semantic"),
            ("opt", "cadence"),
        ):
            self.click(f"ad:-1001:rot{key}:{value}")
            self.assertIn("确认后生效", self.calls("editMessageText")[-1]["text"])
            self.confirm()
        for key in ("hours", "limit", "users", "minutes"):
            step = 10 if key == "minutes" else 1
            self.click(f"n:-1001:rotation_{key}:+{step}:rotation")
        s = self.store.settings(CID)
        self.assertEqual(
            [
                s["rotation_" + key]
                for key in (
                    "mode",
                    "scope",
                    "first",
                    "cadence",
                    "semantic",
                    "hours",
                    "limit",
                    "users",
                    "minutes",
                )
            ],
            ["mute", "all", "always", False, False, 7, 4, 4, 20],
        )
        self.assertEqual(self.store.settings(-1002)["rotation_mode"], "off")
        self.assertEqual(s["slow_mode"], "off")
        self.assertEqual(s["cross_flood_mode"], "off")
        self.click("ad:-1001:rotmode:off", uid=15)
        self.assertEqual(self.store.settings(CID)["rotation_mode"], "mute")
        self.click("ad:-1001:rotmode:observe")
        self.set(rotation_hours=8)
        self.confirm()
        self.assertEqual(self.store.settings(CID)["rotation_mode"], "mute")
        for k, v in (
            ("hours", 25),
            ("users", 1),
            ("limit", 2),
            ("mode", "ban"),
            ("scope", "unknown"),
            ("first", "unknown"),
            ("minutes", 0),
        ):
            with self.assertRaises(ValueError):
                self.store.set(CID, "rotation_" + k, v)


class RotationAITests(ai.AIGuardFixture):
    def setUp(self):
        super().setUp()
        self.store.set(CID, "anti_flood", True)
        self.store.set(CID, "rotation_mode", "enforce")
        self.changes(observe_only=False)
        self.epoch = int(time.time())
        self.bot.ai.classifier = self.classify_job
        self.verdict = {**ai.AD, "category": "job", "intent": "redirect"}

    def classify_job(self, *args):
        self.calls.append(args)
        return self.verdict, {"input": 100, "output": 30, "total": 130}

    def post(self, mid, text):
        with patch("time.time", return_value=self.epoch + mid * 2400):
            self.group(text, mid=mid, uid=mid + 1)
            self.drain()

    def deleted(self):
        return [r["message_id"] for r in self.actions("deleteMessage")]

    def test_medium_trigger_only_uses_one_classification(self):
        self.post(1, ADS[0])
        self.post(2, ADS[1])
        self.post(3, MAYBE)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.deleted(), [3, 2, 1])
        self.assertFalse(self.actions("restrictChatMember"))

    def test_smart_first_keeps_model_only_first(self):
        self.post(1, MAYBE)
        self.post(2, ADS[1])
        self.post(3, ADS[2])
        self.assertEqual(self.deleted(), [3, 2])
        self.assertEqual(len(self.calls), 1)

    def test_model_cannot_make_three_weak_posts_a_campaign(self):
        for mid, text in enumerate((MAYBE, "兼职机会，详情见主页", "点我头像，做任务"), 1):
            self.post(mid, text)
        self.assertEqual(len(self.calls), 3)
        self.assertFalse(self.deleted() or self.actions("restrictChatMember"))

    def test_normal_or_low_confidence_is_not_evidence(self):
        self.verdict = {**self.verdict, "label": "normal", "intent": "none"}
        self.post(1, MAYBE)
        self.verdict = {**ai.AD, "category": "job", "confidence": 0.79}
        self.post(2, "点我头像，做任务")
        self.post(3, ADS[0])
        self.post(4, ADS[1])
        self.assertFalse(self.deleted())

    def test_ai_observation_does_not_authorize_removal(self):
        self.changes(observe_only=True)
        self.post(1, MAYBE)
        self.post(2, ADS[1])
        self.post(3, ADS[2])
        self.assertFalse(self.deleted())

    def test_no_external_call_when_semantics_disabled(self):
        self.changes(semantic_enabled=False)
        self.post(1, MAYBE)
        self.post(2, ADS[1])
        self.post(3, ADS[2])
        self.assertFalse(self.calls or self.deleted())

    def test_failed_model_never_creates_evidence(self):
        self.bot.ai.classifier = lambda *a: (_ for _ in ()).throw(TimeoutError())
        self.post(1, ADS[0])
        self.post(2, MAYBE)
        self.post(3, ADS[2])
        self.assertFalse(self.deleted() or self.actions("restrictChatMember"))

    def test_switching_ai_to_observe_invalidates_prior_ai_evidence(self):
        self.post(1, ADS[0])
        self.post(2, MAYBE)
        self.changes(observe_only=True)
        self.post(3, ADS[2])
        self.assertFalse(self.deleted())
