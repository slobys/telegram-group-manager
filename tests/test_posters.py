"""Poster campaigns via the real polling handler and a local fake Telegram transport."""

from io import BytesIO
import json
from pathlib import Path
import shutil
import subprocess
import time
import unittest
from unittest.mock import patch

from app import posters
from app.ai_guard import images
from app.api import TelegramAPIError
from app.store import DEFAULTS
from tests.test_ai_guard import AIGuardFixture
from tests import test_cross_flood as cross
from tests import test_campaigns as campaigns

COPY = "低价机场节点 全球高速线路 限时优惠 私聊购买 "
VIS = {"size": (600, 400), "tiles": bytes(1024), "hash": 37, "mask": 0, "detail": 48}


def features(i, **changes):
    result = dict(
        visual=VIS,
        qr=[f"https://promo.example/join?ref=SECRET{i}"],
        ocr=COPY + f"@TestSale{i}",
        ocr_confidence=94,
        image_hash=str(i) * 32,
        perceptual="0101010101010101",
        jpeg=b"sanitized",
        sensitive_qr=False,
    )
    return {**result, **changes}


class PosterFixture(AIGuardFixture):
    click = cross.CrossFlowTests.click
    confirm = cross.CrossFlowTests.confirm
    page = cross.CrossFlowTests.page
    retry_all = campaigns.Campaigns.retry_all

    def setUp(self):
        super().setUp()
        self.changes(enabled=False)
        self.settings(
            anti_flood=True,
            cross_ad_enabled=True,
            cross_img_enabled=True,
            cross_img_observe=False,
            cross_flood_mode="enforce",
            cross_regular_enabled=False,
            cross_penalty_scope="all",
            flood_penalty="mute",
            flood_limit=30,
        )
        self.fetches = []
        self.api.fetch_photo = self.fetch
        self.results = {}
        self.bot.ai.image_reader = lambda i: self.results[int(i)]

    def fetch(self, file_id, max_bytes):
        self.fetches.append(file_id)
        return file_id

    def settings(self, **values):
        for k, v in values.items():
            self.store.set(-1001, k, v)

    def send(self, mid, uid=None, result=None, **kw):
        self.results[mid] = features(mid) if result is None else result
        photo = [dict(file_id=str(mid), file_unique_id="image" + str(mid))]
        if "document" not in kw:
            kw.setdefault("photo", photo)
        self.group("", mid, uid or mid + 1, **kw)

    def wave(self, start=1, **kw):
        for i in range(start, start + 3):
            self.send(i, **kw)
        self.drain()

    def deleted(self):
        return [p["message_id"] for p in self.actions("deleteMessage")] + [
            m for batch in self.actions("deleteMessages") for m in batch["message_ids"]
        ]

    def muted(self):
        return [p["user_id"] for p in self.actions("restrictChatMember")]


class PosterTests(PosterFixture):
    def test_three_changed_contacts_and_qr_with_no_ai(self):
        self.send(1)
        self.send(2)
        self.drain()
        self.assertFalse(self.deleted())
        self.send(3)
        self.drain()
        self.assertCountEqual(self.deleted(), [1, 2, 3])
        self.assertCountEqual(self.muted(), [2, 3, 4])
        self.send(4, uid=2)
        self.drain()
        self.assertCountEqual(self.deleted(), [1, 2, 3, 4])
        self.assertCountEqual(self.muted(), [2, 3, 4])
        self.assertFalse(self.calls or self.bot.ai.repo.cases(-1001))
        event = self.bot.campaigns.get(-1001, 1)
        self.assertEqual(event["kind"], "图片广告模板识别")
        self.assertEqual(json.loads(event["sample"])["decision"], "promotion")
        self.assertEqual(len(self.bot.campaigns.entries(1)), 4)
        for word in ("secret", "promo.example", "testsale", "机场节点"):
            self.assertNotIn(
                word,
                (
                    event["sample"]
                    + str(self.bot.cross_guard.records)
                    + str(self.bot.cross_guard.anchors)
                ).lower(),
            )
        self.click("ad:-1001:event:1")
        self.assertIn("图片广告模板识别 ≥ 90%", self.page()["text"])
        self.assertIn("OCR · QR", self.page()["text"])
        self.click("v:-1001:audit")
        self.assertIn("图片广告模板识别", self.page()["text"])

    def test_independent_qr_or_contact_variation(self):
        for i in range(1, 4):
            self.send(i, result=features(i, qr=[]))
        self.drain()
        self.assertCountEqual(self.deleted(), [1, 2, 3])
        for i in range(4, 7):
            self.send(i, result=features(i, ocr="低价机场节点，限时优惠，扫码购买，全球线路"))
        self.drain()
        self.assertCountEqual(self.deleted(), range(1, 7))

    def test_spaced_chinese_ocr(self):
        for i in range(1, 4):
            self.send(
                i,
                result=features(
                    i,
                    ocr="低 价 机 场 节 点 全 球 高 速 线 路 限 时 优 惠 私 聊 购 买 @ TestSale"
                    + str(i),
                ),
            )
        self.drain()
        self.assertCountEqual(self.deleted(), [1, 2, 3])

    def test_screenshot_warning_payment_and_bare_qr_protected(self):
        for i, text in enumerate(
            (
                "",
                "OpenWrt 固件升级 " + COPY,
                "VPS 下载速度测速 " + COPY,
                "这条广告别信 " + COPY,
                "收款二维码 " + COPY,
                "如何拦截广告 " + COPY,
                "GitHub " + COPY,
                "今天看到的套餐上线了",
                "普通科技群分享，无推广",
            )
        ):
            with self.subTest(text=text):
                self.assertIsNone(posters.candidate({"local_text": ""}, features(i, ocr=text), DEFAULTS))
        for code in (
            "WIFI:T:WPA;S:test;;",
            "otpauth://x",
            "wxp://xxx",
            "https://qr.alipay.com/sale",
            "https://github.com/app",
            "bitcoin:wallet",
            "12345",
        ):
            self.assertIsNone(posters.candidate({"local_text": ""}, features(1, qr=[code]), DEFAULTS))
        self.wave(caption="有人发广告，请大家举报")
        self.wave(4, quote={"text": "原文"})
        self.wave(7, reply_to_message={"message_id": 100})
        self.wave(10, caption="截图", caption_entities=[dict(type="code", offset=0, length=2)])
        self.assertFalse(self.deleted() or self.muted())

    def test_weak_images_never_join_even_after_a_trigger(self):
        self.wave()
        self.send(4, result=features(4, ocr="", qr=["https://example.net"]))
        self.send(5, result=features(5, ocr_confidence=45))
        self.send(6, result=features(6, sensitive_qr=True))
        self.send(7, result=features(7, visual={**VIS, "detail": 0}))
        self.send(8, result=features(8, visual={**VIS, "tiles": b"\xff" * 1024}))
        self.send(9, result=features(9, visual={**VIS, "size": (400, 600)}))
        self.send(10, result=features(10, ocr="实测 " + COPY))
        self.drain()
        self.assertCountEqual(self.deleted(), [1, 2, 3])

    def test_observe_layers_and_protected_first(self):
        for i, settings in enumerate(
            (
                dict(cross_img_observe=True),
                dict(cross_img_observe=False, observe_only=True),
                dict(observe_only=False, cross_flood_mode="observe"),
            )
        ):
            self.settings(**settings)
            self.wave(i * 3 + 1)
            self.assertTrue(self.bot.campaigns.get(-1001, i + 1)["observing"])
        self.assertFalse(self.deleted() or self.muted())
        self.settings(
            cross_first_mode="always", cross_flood_mode="enforce", cross_penalty_scope="trigger"
        )
        self.wave(10)
        self.assertCountEqual(self.deleted(), [11, 12])
        self.assertEqual(self.muted(), [13])

    def test_no_download_when_off_exempt_or_oversized(self):
        self.settings(cross_img_enabled=False)
        self.wave()
        self.settings(cross_img_enabled=True, cross_ad_enabled=False)
        self.wave(4)
        self.settings(cross_ad_enabled=True)
        self.bot.ai.repo.list_change(-1001, "user_white", "9", 1)
        self.send(7, uid=1)
        self.send(8)
        self.send(9, date=int(time.time()) - 130)
        self.send(10, photo=[dict(file_id="too_big", file_unique_id="large", file_size=3000001)])
        self.send(11, sender_chat={"id": -1001})
        self.drain()
        self.assertFalse(self.fetches or self.deleted())

    def test_thresholds_scoped_to_time_and_topic(self):
        self.settings(cross_img_users=4, cross_img_limit=5, cross_img_window=10)
        self.send(1, date=int(time.time()) - 16)
        self.send(2, message_thread_id=8)
        self.send(3, cid=-1002)
        for i, u in enumerate((2, 3, 4, 3, 2), 4):
            self.send(i, uid=u)
        self.drain()
        self.assertFalse(self.deleted())
        self.send(9, uid=6)
        self.drain()
        self.assertCountEqual(self.deleted(), range(4, 10))
        self.assertCountEqual(self.muted(), [2, 3, 4, 6])

    def test_switches_prices_destinations_and_billing(self):
        self.settings(cross_img_contacts=False)
        self.wave()
        self.settings(cross_img_contacts=True, cross_img_qr=False)
        self.wave(4)
        self.settings(cross_img_qr=True)
        for i in range(7, 10):
            self.send(i, result=features(i, ocr=COPY + f"月付{i}9元 @HotSale{i}"))
        self.drain()
        self.assertFalse(self.deleted())
        self.settings(cross_img_prices=True)
        for i in range(10, 13):
            self.send(i, result=features(i, ocr=COPY + f"月付{i}元 @HotSale{i}"))
        self.send(13, result=features(13, ocr=COPY + "年付20元 @HotSale13"))
        self.drain()
        self.assertCountEqual(self.deleted(), [10, 11, 12])

    def test_caption_only_and_document(self):
        self.settings(cross_img_ocr=False)
        self.wave()
        self.assertFalse(self.deleted())
        for i in range(4, 7):
            self.send(
                i,
                caption=COPY + f"@TestSale{i}",
                document=dict(
                    file_id=str(i), file_unique_id=str(i), mime_type="image/png", file_size=1234
                ),
            )
        self.drain()
        self.assertCountEqual(self.deleted(), [4, 5, 6])

    def test_pending_edit_admin_and_revert_configuration(self):
        self.send(1)
        self.send(2)
        self.send(3)
        self.group("已改成正常内容", mid=1, uid=2, edit=True)
        self.drain()
        self.assertFalse(self.deleted())
        self.api.members[3] = {"status": "administrator"}
        self.send(4)
        self.drain()
        self.assertFalse(self.deleted())
        self.send(5)
        self.settings(cross_img_observe=True)
        self.settings(cross_img_observe=False)
        self.drain()
        self.assertFalse(self.deleted())

    def test_deleted_elsewhere_skips_late_results_and_no_permissions(self):
        for i in (1, 2, 3):
            self.send(i)
        self.bot.mark_removed(-1001, [1])
        self.drain()
        self.assertFalse(self.deleted())
        with patch.object(self.bot, "bot_can", return_value=False):
            self.send(4)
            self.drain()
        self.assertFalse(self.deleted() or self.muted())

    def test_retry_whitelist_and_correction(self):
        self.api.failures["deleteMessage"] = [
            TelegramAPIError("deleteMessage", "limited", error_code=429, retry_after=2)
        ]
        self.wave()
        self.assertTrue(self.bot.campaigns.pending)
        self.bot.ai.repo.list_change(-1001, "user_white", "2", 1)
        self.retry_all()
        self.assertFalse(self.deleted() or self.muted())
        self.assertTrue(self.bot.campaigns.decide(-1001, 1, 1, "normal"))
        self.send(4)
        self.drain()
        self.retry_all()
        self.assertFalse(self.deleted() or self.muted())

    def test_retries_delete_once(self):
        self.api.failures["deleteMessage"] = [
            TelegramAPIError("deleteMessage", "limited", error_code=429, retry_after=2)
        ]
        self.wave()
        self.retry_all()
        self.assertCountEqual(self.deleted(), [1, 2, 3])
        self.assertCountEqual(self.muted(), [2, 3, 4])

    def test_cumulative_with_regular_guard_counts_only_confirmed_trigger_once(self):
        self.settings(
            cross_regular_enabled=True, flood_penalty="delete", auto_mute_enabled=True, auto_mute_after=2
        )
        self.store.record_moderation(-1001, 4, 100, "previous")
        self.wave()
        self.send(4, uid=4)
        self.drain()
        self.assertCountEqual(self.deleted(), [1, 2, 3, 4])
        self.assertEqual(self.muted(), [4])
        rows = self.store.db.execute("SELECT message_id FROM moderation_events ORDER BY message_id")
        self.assertEqual([row[0] for row in rows], [3, 100])

    def test_cumulative_after_rate_limit_only_on_success(self):
        self.settings(flood_penalty="delete", auto_mute_enabled=True, auto_mute_after=2)
        self.store.record_moderation(-1001, 4, 100, "previous")
        self.api.failures["deleteMessage"] = [
            TelegramAPIError("deleteMessage", "limited", error_code=429, retry_after=2)
        ]
        self.wave()
        self.assertFalse(self.deleted() or self.muted())
        self.retry_all()
        self.assertCountEqual(self.deleted(), [1, 2, 3])
        self.assertEqual(self.muted(), [4])

    def test_older_edited_photo_is_trigger_without_punishing_earlier_senders(self):
        self.settings(cross_edits=True)
        self.group("普通消息", 1, 2)
        self.send(2)
        self.send(3)
        self.drain()
        self.send(1, edit=True, edit_date=int(time.time()))
        self.drain()
        self.assertCountEqual(self.deleted(), [1, 2, 3])
        self.assertFalse(self.muted())

    def test_first_arriving_after_cleanup_moves_protection_without_another_trigger_penalty(self):
        self.settings(cross_first_mode="always", cross_penalty_scope="trigger")
        real = self.bot.poster_result
        with patch.object(self.bot, "poster_result") as pending:
            for i in range(1, 5):
                self.send(i)
            self.drain()
        results = sorted((call.args for call in pending.call_args_list), key=lambda pair: pair[0]["mid"])
        for item, candidate in reversed(results):
            real(item, candidate)
        self.assertCountEqual(self.deleted(), [2, 3, 4])
        self.assertEqual(self.muted(), [5])
        sample = json.loads(self.bot.campaigns.get(-1001, 1)["sample"])
        self.assertEqual(sample["first"], 1)

    def test_image_inspection_failure_and_duplicate_delivery(self):
        self.api.fetch_photo = lambda *a, **kw: (_ for _ in ()).throw(ValueError("bad image"))
        self.wave()
        self.api.fetch_photo = self.fetch
        for _ in range(3):
            self.send(4)
        self.drain()
        self.assertFalse(self.deleted() or self.muted())
        self.assertEqual(self.fetches, ["4"])

    def test_shared_worker_no_extra_model_or_duplicate_removal(self):
        self.changes(enabled=True, images_enabled=True, observe_only=False)
        self.wave()
        self.assertCountEqual(self.fetches, ["1", "2", "3"])
        self.assertCountEqual(self.deleted(), [1, 2, 3])
        self.assertCountEqual(self.muted(), [2, 3, 4])

    def test_optional_vision_evidence_requires_enabled_profile_and_confidence(self):
        self.settings(cross_img_ai=True)
        self.changes(enabled=True, images_enabled=True, observe_only=True, daily_tokens=90000)
        self.settings(cross_img_observe=True)
        for i in range(1, 4):
            self.send(i, result=features(i, ocr="全球高速网络订阅特价 月付19元"))
        self.drain()
        self.assertTrue(self.bot.campaigns.get(-1001, 1)["observing"])
        self.assertEqual(len(self.calls), 3)
        self.assertFalse(self.deleted())

    def test_no_auto_action_when_vision_budget_exhausted(self):
        self.settings(cross_img_ai=True)
        self.changes(enabled=True, images_enabled=True, observe_only=False, daily_tokens=1)
        for i in range(1, 4):
            self.send(i, result=features(i, ocr="全球高速网络订阅特价 月付19元"))
        self.drain()
        self.assertFalse(self.calls or self.deleted() or self.muted())
        self.assertFalse(self.bot.campaigns.get(-1001, 1))

    def test_delayed_first_protected_and_last_author_is_trigger(self):
        self.settings(cross_first_mode="always", cross_penalty_scope="trigger")
        real = self.bot.poster_result
        with patch.object(self.bot, "poster_result") as pending:
            self.wave()
        self.assertEqual(pending.call_count, 3)
        for item, candidate in reversed(
            sorted((call.args for call in pending.call_args_list), key=lambda pair: pair[0]["mid"])
        ):
            real(item, candidate)
        self.assertCountEqual(self.deleted(), [2, 3])
        self.assertEqual(self.muted(), [4])

    def test_normal_correction_survives_new_qr_and_cleared_window(self):
        self.settings(cross_img_observe=True)
        self.wave()
        self.assertTrue(self.bot.campaigns.decide(-1001, 1, 1, "normal"))
        self.bot.cross_guard.clear(-1001)
        self.settings(cross_img_observe=False)
        self.wave(4)
        self.assertFalse(self.deleted() or self.muted())
        self.wave(7, message_thread_id=22)
        self.assertCountEqual(self.deleted(), [7, 8, 9])

    @unittest.skipUnless(images.capabilities()["pillow"], "optional Pillow")
    def test_local_sketch_ignores_qr_and_resizing_but_not_a_different_layout(self):
        from PIL import Image, ImageDraw

        with Image.open(Path(__file__).parent / "fixtures" / "ai-qr.png") as qr:
            im = Image.new("RGB", (800, 500), "white")
            draw = ImageDraw.Draw(im)
            draw.rectangle((0, 0, 799, 80), fill="navy")
            draw.text((28, 115), "SPECIAL OFFER", fill="black", font_size=40)
            draw.text((28, 200), "50% OFF", fill="black", font_size=40)
            draw.text((28, 300), "Order now", fill="black", font_size=40)
            im.paste(qr.resize((190, 190), Image.Resampling.NEAREST), (560, 258))
        first = posters.visual(im, im.size, True)
        self.assertIsNotNone(first["box"])
        jpg = BytesIO()
        im.resize((720, 450)).save(jpg, "JPEG", quality=73)
        with Image.open(BytesIO(jpg.getvalue())) as small:
            other = posters.visual(small, small.size, True)
        self.assertTrue(posters.matches(first, other, DEFAULTS))
        self.assertFalse(posters.matches(first, other, {**DEFAULTS, "cross_img_resize": False}))
        draw.rectangle((0, 90, 510, 460), fill="red")
        self.assertFalse(posters.matches(first, posters.visual(im, im.size, True), DEFAULTS))

    @unittest.skipUnless(
        all(images.capabilities().values()) and shutil.which("qrencode"),
        "optional Linux QR and OCR tools",
    )
    def test_real_poster_ocr_and_different_phone_and_decoded_qr(self):
        from PIL import Image, ImageDraw, ImageFont

        self.bot.ai.image_reader = images.inspect
        files = {}
        self.api.fetch_photo = lambda file_id, max_bytes: files[file_id]
        font = ImageFont.truetype("DejaVuSans-Bold.ttf", 40)
        for i in range(1, 4):
            target = f"https://promo.example/join?ref={i}"
            qr = subprocess.run(
                ["qrencode", "-s", "5", "-m", "4", "-o", "-", target],
                check=True,
                capture_output=True,
                timeout=5,
            ).stdout
            im = Image.new("RGB", (800, 500), "white")
            draw = ImageDraw.Draw(im)
            phone = ("2025550101", "2025550148", "2025550199")[i - 1]
            for y, label in enumerate(
                ("SPECIAL OFFER", "50% OFF", "ORDER NOW", "LIMITED SALE", "Phone: " + phone)
            ):
                draw.text((35, 55 + 90 * y), label, font=font, fill="black")
            with Image.open(BytesIO(qr)) as code:
                im.paste(code.convert("RGBA"), (560, 260))
            out = BytesIO()
            im.save(out, format="PNG")
            files[str(i)] = out.getvalue()
            self.send(i)
            flight = next(iter(self.bot.ai.flights.values()))
            result = flight["future"].result(timeout=20)
            self.assertEqual(result["qr"], [target])
            self.assertIsNotNone(result["visual"]["box"])
            self.assertIn("ORDER NOW", result["ocr"].upper())
            self.assertIn(phone, result["ocr"].replace(" ", ""))
            self.assertIsNotNone(posters.candidate({"local_text": ""}, result, DEFAULTS), result["ocr"])
            self.drain()
        self.assertCountEqual(self.deleted(), [1, 2, 3])
        self.assertCountEqual(self.muted(), [2, 3, 4])
        self.assertFalse(self.calls)

    def test_panel_and_confirm_rechecks(self):
        self.settings(cross_img_enabled=False, cross_img_observe=True)
        self.click("v:-1001:crossad")
        self.assertIn("v:-1001:crossimg", str(self.page()["reply_markup"]))
        self.click("v:-1001:crossimg")
        self.assertIn("fh:-1001:crossimg", str(self.page()["reply_markup"]))
        self.click("fh:-1001:crossimg")
        self.assertIn("每张图片", self.page()["text"])
        self.click("ad:-1001:ximg:cross_img_enabled", uid=3)
        self.click("ad:-1001:ximg:cross_ad_enabled")
        self.click("t:-1001:cross_img_enabled")
        self.assertFalse(self.bot.admin_ui.drafts)
        with patch("app.flood_ui.capabilities", return_value={"ocr": False}):
            self.click("ad:-1001:ximg:cross_img_enabled")
            self.confirm()
            self.assertFalse(self.store.settings(-1001)["cross_img_enabled"])
        with patch("app.flood_ui.capabilities", return_value={"ocr": True, "qr": True, "pillow": True}):
            self.click("ad:-1001:ximg:cross_img_enabled")
            self.assertFalse(self.store.settings(-1001)["cross_img_enabled"])
            self.confirm()
            self.assertTrue(self.store.settings(-1001)["cross_img_enabled"])
            self.assertFalse(self.store.settings(-1002)["cross_img_enabled"])
            self.click("ad:-1001:ximg:cross_img_observe")
            with patch.object(self.bot, "bot_can", return_value=False):
                self.confirm()
            self.assertTrue(self.store.settings(-1001)["cross_img_observe"])
            self.click("ad:-1001:ximg:cross_img_hash")
            self.confirm()
            self.click("ad:-1001:ximg:cross_img_regions")
            self.assertFalse(self.bot.admin_ui.drafts)
            for field, step in (("window", 5), ("users", 1), ("limit", 1), ("similarity", 1)):
                key = "cross_img_" + field
                self.click(f"n:-1001:{key}:+{step}:crossimg")
                self.click(f"n:-1001:{key}:+{step}:crossad")
                self.assertEqual(self.store.settings(-1001)[key], DEFAULTS[key] + step)
