"""Local, opt-in comparison of promotion copy with rotating destinations."""

import re
import unicodedata
from hashlib import sha256
from urllib.parse import urlsplit

from . import similar_ads as ads
from .moderation import _entities, _entity_text, _LINK, _MENTION, _OBFUSCATED_DOT, compact, normalize

_REVIEW = re.compile(
    r"测评|评测|对比|实测|测速|分享|反馈|求证|求问|推荐一下|真假|是真的吗|排查|攻略|安装步骤|"
    r"使用体验|整理|汇总|我看到|我买过|我用过|值不值|靠谱吗|咨询一下|求教|避坑|打假|防骗|反垃圾|垃圾信息|这条消息|群规|群公告|提醒|请注意|切记|"
    r"请大家|禁止|严禁|勿点|勿加|谨慎|小心|别被骗|发现有人|转发自|冒充|[?？❓❔]|"
    r"\b(?:reviews?|benchmark|comparison|tutorial|docs|beware|fraud|phishing|warning)\b",
    re.I,
)
_EMAIL = re.compile(
    r"(?<![a-z0-9_.+-])[a-z0-9_.+-]{1,64}@[a-z0-9.-]{1,100}\.[a-z]{2,20}(?![a-z0-9])", re.I
)
_SOCIAL = re.compile(
    r"(?<![a-z0-9_])(?:微信号?|微[信芯]|薇信|加微|加v|wx|vx|qq|tg|(?:wechat|telegram|line|whatsapp)(?=[\s:=号]))"
    r"\s*[:=号]?\s*[a-z0-9][a-z0-9_-]{4,31}(?![a-z0-9_.@:/-])",
    re.I,
)
_PHONE = re.compile(r"(?<![a-z0-9_./¥$€£-])(?:\+?\d(?:[ -]?\d){7,14})(?![a-z0-9_./:元块折%万千])", re.I)
_PHONE_LABEL = re.compile(
    r"(?:电话|手机号?|联系(?:我|客服)?|热线|客服|tel|phone|whatsapp)\s*[:=]?\s*$", re.I
)
_CHANNEL = re.compile(
    r"(?:电话|手机号?|热线|微信号?|邮箱|电子邮件|推广链接|(?<![a-z0-9_])(?:tel|phone|whatsapp|e-?mail|tg|telegram|qq))\s*[:=]?\s*$",
    re.I,
)
_SALE = re.compile(r"出售|售卖|出租|接单|代购|另售|现货|\b(?:for sale|selling)\b")
_DEAL = re.compile(r"低价|限时优惠|特价|折扣|促销|批发|\bdiscount\b")
_PRICE = re.compile(
    r"(?<![a-z0-9.])[$¥€£]\s*\d{1,7}(?:\.\d{1,4})?(?![\d.])|"
    r"(?<![a-z0-9.])\d{1,7}(?:\.\d{1,4})?\s*(?:元|块|usdt|trx|cny|usd|eur)(?![a-z])"
)
_TELEGRAM = re.compile(r"(?<![a-z0-9_@])(?:t\.me|telegram\.me)/[a-z0-9_+/?&=.%#-]+", re.I)
_TRAILER = re.compile(r"[^\w./%$¥€£]*(?:\d{1,8}[^\w./%$¥€£]*)?")
_TARGET_LABEL = re.compile(
    r"(?:点击这里|点此购买|点击购买|点此加入|点我咨询|立即咨询|详情链接|点击查看)$"
)


def _safe_url(value):
    # A documentation or source link, numeric host or explicit port should
    # not disappear when the destination setting is enabled.
    try:
        url = urlsplit(value if "://" in value else "https://" + value)
        host = (url.hostname or "").lower().rstrip(".")
        return bool(
            url.scheme in ("http", "https")
            and "." in host
            and url.port is None
            and not value.endswith(("?", "❓", "❔"))
            and not url.username
            and not re.fullmatch(r"[\d.]+", host)
            and not re.search(r"[\u3400-\u9fff]", value)
            and not re.search(
                r"(?:^|\.)(?:github\.com|github\.io|gitlab\.com|openwrt\.org|docs\..+)$", host
            )
        )
    except ValueError:
        return False


def _plain_targets(text):
    for pattern, kind in (
        (_LINK, "links"),
        (_TELEGRAM, "links"),
        (_MENTION, "handles"),
        (_EMAIL, "contacts"),
        (_SOCIAL, "contacts"),
        (_PHONE, "contacts"),
    ):
        for m in pattern.finditer(text):
            if pattern is _PHONE:
                digits = re.sub(r"\D", "", m[0])
                if not (
                    m[0].startswith("+")
                    or re.fullmatch(r"(?:86)?1[3-9]\d{9}", digits)
                    or _PHONE_LABEL.search(text[: m.start()])
                ):
                    continue
            end = m.end()
            if pattern is _LINK:
                # The generic bare-domain parser accepts a whole non-space
                # path. Preserve punctuation followed by a warning or prose.
                stop = re.search(r"[,，。！？；;!]", m[0])
                if stop:
                    end = m.start() + stop.start()
            yield m.start(), end, kind


def _extract(message, settings, metadata):
    """Split UTF-16 entities before normalization. Never retain destinations in the guard."""
    media, buttons, _ = metadata
    targets, fixed, layout = [], [], []

    def add(kind, value):
        if kind == "links" and not _safe_url(value):
            raise ValueError
        target = kind, normalize(value) if kind == "handles" else value
        targets.append(target)
        if not settings["cross_tpl_" + kind]:
            fixed.append(target)

    for row in buttons:
        labels = []
        for label, url, callback in row:
            if not url or callback or _REVIEW.search(label) or ads._DISCUSSION.search(label):
                raise ValueError
            add("links", url)
            if not _TARGET_LABEL.fullmatch(label):
                labels.append(label)
        if labels:
            layout.append(labels)

    raw = message.get("text") or message.get("caption") or ""
    encoded = raw.encode("utf-16-le")
    spans = []
    for original, e in _entities(message):
        kind = e.get("type")
        if kind in ("pre", "code", "blockquote", "expandable_blockquote", "bot_command"):
            raise ValueError
        if kind not in ("url", "text_link", "text_mention", "mention", "phone_number", "email"):
            continue
        label = _entity_text(original, e)
        if not label or original != raw:
            raise ValueError
        if kind == "text_link":
            add("links", e.get("url") or "")
            # Keep visible prose, including warnings and prices, for classification.
            if not _TARGET_LABEL.fullmatch(normalize(label)):
                continue
        elif kind == "text_mention":
            add("handles", str((e.get("user") or {}).get("id")))
            if (
                not (e.get("user") or {}).get("id")
                or _REVIEW.search(label)
                or ads._DISCUSSION.search(label)
                or ads._WARNING.search(label)
                or ads._QUESTION.search(label)
                or _PRICE.search(normalize(label))
                or len(label) > 32
            ):
                raise ValueError
        else:
            add({"url": "links", "mention": "handles"}.get(kind, "contacts"), label)
        spans.append((e["offset"] * 2, (e["offset"] + e["length"]) * 2))

    # Keep separators between pieces of visible prose.
    parts, pos = [], 0
    for start, end in sorted(spans):
        if start < pos:
            raise ValueError
        parts.append(encoded[pos:start].decode("utf-16-le"))
        pos = end
    parts.append(encoded[pos:].decode("utf-16-le"))
    body, last = [], ""
    for i, part in enumerate(parts):
        # Keep case-sensitive paths, invitation codes and referral parameters.
        text = "".join(
            c for c in unicodedata.normalize("NFKC", part) if unicodedata.category(c) != "Cf"
        ).strip()
        text = re.sub(r"(?i)(?<![a-z0-9])hxxp(s?)://", r"http\1://", text)
        if re.search(r"(?i)(?:https?://|t\s*[\[(]|dot[\])])", text):
            text = _OBFUSCATED_DOT.sub(".", text)
        pos = 0
        for start, end, kind in sorted(_plain_targets(text), key=lambda x: (x[0], -x[1])):
            if start < pos:
                continue
            body.append(_CHANNEL.sub("", text[pos:start]))
            add(kind, text[start:end])
            pos = end
        last = _CHANNEL.sub("", text[pos:]) if i < len(spans) else text[pos:]
        body.append(last)
    if not targets or len(targets) > 16:
        return None
    if (
        settings["cross_tpl_tails"]
        and (pos or spans)
        and not _REVIEW.search(last)
        and _TRAILER.fullmatch(last)
    ):
        body[-1] = ""
    return normalize(" ".join(body)), (media, layout, fixed), targets


def sample_body(message, settings, metadata):
    """Re-extract only on a match, without caching the original prose or links."""
    result = _extract(message, settings, metadata)
    return result[0] if result else ""


def candidate(message, settings, metadata):
    """Only an independently promotional body can enter the template index."""
    reply = message.get("reply_to_message") or {}
    raw = message.get("text") or message.get("caption") or ""
    if (
        not raw
        or message.get("quote")
        or normalize(raw).startswith("/")
        or reply
        and reply.get("message_id") != message.get("message_thread_id")
    ):
        return None
    try:
        result = _extract(message, settings, metadata)
    except ValueError:
        return None
    if not result:
        return None
    text, fixed, targets = result
    if (
        ads._CODE.search(text)
        or _REVIEW.search(text)
        or ads._DISCUSSION.search(text)
        or ads._WARNING.search(text)
        or ads._QUESTION.search(text)
        or ads._ERROR.search(text)
    ):
        return None
    folded = ads._fold(text)
    clean = compact(folded)
    if (
        _REVIEW.search(folded)
        or _REVIEW.search(clean)
        or ads._WARNING.search(clean)
        or ads._QUESTION.search(clean)
        or ads._DISCUSSION.search(clean)
        or ads.first_signals({"text": text}, has_contact=True) is not True
    ):
        return None
    # Require solicitation in the copy itself. A single sales word followed
    # by different links (e.g. a comparison of discounts) is insufficient.
    invite = ads._CTA.search(folded) or ads._INVITE.search(folded)
    if not (
        invite
        and (
            ads._SELL.search(folded)
            or ads._PITCH.search(folded)
            or ads._PROMISE.search(folded)
            or ads._OFFER.search(folded)
        )
        or ads._DIRECT.search(folded)
        and "联系" in folded
        or _SALE.search(folded)
        and (_DEAL.search(folded) or ads._PRICE.search(folded))
        or ads.detect({"text": text}, has_contact=True)
    ):
        return None
    if settings["cross_tpl_prices"]:
        folded = _PRICE.sub(" ", folded)
    if settings["cross_tpl_tails"]:
        folded = ads._strip_tail(folded)
    else:
        fixed += (re.match(r"[\W\d_]*", text[::-1])[0],)
    core = compact(folded)
    if len(core) < settings["cross_tpl_min_chars"]:
        return None
    hard = fixed, ads._PROTECTED.findall(folded), ads._BILLING.findall(folded)
    destination = sha256(repr(sorted(set(targets))).encode()).digest()
    return ads.sketch_for(hard, core), destination
