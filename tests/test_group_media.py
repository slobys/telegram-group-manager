"""Group-wide ad evidence from asynchronous photos, without a second listener."""

from io import BytesIO
import json
import re
import shutil
import subprocess
import time
import unittest
from unittest.mock import patch

from app.ai_guard import images
from app.api import TelegramAPIError
from app.group_ads import image_evidence
from app.i18n import LOCALES
from app.ocr import OCRWorker
from app.store import DEFAULTS
from tests import test_posters as posters, test_ad_copy as copy, test_ai_guard as ai
from tests.test_group_ads import ADS, CID, TIMES

QR = "https://promo.example/join?ref=marker1725"
PITCH = "投资理财保本高收益"


class MediaTests(posters.PosterFixture):
    def setUp(self):
        super().setUp()
        self.settings(cross_flood_mode="off", cross_img_enabled=False, groupad_mode="enforce")
        self.wall = int(time.time())
        self.mono = time.monotonic()
        self.offset = 0
        for name, base in (("time.time", self.wall), ("time.monotonic", self.mono)):
            mock = patch(name, side_effect=lambda base=base: base + self.offset)
            mock.start()
            self.addCleanup(mock.stop)

    def rows(self):
        return [dict(r) for r in self.store.db.execute("SELECT * FROM group_ads ORDER BY mid")]

    def photo(self, mid, ocr, qr=(), uid=None, *, confidence=94, wait=True, **kwargs):
        self.send(
            mid,
            uid=uid,
            result=posters.features(mid, ocr=ocr, ocr_confidence=confidence, qr=list(qr)),
            **kwargs,
        )
        if wait:
            self.drain()

    def wave(self, wait=True):
        for i, minute in enumerate(TIMES, 1):
            self.offset = minute * 60
            if i % 2:
                self.group(ADS[i - 1], i, i + 1)
            elif i == 2:
                self.photo(2, ADS[1])
            else:
                self.photo(4, PITCH, [QR], wait=wait)

    def test_irregular_text_poster_qr_and_privacy(self):
        self.wave()
        self.assertEqual(self.deleted(), [4, 3, 2, 1])
        self.assertEqual(self.fetches, ["2", "4"])
        self.assertFalse(self.calls or self.muted())
        self.assertEqual([r["media"] for r in self.rows()], ["text", "ocr", "text", "qr"])
        self.assertEqual(
            [r["category"] for r in self.rows()], ["job", "gambling", "proxy", "investment"]
        )
        self.assertEqual([r["sent"] - self.wall for r in self.rows()], [m * 60 for m in TIMES])
        for marker in ("promo.example", "marker1725", PITCH, ADS[1], "sanitized"):
            self.assertNotIn(
                marker,
                str(
                    (
                        self.rows(),
                        self.bot.group_ads.cache,
                        self.bot.group_ads.jobs,
                        self.store.audit_page(CID),
                    )
                ),
            )
        self.assertFalse(self.store.db.execute("SELECT 1 FROM ai_cases").fetchone())
        self.assertEqual(self.store.audit_page(CID)[0][0]["match_kind"], "job")
        self.assertIn("QR · investment", {row["match_kind"] for row in self.store.audit_page(CID)[0]})

    def test_earlier_photo_completed_late_does_not_steal_trigger(self):
        self.settings(groupad_mode="mute", groupad_limit=3)
        self.group(ADS[0], 1, 2)
        self.offset = 1200
        self.photo(2, ADS[1], wait=False)
        self.offset += 65
        self.group(ADS[2], 3, 4)
        self.assertFalse(self.deleted())
        self.drain()
        self.assertEqual(self.deleted(), [3, 2, 1])
        self.assertEqual(self.muted(), [4])
        self.assertEqual(self.rows()[1]["sent"], self.wall + 1200)

    def test_pending_stale_or_edited(self):
        self.photo(1, ADS[1], wait=False)
        self.offset = 121
        self.drain()
        self.photo(2, ADS[2], wait=False)
        self.group("修改内容", 2, 3, edit=True)
        self.drain()
        self.photo(3, ADS[3], wait=False)
        self.settings(groupad_images=False)
        self.settings(groupad_images=True)
        self.drain()
        self.photo(4, ADS[2], wait=False)
        self.store.add_filter(CID, "domain", "example.org", "")
        self.drain()
        self.assertFalse(self.rows() or self.deleted())

    def test_fresh_identity_and_new_exemption(self):
        self.photo(1, ADS[1], wait=False)
        self.api.members[2] = {"status": "administrator"}
        self.drain()
        self.photo(2, ADS[2], wait=False)
        self.bot.ai.repo.list_change(CID, "user_white", 3, 1)
        self.drain()
        self.photo(3, ADS[2], wait=False)
        self.bot.mark_removed(CID, [3])
        self.drain()
        self.assertFalse(self.rows())

    def test_no_download_for_exempt_messages(self):
        self.photo(1, ADS[1], uid=1)
        self.bot.ai.repo.list_change(CID, "user_white", 3, 1)
        self.photo(2, ADS[1])
        for i, extra in enumerate(
            (
                {"quote": {"text": "举报"}},
                {"reply_to_message": {"message_id": 4}},
                {"date": self.wall - 301},
                {"media_group_id": "album"},
                {"caption": "这是骗子的截图，注意防骗"},
                {"forward_origin": {"type": "user"}},
                {"photo": [{"file_id": "big", "file_size": 3000001}]},
                {"document": {"file_id": "pdf", "mime_type": "application/pdf"}},
                {"caption": "OpenWrt 配置"},
                {"caption_entities": [{"type": "code", "length": 4, "offset": 0}]},
            ),
            3,
        ):
            self.photo(i, ADS[1], **extra)
        self.settings(groupad_mode="off")
        self.photo(15, ADS[1])
        self.settings(groupad_mode="enforce", anti_flood=False)
        self.photo(16, ADS[1])
        self.assertFalse(self.rows() or self.fetches)

    def test_normal_photos_do_not_require_individual_api_calls(self):
        for i in range(1, 6):
            self.photo(i, "OpenWrt 路由器管理")
        self.assertFalse(self.rows() or self.actions("getChatMember") or self.calls)

    def test_one_message_is_not_two_and_protected_earliest_photo_stays(self):
        self.settings(groupad_first="always", groupad_mode="mute", groupad_scope="all")
        self.photo(1, ADS[0])
        self.group(ADS[1], 2, 3)
        self.photo(3, ADS[2], caption=ADS[2])
        self.assertEqual(len(self.rows()), 3)
        self.assertFalse(self.deleted())
        self.photo(4, PITCH, [QR])
        self.assertEqual(self.deleted(), [4, 3, 2])
        self.assertEqual(self.muted(), [5, 4, 3])

    def test_group_only_no_extra_model_even_if_assistance_is_on(self):
        self.settings(groupad_ai=True)
        self.changes(enabled=True, images_enabled=False, observe_only=False)
        self.wave()
        self.assertFalse(self.calls)
        self.assertEqual(self.deleted(), [4, 3, 2, 1])

    def test_no_image_tools_falls_back_to_text(self):
        self.bot.ai.image_reader = images.inspect
        self.settings(groupad_limit=3)
        unavailable = {"pillow": True, "qr": False, "ocr": False}
        with (
            patch.object(images, "capabilities", return_value=unavailable),
            patch("app.flood_ui.capabilities", return_value=unavailable),
        ):
            self.photo(1, ADS[1])
            self.click("v:-1001:groupads")
            self.assertIn("gg images on", self.page()["text"])
        for i in range(3):
            self.group(ADS[i], i + 2, i + 3)
        self.assertEqual(self.deleted(), [4, 3, 2])
        self.assertFalse(self.fetches)

    def test_independent_ocr_qr_and_text_switches(self):
        self.settings(groupad_qr=False)
        self.photo(1, PITCH, [QR])
        self.photo(2, ADS[2])
        self.assertEqual([r["mid"] for r in self.rows()], [2])
        self.settings(groupad_ocr=False, groupad_qr=True, groupad_text=False)
        self.group(ADS[1], 3, 4)
        self.photo(4, ADS[1])
        self.photo(5, "", [QR])
        self.photo(6, "", [ADS[2]])
        self.assertEqual([r["mid"] for r in self.rows()], [6])
        self.settings(groupad_images=False)
        self.photo(7, "", [ADS[2]])
        self.assertFalse(self.rows() or "7" in self.fetches)

    def test_ocr_switch_skips_tesseract(self):
        self.settings(groupad_ocr=False)
        self.bot.ai.image_reader = images.inspect
        with (
            patch.object(images, "capabilities", return_value={"pillow": True, "qr": True, "ocr": True}),
            patch.object(
                images, "inspect", return_value=posters.features(1, ocr="", qr=[ADS[1]])
            ) as inspect,
        ):
            self.bot.ai.image_reader = inspect
            self.photo(1, "")
            self.assertFalse(inspect.call_args.kwargs["ocr_enabled"])
        self.assertEqual(self.rows()[0]["media"], "qr")

    def test_document_and_caption_are_single_posts(self):
        self.photo(
            1,
            ADS[0],
            document={"mime_type": "image/webp", "file_id": "1", "file_unique_id": "document_1"},
        )
        self.photo(2, ADS[2], caption=ADS[1])
        self.photo(3, ADS[1], caption="活动海报")
        self.photo(4, ADS[1], caption="这是骗局吗？")
        self.assertEqual(
            [(r["mid"], r["media"]) for r in self.rows()], [(1, "ocr"), (2, "text"), (3, "ocr")]
        )
        self.assertEqual(self.fetches, ["1", "3"])

    def test_unrelated_topics_and_separate_windows(self):
        self.settings(groupad_mixed=False)
        self.wave()
        self.assertFalse(self.deleted())
        self.photo(5, ADS[0])
        self.photo(6, ADS[2], message_thread_id=99)
        self.assertFalse(self.deleted())
        self.photo(7, ADS[2])
        self.assertEqual(self.deleted(), [7, 5, 4, 2])

    def test_image_only_observe_and_no_retroactive_deletions(self):
        self.settings(groupad_mode="observe")
        self.wave()
        self.assertFalse(self.deleted() or self.muted())
        self.assertEqual(self.store.audit_page(CID)[0][0]["outcome"], "observed")
        self.settings(groupad_mode="mute", observe_only=True)
        self.assertFalse(self.rows())
        self.wave()
        self.assertFalse(self.deleted() or self.muted())

    def test_protect_technical_screens_and_sensitive_qr(self):
        for txt in (
            "举报" + ADS[1],
            "警惕" + ADS[2],
            "OpenWrt " + ADS[2],
            "Github " + ADS[2],
            "付款码 " + ADS[2],
            "登录 " + ADS[1],
            "测速 " + ADS[1],
            "请问 " + ADS[0],
            "我看到 " + ADS[3],
            "聊天截图 " + ADS[2],
            "请勿扫码 " + ADS[1],
            "普通广告举报 " + ADS[2],
        ):
            self.assertIsNone(image_evidence(posters.features(1, ocr=txt, qr=[QR]), DEFAULTS), txt)
        for codes in (
            ["WIFI:T:WPA;S:demo"],
            ["tg://login?token=x"],
            ["otpauth://totp/foo"],
            ["https://pay.example.org/checkout"],
            ["https://docs.example.org/help"],
            ["https://github.com/foo/bar"],
            ["https://qr.alipay.com/aaa"],
            ["https://site.org/pay/123"],
            ["https://site.org/login?id=test"],
            ["https://site.org/oauth"],
            [QR, QR],
            ["BEGIN:VCARD"],
            ["123456"],
        ):
            self.assertIsNone(image_evidence(posters.features(1, ocr=ADS[1], qr=codes), DEFAULTS), codes)
        for extra in (
            {"ocr_truncated": True},
            {"qr_truncated": True},
            {"qr_failed": True},
            {"sensitive_qr": True},
            {"ocr_confidence": 84.99},
            {"ocr_confidence": 101},
            {"ocr_confidence": float("nan")},
        ):
            self.assertIsNone(image_evidence(posters.features(1, ocr=ADS[1], **extra), DEFAULTS), extra)
        self.assertIsNone(image_evidence(posters.features(1, ocr="", qr=[QR]), DEFAULTS))
        self.assertIsNone(image_evidence(posters.features(1, ocr="OpenWrt", qr=[QR]), DEFAULTS))
        self.photo(1, ADS[2], confidence=85)
        self.assertEqual(len(self.rows()), 1)
        self.settings(groupad_protect=False)
        self.photo(2, "OpenWrt " + ADS[2])
        self.photo(3, "支付码 " + ADS[2])
        self.assertEqual([r["mid"] for r in self.rows()], [2])

    def test_domain_and_ai_exemptions(self):
        self.store.add_filter(CID, "domain", "promo.example", "")
        self.bot.ai.repo.list_change(CID, "domain_white", "help.example.org", 1)
        self.photo(1, PITCH, [QR])
        self.photo(2, ADS[2], ["https://help.example.org/buy"])
        self.photo(3, ADS[2] + " https://help.example.org/buy")
        self.assertFalse(self.rows())

    def test_frozen_retry_respects_enriched_correction(self):
        self.api.failures["deleteMessage"] = [
            TelegramAPIError("deleteMessage", error_code=429, retry_after=2)
        ]
        self.wave()
        self.assertTrue(self.bot.group_ads.pending)
        fp = self.rows()[1]["image_fp"]
        self.assertTrue(fp)
        self.store.db.execute(
            "INSERT INTO ai_lists VALUES(?,?,?,?,?)",
            (CID, "normal_fingerprint", fp, 1, int(time.time())),
        )
        self.offset += 5
        self.bot.group_ads.retry()
        self.assertFalse(self.deleted())

    def test_one_mute_per_author_and_failed_delete(self):
        self.settings(groupad_mode="mute", groupad_scope="all")
        self.api.failures["deleteMessage"] = [None, TelegramAPIError("deleteMessage", error_code=400)]
        self.wave()
        self.assertEqual(self.deleted(), [4, 2, 1])
        self.assertEqual(self.muted(), [5, 3, 2])
        self.photo(4, PITCH, [QR])
        self.assertEqual(self.muted(), [5, 3, 2])

    def test_coalescing_bounded_queue_cache_and_expiry(self):
        same = [{"file_id": "1", "file_unique_id": "stable"}]
        self.photo(1, ADS[1], photo=same, wait=False)
        self.photo(2, ADS[1], photo=same)
        self.photo(3, ADS[1], photo=same)
        self.assertEqual(self.fetches, ["1"])
        self.assertEqual(len(self.rows()), 3)
        self.offset += 601
        self.photo(4, ADS[1], photo=same)
        self.assertEqual(self.fetches, ["1", "1"])
        for i in range(5, 20):
            self.photo(i, ADS[1], wait=False)
        self.assertEqual(len(self.bot.ai.flights), 8)
        self.drain()
        self.assertEqual(len(self.fetches), 10)
        self.assertFalse(self.calls or self.deleted())

    def test_one_scan_for_short_and_long_rules_and_keyword_ocr(self):
        self.settings(
            cross_flood_mode="enforce",
            cross_mixed_enabled=True,
            cross_mixed_observe=False,
            cross_img_enabled=True,
            ocr_mode="review",
            word_filter_enabled=True,
        )
        self.bot.ocr = OCRWorker(self.api, enabled=True, extractor=lambda data: self.fail("double OCR"))
        self.addCleanup(self.bot.ocr.shutdown)
        self.store.add_filter(CID, "word", "低价机场节点", "contains")
        self.photo(1, ADS[2])
        self.bot.drain_ocr()
        self.assertEqual(self.fetches, ["1"])
        self.assertEqual(self.rows()[0]["media"], "ocr")
        self.assertTrue(any(row["source"] == "ocr" for row in self.store.audit_page(CID)[0]))

    def test_short_campaign_correction_withdraws_long_evidence(self):
        self.settings(cross_flood_mode="observe", cross_copy_enabled=True, cross_copy_observe=True)
        for i in range(1, 4):
            self.photo(i, copy.BODY + copy.CONTACTS[i])
        self.assertTrue(self.bot.campaigns.get(CID, 1))
        self.assertTrue(self.bot.campaigns.decide(CID, 1, 1, "normal"))
        self.photo(4, copy.BODY + copy.CONTACTS[0])
        self.assertFalse([r for r in self.rows() if r["fingerprint"]])

    def test_ai_assistance_requires_opt_in_and_prior_independent_review(self):
        self.settings(groupad_ai=True)
        weak = "副业招募，私聊报名，限时优惠"
        self.photo(1, weak, [QR])
        self.assertFalse(self.calls or self.rows())
        self.changes(enabled=True, images_enabled=True, observe_only=False, local_enabled=False)
        self.bot.ai.classifier = lambda *args: (
            self.calls.append(args) or {**ai.AD, "category": "job", "intent": "redirect"},
            {"input": 10, "output": 3, "total": 13},
        )
        self.photo(2, weak, [QR])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual([(r["mid"], r["media"], r["grade"]) for r in self.rows()], [(2, "ai", 1)])
        self.assertEqual(self.deleted(), [2])
        self.changes(images_enabled=False)
        self.group(ADS[0], 3, 4)
        self.group(ADS[1], 4, 5)
        self.group(ADS[2], 5, 6)
        self.assertEqual(self.deleted(), [2])

    def test_legacy_enforcement_does_not_expand_on_upgrade(self):
        self.store.db.execute(
            "UPDATE chats SET settings=? WHERE chat_id=?",
            (json.dumps({"groupad_mode": "enforce", "anti_flood": True}), CID),
        )
        self.assertFalse(self.store.settings(CID)["groupad_images"])
        self.photo(1, ADS[1])
        self.assertFalse(self.fetches)
        self.settings(groupad_images=True)
        self.photo(2, ADS[1])
        self.assertEqual(len(self.rows()), 1)

    def test_in_place_upgrade_preserves_text_evidence(self):
        self.group(ADS[0], 1, 2)
        db = self.store.db
        # Recreate the previous schema in this test's isolated memory database.
        for column in ("media", "image_fp", "ai_revision"):
            db.execute("ALTER TABLE group_ads DROP COLUMN " + column)
        self.store._init()
        self.store._init()
        self.assertEqual(
            [(r["mid"], r["media"], r["category"]) for r in self.rows()], [(1, "text", "job")]
        )
        self.photo(2, ADS[1])
        self.group(ADS[2], 3, 4)
        self.photo(4, PITCH, [QR])
        self.assertEqual(self.deleted(), [4, 3, 2, 1])

    def test_menu_and_translations(self):
        for locale in LOCALES:
            self.store.set_ui_language(1, locale)
            self.click("v:-1001:groupads")
            page = self.page()
            buttons = [b for row in page["reply_markup"]["inline_keyboard"] for b in row]
            self.assertTrue(all(len(b.get("callback_data", "").encode()) <= 64 for b in buttons))
            for opt in ("text", "images", "qr", "ocr", "mixed", "protect", "ai"):
                self.assertIn(f"ad:-1001:gopt:{opt}", [b.get("callback_data") for b in buttons])
            self.click("fh:-1001:groupads")
            if locale != "zh-CN":
                self.assertIsNone(
                    re.search(
                        "[一-龥]",
                        self.page()["text"] + page["text"] + "".join(b["text"] for b in buttons),
                    ),
                    locale,
                )
        self.store.set_ui_language(1, "zh-CN")
        for name in ("text", "images", "qr", "ocr", "mixed", "protect", "ai"):
            old = self.store.settings(CID)["groupad_" + name]
            self.click(f"ad:-1001:gopt:{name}")
            self.confirm()
            self.assertEqual(self.store.settings(CID)["groupad_" + name], not old)
        self.click("n:-1001:groupad_confidence:+5:groupads")
        self.assertEqual(self.store.settings(CID)["groupad_confidence"], 90)

    @unittest.skipUnless(
        all(images.capabilities().values()) and shutil.which("qrencode"), "Linux image tools"
    )
    def test_real_ocr_and_qr_mixed_wave(self):
        from PIL import Image, ImageDraw, ImageFont

        files = {}
        self.bot.ai.image_reader = images.inspect
        self.api.fetch_photo = lambda file_id, max_bytes: files[file_id]
        im = Image.new("RGB", (880, 460), "white")
        draw = ImageDraw.Draw(im)
        font = ImageFont.truetype("DejaVuSans-Bold.ttf", 50)
        for y, line in enumerate(["VPN SPECIAL OFFER", "50% OFF", "ORDER NOW"]):
            draw.text((46, 45 + 100 * y), line, fill="black", font=font)
        buf = BytesIO()
        im.save(buf, format="PNG")
        files["2"] = buf.getvalue()
        files["4"] = subprocess.run(
            ["qrencode", "-s", "8", "-m", "4", "-o", "-", "ESIM SPECIAL OFFER ORDER NOW"],
            check=True,
            capture_output=True,
            timeout=6,
        ).stdout
        self.group(ADS[0], 1, 2)
        self.photo(2, "", wait=False)
        pic = next(iter(self.bot.ai.flights.values()))["future"].result(timeout=20)
        self.assertIn("ORDER NOW", pic["ocr"])
        self.assertGreaterEqual(pic["ocr_confidence"], 85)
        self.drain()
        self.group(ADS[1], 3, 4)
        self.photo(4, "", wait=False)
        result = next(iter(self.bot.ai.flights.values()))["future"].result(timeout=20)
        self.assertEqual(result["qr"], ["ESIM SPECIAL OFFER ORDER NOW"])
        self.drain()
        self.assertEqual([r["media"] for r in self.rows()], ["text", "ocr", "text", "qr"])
        self.assertEqual(self.deleted(), [4, 3, 2, 1])
        self.assertFalse(self.calls)
