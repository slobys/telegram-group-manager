"""Ad copy matching through the polling handler, including delayed and overlapping decisions."""

from io import BytesIO
import json
import re
import unittest
from unittest.mock import patch

from app import ad_copy
from app.ai_guard import images
from app.api import TelegramAPIError
from app.i18n import LOCALES
from app.store import DEFAULTS
from tests import test_posters as fixture

BODY = "全球高速机场节点限时优惠立即订购联系客服 "
CONTACTS = ["@CloudAgent", "@SaleWorld", "@StoreAgent", "@AnotherName"]


class CopyTests(fixture.PosterFixture):
    def setUp(self):
        super().setUp()
        self.settings(
            cross_img_enabled=False,
            cross_copy_enabled=True,
            cross_copy_observe=False,
            cross_mixed_enabled=False,
            cross_mixed_observe=False,
        )

    def mixed(self):
        self.settings(cross_copy_enabled=False, cross_mixed_enabled=True)

    def pic(self, mid, uid=None, ocr=None, **kwargs):
        content = ocr if ocr is not None else BODY + CONTACTS[mid % 4]
        self.send(
            mid,
            uid,
            result=fixture.features(
                mid,
                ocr=content,
                qr=[],
                visual={
                    **fixture.VIS,
                    "tiles": bytes([mid * 61 % 256]) * 1024,
                    "size": (400 + mid * 21, 500),
                },
            ),
            **kwargs,
        )

    def text(self, mid, uid=None, **kwargs):
        self.group(BODY + CONTACTS[mid % 4], mid, uid or mid + 1, **kwargs)

    def sequence(self, order, *, start=1, topic=0, wait=True):
        for i, c in enumerate(order, start):
            (self.text if c == "t" else self.pic)(i, message_thread_id=topic)
            if wait:
                self.drain()
        self.drain()

    def event(self, eid=1):
        return self.bot.campaigns.get(-1001, eid)

    def test_swap_contact_type_layout_color_and_normalize_chinese(self):
        self.pic(1, ocr=BODY + "@FirstHelp #333")
        self.pic(2, ocr="全 球 高 速 机 场 节 点 限 时 优 惠 立 即 订 购 联 系 客 服 电话 13912345678")
        self.pic(3, ocr=BODY + "https://promo.example/join?id=3")
        self.drain()
        self.assertEqual(sorted(self.deleted()), [1, 2, 3])
        self.assertEqual(sorted(self.muted()), [2, 3, 4])
        self.assertFalse(self.calls)
        self.assertEqual(self.event()["kind"], "图片广告文案识别")
        self.assertEqual(json.loads(self.event()["sample"])["images"], 3)
        snapshot = (
            str(self.bot.cross_guard.anchors)
            + str(self.bot.cross_guard.records)
            + str(dict(self.event()))
        )
        for raw in ("13912345678", "FirstHelp", "promo.example", "全球高速"):
            self.assertNotIn(raw, snapshot)
        self.click("ad:-1001:event:1")
        self.assertIn("OCR × 3", self.page()["text"])
        self.assertNotIn(":sample:", str(self.page()["reply_markup"]))

    def test_default_length_and_labeled_short_ids(self):
        for i in range(1, 4):
            self.pic(i, ocr="全球高速机场，限时优惠，联系客服 @" + chr(64 + i) * 3)
        self.drain()
        self.assertFalse(self.event())
        self.settings(cross_copy_min_chars=14)
        for i in range(4, 7):
            self.pic(i, ocr="全球高速机场，限时优惠，联系客服 @" + chr(64 + i) * 3)
        self.drain()
        self.assertCountEqual(self.deleted(), [4, 5, 6])

    def test_mixed_all_orders_and_pending_ocr(self):
        self.mixed()
        for k, order in enumerate(("itt", "tii", "tti", "iit", "iti", "tit")):
            start = k * 3 + 1
            with self.subTest(order=order):
                self.sequence(order, start=start, topic=k + 1, wait=k % 2 == 0)
                self.assertEqual(self.event(k + 1)["kind"], "跨媒体广告识别")
                data = json.loads(self.event(k + 1)["sample"])
                self.assertEqual((data["images"], data["texts"]), (order.count("i"), order.count("t")))
        self.assertCountEqual(self.deleted(), range(1, 19))
        self.assertCountEqual(self.muted(), range(2, 20))
        self.assertEqual(len(self.fetches), 9)

    def test_one_type_or_caption_never_supplies_both_sides(self):
        self.mixed()
        self.sequence("iii", topic=1)
        self.sequence("ttt", start=4, topic=2)
        self.pic(7, caption=BODY + CONTACTS[0], ocr="", message_thread_id=2)
        self.pic(8, caption=BODY + CONTACTS[1], ocr="测速正常，路由器运行良好", message_thread_id=2)
        self.drain()
        self.assertFalse(self.deleted() or self.event())
        self.text(9, message_thread_id=1)
        self.assertCountEqual(self.deleted(), [1, 2, 3, 9])

    def test_each_threshold_separate_and_not_pooled(self):
        self.settings(cross_copy_users=4, cross_mixed_enabled=True, cross_mixed_limit=5)
        self.pic(1)
        self.pic(2)
        self.pic(3, uid=2)
        self.drain()
        self.text(4)
        self.assertFalse(self.event())
        self.text(5)
        self.assertEqual(self.event()["kind"], "跨媒体广告识别")
        self.assertCountEqual(self.deleted(), range(1, 6))

    def test_mixed_requires_live_image_even_after_success(self):
        self.mixed()
        self.sequence("itt")
        self.group("修正", 1, 2, edit=True)
        self.text(4)
        self.assertCountEqual(self.deleted(), [1, 2, 3])

    def test_quoted_text_cannot_complete_a_mixed_wave(self):
        self.mixed()
        self.sequence("ii")
        self.text(3, reply_to_message={"message_id": 1})
        self.text(4, entities=[{"type": "blockquote", "offset": 0, "length": 10}])
        self.group("这个是诈骗 " + BODY + CONTACTS[1], 5, 6)
        self.assertFalse(self.event())
        self.text(6)
        self.assertCountEqual(self.deleted(), [1, 2, 6])

    def test_link_rule_and_cross_media_do_not_delete_twice(self):
        self.mixed()
        self.settings(block_links=True)
        self.group(BODY + "https://promo.example/buy", 1, 2)
        self.assertEqual(self.deleted(), [1])
        self.sequence("ii", start=2)
        self.assertCountEqual(self.deleted(), [1, 2, 3])
        self.assertEqual(self.event()["kind"], "跨媒体广告识别")

    def test_pending_edit_admin_and_whitelist_do_not_contribute(self):
        self.mixed()
        self.text(1)
        self.pic(2)
        self.pic(3)
        self.group("普通消息", 1, 2, edit=True)
        self.drain()
        self.api.members[3] = {"status": "administrator"}
        self.text(4)
        self.bot.ai.repo.list_change(-1001, "user_white", "4", 1)
        self.text(5)
        self.assertFalse(self.event() or self.deleted())
        self.pic(6)
        self.drain()
        self.assertCountEqual(self.deleted(), [4, 5, 6])

    def test_stale_ocr_cannot_reenter_new_window(self):
        self.pic(1)
        self.pic(2)
        self.pic(3)
        self.settings(cross_copy_observe=True)
        self.settings(cross_copy_observe=False)
        self.drain()
        self.assertFalse(self.deleted())
        self.pic(4)
        self.drain()
        self.assertFalse(self.event())
        self.pic(5)
        self.drain()
        self.pic(6)
        self.drain()
        self.assertCountEqual(self.deleted(), [4, 5, 6])

    def test_each_window_uses_original_message_time(self):
        import time

        self.settings(cross_mixed_enabled=True, cross_copy_window=5, cross_mixed_window=60)
        self.pic(1, date=int(time.time()) - 15)
        self.pic(2)
        self.pic(3)
        self.drain()
        self.assertFalse(self.event())
        self.text(4)
        self.assertCountEqual(self.deleted(), [1, 2, 3, 4])

    def test_normal_discussion_cannot_complete_a_wave(self):
        self.pic(1)
        self.pic(2)
        self.drain()
        for i, caption in enumerate(
            ["这是真的吗？", "OpenWrt 代理设置", "举报这个号", "请大家避坑", "我购买过", "有人用过"], 3
        ):
            self.pic(i, caption=caption)
        self.pic(9, reply_to_message={"message_id": 2})
        self.pic(10, quote={"text": "避坑"})
        self.drain()
        self.assertFalse(self.event())
        self.pic(11)
        self.drain()
        self.assertCountEqual(self.deleted(), [1, 2, 11])

    def test_low_confidence_truncation_technical_and_sensitive_images(self):
        for change in (
            {"ocr_confidence": 79.99},
            {"ocr_confidence": float("nan")},
            {"ocr_truncated": True},
            {"qr": ["WIFI:T:WPA;S:demo;;"]},
            {"sensitive_qr": True},
            {"qr": ["https://github.com/dev"]},
            {"ocr": BODY + "配 置 教 程 @MyStore"},
            {"ocr": "求购 " + BODY + "@MyStore"},
            {"ocr": "防诈提醒 " + BODY + "@MyStore"},
            {"ocr": "OpenWrt " + BODY + "@MyStore"},
            {"ocr": "机场节点 OpenWrt 软路由 交流群 频道 测速"},
            {"ocr": "今天正常讨论一个全球服务器产品的网络连接 @CloudSeller"},
        ):
            result = fixture.features(1, **change)
            with self.subTest(change=change):
                self.assertIsNone(ad_copy.candidate({}, DEFAULTS, "copy", result=result))
        for i in range(1, 4):
            self.send(i, result=fixture.features(i, ocr_confidence=80))
        self.drain()
        self.assertCountEqual(self.deleted(), [1, 2, 3])

    def test_prices_billing_versions_and_identifiers_remain_separate(self):
        for i, ext in enumerate(
            ("月付19元", "月付29元", "年付29元", "月付29GB", "月付29TB", "月付29.5元"), 1
        ):
            self.pic(i, ocr=BODY + ext + " @MyStore")
        self.drain()
        self.assertFalse(self.event())
        self.settings(cross_copy_prices=True)
        for i, ext in enumerate(("月付19元", "月付29元", "月付49元", "年付39元"), 7):
            self.pic(i, ocr=BODY + ext + " @MyStore")
        self.drain()
        self.assertCountEqual(self.deleted(), [7, 8, 9])

    def test_independent_destination_and_tail_controls(self):
        for index, (name, values) in enumerate(
            (
                ("contacts", CONTACTS[:3]),
                ("links", [f"https://promo.example/?id={i}" for i in range(3)]),
                ("tails", [f"@MyContact #{i}" for i in range(3)]),
            )
        ):
            key = "cross_copy_" + name
            self.settings(**{key: False})
            for i, dest in enumerate(values, index * 3 + 1):
                self.pic(i, ocr=BODY + dest)
            self.drain()
            self.settings(**{key: True})
        self.assertFalse(self.deleted())

    def test_reordered_lines_and_near_copy_respect_threshold(self):
        alt = "限时优惠全球高速机场节点立即订购联系客服 @OtherSeller"
        self.settings(cross_copy_similarity=100)
        self.pic(1)
        self.pic(2, ocr=alt)
        self.pic(3, ocr=BODY.replace("高速", "极速") + "@Customer")
        self.drain()
        self.assertFalse(self.event())
        self.settings(cross_copy_similarity=90)
        self.pic(4)
        self.pic(5, ocr=alt)
        self.pic(6, ocr=BODY.replace("高速", "极速") + "@Customer")
        self.drain()
        self.assertCountEqual(self.deleted(), [4, 5, 6])

    def test_duplicate_delivery_and_overlapping_detection(self):
        self.settings(cross_img_enabled=True, cross_mixed_enabled=True, cross_regular_enabled=True)
        self.group(fixture.COPY + "@ContactName", 1, 2)
        for i in range(2, 6):
            for _ in range(2):
                self.send(i, uid=i + 1 if i < 5 else 3)
        self.drain()
        self.assertEqual(len(self.fetches), 4)
        self.assertCountEqual(self.deleted(), range(1, 6))
        self.assertCountEqual(self.muted(), [2, 3, 4, 5])

    def test_own_observation_and_enforcement(self):
        self.settings(cross_mixed_enabled=True, cross_mixed_observe=True)
        self.sequence("tiii")
        self.assertCountEqual(self.deleted(), [2, 3, 4])
        self.assertEqual(self.event(1)["observing"], 1)
        self.assertEqual(self.event(2)["observing"], 0)
        self.assertEqual(self.event(2)["kind"], "图片广告文案识别")

    def test_global_observation_and_parent_switches(self):
        self.settings(observe_only=True)
        self.sequence("iii")
        self.assertTrue(self.event()["observing"])
        self.settings(observe_only=False, cross_flood_mode="observe")
        self.sequence("iii", start=4)
        self.assertTrue(self.event(2)["observing"])
        self.settings(cross_flood_mode="enforce", cross_ad_enabled=False)
        self.sequence("iii", start=7)
        self.assertFalse(self.deleted() or self.muted())
        self.assertEqual(len(self.fetches), 6)

    def test_correction_also_protects_same_copy_with_new_media(self):
        self.settings(cross_copy_observe=True)
        self.sequence("iii")
        self.assertTrue(self.bot.campaigns.decide(-1001, 1, 1, "normal"))
        self.mixed()
        self.sequence("itt", start=4)
        self.assertFalse(self.deleted())
        self.sequence("itt", start=7, topic=5)
        self.assertCountEqual(self.deleted(), [7, 8, 9])

    def test_correcting_one_rule_stops_an_already_active_related_rule(self):
        self.settings(cross_copy_observe=True, cross_mixed_enabled=True)
        self.sequence("tiii")
        self.assertEqual(self.event(1)["kind"], "跨媒体广告识别")
        self.assertEqual(self.event(2)["kind"], "图片广告文案识别")
        self.assertTrue(self.bot.campaigns.decide(-1001, 2, 1, "normal"))
        self.pic(5)
        self.drain()
        self.assertCountEqual(self.deleted(), [1, 2, 3, 4])

    def test_mixed_trigger_retry_loses_only_text(self):
        self.mixed()
        self.api.failures["deleteMessage"] = [
            TelegramAPIError("deleteMessage", "limited", error_code=429, retry_after=2)
        ]
        self.sequence("tii")
        self.assertTrue(self.bot.campaigns.pending)
        self.group("已撤回", 1, 2, edit=True)
        self.retry_all()
        self.assertFalse(self.deleted() or self.muted())

    def test_late_image_respects_first_and_current_only(self):
        self.mixed()
        self.settings(cross_penalty_scope="trigger", cross_first_mode="always")
        self.sequence("itt", wait=False)
        self.assertCountEqual(self.deleted(), [2, 3])
        self.assertEqual(self.muted(), [4])

    def test_admin_controls_permissions_and_translation(self):
        self.click("v:-1001:crossad")
        menu = str(self.page()["reply_markup"])
        for name in ("copy", "mixed"):
            page = "cross" + name
            self.assertIn("v:-1001:" + page, menu)
            prefix = "cross_" + name + "_"
            self.settings(**{prefix + "enabled": False, prefix + "observe": True})
            action = f"ad:-1001:x{name}:{prefix}"
            self.click(action + "enabled", uid=3)
            self.click(f"t:-1001:{prefix}enabled")
            self.click(f"ad:-1001:x{name}:cross_img_enabled")
            self.assertFalse(self.bot.admin_ui.drafts)
            with patch("app.flood_ui.capabilities", return_value={"ocr": False}):
                self.click(action + "enabled")
                self.confirm()
                self.assertFalse(self.store.settings(-1001)[prefix + "enabled"])
            with patch(
                "app.flood_ui.capabilities", return_value={"ocr": True, "qr": True, "pillow": True}
            ):
                self.click(action + "enabled")
                self.confirm()
                self.assertTrue(self.store.settings(-1001)[prefix + "enabled"])
                self.assertFalse(self.store.settings(-1002)[prefix + "enabled"])
                self.click(action + "observe")
                with patch.object(self.bot, "bot_can", return_value=False):
                    self.confirm()
                self.assertTrue(self.store.settings(-1001)[prefix + "observe"])
                self.click(action + "observe")
                self.confirm()
                self.assertFalse(self.store.settings(-1001)[prefix + "observe"])
                for key, step in (
                    ("window", 5),
                    ("users", 1),
                    ("limit", 1),
                    ("min_chars", 1),
                    ("similarity", 1),
                    ("confidence", 5),
                ):
                    field = prefix + key
                    self.click(f"n:-1001:{field}:+{step}:{page}")
                    self.click(f"n:-1001:{field}:+{step}:crossimg")
                    self.assertEqual(self.store.settings(-1001)[field], DEFAULTS[field] + step)
        for language in LOCALES:
            self.store.set_ui_language(1, language)
            for page in ("crosscopy", "crossmixed"):
                for action in ("v", "fh"):
                    self.click(f"{action}:-1001:{page}")
                    body = self.page()["text"]
                    self.assertLess(len(body), 4096)
                    if language != "zh-CN":
                        self.assertIsNone(re.search("[一-龥]", body), body)
                    for row in self.page()["reply_markup"]["inline_keyboard"]:
                        for b in row:
                            self.assertLessEqual(len(b.get("callback_data", "").encode()), 64)
                            if language != "zh-CN":
                                self.assertIsNone(re.search("[一-龥]", b["text"]))

    @unittest.skipUnless(all(images.capabilities().values()), "requires Linux image tools")
    def test_real_changed_background_layout_contacts_and_text(self):
        from PIL import Image, ImageDraw, ImageFont

        self.mixed()
        self.settings(cross_copy_enabled=True)
        self.bot.ai.image_reader = images.inspect
        files = {}
        self.api.fetch_photo = lambda file_id, max_bytes: files[file_id]
        font = ImageFont.truetype("DejaVuSans-Bold.ttf", 40)
        layouts = [("#ffffff", (40, 40), 86), ("#f5e4a4", (245, 85), 77), ("#ccf2ff", (120, 55), 91)]
        labels = ("SPECIAL OFFER", "50% OFF", "ORDER NOW", "LIMITED SALE")
        for i, (bg, (x, y), height) in enumerate(layouts, 1):
            phone = ("2025550101", "2025550148", "2025550199")[i - 1]
            im = Image.new("RGB", (880, 560), bg)
            draw = ImageDraw.Draw(im)
            for pos, line in enumerate((*labels, "Phone: " + phone)):
                draw.text((x, y + height * pos), line, font=font, fill="black")
            out = BytesIO()
            im.save(out, format="PNG")
            files[str(i)] = out.getvalue()
            self.send(i)
            result = next(iter(self.bot.ai.flights.values()))["future"].result(timeout=20)
            self.assertIn(phone, result["ocr"].replace(" ", ""))
            self.assertGreaterEqual(result["ocr_confidence"], 80)
            self.drain()
        self.assertCountEqual(self.deleted(), [1, 2, 3])
        self.assertEqual(self.event()["kind"], "图片广告文案识别")
        self.settings(cross_copy_enabled=False)
        self.group(" ".join(labels) + " @ShopNow", 4, 5)
        for i in (5, 6):
            files[str(i)] = files[str(i - 4)]
            self.send(i)
            next(iter(self.bot.ai.flights.values()))["future"].result(timeout=20)
            self.drain()
        self.assertCountEqual(self.deleted(), range(1, 7))
        self.assertEqual(self.event(2)["kind"], "跨媒体广告识别")
        self.assertFalse(self.calls)
