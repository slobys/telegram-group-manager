"""Opt-in, bounded advertising combinations; no single-token or semantic ban."""
import re

from .i18n import msg as _ui
from .moderation import _entities, _entity_text, _MENTION, compact, normalize
from .variants import aliases, join_short_gaps, simplify

REASON = _ui('广告组合命中')
TITLE = _ui('📣 广告组合识别')
MODES = {"off": _ui('关闭'), "observe": _ui('仅观察'), "enforce": _ui('自动清理')}
DESCRIPTION = _ui('识别能量租赁、博彩包赢和刷视频赚钱引流。引导查看、赚钱承诺和刷视频任务同时出现时，首条即可命中。')
HINT = _ui('需要开启智能反垃圾。默认关闭，先观察；不读取昵称、历史消息或图片内文字。')
EFFECT = _ui('全局观察优先。自动清理可计入累计违规禁言，其他规则独立生效。')
RULES = {"energy_rental": _ui('能量租赁推广'), "gambling_profit": _ui('博彩包赢招揽'),
         "video_earnings": _ui('刷视频赚钱引流')}

_CHAIN = re.compile(r"(?<![a-z])(?:trx|tron|usdt)(?![a-z])|波场")
_PRICE = re.compile(r"\d{1,8}(?:\.\d{1,8})?\s*(?:trx|usdt)(?![a-z])")
_ENERGY_OFFER = re.compile(r"(?:出租|租赁|租用|租)[^\n。！？!?]{0,12}能量|能量\s*(?:出租|租赁|租用|特价)")
_BONUS = re.compile(r"每天免费|免费领取|赠送|每笔省|只要|特价|优惠|限时")
_BETTING = re.compile(r"博彩|赌博|赌场|盘口|投注|下注|彩票")
_SPORTS = re.compile(r"足球|篮球|球赛|体育")
_GUARANTEE = re.compile(r"包赢|包嬴|稳赢|稳赚|包赚|必中|保赢|百分百中")
_PROFIT = re.compile(r"(?:日赚|日入|日赢|每天赚|每日赚|日盈利|月入)\s*[约达可至:：]?\s*[\d一二三四五六七八九十百千万两]+")
# Keep explicit warnings/requests conservative. This is intentionally not a
# language model: obfuscated warnings or adversarial prose can still evade it.
_DISCUSSION = re.compile(r"警惕|谨防|不要相信|不要参与|别信|勿信|切勿|骗局|诈骗|骗子|反诈|举报|辟谣|广告样本|诈骗示例|风险提示|教程|科普|请问|谁知道")

# Only fold ambiguous characters inside a complete, short video pitch.
# Full matching prevents a report, negation or unrelated sentence from
# providing the missing context. Never combine the body with a button.
_SCROLL = re.compile(r"(?:刷|唰|涮|shua)")
_DOUYIN = re.compile(r"(?:抖|斗|dou)(?:音|yin)")
_EARN = re.compile(r"(?:赚|挣|铮|争|zheng|zhuan)(?:到?钱)?")
_WATCH = r"(?:刷(?:抖音|快手|短?视频)|看短?视频)"
_HOOK = r"(?:(?:看|点|点击)这(?:里|个)?|(?:看|点|点开|点击)我(?:的)?(?:头像|简介|主页)|私信我)"
_CLAIM = r"(?:就能|就可以|也能|就可|即可)赚"
_VIDEO_PITCH = re.compile(
    rf"(?:{_HOOK}{_CLAIM}{_WATCH}|{_WATCH}{_HOOK}{_CLAIM}|{_WATCH}{_CLAIM}{_HOOK}|{_HOOK}{_WATCH}{_CLAIM})"
)
_QUOTED = re.compile(r"""[?❓❔⁉'"“”‘’「」『』«»<>\x60]|\n\s*\n|^\s*/""")
_TAG = re.compile(r"(?:[\s#·|_-]+\d{1,8})[!。]*$")


def quoted_or_reply(message):
    """A topic root reference alone is not a reply to another member."""
    reply = message.get("reply_to_message") or {}
    return bool(
        message.get("quote")
        or message.get("external_reply")
        or reply
        and reply.get("message_id") != message.get("message_thread_id")
    )


def quoted_or_code(message):
    return quoted_or_reply(message) or any(
        e.get("type") in ("pre", "code", "blockquote", "expandable_blockquote")
        for _, e in _entities(message)
    )


def video_pitch(message):
    """Canonicalize only a complete solicitation. Do not consult a sender's profile."""
    raw = message.get("text") or message.get("caption") or ""
    if not 8 <= len(raw) <= 128 or not any(c in raw for c in ("看", "点", "點", "私")):
        return None
    if quoted_or_reply(message) or any(
        e.get("type") in ("pre", "code", "blockquote", "expandable_blockquote", "bot_command")
        for _, e in _entities(message)
    ):
        return None
    text = simplify(raw)
    if _QUOTED.search(text):
        return None
    # Keep attached digits, amounts and identifiers. Only ignore isolated counters.
    text = _TAG.sub("", text)
    body = _SCROLL.sub("刷", compact(text))
    body = _DOUYIN.sub("抖音", body)
    body = _EARN.sub("赚", body)
    return body if _VIDEO_PITCH.fullmatch(body) else None


def detect(message, *, has_contact=False):
    """Return a stable rule ID, without retaining text or reading sender names.

    Features must co-occur in a bounded paragraph/window. A lone link/contact,
    price, crypto token, sports term or homophone is never sufficient.
    """
    if quoted_or_code(message):
        return None
    if video_pitch(message):
        return "video_earnings"
    content = message.get("text") or message.get("caption") or ""
    if re.search(r"[“”「」『』]|被骗|靠谱吗",content):
        return None
    buttons = [b for row in (message.get("reply_markup") or {}).get("inline_keyboard", [])[:20]
               for b in row[:8] if isinstance(b, dict)]
    text = "\n".join([str(content)[:4096]] + [str(b.get("text") or "")[:80] for b in buttons])
    # Entity/button destinations are signals only; never follow external URLs.
    contact_labels = [normalize(_entity_text(original, e)) for original, e in _entities(message)
                      if e.get("type") in ("text_mention", "text_link")]
    contact_labels += [normalize(b.get("text") or "") for b in buttons if b.get("url")]
    for paragraph in re.split(r"\n\s*\n", normalize(text)):
        for start in range(0, len(paragraph), 512):
            window = paragraph[start:start+1024]
            folded = join_short_gaps(simplify(window))
            if _DISCUSSION.search(folded):
                continue
            clean = aliases().rewrite(folded)
            contact = has_contact or any(label and label in window for label in contact_labels) or bool(_MENTION.search(window)) or any(
                term in clean for term in ("私聊", "私信", "联系我", "联系客服", "加我", "立即下单"))
            if ("能量" in clean and _CHAIN.search(clean) and _PRICE.search(clean)
                    and contact and (_ENERGY_OFFER.search(clean) or _BONUS.search(clean))):
                return "energy_rental"
            if (_GUARANTEE.search(clean) and _PROFIT.search(clean)
                    and (_SPORTS.search(clean) or _BETTING.search(clean))
                    and (_BETTING.search(clean) or contact)):
                return "gambling_profit"
    return None


def hit(message, settings):
    if not settings.get("spam_guard_enabled") or settings.get("promotion_mode", "off") not in ("observe", "enforce"):
        return None
    rule = detect(message)
    return {"rule": rule, "observe": settings["promotion_mode"] == "observe"} if rule else None


def page(bot, cid):
    conf, b = bot.store.settings(cid), bot._button
    text = TITLE + "\n" + MODES[conf["promotion_mode"]] + "\n\n" + DESCRIPTION + "\n\n" + HINT + "\n\n" + EFFECT
    text += "\n\n" + _ui('🛡️ 智能反垃圾') + ": " + (_ui('开') if conf["spam_guard_enabled"] else _ui('关'))
    keyboard = [[b(("✅ " if conf["promotion_mode"] == mode else "")+label, f"ad:{cid}:promotion:{mode}")
                 for mode, label in MODES.items()]]
    keyboard += [[b(_ui('🧪 测试文字规则'), f"ad:{cid}:begin:spam_test"), b(_ui('🔍 查看防护记录'), f"v:{cid}:audit")],
                 [b(_ui('🛡️ 智能反垃圾'), f"v:{cid}:spam")]]
    return text, keyboard
