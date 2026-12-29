"""Bounded, local-only video sampling. No bot actions or database access in workers."""

import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import unicodedata

from . import ad_copy, posters
from .ai_guard import images
from .moderation import compact, extract_domains, normalize_domain, obfuscated_domains


def speech_model():
    path = os.environ.get("GROUPGUARD_WHISPER_MODEL", "")
    if path and os.path.isabs(path) and Path(path).is_file() and shutil.which("whisper-cli"):
        return path


def capabilities():
    return bool(shutil.which("ffmpeg")), bool(speech_model())


def protected(text, enabled):
    from .group_ads import _DISCUSSION

    return bool(
        text
        and (
            ad_copy._protected(text, enabled)
            or _DISCUSSION.search(compact(text))
            or enabled
            and re.search(
                r"教程|教学|测评|演示|录屏|防骗|举报|曝光|案例|辟谣|新闻|纪录片|切勿|勿信|"
                r"\b(?:tutorial|demo|walkthrough|scams?|warning|beware|review|example|news)\b",
                text,
                re.I,
            )
        )
    )


def plan(video, s):
    """Decide before any download. Missing/oversized metadata never expands the budget."""
    if not s["groupad_video"] or not isinstance(video, dict) or not video.get("file_id"):
        return None
    seconds, size = video.get("duration"), video.get("file_size", s["groupad_vmb"] * 1_000_000)
    if (
        type(seconds) is not int
        or not 1 <= seconds <= s["groupad_vseconds"]
        or type(size) is not int
        or not 0 < size <= s["groupad_vmb"] * 1_000_000
        or video.get("mime_type", "video/mp4") != "video/mp4"
    ):
        return None
    width, height = video.get("width"), video.get("height")
    if (
        type(width) is not int
        or type(height) is not int
        or min(width, height) <= 0
        or max(width, height) > 4096
        or width * height > 4_194_304
    ):
        return None
    ffmpeg, voice = capabilities()
    visual = (s["groupad_vocr"] or s["groupad_vqr"]) and all(images.capabilities().values())
    if not visual or (s["groupad_vframes"] and not ffmpeg):
        return None
    thumb = (video.get("cover") or [video.get("thumbnail") or {}])[-1]
    cover = None
    if s["groupad_vcover"] and (thumb.get("file_size") or 0) <= 1_000_000:
        cover = thumb.get("file_id")
    count = s["groupad_vcount"] if s["groupad_vframes"] else 0
    speech = bool(s["groupad_vspeech"] and voice and ffmpeg)
    if not (cover or count):
        return None
    # Use stable identifiers, never reusable download handles, as cache identity.
    ids = (
        video.get("file_unique_id") or video["file_id"],
        (thumb.get("file_unique_id") or cover) if cover else None,
        seconds,
        count,
        speech,
    )
    return dict(
        file=video["file_id"],
        cover=cover,
        size=size,
        seconds=seconds,
        count=count,
        speech=speech,
        key=hashlib.sha256(repr(ids).encode()).hexdigest(),
    )


def _budget(deadline, maximum):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("video_budget")
    return min(maximum, remaining)


def decode(stream, second, deadline, *, audio=False):
    # fd: is seekable even for moov-at-end MP4. No path, URL, playlist or sidecar input.
    stream.seek(0)
    args = [
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-xerror",
        "-max_alloc",
        "33554432",
        "-threads",
        "1",
        "-filter_threads",
        "1",
        "-ss",
        str(second),
        "-f",
        "mov",
        "-protocol_whitelist",
        "fd",
        "-enable_drefs",
        "0",
        "-max_pixels",
        "4194304",
        "-codec_whitelist",
        "aac,mp3,opus" if audio else "h264,hevc,vp9,av1,mpeg4",
        "-sn",
        "-dn",
        "-i",
        "fd:",
        "-threads",
        "1",
    ]
    if audio:
        args += ["-map", "0:a:0", "-vn", "-t", "15", "-ac", "1", "-ar", "16000", "-f", "wav"]
    else:
        args += [
            "-map",
            "0:V:0",
            "-an",
            "-frames:v",
            "1",
            "-vf",
            "scale='min(960,iw)':'min(960,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2",
            "-c:v",
            "mjpeg",
            "-q:v",
            "3",
            "-f",
            "image2pipe",
        ]
    proc = subprocess.run(
        [*args, "pipe:1"],
        stdin=stream,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=_budget(deadline, 5),
        check=True,
    )
    if len(proc.stdout) > (500_000 if audio else 3_000_000):
        raise ValueError("video_output")
    return proc.stdout


def _speech(stream, deadline):
    model = speech_model()
    if not model:
        return ""
    try:
        data = decode(stream, 0, deadline, audio=True)
        if data:
            proc = subprocess.run(
                ["whisper-cli", "-m", model, "-t", "1", "-l", "auto", "-nt", "-np", "-f", "-"],
                input=data,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=_budget(deadline, 12),
                check=True,
            )
            return proc.stdout[:4096].decode("utf-8", "replace").strip()
    except subprocess.CalledProcessError:
        # Silent clips are common. A missing audio stream supplies no evidence.
        pass
    return ""


def samples(count, seconds):
    if count == 1:
        return [round(seconds * 0.45, 3)]
    return [round((0.08 + 0.80 * i / (count - 1)) * seconds, 3) for i in range(count)]


def inspect(spec, settings, fetch, expires):
    """Return only a decision and hosts for the main thread's allowlist check."""
    from .group_ads import classify, image_evidence

    deadline = min(expires, time.monotonic() + 35)
    s = dict(
        settings,
        groupad_ai=False,
        groupad_ocr=settings["groupad_vocr"],
        groupad_qr=settings["groupad_vqr"],
        groupad_protect=settings["groupad_vprotect"],
    )
    seen, hits, hosts = {}, [], set()
    protect = s["groupad_protect"]

    def read(data, origin):
        _budget(deadline, 35)
        digest = hashlib.sha256(data).digest()
        if digest in seen:
            if seen[digest]:
                hits.append((seen[digest], origin))
            return True
        result = images.inspect(data, ocr_enabled=s["groupad_ocr"])
        codes = result.get("qr") or []
        text = unicodedata.normalize("NFKC", result.get("ocr", ""))
        if (
            result.get("sensitive_qr")
            or result.get("qr_failed")
            or result.get("qr_truncated")
            or result.get("ocr_truncated")
            or len(codes) > 1
            or protected(text, protect)
        ):
            return False
        for raw in (text, *codes):
            hosts.update(extract_domains({"text": raw}) + obfuscated_domains(raw))
        for code in codes:
            if posters._QR_LINK.match(code):
                hosts.add(normalize_domain(code))
            elif protected(code, protect):
                return False
        hit = image_evidence(result, s)
        seen[digest] = hit
        if hit:
            hits.append((hit, origin))
        return True

    _budget(deadline, 35)
    if spec["cover"]:
        if not read(fetch(spec["cover"], max_bytes=1_000_000), "cover"):
            return None
    if spec["count"] or spec["speech"]:
        _budget(deadline, 35)
        with tempfile.TemporaryFile() as stream:
            stream.write(fetch(spec["file"], max_bytes=spec["size"]))
            stream.flush()
            for ts in samples(spec["count"], spec["seconds"]):
                data = decode(stream, ts, deadline)
                if data and not read(data, "frame"):
                    return None
            if spec["speech"]:
                text = _speech(stream, deadline)
                if text and protected(text, protect):
                    return None
                if text:
                    hosts.update(extract_domains({"text": text}) + obfuscated_domains(text))
                    hit = classify({"text": text}, protect=protect)
                    if hit:
                        hits.append(((hit, "speech"), "speech"))
    _budget(deadline, 35)
    if not hits or len({hit[0][0] for hit, _ in hits}) != 1:
        return None
    # Don't act on a passing screenshot or isolated speech transcript.
    if (protect and spec["count"] >= 2 and len(hits) < 2) or all(src == "speech" for _, src in hits):
        return None
    (hit, kind), origin = next((h for h in hits if h[1] == "frame"), hits[0])
    return hit[0], "video_" + origin + "_" + kind, hosts
