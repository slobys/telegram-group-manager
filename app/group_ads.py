"""Opt-in group-wide evidence window for unrelated, irregular promotion types."""

from collections import OrderedDict
import re
import time
import unicodedata

from . import ad_copy, ad_templates, posters, promotion, video_ads
from .moderation import allowed, compact, extract_domains, obfuscated_domains, normalize_domain
from .rotation import MAX_ROWS, RotationGuard, classify_prose, vetted

REASON = "全群广告行为检测"
# A different topic, timing or writing style contributes no evidence by itself.
# Each message must have its own pitch. Err on the side of missing commentary.
_DISCUSSION = re.compile(
    r"注意|上当|有事私|上班|今天兼职|交流|经验|避坑|警告|不要理|别理|举报|辟谣|"
    r"虚假|别信|别买|不可信|不相信|不要信|不建议|不可能|不售|不卖|无法|不能|"
    r"骗局|诈骗|骗钱|被.{0,4}骗|远离|小心|风险提示|广告|慎重|谨防|拒绝|"
    r"我觉得|我认为|据说|听说|他说|她说|说是|这种|那种|不是|如何|怎么|"
    r"是不是|例子|例如|样本|文案|测试|拦截|求证|辨别|[真假]的|可靠吗"
)
_BET = re.compile(
    r"(?:足球|篮球|球赛){1,2}(?:包赢|稳赚|稳赢)(?:日赚|日入|每天赚)[0-9一二三四五六七八九十百千万]{1,7}元?"
)
_SELL = re.compile(r"出售|售卖|下单|订购|抢购|购买|买一送一|代充|代开|限时抢购")
_GUARANTEE = re.compile(r"保本|翻倍|稳赚|零风险|日收益\d")
_EN_SALE = re.compile(r"\b(?:vpn|esim)\b", re.I)
_EN_INTENT = re.compile(r"\b(?:order now|buy now|sign up now)\b", re.I)
_EN_OFFER = re.compile(r"\b(?:special offer|limited sale|discount|[0-9]{1,2}\s*%\s*off)\b", re.I)


def classify(message, *, protect=True, qr_contact=False, review=False):
    evidence = vetted(message, protect=protect)
    if not evidence:
        return None
    _, body, _ = evidence
    if _DISCUSSION.search(body):
        # Keep the general 上班 veto, except for a complete opt-in job pitch.
        if "上班" in body and promotion.recruitment(message) == "piecework":
            return "job", 2
        return None
    if _BET.fullmatch(body):
        return "gambling", 2
    prose = evidence[0]
    sale = _EN_SALE.search(prose)
    if (
        sale
        and _EN_INTENT.search(prose)
        and _EN_OFFER.search(prose)
        and not re.search(
            r"\b(?:not|never|avoid|don't|saw|said|scam|report|warning|example|review)\b", prose, re.I
        )
    ):
        return ("proxy" if sale[0].lower() == "vpn" else "sim"), 2
    hit = classify_prose(prose, body, evidence[2] or qr_contact)
    if review and hit == ("job", 0):
        return hit
    if not hit or hit[1] != 2:
        return None
    # A price, thank-you, discussion of a provider, or a generic DM alone
    # is especially ambiguous in a technology group.
    category = hit[0]
    if category in ("proxy", "sim", "membership") and not _SELL.search(body):
        return None
    if category == "investment" and not _GUARANTEE.search(body):
        return None
    return hit


def image_evidence(result, s):
    """A decoded link may corroborate an offer, never supply its subject.

    A QR containing an explicit written solicitation can qualify on its own.
    Never open, combine or infer intent from two unrelated QR payloads.
    """
    if (
        result.get("sensitive_qr")
        or result.get("ocr_truncated")
        or result.get("qr_truncated")
        or result.get("qr_failed")
    ):
        return None
    protect = s["groupad_protect"]
    text = unicodedata.normalize("NFKC", result.get("ocr", "")).strip()
    text = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", text)
    if text and (ad_copy._protected(text, protect) or _DISCUSSION.search(compact(text))):
        return None
    codes = result.get("qr") or []
    if len(codes) > 1:
        return None
    code = codes[0].strip() if codes else ""
    link = bool(posters._QR_LINK.match(code))
    if code and (
        len(code) >= 800
        or posters._SAFETY.search(code)
        or re.search(
            r"(?i)(?:login|sign[-_]?in|oauth|authenticat|token=|payment|checkout|/pay\b|passport|password|secret=)",
            code,
        )
        or (link and not ad_templates._safe_url(code))
        or (not link and (re.match(r"(?i)^[a-z][\w+.-]*:", code) or ad_copy._protected(code, protect)))
    ):
        return None
    if code and not link:
        if not s["groupad_qr"]:
            return None
        hit = classify({"text": code}, protect=protect)
        if not hit:
            return None
        return hit, "qr"
    if (
        not s["groupad_ocr"]
        or not text
        or not s["groupad_confidence"] <= result.get("ocr_confidence", 0) <= 100
    ):
        return None
    hit = classify({"text": text}, protect=protect, review=s["groupad_ai"])
    if hit:
        return hit, "ocr"
    if link and s["groupad_qr"]:
        hit = classify({"text": text}, protect=protect, qr_contact=True, review=s["groupad_ai"])
        if hit:
            return hit, "qr"
    return None


def select(rows, s):
    """Bound the number of contributors to recheck and individual deletions."""
    rows = rows[-12:]
    if (
        len(rows) < s["groupad_limit"]
        or len({r["uid"] for r in rows}) < s["groupad_users"]
        or len({r["category"] for r in rows}) < s["groupad_types"]
    ):
        return []
    return rows


class GroupAdGuard(RotationGuard):
    table = "group_ads"
    prefix = "groupad_"
    reason = REASON
    select = staticmethod(select)

    def __init__(self, bot):
        super().__init__(bot)
        self.jobs = OrderedDict()
        self.cache = OrderedDict()

    def record(self, message, s, now):
        if s["groupad_text"]:
            return super().record(message, s, now)

    def _match_kind(self, row):
        return (
            row["category"] if row["media"] == "text" else row["media"].upper() + " · " + row["category"]
        )

    def discard(self, cid, mid):
        self.jobs.pop((cid, mid), None)
        super().discard(cid, mid)

    def reject(self, item):
        self.jobs.pop((item["cid"], item["mid"]), None)
        super().reject(item)

    def corrected(self, cid, mid):
        # Honour a review of the same message even if a different media rule
        # first presented it for moderation.
        row = self.bot.cross_guard.records.get((cid, mid))
        return bool(row and self.bot.campaigns.media_corrected(cid, row))

    def removed(self, cid, ids):
        for mid in ids:
            self.jobs.pop((cid, mid), None)
        super().removed(cid, ids)

    def trusted(self, cid, domains):
        if not domains:
            return False
        trusted = [r["key"] for r in self.bot.store.filters(cid, "domain")]
        trusted.extend(self.bot.ai.repo.listed(cid, "domain_white"))
        return any(domain and allowed(domain, trusted) for domain in domains)

    def classify(self, message):
        hit = classify(message)
        if not hit:
            return None
        domains = extract_domains(message) + obfuscated_domains(
            message.get("text") or message.get("caption") or ""
        )
        for row in (message.get("reply_markup") or {}).get("inline_keyboard", ()):
            domains.extend(normalize_domain(b["url"]) for b in row if b.get("url"))
        if self.trusted(message["chat"]["id"], domains):
            return None
        return hit

    def image_job(self, message, s):
        video = message.get("video")
        if (
            not s["anti_flood"]
            or s["groupad_mode"] == "off"
            or (not video and not (s["groupad_images"] and (s["groupad_ocr"] or s["groupad_qr"])))
            or message.get("media_group_id")
            or promotion.quoted_or_reply(message)
            or any(
                message.get(k)
                for k in (
                    "forward_origin",
                    "forward_date",
                    "forward_from",
                    "forward_from_chat",
                    "via_bot",
                    "is_automatic_forward",
                )
            )
            or any(
                e.get("type") in ("pre", "code", "blockquote", "expandable_blockquote")
                for e in message.get("caption_entities", [])
            )
        ):
            return None
        spec = video_ads.plan(video, s) if video else None
        photo = video or (message.get("photo") or [message.get("document") or {}])[-1]
        if video and not spec:
            return None
        if not video and (not photo.get("file_id") or (photo.get("file_size") or 0) > 3_000_000):
            return None
        if (
            not video
            and not message.get("photo")
            and photo.get("mime_type")
            not in (
                "image/jpeg",
                "image/png",
                "image/webp",
            )
        ):
            return None
        now = int(time.time())
        sent = message.get("edit_date", message.get("date", now))
        if type(sent) is not int or not now - 300 <= sent <= now + 30:
            return None
        caption = message.get("caption") or message.get("text") or ""
        if caption and (
            (
                video_ads.protected(caption, s["groupad_vprotect"])
                if video
                else ad_copy._protected(caption, s["groupad_protect"])
            )
            or _DISCUSSION.search(compact(caption))
            or promotion._QUOTED.search(caption)
            or "⚠" in caption
        ):
            return None
        cid, mid = message["chat"]["id"], message["message_id"]
        admins = self.bot._get_admins(cid)
        if admins is None or message["from"]["id"] in admins:
            return None
        previous = self.jobs.get((cid, mid))
        if (
            previous and previous["epoch"] == self.bot.store.groupad_epochs.get(cid, 0)
        ) or self.db.execute("SELECT 1 FROM group_ads WHERE chat_id=? AND mid=?", (cid, mid)).fetchone():
            return None
        job = {
            "sent": sent,
            "topic": self.topic(message, s),
            "epoch": self.bot.store.groupad_epochs.get(cid, 0),
            "unique": bool(photo.get("file_unique_id")),
        }
        if spec:
            job["video"] = spec
        self.jobs[cid, mid] = job
        while len(self.jobs) > 512:
            self.jobs.popitem(last=False)
        return job

    def live(self, item):
        job = item.get("group_job")
        return bool(
            job
            and self.jobs.get((item["cid"], item["mid"])) is job
            and time.monotonic() < item["expires"]
            and job["epoch"] == self.bot.store.groupad_epochs.get(item["cid"], 0)
        )

    def cache_key(self, item):
        job = item["group_job"]
        return item["cid"], job["topic"], job["epoch"], item["version"], job.get("video", {}).get("key")

    def cached(self, item):
        if not item["group_job"]["unique"]:
            return False
        key = self.cache_key(item)
        entry = self.cache.get(key)
        if not entry or entry[0] <= time.monotonic():
            return False
        self.cache.move_to_end(key)
        if entry[1]:
            self.accept(item, *entry[1])
        return True

    def remember(self, item, decision):
        self.cache[self.cache_key(item)] = time.monotonic() + 600, decision
        while len(self.cache) > 256:
            self.cache.popitem(last=False)

    def video_result(self, item, result):
        if not self.live(item):
            return
        decision = None
        if result:
            category, media, hosts = result
            if self.trusted(item["cid"], hosts):
                return
            decision = (category, media, item["group_job"]["video"]["key"])
        if item["group_job"]["unique"]:
            self.remember(item, decision)
        if decision:
            self.accept(item, *decision)

    def inspect(self, item, result):
        """Main thread only. Cache a verdict and digests, never pixels, QR data or OCR text."""
        if not self.live(item):
            return
        cid = item["cid"]
        s = self.bot.ai.unified.settings(cid)
        hit = image_evidence(result, s)
        domains = [d for d in item["targets"] if not d.startswith("@")]
        for raw in (result.get("ocr", ""), *result.get("qr", ())):
            domains.extend(extract_domains({"text": raw}) + obfuscated_domains(raw))
        for code in result.get("qr", ()):
            if posters._QR_LINK.match(code):
                domains.append(normalize_domain(code))
        if self.trusted(cid, domains):
            return
        decision = None
        if hit:
            (category, grade), media = hit
            if not grade:
                # Only a separately enabled image model may support a weak pitch.
                if not item.get("poster_only") and item.get("jpeg"):
                    item["group_review"] = category
                return
            decision = (category, media, item["fingerprint"])
        if (
            item["group_job"]["unique"]
            and not result.get("sensitive_qr")
            and not result.get("qr_failed")
            and (decision or result.get("ocr") or result.get("qr"))
        ):
            self.remember(item, decision)
        if decision:
            self.accept(item, *decision)

    def assist(self, item, config, verdict):
        if (
            item.get("group_review")
            and item.get("jpeg")
            and config["enabled"]
            and config["images_enabled"]
            and not config["observe_only"]
            and not item.get("observing")
            and verdict["label"] == "ad"
            and verdict["confidence"] >= max(0.95, config["threshold"])
            and verdict["category"] == item["group_review"]
            and verdict["intent"] in ("redirect", "sell", "scam")
        ):
            self.accept(item, item["group_review"], "ai", item["fingerprint"], config["revision"])

    def accept(self, item, category, media, image_fp, revision=None):
        if not self.live(item):
            return
        cid, mid, uid = item["cid"], item["mid"], item["uid"]
        job = item["group_job"]
        if (
            self.bot.store.already_removed(cid, mid, uid)
            or self.bot.ai.repo.has(cid, "user_white", uid)
            or any(
                self.bot.ai.repo.has(cid, "normal_fingerprint", fp) for fp in (image_fp, item["version"])
            )
            or not self.bot.campaigns.member(cid, uid)
        ):
            return
        s = self.bot.ai.unified.settings(cid)
        switch = "groupad_video" if media.startswith("video_") else "groupad_images"
        if not s["anti_flood"] or s["groupad_mode"] == "off" or not s[switch]:
            return
        key = self.insert(
            (cid, job["topic"], category),
            uid,
            mid,
            job["sent"],
            item["version"],
            2 if revision is None else 1,
            s,
            media,
            image_fp,
            revision,
        )
        if key:
            self.process(key)

    def insert(self, scope, uid, mid, sent, fp, grade, s, media="text", image_fp="", revision=None):
        if self.corrected(scope[0], mid):
            return
        added = self.db.execute(
            "INSERT OR IGNORE INTO group_ads(chat_id,topic,category,uid,mid,sent,expires,fingerprint,grade,"
            "media,image_fp,ai_revision) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                *scope,
                uid,
                mid,
                sent,
                sent + s["groupad_hours"] * 3600,
                fp,
                grade,
                media,
                image_fp,
                revision,
            ),
        )
        if added.rowcount:
            self.trim(scope)
            return self._trigger(scope[0], mid, s)

    def topic(self, message, s):
        return 0 if s["groupad_topics"] else super().topic(message, s)

    def trim(self, scope):
        cid, topic, _ = scope
        self.db.execute(
            "DELETE FROM group_ads WHERE chat_id=? AND mid IN "
            "(SELECT mid FROM group_ads WHERE chat_id=? AND topic=? "
            "ORDER BY sent DESC,mid DESC LIMIT -1 OFFSET ?)",
            (cid, cid, topic, MAX_ROWS),
        )

    def _matches(self, key, s):
        cid, mid = key[:2]
        config = self.bot.ai.repo.config(cid) if s["groupad_ai"] else None
        revision = (
            config["revision"]
            if config and config["enabled"] and config["images_enabled"] and not config["observe_only"]
            else -1
        )
        # A late OCR result joins the original timeline. Never let a retry
        # change its trigger or substitute evidence outside the frozen set.
        rows = self.db.execute(
            "SELECT r.* FROM group_ads r JOIN group_ads anchor "
            "ON anchor.chat_id=r.chat_id AND anchor.topic=r.topic "
            "WHERE r.chat_id=? AND anchor.mid=? AND (? OR ((r.media='text')=(anchor.media='text') "
            "AND (r.media GLOB 'video_*')=(anchor.media GLOB 'video_*'))) "
            "AND (r.grade=2 OR r.ai_revision=?) "
            "AND r.expires>=? AND r.fingerprint<>'' AND NOT EXISTS "
            "(SELECT 1 FROM ai_lists a WHERE a.chat_id=r.chat_id AND "
            "((a.kind='user_white' AND a.value=CAST(r.uid AS TEXT)) OR "
            "(a.kind='normal_fingerprint' AND a.value IN (r.fingerprint,r.image_fp)))) ORDER BY r.sent,r.mid",
            (cid, mid, s["groupad_mixed"], revision, int(time.time())),
        ).fetchall()
        if len(key) > 2:
            rows = [r for r in rows if (r["mid"],r["fingerprint"]) in key[2]]
        if (
            not rows
            or (len(key) > 2 and rows[-1]["mid"] != mid)
            or mid not in {r["mid"] for r in rows[-12:]}
        ):
            return []
        return select(rows, s)
