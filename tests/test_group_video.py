"""Real update handling with simulated Telegram I/O and optional real MP4 decoding."""

from io import BytesIO
import json
import re
import shutil
import subprocess
import time
import unittest
from unittest.mock import patch

from app import video_ads
from app.api import TelegramAPIError
from app.ai_guard import images
from app.ai_guard.rules import prepare
from app.i18n import LOCALES
from tests import test_group_media as media, test_posters as posters
from tests.test_group_ads import ADS, CID, TIMES


def clip(mid, **kw):
    return dict(
        dict(
            file_id="file" + str(mid),
            file_unique_id="video" + str(mid),
            duration=30,
            width=1280,
            height=720,
            file_size=32000,
            mime_type="video/mp4",
        ),
        **kw,
    )


def frame(ocr="", qr=(), **kw):
    return posters.features(1, ocr=ocr, qr=list(qr), **kw)


class VideoTests(posters.PosterFixture):
    rows = media.MediaTests.rows
    photo = media.MediaTests.photo

    def setUp(self):
        super().setUp()
        self.settings(cross_flood_mode="off", cross_img_enabled=False, groupad_mode="enforce")
        self.wall, self.offset = int(time.time()), 0
        for name, base in (("time.time", self.wall), ("time.monotonic", time.monotonic())):
            self.enterContext(patch(name, side_effect=lambda base=base: base + self.offset))
        self.downloads = []
        self.api.fetch_file = self.fetch_video
        self.tools = self.enterContext(
            patch.object(video_ads, "capabilities", return_value=(True, False))
        )
        self.enterContext(
            patch.object(images, "capabilities", return_value={"ocr": True, "qr": True, "pillow": True})
        )
        self.decode = self.enterContext(
            patch.object(video_ads, "decode", side_effect=lambda stream, ts, d: str(ts).encode())
        )
        self.reader = self.enterContext(patch.object(images, "inspect", return_value=frame(ADS[2])))

    def fetch_video(self, file_id, max_bytes):
        self.downloads.append((file_id, max_bytes))
        return file_id.encode()

    def video(self, mid, uid=None, *, wait=True, video=None, **kw):
        self.group("", mid, uid or mid + 1, video=video or clip(mid), **kw)
        if wait:
            self.drain()

    def wave(self):
        self.group(ADS[0], 1, 2)
        self.offset = TIMES[1] * 60
        self.photo(2, ADS[1])
        self.offset = TIMES[2] * 60
        self.video(3)
        self.offset = TIMES[3] * 60
        self.photo(4, media.PITCH, [media.QR])

    def test_irregular_text_image_pure_video_qr_wave(self):
        self.wave()
        self.assertEqual(self.deleted(), [4, 3, 2, 1])
        self.assertEqual([r["media"] for r in self.rows()], ["text", "ocr", "video_frame_ocr", "qr"])
        self.assertEqual([r["sent"] - self.wall for r in self.rows()], [m * 60 for m in TIMES])
        self.assertEqual(self.downloads, [("file3", 32000)])
        self.assertEqual(self.fetches, ["2", "4"])
        self.assertEqual(self.decode.call_count, 3)
        self.assertFalse(self.calls or self.muted())
        for marker in ("file3", "video3", ADS[2], media.PITCH, media.QR):
            self.assertNotIn(
                marker, str((self.rows(), self.bot.group_ads.cache, self.store.audit_page(CID)))
            )

    def test_late_video_original_time_and_single_trigger(self):
        self.settings(groupad_mode="mute", groupad_limit=3)
        self.group(ADS[0], 1, 2)
        self.offset = 1200
        self.video(2, wait=False)
        # The worker finishes inside its budget. Polling consumes the result later.
        self.assertIsNotNone(next(iter(self.bot.ai.flights.values()))["future"].result(timeout=5))
        self.offset += 45
        self.group(ADS[1], 3, 4)
        self.assertFalse(self.deleted())
        self.drain()
        self.assertEqual(self.deleted(), [3, 2, 1])
        self.assertEqual(self.muted(), [4])
        self.video(2)
        self.assertEqual(self.muted(), [4])

    def test_scope_all_deduplicates_and_respects_first(self):
        self.settings(groupad_mode="mute", groupad_scope="all", groupad_first="always")
        self.group(ADS[0], 1, 2)
        self.video(2, 3)
        self.video(3, 3)
        self.group(ADS[1], 4, 4)
        self.assertEqual(self.deleted(), [4, 3, 2])
        self.assertEqual(self.muted(), [4, 3])

    def test_caption_counts_once_and_skips_download(self):
        self.video(1, caption=ADS[0])
        self.assertFalse(self.downloads)
        self.assertEqual([r["media"] for r in self.rows()], ["text"])
        self.settings(groupad_text=False)
        self.video(2, caption=ADS[0])
        self.assertEqual([r["media"] for r in self.rows()], ["video_frame_ocr"])

    def test_cover_only_and_no_decoder(self):
        self.settings(groupad_vframes=False)
        self.tools.return_value = (False, False)
        self.video(1, video=clip(1, thumbnail={"file_id": "thumb"}))
        self.video(2)
        self.assertEqual(self.downloads, [("thumb", 1_000_000)])
        self.assertEqual([r["media"] for r in self.rows()], ["video_cover_ocr"])
        self.assertFalse(self.decode.called)
        self.settings(groupad_vcover=False)
        self.video(3, video=clip(3, thumbnail={"file_id": "thumb"}))
        self.assertEqual(len(self.downloads), 1)

    def test_video_qr_and_independent_switches(self):
        self.settings(groupad_images=False, groupad_ocr=False, groupad_qr=False, groupad_vocr=False)
        self.reader.return_value = frame(qr=[ADS[1]])
        self.video(1)
        self.assertEqual(self.rows()[0]["media"], "video_frame_qr")
        self.assertFalse(self.reader.call_args.kwargs["ocr_enabled"])
        self.settings(groupad_vqr=False)
        self.video(2)
        self.assertFalse(self.rows())
        self.assertEqual(len(self.downloads), 1)
        self.settings(groupad_vocr=True)
        self.video(3)
        self.assertFalse(self.rows())

    def test_weak_or_contradictory_content_not_evidence(self):
        for mid, results in enumerate(
            (
                [frame(ADS[2]), frame(), frame()],
                [frame(ADS[2]), frame(ADS[2]), frame("OpenWrt 安装教程")],
                [frame(ADS[2]), frame(ADS[2]), frame("警告！这是诈骗")],
                [frame(ADS[2]), frame(ADS[2]), frame(ADS[0])],
                [frame(ADS[2]), frame(ADS[2]), frame(sensitive_qr=True)],
                [frame(ADS[2]), frame(ADS[2]), frame(qr=[media.QR, media.QR])],
                [frame(ADS[2], ocr_confidence=84)] * 3,
                [frame(ADS[2], qr_failed=True)] * 3,
                [frame("GitHub OpenWrt"), frame(qr=[media.QR]), frame("VPN")],
            ),
            1,
        ):
            self.reader.side_effect = results
            self.video(mid)
            self.assertFalse(self.rows(), mid)
        self.assertFalse(self.deleted() or self.calls)

    def test_limits_and_protected_posts_before_download(self):
        for mid, over in enumerate(
            (
                dict(duration=121),
                dict(file_size=10_000_001),
                dict(width=99999),
                dict(duration=0),
                dict(mime_type="text/plain"),
                dict(file_size=-1),
            ),
            1,
        ):
            self.video(mid, video=clip(mid, **over))
        for mid, kw in enumerate(
            (
                dict(forward_origin={"type": "user"}),
                dict(reply_to_message={"message_id": 2}),
                dict(media_group_id="album"),
                dict(caption="举报广告"),
                dict(caption="GitHub 教程"),
                dict(caption="OpenWrt"),
                dict(edit=True),
            ),
            10,
        ):
            self.video(mid, **kw)
        self.video(20, uid=1)
        self.bot.ai.repo.list_change(CID, "user_white", 22, 1)
        self.video(21, uid=22)
        self.assertFalse(self.downloads)
        v = clip(23)
        del v["file_size"]
        self.video(23, video=v)
        self.assertEqual(self.downloads, [("file23", 10_000_000)])

    def test_changed_settings_membership_edit_and_feedback(self):
        self.video(1, wait=False)
        self.group("edited", 1, 2, edit=True)
        self.drain()
        self.video(2, wait=False)
        self.api.members[3] = {"status": "administrator"}
        self.drain()
        self.video(3, wait=False)
        self.settings(groupad_video=False)
        self.settings(groupad_video=True)
        self.drain()
        self.video(4, wait=False)
        self.bot.ai.repo.list_change(CID, "user_white", 5, 1)
        self.drain()
        self.video(5, wait=False)
        self.bot.group_ads.reject(
            {"cid": CID, "mid": 5, "version": prepare({"video": clip(5)}, fingerprint_only=True)}
        )
        self.drain()
        self.assertFalse(self.rows() or self.deleted())

    def test_whitelisted_hosts_exclude_whole_video(self):
        self.store.add_filter(CID, "domain", "promo.example", "")
        self.reader.return_value = frame(media.PITCH, [media.QR])
        self.video(1)
        self.video(2, caption=media.QR)
        self.assertEqual(len(self.downloads), 1)
        self.assertFalse(self.rows())

    def test_coalesced_bounded_expiring_and_isolated(self):
        for mid in range(1, 4):
            self.video(mid, video=clip(1), wait=False)
        for mid in range(4, 12):
            self.video(mid, wait=False)
        self.assertEqual(len(self.bot.ai.flights), 3)
        self.assertEqual(self.bot.ai.video_executor._max_workers, 1)
        self.drain()
        self.assertEqual(len(self.downloads), 3)
        self.video(12, video=clip(1))
        self.assertEqual(len(self.downloads), 3)
        self.offset += 601
        self.video(13, video=clip(1))
        self.video(14, video=clip(1), message_thread_id=77)
        self.assertEqual(len(self.downloads), 5)
        self.assertEqual(len(self.rows()), 8)

    def test_no_retroactive_observe_or_mixed_off(self):
        self.settings(groupad_mode="observe")
        self.wave()
        self.assertTrue(self.store.audit_page(CID)[0])
        self.assertFalse(self.deleted())
        self.settings(groupad_mode="enforce", groupad_mixed=False)
        self.assertFalse(self.rows())
        self.offset += 60
        self.group(ADS[0], 5, 2)
        self.photo(6, ADS[1])
        self.video(7)
        self.photo(8, media.PITCH, [media.QR])
        self.assertFalse(self.deleted())
        self.assertEqual(len(self.rows()), 4)
        self.photo(9, ADS[0])
        self.assertFalse(self.deleted())  # Three photos and one video must stay separate.
        self.photo(10, ADS[2])
        self.assertEqual(self.deleted(), [10, 9, 8, 6])

    def test_expired_or_failed_task_never_deletes(self):
        self.video(1, wait=False)
        self.offset += 121
        self.drain()
        self.decode.side_effect = TimeoutError()
        self.video(2)
        self.decode.side_effect = ValueError()
        self.video(3)
        self.assertFalse(self.rows() or self.calls)
        self.group(ADS[0], 4, 5)
        self.assertEqual(len(self.rows()), 1)

    def test_correction_prevents_rate_limited_sweep(self):
        self.api.failures["deleteMessage"] = [
            TelegramAPIError("deleteMessage", error_code=429, retry_after=2)
        ]
        self.wave()
        self.assertTrue(self.bot.group_ads.pending)
        self.store.db.execute(
            "INSERT INTO ai_lists VALUES(?,?,?,?,?)",
            (CID, "normal_fingerprint", self.rows()[2]["image_fp"], 1, int(time.time())),
        )
        self.offset += 5
        self.bot.group_ads.retry()
        self.assertFalse(self.deleted())

    def test_speech_is_local_opt_in_and_never_sufficient_alone(self):
        self.tools.return_value = (True, True)
        with patch.object(video_ads, "_speech", return_value=ADS[2]) as speech:
            self.video(1)
            self.assertFalse(speech.called)
            self.settings(groupad_vspeech=True)
            self.reader.return_value = frame()
            self.video(2)
            self.assertFalse(self.rows())
            self.reader.side_effect = [frame(), frame(ADS[2]), frame()]
            self.video(3)
            self.assertEqual([r["mid"] for r in self.rows()], [3])
            self.assertEqual(speech.call_count, 2)

    def test_upgrade_and_invalid_settings(self):
        self.store.db.execute(
            "UPDATE chats SET settings=? WHERE chat_id=?",
            (json.dumps({"groupad_mode": "enforce", "anti_flood": True, "groupad_images": True}), CID),
        )
        self.video(1)
        self.assertFalse(self.downloads)
        self.assertTrue(self.store.settings(CID)["groupad_images"])
        for key, value in (("vmb", 21), ("vcount", 0), ("vseconds", 301), ("vocr", 1)):
            with self.assertRaises(ValueError):
                self.settings(**{"groupad_" + key: value})

    def test_video_menu_callbacks_and_translation(self):
        for lang in LOCALES:
            self.store.set_ui_language(1, lang)
            for route in ("v:-1001:groupads", "v:-1001:groupvideo", "fh:-1001:groupvideo"):
                self.click(route)
                page = self.page()
                buttons = [b for row in page["reply_markup"]["inline_keyboard"] for b in row]
                callbacks = [b.get("callback_data", "") for b in buttons]
                self.assertTrue(all(len(v.encode()) <= 64 for v in callbacks))
                if route.endswith("groupads"):
                    self.assertIn("v:-1001:groupvideo", callbacks)
                if route == "v:-1001:groupvideo":
                    self.assertIn("fh:-1001:groupvideo", callbacks)
                if lang != "zh-CN":
                    self.assertIsNone(
                        re.search("[一-龥]", page["text"] + "".join(b["text"] for b in buttons)), lang
                    )
        self.store.set_ui_language(1, "zh-CN")
        for name in ("video", "vcover", "vframes", "vocr", "vqr", "vprotect"):
            self.click("ad:-1001:gopt:" + name)
            self.assertIn("确认后生效", self.page()["text"])
            self.confirm()
            self.assertIn("视频广告检测", self.page()["text"])
            self.assertFalse(self.store.settings(CID)["groupad_" + name])
            self.assertTrue(self.store.settings(-1002)["groupad_" + name])
        self.click("ad:-1001:gopt:vspeech")
        self.confirm()
        self.assertFalse(self.store.settings(CID)["groupad_vspeech"])
        for name, step, expect in (("vmb", 1, 11), ("vseconds", 30, 150), ("vcount", 1, 4)):
            self.click(f"n:-1001:groupad_{name}:+{step}:groupvideo")
            self.assertEqual(self.store.settings(CID)["groupad_" + name], expect)


def make_mp4(png):
    return subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "image2pipe",
            "-framerate",
            "5",
            "-i",
            "pipe:0",
            "-vf",
            "loop=loop=9:size=1:start=0",
            "-threads",
            "1",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "frag_keyframe+empty_moov",
            "-f",
            "mp4",
            "pipe:1",
        ],
        input=png,
        capture_output=True,
        timeout=8,
        check=True,
    ).stdout


@unittest.skipUnless(
    shutil.which("ffmpeg") and all(images.capabilities().values()) and shutil.which("qrencode"),
    "Local FFmpeg, OCR, QR and image tools",
)
class RealVideoTests(posters.PosterFixture):
    rows = media.MediaTests.rows

    def test_real_mp4_to_ocr_qr_and_joint_cleanup(self):
        from PIL import Image, ImageDraw, ImageFont

        self.settings(cross_flood_mode="off", cross_img_enabled=False, groupad_mode="enforce")
        png = Image.new("RGB", (880, 460), "white")
        draw = ImageDraw.Draw(png)
        font = ImageFont.truetype("DejaVuSans-Bold.ttf", 50)
        for y, text in enumerate(["VPN SPECIAL OFFER", "50% OFF", "ORDER NOW"]):
            draw.text((46, 45 + 100 * y), text, font=font, fill="black")
        buf = BytesIO()
        png.save(buf, format="PNG")
        qr = subprocess.run(
            ["qrencode", "-s", "12", "-m", "4", "-o", "-", "ESIM SPECIAL OFFER ORDER NOW"],
            capture_output=True,
            check=True,
            timeout=6,
        ).stdout
        files = {"file3": make_mp4(buf.getvalue()), "file4": make_mp4(qr)}
        self.api.fetch_file = lambda file_id, max_bytes: files[file_id]
        self.group(ADS[0], 1, 2)
        self.send(2, result=frame(ADS[1]))
        self.drain()
        for mid in (3, 4):
            self.group("", mid, mid + 1, video=clip(mid, duration=2, file_size=len(files[f"file{mid}"])))
            future = next(iter(self.bot.ai.flights.values()))["future"]
            self.assertIsNotNone(future.result(timeout=40), mid)
            self.drain()
        self.assertEqual(
            [r["media"] for r in self.rows()], ["text", "ocr", "video_frame_ocr", "video_frame_qr"]
        )
        self.assertEqual(self.deleted(), [4, 3, 2, 1])
        self.assertFalse(self.calls)
