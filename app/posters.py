"""Bounded local comparison of ad posters. Only digests and sketches enter the window."""

from hashlib import sha256
from itertools import combinations
import re

from . import ad_templates as templates, similar_ads as ads
from .moderation import compact, normalize

# QR finder patterns have 1:1:3:1:1 black/white runs in both directions.
_RUN = re.compile(b"\x00+|\xff+")
_GRID = 16
_SAFETY = re.compile(
    r"收款|付款码|支付码|转账|支付宝|微信支付|登录|登陆|验证码|身份验证|密钥|配网|配置|测速|跑分|"
    r"聊天记录|聊天截图|防诈|警告|求助|教程|举报|辟谣|谨防|骗局|诈骗|请勿|风险提示|"
    r"wifi|wi-fi|otpauth|payment|payee|login|log in|authenticator|verify your|speedtest|benchmark|"
    r"alipay|wxp://|weixin://|bitcoin:|ethereum:|upi:|tel:|vcard|mecard",
    re.I,
)
_TECH = re.compile(
    r"openwrt|github|gitlab|路由器|固件|软路由|配置文件|服务器状态|控制台|上行|下行|下载速度|延迟|ping\b|mbps|ipconfig|docker|debian|ubuntu|bandwidth|latency|kernel|traceback|settings|聊天|转发自|在线人数|日志|群公告",
    re.I,
)
_ACTION = re.compile(
    r"扫码(?:抢购|购买|下单|领取|加入|咨询|进群|订阅)|立即订购|私聊|私信|联系(?:我|客服)|进群|领取|下单|购买|加我|加群|\b(?:order now|buy now|join now|sign up|dm me|contact us|shop now)\b",
    re.I,
)
_OFFER = re.compile(
    r"优惠|限时|低价|折扣|特价|促销|返佣|高收益|免费|福利|日赚|稳赚|折起|出[售租]|订阅套餐|代购|特惠|折扣码|\b(?:special offer|discount|sale|selling|free trial|off)\b",
    re.I,
)
_SPECIFIC = re.compile(
    r"[\d]+(?:[.,:/-]\d+)*|[$¥€£%]|[零一二三四五六七八九十百千万两]+(?:元|折|个月|天|年)"
)
_DISCOUNT = re.compile(r"(?<![\d.])\d{1,3}(?:\.\d+)?\s*[%折]")
_QR_LINK = re.compile(r"^(?:https?://|t\.me/|telegram\.me/|tg://resolve\?)", re.I)


def _centres(line):
    runs = list(_RUN.finditer(line))
    for i in range(0 if line[0] == 0 else 1, len(runs) - 4, 2):
        a, b, c, d, e = runs[i : i + 5]
        unit = (e.end() - a.start()) / 7
        if (
            unit >= 1.4
            and 2.3 * unit <= len(c[0]) <= 3.7 * unit
            and all(0.45 * unit <= len(x[0]) <= 1.6 * unit for x in (a, b, d, e))
        ):
            yield (c.start() + c.end()) // 2, unit


def qr_box(image):
    """Locate a single upright QR, never mask a large or ambiguous region."""
    gray = image.convert("L")
    gray.thumbnail((640, 640))
    w, h = gray.size
    data = gray.point(lambda p: 255 if p >= 128 else 0).tobytes()
    columns = {}
    found = []
    for y in range(1, h, 2):
        for x, u in _centres(data[y * w : (y + 1) * w]):
            if x not in columns:
                columns[x] = list(_centres(data[x::w]))
            for v, s in columns[x]:
                if (
                    abs(v - y) <= u
                    and 0.65 * u <= s <= 1.5 * u
                    and not any(abs(a - x) + abs(b - v) < 3 * u for a, b, _ in found)
                ):
                    found.append((x, v, u))
                    if len(found) > 14:
                        return None
    for triple in combinations(found, 3):
        xs, ys, sizes = zip(*triple)
        u = sum(sizes) / 3
        dx, dy = max(xs) - min(xs), max(ys) - min(ys)
        if min(sizes) * 1.45 < max(sizes) or min(dx, dy) < 11 * u or abs(dx - dy) > 2 * u:
            continue
        if any(
            min(x - min(xs), max(xs) - x) > u or min(y - min(ys), max(ys) - y) > u for x, y, _ in triple
        ):
            continue
        box = (
            max(0, (min(xs) - 4 * u) / w),
            max(0, (min(ys) - 4 * u) / h),
            min(1, (max(xs) + 4 * u) / w),
            min(1, (max(ys) + 4 * u) / h),
        )
        if (box[2] - box[0]) * (box[3] - box[1]) <= 0.25:
            return box
    return None


def visual(image, size, has_qr):
    """Compute fixed-size tile colours, gradient bits and local contrast."""
    from PIL import Image

    box = qr_box(image) if has_qr else None
    clean = image.copy()
    if box:
        clean.paste("white", tuple(round(v * clean.size[i % 2]) for i, v in enumerate(box)))
    tiny = clean.resize((_GRID, _GRID), Image.Resampling.BOX)
    gray = clean.convert("L").resize((_GRID * 3, _GRID * 3)).tobytes()
    bits = mask = distinct = 0
    contrast = bytearray()
    for i in range(_GRID**2):
        x, y = i % _GRID, i // _GRID
        offset = 3 * x + 9 * _GRID * y
        pixels = b"".join(gray[offset + 3 * _GRID * j : offset + 3 * _GRID * j + 3] for j in range(3))
        shade = max(pixels) - min(pixels)
        contrast.append(shade)
        if box and box[0] * _GRID - 1 < x < box[2] * _GRID and box[1] * _GRID - 1 < y < box[3] * _GRID:
            mask |= 1 << i
        elif shade >= 18:
            distinct += 1
        if sum(pixels[::3]) > sum(pixels[2::3]) + 15:
            bits |= 1 << i
    return {
        "size": size,
        "hash": bits,
        "mask": mask,
        "tiles": tiny.tobytes() + bytes(contrast),
        "detail": distinct,
        "box": box,
    }


def matches(a, b, s):
    aw, ah = a["size"]
    bw, bh = b["size"]
    if s["cross_img_resize"]:
        if abs(aw * bh - bw * ah) > 0.035 * max(aw * bh, bw * ah):
            return False
    elif (aw, ah) != (bw, bh):
        return False
    mask = a["mask"] | b["mask"]
    n = _GRID**2 - mask.bit_count()
    if n < 0.70 * _GRID**2:
        return False
    budget = n * (100 - s["cross_img_similarity"])
    if s["cross_img_hash"] and ((a["hash"] ^ b["hash"]) & ~mask).bit_count() * 100 > budget:
        return False
    if s["cross_img_regions"]:
        left, right = a["tiles"], b["tiles"]
        tolerance = 20 if s["cross_img_resize"] else 0
        for i in range(_GRID**2):
            if mask >> i & 1:
                continue
            if (
                any(abs(left[j] - right[j]) > tolerance for j in range(3 * i, 3 * i + 3))
                or abs(left[3 * _GRID**2 + i] - right[3 * _GRID**2 + i]) > tolerance * 2
            ):
                budget -= 100
                if budget < 0:
                    return False
    return bool(s["cross_img_hash"] or s["cross_img_regions"])


def enabled(s):
    return (
        s["anti_flood"]
        and s["cross_flood_mode"] != "off"
        and s["cross_ad_enabled"]
        and s["cross_img_enabled"]
        and (s["cross_img_hash"] or s["cross_img_regions"])
    )


def candidate(item, result, s):
    """Every image needs its own promotion evidence. A QR or a visual match alone is insufficient."""
    vis = result.get("visual")
    if not vis or min(vis["size"]) < 100 or vis["detail"] < 6 or result.get("sensitive_qr"):
        return None
    codes = result.get("qr", [])
    if any(not _QR_LINK.match(q) or _SAFETY.search(q) or not templates._safe_url(q) for q in codes):
        return None
    caption = item["local_text"]
    ocr = result.get("ocr", "")
    if _SAFETY.search(caption + " " + ocr) or _SAFETY.search(compact(caption + " " + ocr)):
        return None
    if s["cross_img_protect"] and (
        _TECH.search(caption + " " + ocr) or _TECH.search(compact(caption + " " + ocr))
    ):
        return None
    if not s["cross_img_ocr"]:
        ocr = ""
    if ocr and result.get("ocr_confidence", 0) < 65:
        return None
    text = normalize(caption + "\n" + ocr)
    if not text or text.startswith("/"):
        return None
    # Reuse the text template's contact extraction, including labelled phones and social accounts.
    # OCR occasionally inserts spaces between an @ sign and the identifier.
    text = re.sub(r"@\s+(?=[a-z0-9_])", "@", text)
    flags = {"cross_tpl_" + key: s["cross_img_contacts"] for key in ("handles", "links", "contacts")}
    flags["cross_tpl_tails"] = False
    try:
        split = templates._extract({"text": text}, flags, ([], [], []))
    except ValueError:
        return None
    body, fixed, targets = split or (text, ([], [], []), [])
    folded = ads._fold(body)
    clean = compact(folded)
    if (
        len(clean) < 10
        or ads._CODE.search(body)
        or any(
            p.search(x)
            for x in (body, folded, clean)
            for p in (templates._REVIEW, ads._WARNING, ads._DISCUSSION, ads._QUESTION, ads._ERROR)
        )
    ):
        return None
    invite = bool(_ACTION.search(folded) or ads._INVITE.search(folded))
    offer = bool(_OFFER.search(folded) or ads._PITCH.search(folded) or ads._PROMISE.search(folded))
    contact = bool(codes or targets)
    price = bool(templates._PRICE.search(folded) or _DISCOUNT.search(folded))
    known = ads.detect({"text": body}, has_contact=contact)
    strong = bool(
        known
        or invite
        and offer
        and (contact or price or templates._SALE.search(folded))
        or contact
        and templates._SALE.search(folded)
        and price
    )
    if not strong and not (s["cross_img_ai"] and contact and (offer or invite) and price):
        return None
    if s["cross_img_prices"]:
        folded = _DISCOUNT.sub(" ", templates._PRICE.sub(" ", folded))
    # Keep amounts, billing periods and identifiers separate. Never store a decoded QR in the index.
    fixed_codes = () if s["cross_img_qr"] else tuple(sorted(codes))
    hard = (fixed, fixed_codes, _SPECIFIC.findall(folded), ads._BILLING.findall(folded))
    core = compact(folded)
    if len(core) < 10:
        return None
    hard, digest, sketch, _ = ads.sketch_for(hard, core)
    return {
        "hard": sha256(repr(hard).encode()).digest(),
        "digest": digest,
        "sketch": sketch,
        "visual": vis,
        "strong": strong,
        "qr": bool(codes),
        "ocr": bool(ocr),
    }
