"""Local ad copy shared by OCR-only and mixed text/photo campaigns."""

from collections import Counter
import re
import unicodedata

from . import ad_templates as templates, posters, similar_ads as ads
from .moderation import compact, normalize

# Prices, periods and quantities are hard constraints. A small OCR change
# in these spans must never be hidden by a high overall similarity score.
_QUANTITY = re.compile(
    r"\d+(?:[.,:/-]\d+)*\s*(?:gbps|mbps|gb|tb|mb|usdt|trx|usd|cny|元|块|折|天|月|年|小时|人|次|%|万|千)"
)
_PERIOD = re.compile(r"(?:月付|年付|季付|月租|年费|每天|每月|每年|每小时|日赚|monthly|yearly|annually)")
_REPORT = re.compile(
    r"曝光|反广告|转给大家|请看|骗子|别下单|是真的吗|勿扫|别扫|不要扫|骗钱|千万别|提醒|"
    r"不是广告|仿冒|冒充|避坑|求鉴定|小心|别信|警示|投诉|救命|问大家|哪家好|我购买过|有人用过|"
    r"收集广告|看到[了过]|广告截图|求购|想买|我买|值得买吗|别上当|这个能用|谁发的|"
    r"\b(?:avoid|report(?:ed)?|fake|do not|don't|beware|phishing|fraud|screenshot)\b",
    re.I,
)
_SUFFIX = re.compile(r"[\d\W_]+")
_REVIEW = (templates._REVIEW, ads._WARNING, ads._DISCUSSION, ads._QUESTION, ads._ERROR, _REPORT)
_SHORT_ID = re.compile(
    r"(?:客服|联系我|私聊|私信|咨询|加我|contact|dm me)\s*[:：]?\s*(@[a-z][a-z0-9_]{2,3})(?![a-z0-9_.])",
    re.I,
)


def similar_copy(a, b, threshold):
    """Also allow reordered lines when all characters and almost all adjacent pairs agree."""
    if ads.close_enough(a, b, threshold):
        return True
    if a is None or b is None or threshold == 100 or len(a) != len(b) or Counter(a) != Counter(b):
        return False
    common = Counter(zip(a, a[1:])) & Counter(zip(b, b[1:]))
    # Each lost adjacency represents a break between two runs. An intact
    # first character and N-1 preserved links give N matching positions.
    return (1 + sum(common.values())) * 100 >= threshold * len(a)


def _protected(text, protect, folded=None):
    text = normalize(text)
    if any(p.search(text) for p in _REVIEW):
        return True
    if folded is None:
        folded = ads._fold(text)
    for variant in (folded, compact(folded)):
        if (
            posters._SAFETY.search(variant)
            or any(p.search(variant) for p in _REVIEW)
            or protect
            and posters._TECH.search(variant)
        ):
            return True
    return bool(ads._CODE.search(folded) or folded.startswith("/"))


def candidate(message, settings, rule, *, result=None, buttons=()):
    """Require direct evidence in the OCR itself. The caption can veto, never supply the pitch."""
    prefix = f"cross_{rule}_"
    protect = settings[prefix + "protect"]
    ignore_links = settings[prefix + "links"]
    ignore_contacts = settings[prefix + "contacts"]
    ignore_tails = settings[prefix + "tails"]
    codes = ()
    if result is not None:
        if (
            not result.get("ocr")
            or not settings[prefix + "confidence"] <= result.get("ocr_confidence", 0) <= 100
            or result.get("sensitive_qr")
            or result.get("ocr_truncated")
        ):
            return None
        codes = result.get("qr", ())
        if any(
            not posters._QR_LINK.match(c) or posters._SAFETY.search(c) or not templates._safe_url(c)
            for c in codes
        ):
            return None
        caption = message.get("caption") or message.get("text") or ""
        if caption and _protected(caption, protect):
            return None
        raw = unicodedata.normalize("NFKC", result["ocr"]).strip()
        raw = re.sub(r"@\s+(?=[a-zA-Z])", "@", raw)
        raw = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", raw)
        message = {"text": raw}
    else:
        raw = message.get("text", "")
        if (
            not raw
            or message.get("quote")
            or message.get("sender_chat")
            or message.get("reply_to_message")
            and message["reply_to_message"].get("message_id") != message.get("message_thread_id")
        ):
            return None
    if len(raw) < settings[prefix + "min_chars"] or normalize(raw).startswith("/"):
        return None
    flags = {
        "cross_tpl_handles": ignore_contacts,
        "cross_tpl_contacts": ignore_contacts,
        "cross_tpl_links": ignore_links,
        "cross_tpl_tails": ignore_tails,
    }
    try:
        split = templates._extract(message, flags, ([], buttons, []))
    except ValueError:
        return None
    body, fixed, targets = split or (normalize(raw), ([], [], []), [])
    # Short IDs are too ambiguous without an explicit call to contact the seller.
    short = _SHORT_ID.search(body)
    if short:
        targets.append(("handles", short[1]))
        if not ignore_contacts:
            fixed[-1].append(("handles", short[1]))
        body = body[: short.start(1)] + body[short.end(1) :]
    folded = ads._fold(body)
    if _protected(body, protect, folded):
        return None
    invite = posters._ACTION.search(folded) or ads._INVITE.search(folded) or ads._CTA.search(folded)
    rest = folded[: invite.start()] + " " + folded[invite.end() :] if invite else folded
    offer = posters._OFFER.search(rest) or ads._PITCH.search(rest) or ads._PROMISE.search(rest)
    contact = bool(targets or codes)
    price = bool(templates._PRICE.search(folded) or posters._DISCOUNT.search(folded))
    sale = templates._SALE.search(rest)
    if not (
        invite
        and offer
        and (contact or price or sale)
        or sale
        and price
        and contact
        or ads.detect({"text": body}, has_contact=contact)
    ):
        return None
    if settings[prefix + "prices"]:
        folded = posters._DISCOUNT.sub(" ", templates._PRICE.sub(" ", folded))
    if ignore_tails:
        folded = ads._strip_tail(folded)
    core = compact(folded)
    if len(core) < settings[prefix + "min_chars"] or len(set(core)) < 6:
        return None
    tail = _SUFFIX.match(folded[::-1]) if not ignore_tails else None
    hard = (
        fixed,
        () if ignore_links else sorted(codes),
        posters._SPECIFIC.findall(folded),
        [normalize(q).replace(" ", "") for q in _QUANTITY.findall(folded)],
        _PERIOD.findall(folded),
        tail[0] if tail else "",
    )
    return ads.sketch_for(hard, core)
