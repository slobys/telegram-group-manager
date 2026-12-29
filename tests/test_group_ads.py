"""Mixed campaigns through real update handlers, a fake Telegram API and SQLite."""

import time
import unittest
from unittest.mock import patch

from app.api import TelegramAPIError
from app.group_ads import classify, REASON
from app.service import GroupBot
from app.store import Store
from tests import test_rotation as base

CID = base.CID
ADS = (
    "刷抖音，每天轻松赚300。",
    "菠莱足球篮球包赢 日赚5千",
    "低价机场节点出售，私聊购买",
    "投资理财保本高收益，联系我领取方案",
)
TIMES = (0, 20, 70, 190)


class GroupAdTests(unittest.TestCase):
    calls = base.RotationTests.calls
    batches = base.RotationTests.batches
    click = base.RotationTests.click
    confirm = base.RotationTests.confirm
    set = base.RotationTests.set
    deleted = base.RotationTests.deleted
    post = base.RotationTests.post
    mutes = base.RotationTests.mutes

    def setUp(self):
        base.RotationTests.setUp(self)
        self.set(rotation_mode="off", groupad_mode="enforce")

    def entries(self):
        return [dict(r) for r in self.bot.store.db.execute("SELECT * FROM group_ads ORDER BY mid")]

    def wave(self, start=1, uid=None, topics=None, times=TIMES, ads=ADS):
        for i, (minute, text) in enumerate(zip(times, ads)):
            self.post(
                i + start,
                minute,
                text,
                uid=uid[i] if uid else i + 2,
                message_thread_id=topics[i] if topics else None,
            )

    def test_actual_intervals_and_unrelated_chat(self):
        self.set(rotation_mode="enforce", rotation_cadence=False, slow_mode="enforce")
        self.post(1, 0, ADS[0], uid=2)
        self.post(2, 20, ADS[1], uid=3)
        self.post(3, 40, "OpenWrt 怎么配置？", uid=2)
        self.post(4, 70, ADS[2], uid=4)
        self.post(5, 112, "机场特价 19 元，有人测试过吗？", uid=5)
        self.assertFalse(self.deleted())
        self.post(6, 190, ADS[3], uid=2)
        self.assertEqual(self.deleted(), [6, 4, 2, 1])
        self.assertFalse(self.mutes() or self.batches())
        self.assertEqual(
            [r["category"] for r in self.entries()], ["job", "gambling", "proxy", "investment"]
        )
        self.assertNotIn(ADS[0], str(self.entries()))
        self.assertTrue(
            all(
                r["reason"] == REASON and r["outcome"] == "deleted"
                for r in self.store.audit_page(CID)[0]
            )
        )

    def test_categories_and_standalone_signals(self):
        for a, category in zip(
            (
                *ADS,
                "足球篮球包赢，日赚5千",
                "同城约炮，预约上门，私聊我",
                "会员代充特价，联系客服",
                "ESIM 流量卡低价出售，联系我",
                "出租波场能量，私聊我",
                "看·这·就能铮！·唰/斗/音",
            ),
            (
                "job",
                "gambling",
                "proxy",
                "investment",
                "gambling",
                "adult",
                "membership",
                "sim",
                "energy",
                "job",
            ),
        ):
            self.assertEqual(classify({"text": a}), (category, 2), a)
        for a in (
            "注意低价机场节点出售，私聊购买",
            "低价机场套餐，有兴趣私聊我交流购买经验",
            "今天上班兼职日结，有事私聊我",
            "机场节点低价，私聊交流",
            "VPS 低价 10 元一年",
            "找兼职，日结联系我",
            "私聊了解副业",
            "大家帮忙举报，" + ADS[2],
            "别信" + ADS[3],
            "听说" + ADS[1],
            "短视频点赞，日赚300 是假的",
            "你见过刷抖音赚钱的消息吗？",
            "请问有没有靠谱机场，联系我",
            "投资理财高收益，私聊交流",
            "https://example.org/出售/机场/私聊购买",
            "OpenWrt GitHub VPN 代理节点 AI",
            "我朋友在做兼职，工资日结，联系我",
            "今晚看足球篮球包赢，日赚5千",
            "不建议低价机场套餐，私聊购买",
        ):
            self.assertIsNone(classify({"text": a}), a)

    def test_non_ad_families_do_not_accumulate(self):
        self.wave(
            ads=(
                "OpenWrt 怎么设置代理？",
                "GitHub 项目 https://example.org",
                "AI 模型能本地跑吗",
                "低价机场推荐",
            )
        )
        self.assertFalse(self.entries() or self.deleted())

    def test_protected_and_ambiguous_context(self):
        for i, kw in enumerate(
            (
                {"uid": 1},
                {"quote": {"text": ADS[0]}},
                {"reply_to_message": {"message_id": 97}},
                {"forward_origin": {"type": "user"}},
                {"media_group_id": "album"},
                {"entities": [{"type": "code", "offset": 0, "length": 4}]},
                {"via_bot": {"id": 43}},
                {"from": {"id": 9, "is_bot": True}},
                {"date": self.epoch - 500},
            ),
            1,
        ):
            self.post(i, 10 * i, ADS[0], **kw)
        self.assertFalse(self.entries() or self.deleted())

    def test_off_and_same_kind_rule_do_not_combine_groups(self):
        self.assertEqual(self.store.settings(-1002)["groupad_mode"], "off")
        self.set(groupad_mode="off", rotation_mode="enforce", rotation_cadence=False)
        self.wave()
        self.assertFalse(self.entries() or self.deleted())
        self.set(groupad_mode="enforce")
        self.store.set(-1002, "groupad_mode", "enforce")
        self.wave(start=5, times=(200, 220, 230))
        self.post(8, 240, ADS[3], uid=5, cid=-1002)
        self.assertFalse(self.deleted())

    def test_thresholds_are_conjunctive(self):
        self.wave(uid=(2, 3, 2, 3))
        self.assertFalse(self.deleted())
        self.set(groupad_users=4)
        self.wave(start=5, ads=ADS[:2] * 2)
        self.assertFalse(self.deleted())
        self.set(groupad_types=2, groupad_limit=5)
        self.wave(start=9, ads=ADS[:2] * 2)
        self.assertFalse(self.deleted())
        self.post(13, 225, ADS[2], uid=6)
        self.assertEqual(self.deleted(), [13, 12, 11, 10, 9])

    def test_caption_and_short_window(self):
        self.set(groupad_limit=3)
        self.wave(times=(0, 1))
        self.post(3, 2, "", caption=ADS[2], photo=[{"file_id": "fake"}], uid=4)
        self.assertEqual(self.deleted(), [3, 2, 1])

    def test_topic_scoping(self):
        topics = (12, 42, 12, 42)
        self.wave(topics=topics)
        self.assertFalse(self.deleted())
        self.set(groupad_topics=True)
        self.wave(start=5, topics=topics)
        self.assertEqual(self.deleted(), [8, 7, 6, 5])

    def test_stale_and_expiry(self):
        self.wave(times=(0, 20, 70, 361))
        self.assertFalse(self.deleted())
        self.bot.group_ads.retry()
        self.assertEqual([r["mid"] for r in self.entries()], [2, 3, 4])
        self.post(5, 362, ADS[0], uid=2)
        self.assertEqual(self.deleted(), [5, 4, 3, 2])

    def test_observe_switch_and_global_off_reset(self):
        self.set(groupad_mode="observe")
        self.wave()
        self.assertEqual(self.store.audit_page(CID)[0][0]["outcome"], "observed")
        self.set(groupad_mode="mute", observe_only=True)
        self.wave(start=5)
        self.assertFalse(self.deleted() or self.mutes())
        self.set(observe_only=False, anti_flood=False)
        self.wave(start=9)
        self.assertFalse(self.entries())
        self.set(anti_flood=True)
        self.post(13, 191, ADS[0], uid=6)
        self.assertFalse(self.deleted())

    def test_mute_dedup_replay_and_first_protection(self):
        self.set(groupad_mode="mute", groupad_scope="all", groupad_first="always")
        self.wave(uid=(2, 3, 4, 3))
        self.post(4, 190, ADS[3], uid=3)
        self.assertEqual(self.deleted(), [4, 3, 2])
        self.assertEqual(self.mutes(), [3, 4])

    def test_no_backfill_or_retrospective_punishment(self):
        self.set(groupad_mode="mute", groupad_history=False, groupad_scope="all")
        self.wave()
        self.assertEqual(self.deleted(), [4])
        self.assertEqual(self.mutes(), [5])

    def test_user_and_domain_allowlists(self):
        self.bot.ai.repo.list_change(CID, "user_white", 2, 1)
        self.store.add_filter(CID, "domain", "example.org", "")
        self.bot.ai.repo.list_change(CID, "domain_white", "example.net", 1)
        self.post(1, 0, ADS[0], uid=2)
        self.post(2, 20, ADS[2] + " https://foo.example.org", uid=3)
        self.post(
            3,
            70,
            ADS[2],
            uid=4,
            entities=[{"type": "text_link", "url": "https://example.net", "offset": 0, "length": 2}],
        )
        self.assertFalse(self.entries())
        self.post(4, 80, ADS[2] + " https://other.org", uid=4)
        self.assertEqual(len(self.entries()), 1)
        self.bot.ai.repo.list_change(CID, "domain_white", "other.org", 1)
        self.assertFalse(self.entries())

    def test_edited_message_and_restart(self):
        self.wave(times=TIMES[:3])
        self.post(1, 72, "已改成正常文字", edit=True)
        self.post(1, 73, ADS[0])
        restarted = Store()
        self.addCleanup(restarted.close)
        self.store.db.backup(restarted.db)
        self.bot = GroupBot(self.api, restarted, 999, "MyBot")
        self.addCleanup(self.bot.ocr.shutdown)
        self.addCleanup(self.bot.ai.shutdown)
        self.post(4, 190, ADS[3], uid=5)
        self.assertFalse(self.deleted())
        self.post(5, 200, ADS[0], uid=6)
        self.assertEqual(self.deleted(), [5, 4, 3, 2])

    def test_new_admin_removed_from_counts(self):
        self.wave(times=TIMES[:3])
        original = self.api.call

        def promoted(name, **p):
            if name == "getChatMember" and p.get("user_id") == 2:
                return {"status": "administrator"}
            return original(name, **p)

        with patch.object(self.api, "call", side_effect=promoted):
            self.post(4, 190, ADS[3], uid=5)
            self.assertFalse(self.deleted())
            self.post(5, 210, ADS[0], uid=6)
        self.assertEqual(self.deleted(), [5, 4, 3, 2])

    def fail_once(self, mid):
        original = self.api.call

        def fail(name, **p):
            if name == "deleteMessage" and p["message_id"] == mid:
                raise TelegramAPIError(name, error_code=429, retry_after=3)
            return original(name, **p)

        with patch.object(self.api, "call", side_effect=fail):
            self.wave()
        self.assertTrue(self.bot.group_ads.pending)
        self.minute += 1

    def test_retry_only_remaining_once(self):
        self.set(groupad_mode="mute", groupad_scope="all")
        self.fail_once(3)
        self.bot.group_ads.retry()
        self.bot.group_ads.retry()
        self.assertEqual(self.deleted(), [4, 3, 2, 1])
        self.assertEqual(self.mutes(), [5, 4, 3, 2])

    def test_retry_corrected_or_whitelisted_evidence(self):
        self.fail_once(4)
        fp = self.entries()[0]["fingerprint"]
        self.store.db.execute(
            "INSERT INTO ai_lists VALUES(?,?,?,?,?)",
            (CID, "normal_fingerprint", fp, 1, int(time.time())),
        )
        self.bot.group_ads.retry()
        self.assertFalse(self.deleted())

    def test_retry_allowlist_or_edit(self):
        self.fail_once(3)
        self.bot.ai.repo.list_change(CID, "user_white", 2, 1)
        self.bot.group_ads.retry()
        self.assertEqual(self.deleted(), [4])

    def test_retry_policy_changed(self):
        self.fail_once(4)
        self.set(groupad_limit=3)
        self.bot.group_ads.retry()
        self.assertFalse(self.deleted())

    def test_permission_failure_does_not_mute(self):
        self.set(groupad_mode="mute", groupad_scope="all")
        with patch.object(self.bot, "bot_can", return_value=False):
            self.wave()
        self.assertFalse(self.deleted() or self.mutes())

    def test_overlap_with_same_category(self):
        self.set(
            groupad_mode="mute",
            groupad_scope="all",
            groupad_limit=5,
            rotation_mode="mute",
            rotation_scope="all",
        )
        self.wave(
            times=(0, 13, 20, 40, 80),
            ads=(ADS[0], ADS[1], ADS[2], base.ADS[1], base.ADS[2]),
            uid=(2, 3, 4, 5, 6),
        )
        self.assertEqual(self.deleted(), [5, 4, 1, 3, 2])
        self.assertEqual(self.mutes(), [6, 5, 2, 4, 3])

    def test_rate_limited_overlapping_trigger_resumes_both_windows(self):
        self.set(groupad_limit=5, rotation_mode="enforce")
        original = self.api.call
        attempts = []

        def fail(name, **p):
            if name == "deleteMessage":
                attempts.append(p["message_id"])
                raise TelegramAPIError(name, error_code=429, retry_after=5)
            return original(name, **p)

        with patch.object(self.api, "call", side_effect=fail):
            self.wave(
                times=(0, 13, 20, 40, 80),
                ads=(ADS[0], ADS[1], ADS[2], base.ADS[1], base.ADS[2]),
                uid=(2, 3, 4, 5, 6),
            )
        self.assertEqual(attempts, [5])
        self.minute += 1
        self.bot.rotation.retry()
        self.assertEqual(self.deleted(), [5, 4, 1, 3, 2])

    def test_negative_model_verdict_with_same_version_removes_evidence(self):
        self.wave(times=TIMES[:3])
        row = self.entries()[0]
        item = {"cid": CID, "mid": 1, "uid": 2, "version": row["fingerprint"], "rotation_only": True}
        with patch.object(self.bot.ai, "_valid", return_value=True):
            self.bot.ai._apply_verdict(item, {"label": "normal"}, "cache")
        self.post(4, 190, ADS[3], uid=5)
        self.assertFalse(self.deleted())

    def test_expanding_allowlist_cancels_pending_wave(self):
        self.fail_once(4)
        self.store.add_filters_bulk(CID, "domain", [("example.org", "")])
        self.bot.group_ads.retry()
        self.assertFalse(self.deleted() or self.entries())

    def test_only_latest_twelve_and_no_replacements_on_retry(self):
        self.set(groupad_limit=12, groupad_types=4)
        for mid in range(1, 13):
            self.post(mid, mid * 4, ADS[mid % 3], uid=2 + mid % 3)
        self.assertFalse(self.deleted())
        original = self.api.call

        def fail(name, **p):
            if name == "deleteMessage":
                raise TelegramAPIError(name, error_code=429, retry_after=4)
            return original(name, **p)

        with patch.object(self.api, "call", side_effect=fail):
            self.post(13, 55, ADS[3], uid=6)
        self.assertTrue(self.bot.group_ads.pending)
        self.post(2, 56, "正常聊天", uid=4, edit=True)
        self.bot.group_ads.retry()
        self.assertFalse(self.deleted())

    def test_stale_preview_and_non_admin_cannot_enable(self):
        self.set(groupad_mode="off")
        self.click("ad:-1001:gmode:mute", uid=13)
        self.assertEqual(self.store.settings(CID)["groupad_mode"], "off")
        self.click("ad:-1001:gmode:mute")
        self.set(groupad_hours=7)
        self.confirm()
        self.assertEqual(self.store.settings(CID)["groupad_mode"], "off")

    def test_menu_permissions_and_preview(self):
        self.set(groupad_mode="off")
        self.click("v:-1001:groupads")
        self.assertIn(REASON, self.calls("editMessageText")[-1]["text"])
        self.click("fh:-1001:groupads")
        self.assertIn("仅观察", self.calls("editMessageText")[-1]["text"])
        self.click("ad:-1001:gmode:mute")
        with patch.object(self.bot, "bot_can", return_value=False):
            self.confirm()
        self.assertEqual(self.store.settings(CID)["groupad_mode"], "off")
        for key, value in (
            ("mode", "mute"),
            ("scope", "all"),
            ("first", "always"),
            ("opt", "topics"),
            ("opt", "history"),
        ):
            self.click(f"ad:-1001:g{key}:{value}")
            self.assertIn("确认后生效", self.calls("editMessageText")[-1]["text"])
            self.confirm()
        for key in ("hours", "limit", "users", "types", "minutes"):
            self.click(f"n:-1001:groupad_{key}:+{10 if key == 'minutes' else 1}:groupads")
        s = self.store.settings(CID)
        self.assertEqual(
            [
                s["groupad_" + k]
                for k in (
                    "mode",
                    "scope",
                    "first",
                    "topics",
                    "history",
                    "hours",
                    "limit",
                    "users",
                    "types",
                    "minutes",
                )
            ],
            ["mute", "all", "always", True, False, 7, 5, 4, 4, 20],
        )
        self.assertEqual(self.store.settings(-1002)["groupad_mode"], "off")
        self.assertEqual(s["rotation_mode"], "off")

    def test_invalid_inputs(self):
        for key, val in (
            ("mode", "ban"),
            ("first", "bad"),
            ("scope", "everyone"),
            ("users", 2),
            ("types", 1),
            ("hours", 25),
            ("limit", 13),
        ):
            with self.assertRaises(ValueError):
                self.set(**{"groupad_" + key: val})
