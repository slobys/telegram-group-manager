"""Cross-account scenarios through the real update pipeline, with no Telegram network."""

import json
import time
import unittest
from unittest.mock import patch

from app.api import TelegramAPI, TelegramAPIError
from app.service import RESTRICTED
from tests import test_cross_flood as base

AD = base.AD
COPY = "低价机场节点，全球高速线路，限时优惠，私聊购买 "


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

    def coordinated(self, *, only=False, **overrides):
        self.enable_all("mute")
        for name, value in dict(
            cross_ad_enabled=True, cross_regular_enabled=not only, **overrides
        ).items():
            self.store.set(-1001, name, value)

    def three_posts(self, start=1, text=AD, **fields):
        for mid, uid in enumerate((2, 3, 4), start):
            self.group(uid, mid, text + base.TAILS[mid % 5], **fields)

    def rotating(self, start=1, targets=("@Alpha123", "@Bravo567", "https://t.me/Charlie42"), **extra):
        for i, target in enumerate(targets):
            self.group(2 + i, start + i, COPY + target, **extra)

    def test_wholesale_phone_wave_with_different_separators(self):
        from tests.test_promotion import WHOLESALE
        self.coordinated(only=True)
        for mid,text in enumerate((WHOLESALE,"六折出水果机正品全新批发价","六 折 出 水 果 机，正 品 全 新 批 发 价"),1):
            self.group(mid+1,mid,text)
            if mid < 3:
                self.assertFalse(self.deleted())
        self.assertCountEqual(self.deleted(),[1,2,3])
        self.assertCountEqual([p["user_id"] for p in self.calls("restrictChatMember")],[2,3,4])

    def test_template_panel_permissions_confirm_and_limits(self):
        self.coordinated(only=True)
        self.rotating()
        self.assertFalse(self.deleted())
        self.click("v:-1001:crossad")
        self.assertIn("v:-1001:crosstpl", str(self.page()["reply_markup"]))
        self.click("v:-1001:crosstpl")
        buttons = {
            b.get("callback_data") for row in self.page()["reply_markup"]["inline_keyboard"] for b in row
        }
        self.assertIn("fh:-1001:crosstpl", buttons)
        self.click("fh:-1001:crosstpl")
        self.assertIn("至少两组", self.page()["text"])
        self.assertIn("cross-account-flood.html#", str(self.page()["reply_markup"]))
        self.click("ad:-1001:xtpl:cross_tpl_enabled", uid=3)
        self.click("ad:-1001:xtpl:cross_ad_enabled")
        self.click("t:-1001:cross_tpl_enabled")
        self.assertFalse(self.bot.admin_ui.drafts)
        for denied in ("can_delete_messages", "can_restrict_members"):
            self.click("ad:-1001:xtpl:cross_tpl_enabled")
            with patch.object(self.bot, "bot_can", side_effect=lambda cid, right: right != denied):
                self.confirm()
            self.assertFalse(self.store.settings(-1001)["cross_tpl_enabled"])
        for option in ("enabled", "links", "handles", "contacts", "prices", "tails"):
            key = "cross_tpl_" + option
            old = self.store.settings(-1001)[key]
            cb = f"ad:-1001:xtpl:{key}"
            self.assertIn(cb, buttons)
            self.click(cb)
            self.assertEqual(self.store.settings(-1001)[key], old)
            self.assertIn("广告模板识别", self.page()["text"])
            self.confirm()
            self.assertIn("至少两组", self.page()["text"])
            self.assertEqual(self.store.settings(-1001)[key], not old)
            self.assertEqual(self.store.settings(-1002)[key], old)
        for field, initial, step in (
            ("window", 120, 5),
            ("users", 3, 1),
            ("limit", 3, 1),
            ("similarity", 90, 1),
            ("min_chars", 12, 1),
        ):
            key = "cross_tpl_" + field
            cb = f"n:-1001:{key}:+{step}:crosstpl"
            self.assertIn(cb, buttons)
            self.click(cb)
            self.click(f"n:-1001:{key}:+{2 * step}:crosstpl")
            self.click(f"n:-1001:{key}:+{step}:crossad")
            self.assertEqual(self.store.settings(-1001)[key], initial + step)
        self.assertEqual(self.store.settings(-1001)["cross_ad_users"], 3)
        self.click("ad:-1001:xtpl:cross_tpl_prices")
        self.store.set(-1001, "cross_tpl_limit", 5)
        self.confirm()
        self.assertTrue(self.store.settings(-1001)["cross_tpl_prices"])

    def test_template_mixed_destinations_smart_first_redaction_and_audit(self):
        self.coordinated(only=True, cross_tpl_enabled=True, cross_tpl_similarity=100)
        self.group(2, 1, COPY + "@ABC123 123🔥")
        self.group(3, 2, COPY + "@DEF456 ＃４５６")
        self.assertFalse(self.deleted())
        self.group(4, 3, COPY + "https://t.me/XXX789?start=Secret123")
        self.assertCountEqual(self.deleted(), [1, 2, 3])
        self.assertCountEqual([p["user_id"] for p in self.calls("restrictChatMember")], [2, 3, 4])
        event = self.bot.campaigns.get(-1001, 1)
        self.assertEqual((event["kind"], event["minimum"]), ("广告模板识别", 100))
        self.assertEqual(json.loads(event["sample"])["decision"], "promotion")
        self.assertIn("机场节点", event["sample"])
        for word in ("abc123", "def456", "xxx789", "secret123", "t.me"):
            self.assertNotIn(word, (event["sample"] + str(self.bot.cross_guard.records)).lower())
        self.click("ad:-1001:event:1")
        self.assertIn("广告模板识别 ≥ 100%", self.page()["text"])
        self.click("v:-1001:audit")
        self.assertIn("识别：广告模板识别", self.page()["text"])

    def test_template_contacts_and_query_variations(self):
        self.coordinated(only=True, cross_tpl_enabled=True, cross_tpl_similarity=100)
        self.rotating(
            targets=(
                "微信：abc112",
                "QQ 12345678",
                "手机号：13800000002",
                "+1 202 555 0123",
                "sale12@example.org",
                "https://example.com/offer?ref=3",
                "t.me/example33",
                "https://shop.example/sale?aff=X2",
            )
        )
        self.assertCountEqual(self.deleted(), range(1, 9))
        self.assertNotIn("example.org", self.bot.campaigns.get(-1001, 1)["sample"])

    def test_template_caption_utf16_entities_buttons_and_media_identity(self):
        self.coordinated(only=True, cross_tpl_enabled=True, cross_tpl_similarity=100)
        head = "🚀 " + COPY
        offset = len(head.encode("utf-16-le")) // 2
        photo = [{"file_unique_id": "same"}]
        for i in range(1, 4):
            self.group(
                i + 1,
                i,
                "",
                caption=head + "点击这里",
                photo=photo if i > 1 else [{"file_unique_id": "other"}],
                caption_entities=[
                    dict(type="text_link", offset=offset, length=4, url=f"https://demo.test/?ref={i}")
                ],
            )
        self.assertFalse(self.deleted())
        self.group(
            5,
            4,
            "",
            caption=head,
            photo=photo,
            reply_markup={
                "inline_keyboard": [[{"text": "点击这里", "url": "https://demo.test/?ref=4"}]]
            },
        )
        self.group(
            6,
            5,
            "",
            caption=head + "客服",
            photo=photo,
            caption_entities=[dict(type="text_mention", offset=offset, length=2, user={"id": 1234})],
        )
        self.assertCountEqual(self.deleted(), [2, 3, 4, 5])

    def test_template_each_field_can_be_preserved(self):
        from app.store import DEFAULTS

        for field, target in (
            ("handles", "@Agent{}"),
            ("links", "https://example.com/offer?ref={}"),
            ("contacts", "微信:Person{}"),
            ("tails", "@Agent{} 10{}"),
            ("tails", "@Agent{} {}!"),
        ):
            with self.subTest(field=field):
                guard = base.CrossAccountGuard()
                conf = {
                    **DEFAULTS,
                    "cross_flood_mode": "enforce",
                    "cross_ad_enabled": True,
                    "cross_tpl_enabled": True,
                    "cross_regular_enabled": False,
                    "cross_tpl_" + field: False,
                }
                for i in range(1, 4):
                    self.assertIsNone(
                        guard.check(base.message(i + 1, i, COPY + target.format(i, i)), conf)
                    )
        self.coordinated(only=True, cross_tpl_enabled=True)
        self.store.set(-1001, "cross_ad_enabled", False)
        self.rotating()
        self.assertFalse(self.deleted())

    def test_template_prices_protected_by_default_and_optional_only_for_amounts(self):
        self.coordinated(only=True, cross_tpl_enabled=True)
        for i in range(1, 4):
            self.group(i + 1, i, COPY + f"月付 {i}9.90 元 @Shop{i}abc")
        self.assertFalse(self.deleted())
        self.store.set(-1001, "cross_tpl_prices", True)
        for i in range(1, 4):
            self.group(i + 1, i + 3, COPY + f"月付 {i}9.90 元 @Shop{i}abc")
        self.assertCountEqual(self.deleted(), [4, 5, 6])
        for i in range(1, 4):
            self.group(i + 1, i + 6, COPY + f"年付 $ {i}9.9 端口 443{i} @Shop{i}abc")
        self.assertCountEqual(self.deleted(), [4, 5, 6])

    def test_template_no_punishment_for_discussion_reports_or_ambiguous_posts(self):
        from app.store import DEFAULTS

        conf = {
            **DEFAULTS,
            "cross_flood_mode": "enforce",
            "cross_ad_enabled": True,
            "cross_tpl_enabled": True,
            "cross_regular_enabled": False,
            "cross_tech": False,
            "cross_code": False,
        }
        for copy, extra in (
            ("GitHub 上的 OpenWrt 固件下载地址在这里 {}", {}),
            ("这家 VPS 低价套餐测速分享，联系 {}", {}),
            ("咨询一下 VPN 低价机场节点最新价格 {}", {}),
            ("本周整理的节点限时优惠月付20元 {}", {}),
            ("我看到的机场限时优惠月付20元 {}", {}),
            (COPY + "t.me/{}，别信", {}),
            (COPY + "Telegram: https://github.com/demo/{}", {}),
            ("这是我看到的节点套餐限时优惠 {}", {}),
            ("出售机场节点，私聊购买 {}", {}),
            ("别信 " + COPY + "{}", {}),
            ("反诈提醒 " + COPY + "{}", {}),
            ("求助 " + COPY + "{}", {}),
            (COPY + "{} ？", {}),
            (COPY + "{} 是骗局吗", {}),
            (COPY + "{} 这是广告吗", {}),
            ("转发自 " + COPY + "{}", {}),
            (COPY + "{}", {"quote": {"text": "原文"}}),
            (COPY + "{}", {"reply_to_message": {"message_id": 99}}),
            (COPY + "{}", {"entities": [{"type": "code", "offset": 2, "length": 5}]}),
            (
                COPY + "{}",
                {
                    "entities": [
                        {"type": "text_link", "offset": 555, "length": 3, "url": "https://example.org"}
                    ]
                },
            ),
            ("/help " + COPY + "{}", {}),
            ("curl https://demo.test " + COPY + "{}", {}),
            (COPY + "https://github.com/owner/{}", {}),
            (COPY + "https://docs.demo.org/{}", {}),
            (COPY + "https://10.0.0.1/{}", {}),
            (COPY + "https://demo.test:443/{}", {}),
            (COPY + "OpenWrt 24.10.{0} @abc12{0}", {}),
            (COPY + "10.0.0.{0}:443 @abc12{0}", {}),
        ):
            with self.subTest(copy=copy, extra=extra):
                guard = base.CrossAccountGuard()
                for i in range(1, 4):
                    msg = base.message(
                        i + 1, i, copy.format(f"@SaleBot{i}" if "{0}" not in copy else i), **extra
                    )
                    self.assertIsNone(guard.check(msg, conf))
                if "{0}" not in copy:
                    self.assertFalse(any("tpl" in row for row in guard.records.values()))

    def test_template_independent_window_minimum_accounts_and_targets(self):
        self.coordinated(
            only=True,
            cross_tpl_enabled=True,
            cross_ad_limit=8,
            cross_tpl_limit=4,
            cross_tpl_users=4,
            cross_tpl_window=5,
        )
        self.group(6, 1, COPY + "@OldTarget", date=int(time.time()) - 10)
        self.group(7, 2, COPY + "@OtherTopic", message_thread_id=10)
        self.rotating(start=3, targets=("@SameContact",) * 4)
        self.assertFalse(self.deleted())
        self.group(3, 7, COPY + "@OtherContact")
        self.assertCountEqual(self.deleted(), range(3, 8))

    def test_template_query_case_disguised_links_and_original_energy_ad(self):
        self.coordinated(only=True, cross_tpl_enabled=True, cross_ad_limit=9)
        self.rotating(targets=tuple("https://demo.test/order?ref=" + ref for ref in ("Ab", "ab", "aB")))
        self.assertCountEqual(self.deleted(), [1, 2, 3])
        energy = "⚡ 转 USDT 别再烧 TRX！旺旺租波场能量，65K 能量 1 小时约 1.98 TRX，每笔省约 4.5 TRX。每天免费 1 次，另售 eSIM 只要 20.9 USDT 👉 "
        for i, target in enumerate(
            ("@TRXGO_APP", "t[.]me/Agent888", "hxxps://sale[.]test/energy?aff=002"), 4
        ):
            self.group(i + 1, i, energy + target)
        self.assertCountEqual(self.deleted(), range(1, 7))

    def test_template_early_link_filter_and_later_trigger_do_not_delete_twice(self):
        self.coordinated(only=True, cross_tpl_enabled=True)
        self.store.set(-1001, "block_links", True)
        self.rotating(targets=("https://example.org/a", "https://example.org/b", "@ThirdSale"))
        self.assertCountEqual(self.deleted(), [1, 2, 3])
        self.assertCountEqual([p["user_id"] for p in self.calls("restrictChatMember")], [2, 3, 4])

    def test_template_review_sample_masks_long_identifiers_before_truncation(self):
        self.coordinated(only=True, cross_tpl_enabled=True)
        secret = "abc" * 100
        for i in range(1, 4):
            self.group(i + 1, i, COPY + "编号" + secret + "结束 微信:SaleBot" + str(i))
        sample = json.loads(self.bot.campaigns.get(-1001, 1)["sample"])
        self.assertIn("[identifier]", sample["text"])
        self.assertNotIn("abcabc", sample["text"])
        self.assertNotIn("salebot", sample["text"])
        self.assertTrue(sample["fingerprint"])

    def test_template_small_index_is_bounded_and_can_be_cleared(self):
        from app.store import DEFAULTS

        guard = base.CrossAccountGuard(max_records=8, max_buckets=12)
        s = {
            **DEFAULTS,
            "cross_flood_mode": "enforce",
            "cross_ad_enabled": True,
            "cross_tpl_enabled": True,
            "cross_match": "similar",
        }
        for mid in range(1, 65):
            guard.check(base.message(2, mid, COPY + f"月付{mid}元 @Sales{mid}"), s)
            self.assertLessEqual(len(guard.buckets), 12)
            self.assertLessEqual(len(guard.records), 8)
        self.assertTrue(any("tpl" in r for r in guard.records.values()))
        guard.clear(-1001)
        self.assertFalse(guard.records or guard.buckets or guard.anchors or guard.active)

    def test_template_similarity(self):
        self.coordinated(only=True, cross_tpl_enabled=True)
        for offset, ratio in ((0, 100), (3, 90)):
            self.bot.cross_guard.clear(-1001)
            self.store.set(-1001, "cross_tpl_similarity", ratio)
            for i, word in enumerate(("全球", "全网", "全球"), 1):
                self.group(i + 1, offset + i, COPY.replace("全球", word) + f"@Agent{i}")
            self.assertCountEqual(self.deleted(), [] if ratio == 100 else [4, 5, 6])

    def test_template_overlap_with_fixed_destination_and_other_rules(self):
        self.coordinated(cross_tpl_enabled=True)
        for i, (uid, target) in enumerate(
            (
                (2, "Alpha"),
                (3, "Bravo"),
                (4, "Alpha"),
                (3, "Alpha"),
                (2, "Alpha"),
                (5, "Alpha"),
                (6, "Alpha"),
                (5, "Bravo"),
            ),
            1,
        ):
            self.group(uid, i, COPY + "@" + target)
        self.assertCountEqual(self.deleted(), range(1, 9))
        self.assertCountEqual([p["user_id"] for p in self.calls("restrictChatMember")], [2, 3, 4, 5, 6])
        self.assertIsNone(self.bot.campaigns.get(-1001, 2))

    def test_template_observe_trigger_only_and_always_keep_first(self):
        self.coordinated(only=True, cross_tpl_enabled=True, cross_flood_mode="observe")
        self.rotating()
        self.assertFalse(self.deleted() or self.calls("restrictChatMember"))
        self.assertTrue(self.bot.campaigns.get(-1001, 1)["observing"])
        self.bot.cross_guard.clear(-1001)
        self.store.set(-1001, "cross_flood_mode", "enforce")
        self.store.set(-1001, "cross_first_mode", "always")
        self.store.set(-1001, "cross_penalty_scope", "trigger")
        self.rotating(4)
        self.assertCountEqual(self.deleted(), [5, 6])
        self.assertEqual([p["user_id"] for p in self.calls("restrictChatMember")], [4])

    def test_template_retry_revalidates_distinct_destinations_and_whitelist(self):
        self.coordinated(only=True, cross_tpl_enabled=True, cross_ad_limit=8, cross_tpl_limit=4)
        with self.limited("deleteMessage"):
            for i in range(1, 6):
                self.group(i + 1, i, COPY + ("@OtherTarget" if i == 2 else "@SameTarget"))
        self.assertTrue(self.bot.campaigns.pending)
        self.bot.ai.repo.list_change(-1001, "user_white", "3", 1)
        self.retry_all()
        self.assertFalse(self.deleted() or self.calls("restrictChatMember"))

    def test_template_edit_and_correction_stop_delayed_deletion(self):
        self.coordinated(only=True, cross_tpl_enabled=True)
        with self.limited("deleteMessage"):
            self.rotating()
        self.group(2, 1, "内容已修改", edit=True)
        self.retry_all()
        self.assertFalse(self.deleted())
        self.assertTrue(self.bot.campaigns.decide(-1001, 1, 1, "normal"))
        self.bot.cross_guard.clear(-1001)
        self.rotating(4, targets=("@PluginA", "https://t.me/example", "@PluginB"))
        self.retry_all()
        self.assertFalse(self.deleted() or self.calls("restrictChatMember"))

    def test_dual_trigger_settings_validate_and_stay_independent(self):
        self.click("v:-1001:crossflood")
        buttons = {
            b["callback_data"]: b["text"]
            for row in self.page()["reply_markup"]["inline_keyboard"]
            for b in row
            if "callback_data" in b
        }
        self.assertIn("✅ 普通刷屏", buttons["v:-1001:crossnormal"])
        self.assertIn("⭕ 协同广告", buttons["v:-1001:crossad"])
        self.click("v:-1001:crossad")
        controls = {
            b.get("callback_data")
            for row in self.page()["reply_markup"]["inline_keyboard"]
            for b in row
        }
        self.assertIn("ad:-1001:xtrigger:crossad", controls)
        self.assertIn("fh:-1001:crossad", controls)
        self.click("fh:-1001:crossad")
        self.assertIn("每条都有明确推广信号", self.page()["text"])
        self.click("ad:-1001:xtrigger:crossad", uid=3)
        self.click("ad:-1001:xtrigger:cross_policy")
        self.click("t:-1001:cross_ad_enabled")
        self.assertFalse(self.bot.admin_ui.drafts)
        self.click("ad:-1001:xtrigger:crossad")
        self.assertIn("✅ 协同广告", self.page()["text"])
        self.assertFalse(self.store.settings(-1001)["cross_ad_enabled"])
        self.confirm()
        for field, step in (
            ("users", 1),
            ("limit", 1),
            ("window", 5),
            ("min_chars", 1),
            ("similarity", 1),
        ):
            cb = f"n:-1001:cross_ad_{field}:+{step}:crossad"
            self.assertIn(cb, controls)
            self.click(cb)
        self.click("n:-1001:cross_ad_users:+2:crossad")
        self.click("n:-1001:cross_flood_users:+1:crossad")
        self.click("n:-1001:cross_ad_users:+1:crossnormal")
        self.click("n:-1001:cross_flood_limit:+1:crossnormal")
        self.click("ad:-1001:xtrigger:crossnormal")
        self.confirm()
        conf = self.store.settings(-1001)
        self.assertEqual((conf["cross_flood_limit"], conf["cross_flood_users"]), (6, 3))
        self.assertFalse(conf["cross_regular_enabled"])
        self.assertTrue(conf["cross_ad_enabled"])
        self.assertEqual(
            [
                conf["cross_ad_" + key]
                for key in ("users", "limit", "window", "min_chars", "similarity")
            ],
            [4, 4, 125, 9, 91],
        )
        self.assertFalse(self.store.settings(-1002)["cross_ad_enabled"])
        self.click("ad:-1001:preset:balanced")
        self.confirm()
        after = self.store.settings(-1001)
        for key in conf:
            if key.startswith(("cross_ad_", "cross_regular_")):
                self.assertEqual(after[key], conf[key])
        for key, bad in (
            ("users", 1),
            ("limit", 2),
            ("similarity", 89),
            ("window", 301),
            ("min_chars", 7),
            ("enabled", 1),
        ):
            with self.assertRaises(ValueError):
                self.store.set(-1001, "cross_ad_" + key, bad)

    def test_dual_legacy_preview_epoch_and_permissions(self):
        self.enable_all("mute")
        self.three_posts()
        self.assertFalse(self.deleted())
        self.click("ad:-1001:xtrigger:crossad")
        self.store.set(-1001, "cross_flood_limit", 6)
        self.confirm()
        self.assertFalse(self.store.settings(-1001)["cross_ad_enabled"])
        for denied in ("can_restrict_members", "can_delete_messages"):
            self.click("ad:-1001:xtrigger:crossad")
            with patch.object(
                self.bot, "bot_can", side_effect=lambda cid, right: right != denied
            ):
                self.confirm()
            self.assertFalse(self.store.settings(-1001)["cross_ad_enabled"])
        self.click("ad:-1001:xtrigger:crossad")
        self.confirm()
        self.group(5, 4, AD)
        self.assertFalse(self.deleted())
        self.group(2, 5, AD)
        self.group(3, 6, AD)
        self.assertCountEqual(self.deleted(), [4, 5, 6])

    def test_dual_three_accounts_then_all_three_detectors_only_one_action(self):
        self.coordinated(cross_ad_similarity=97)
        for i, uid in enumerate((2, 3, 4, 2, 3, 5), 1):
            self.group(uid, i, AD)
            self.assertCountEqual(self.deleted(), range(1, i + 1) if i >= 3 else [])
        self.assertCountEqual(
            [p["user_id"] for p in self.calls("restrictChatMember")], [2, 3, 4, 5]
        )
        self.assertIsNone(self.bot.campaigns.get(-1001, 2))
        self.assertEqual(len(self.bot.campaigns.entries(1)), 6)
        self.click("ad:-1001:event:1")
        self.assertIn("协同广告 ≥ 97%", self.page()["text"])
        self.click("v:-1001:audit")
        self.assertIn("识别：协同广告", self.page()["text"])

    def test_coordinated_video_pitch_checks_each_short_post_before_folding(self):
        self.coordinated(only=True)
        self.group(2, 1, "看·这·就能铮！·唰/斗/音")
        self.group(3, 2, "看这就能挣，刷抖音")
        self.group(4, 3, "看这就能挣？刷抖音")
        self.assertFalse(self.deleted())
        self.group(5, 4, "看这就能赚，刷/dou/音")
        self.assertCountEqual(self.deleted(), [1, 2, 4])
        self.assertCountEqual([p["user_id"] for p in self.calls("restrictChatMember")], [2, 3, 5])

    def test_dual_clear_ads_including_short_sales_homophones_and_counters(self):
        self.coordinated(only=True, cross_match="exact")
        for i, text in enumerate(
            ("出售机场节点，私聊购买", "菠菜足球篮球包赢 日赚5千", AD)
        ):
            self.three_posts(1 + i * 3, text)
        for i, text in enumerate(
            ("限时优惠进群领取福利", "限时优蕙进裙领取福利", "限时you惠 jin群领取福利")
        ):
            self.group(i + 2, 10 + i, text + " 10" + str(i))
        self.assertCountEqual(self.deleted(), range(1, 13))
        self.assertEqual(len(self.calls("restrictChatMember")), 12)

    def test_dual_weak_lookalike_is_not_punished_when_wider_rule_matures(self):
        self.coordinated()
        original = "私聊获取最新资料和完整文件 @ContactBot"
        self.group(2, 1, original)
        self.group(3, 2, "优惠" + original)
        self.group(4, 3, "优惠" + original)
        self.assertFalse(self.deleted())
        self.group(5, 4, "优惠" + original)
        self.assertCountEqual(self.deleted(), [2, 3, 4])
        self.group(3, 5, "优惠" + original)
        self.assertCountEqual(self.deleted(), [2, 3, 4, 5])
        self.assertCountEqual(
            [p["user_id"] for p in self.calls("restrictChatMember")], [3, 4, 5]
        )
        self.click("ad:-1001:event:1")
        self.assertIn("保留首条 · #1", self.page()["text"])

    def test_dual_requires_promotion_for_each_post_even_in_active_wave(self):
        self.coordinated(only=True, cross_code=False, cross_tech=False)
        for i, text in enumerate(
            (
                "昨天分享的免费资料进群领取",
                "私聊获取最新资料和完整文件 @ContactBot",
                "请问这个机场靠谱吗 " + AD,
                "警惕诈骗 " + AD,
                "git clone " + AD,
                "https://github.com/example/demo",
                "VPN 节点连接失败 " + AD,
                "低价节点",
                "周末我们一起去海边看日落",
            )
        ):
            for j in range(3):
                self.group(j + 2, i * 3 + j + 1, text)
        self.assertFalse(self.deleted())
        self.three_posts(31, quote={"text": AD})
        self.three_posts(34, reply_to_message={"message_id": 1})
        self.three_posts(37, entities=[{"type": "pre", "offset": 0, "length": len(AD)}])
        self.assertFalse(self.deleted())
        self.three_posts(40)
        self.group(5, 43, AD + " 是骗局吗？")
        self.group(6, 44, "请勿相信" + AD)
        self.assertCountEqual(self.deleted(), [40, 41, 42])

    def test_dual_discussing_ads_is_not_advertising(self):
        self.coordinated()
        for i, text in enumerate(
            (
                "请帮忙识别这个广告 " + AD,
                "这条限时优惠私聊信息是广告",
                "谁用过这个出售节点的 @ExampleBot",
                "出售节点的 @ExampleBot 骗人",
                "大家看这个广告 " + AD,
                "我看到限时优惠请联系我这种广告",
            )
        ):
            self.three_posts(i * 3 + 1, text, message_thread_id=i + 1)
        self.assertFalse(self.deleted() or self.calls("restrictChatMember"))

    def test_dual_no_pooling_across_destinations_prices_users_topics_or_time(self):
        self.coordinated(only=True, cross_ad_window=5)
        for mid, text in enumerate(
            (AD + " 月付 {}元", AD + "{}", AD + " https://example.com/{}"), 1
        ):
            for uid in (2, 3, 4):
                self.group(uid, 10 * mid + uid, text.format(100 + uid))
        self.group(2, 41, AD, date=int(time.time()) - 10)
        self.group(2, 42, AD, message_thread_id=7)
        self.group(2, 43, AD)
        self.group(3, 44, AD)
        self.group(4, 44, AD)
        self.group(3, 45, AD)
        self.assertFalse(self.deleted())
        self.group(4, 46, AD)
        self.assertCountEqual(self.deleted(), [43, 44, 45, 46])

    def test_dual_adjustable_account_total_and_similarity_limits(self):
        self.coordinated(
            only=True, cross_ad_users=4, cross_ad_limit=5, cross_ad_similarity=100
        )
        original = "限时优惠进群领取活动福利天天惊喜欢迎联系我"
        for i, uid in enumerate((2, 3, 4, 5, 6), 1):
            self.group(uid, i, original if i != 1 else original.replace("天天", "每日"))
        self.assertFalse(self.deleted())
        self.group(3, 6, original)
        self.assertCountEqual(self.deleted(), range(2, 7))
        self.store.set(-1001, "cross_ad_similarity", 90)
        for i, uid in enumerate((2, 3, 4, 2, 3), 7):
            self.group(uid, i, original if i != 7 else original.replace("天天", "每日"))
        self.assertCountEqual(self.deleted(), range(2, 7))
        self.group(5, 12, original)
        self.assertCountEqual(self.deleted(), range(2, 13))

    def test_dual_regular_flood_works_without_clear_promotions(self):
        self.coordinated()
        text = "今晚大家一起去看日落"
        for i, uid in enumerate((2, 3, 4, 3), 1):
            self.group(uid, i, text)
        self.assertFalse(self.deleted())
        self.group(4, 5, text)
        self.assertCountEqual(self.deleted(), [2, 3, 4, 5])
        self.store.set(-1001, "cross_regular_enabled", False)
        self.wave(text, start=6)
        self.assertCountEqual(self.deleted(), [2, 3, 4, 5])

    def test_dual_observation_first_mode_and_trigger_scope(self):
        self.coordinated(cross_flood_mode="observe")
        self.three_posts()
        self.assertEqual(self.bot.campaigns.get(-1001, 1)["observing"], 1)
        self.store.set(-1001, "cross_flood_mode", "enforce")
        self.store.set(-1001, "observe_only", True)
        self.three_posts(4)
        self.assertFalse(self.deleted() or self.calls("restrictChatMember"))
        self.store.set(-1001, "observe_only", False)
        self.store.set(-1001, "cross_first_mode", "always")
        self.store.set(-1001, "cross_penalty_scope", "trigger")
        self.three_posts(7)
        self.assertCountEqual(self.deleted(), [8, 9])
        self.assertEqual([p["user_id"] for p in self.calls("restrictChatMember")], [4])

    def test_dual_rate_limit_rechecks_individual_rule(self):
        self.coordinated()
        with self.limited("deleteMessage"):
            self.three_posts()
        self.retry_all()
        self.assertCountEqual(self.deleted(), [1, 2, 3])
        self.assertEqual(len(self.calls("restrictChatMember")), 3)
        self.bot.cross_guard.clear(-1001)
        with self.limited("deleteMessage"):
            self.three_posts(4)
        self.group(2, 4, "我已经改成正常内容", edit=True)
        self.retry_all()
        self.assertCountEqual(self.deleted(), [1, 2, 3])
        self.group(5, 7, AD)
        self.assertTrue(self.bot.campaigns.pending)
        self.retry_all()
        self.assertCountEqual(self.deleted(), [1, 2, 3, 5, 6, 7])

    def test_dual_retry_cannot_combine_incomplete_sets(self):
        self.coordinated(cross_match="exact", cross_flood_limit=3, cross_ad_window=5)
        self.group(2, 1, AD, date=int(time.time()) - 10)
        self.group(3, 2, AD + " 123")
        self.group(4, 3, AD)
        with self.limited("deleteMessage"):
            self.group(5, 4, AD)
        self.assertTrue(self.bot.campaigns.pending)
        self.group(4, 3, "改成普通聊天", edit=True)
        self.retry_all()
        self.assertFalse(self.deleted() or self.calls("restrictChatMember"))

    def test_dual_retry_backfills_only_remaining_valid_bucket(self):
        self.coordinated(cross_match="exact", cross_flood_limit=3, cross_ad_window=5)
        self.group(2, 1, AD, date=int(time.time()) - 10)
        self.group(3, 2, AD + " 123")
        self.group(4, 3, AD)
        with self.limited("deleteMessage"):
            self.group(5, 4, AD)
        self.group(3, 2, "正常聊天", edit=True)
        self.retry_all()
        self.assertCountEqual(self.deleted(), [1, 3, 4])
        self.group(6, 5, AD + " 889")
        self.retry_all()
        self.assertCountEqual(self.deleted(), [1, 3, 4, 5])
        self.assertEqual(len(self.calls("restrictChatMember")), 4)

    def test_dual_correction_applies_across_modes_and_cancels_retries(self):
        self.coordinated()
        with self.limited("deleteMessage"):
            for uid in (2, 3, 4):
                self.group(uid, uid, AD)
        self.assertTrue(self.bot.campaigns.decide(-1001, 1, 1, "normal"))
        self.retry_all()
        self.store.set(-1001, "cross_ad_enabled", False)
        self.wave(start=10)
        self.assertFalse(self.deleted() or self.calls("restrictChatMember"))

    def test_dual_minimum_length_and_album_identity(self):
        self.coordinated(only=True, cross_ad_min_chars=12)
        self.three_posts(text="限时优惠进群领取福利")
        self.assertFalse(self.deleted())
        for mid, uid in enumerate((2, 3, 4, 5), 4):
            self.group(
                uid,
                mid,
                "",
                photo=[{"file_unique_id": "different" if mid == 4 else "same"}],
                caption=AD + " " + str(100 + mid),
            )
        self.assertCountEqual(self.deleted(), [5, 6, 7])

    def test_dual_recheck_admin_and_cancel_on_setting_change(self):
        self.coordinated()
        self.group(2, 1, AD)
        self.group(3, 2, AD)
        original = self.api.call

        def promote(method, **kw):
            if method == "getChatMember" and kw["user_id"] == 2:
                return {"status": "administrator"}
            return original(method, **kw)

        with patch.object(self.api, "call", side_effect=promote):
            self.group(4, 3, AD)
        self.assertFalse(self.deleted() or self.calls("restrictChatMember"))
        with self.limited("deleteMessage"):
            self.group(5, 4, AD)
        self.assertTrue(self.bot.campaigns.pending)
        self.click("n:-1001:cross_ad_window:+5:crossad")
        self.retry_all()
        self.assertFalse(self.deleted() or self.calls("restrictChatMember"))

    def test_dual_excludes_trusted_participants_and_normal_fingerprints(self):
        from app.ai_guard.rules import prepare

        self.coordinated(only=True, cross_first_mode="off")
        repo = self.bot.ai.repo
        repo.list_change(-1001, "user_white", "3", 1)
        self.three_posts()
        self.assertFalse(self.deleted())
        self.group(5, 4, AD)
        self.assertCountEqual(self.deleted(), [1, 3, 4])
        self.assertCountEqual([p["user_id"] for p in self.calls("restrictChatMember")], [2, 4, 5])
        self.group(3, 5, AD)
        fingerprint = prepare(base.message(6, 6, AD), fingerprint_only=True)
        self.store.db.execute(
            "INSERT INTO ai_lists VALUES(?,?,?,?,?)",
            (-1001, "normal_fingerprint", fingerprint, 1, int(time.time())),
        )
        self.group(6, 6, AD)
        self.assertCountEqual(self.deleted(), [1, 3, 4])

    def test_dual_trusted_user_added_between_trigger_and_retry(self):
        self.coordinated()
        with self.limited("deleteMessage"):
            self.three_posts()
        self.bot.ai.repo.list_change(-1001, "user_white", "3", 1)
        self.retry_all()
        self.assertFalse(self.deleted() or self.calls("restrictChatMember"))

    def test_dual_bounds_and_invalidation(self):
        from app.store import DEFAULTS

        guard = base.CrossAccountGuard(max_records=8, max_buckets=9)
        conf = {
            **DEFAULTS,
            "cross_flood_mode": "enforce",
            "cross_ad_enabled": True,
            "cross_match": "similar",
        }
        for mid in range(1, 80):
            guard.check(base.message(2, mid, AD + str(mid)), conf)
            self.assertLessEqual(len(guard.buckets), 9)
            self.assertLessEqual(len(guard.records), 8)
        self.assertTrue(guard.anchors)
        guard.clear(-1001)
        self.assertFalse(
            guard.records or guard.anchors or guard.buckets or guard.active
        )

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
