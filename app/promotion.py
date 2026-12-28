"""Opt-in, bounded advertising combinations; no single-token or semantic ban."""
import re

from .i18n import msg as _ui
from .moderation import _entities, _entity_text, _MENTION, normalize
from .variants import aliases, join_short_gaps, simplify

REASON = _ui('广告组合命中')
TITLE = _ui('📣 广告组合识别')
MODES = {"off": _ui('关闭'), "observe": _ui('仅观察'), "enforce": _ui('自动清理')}
DESCRIPTION = _ui('组合检查能量租赁广告与博彩包赢招揽；不单凭币种、体育或一个@账号拦截。')
HINT = _ui('需要开启智能反垃圾。默认关闭，先观察；不读取昵称、历史消息或图片内文字。')
EFFECT = _ui('全局观察优先。自动清理可计入累计违规禁言，其他规则独立生效。')
RULES = {"energy_rental": _ui('能量租赁推广'), "gambling_profit": _ui('博彩包赢招揽')}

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


def detect(message, *, has_contact=False):
    """Return a stable rule ID, without retaining text or reading sender names.

    Features must co-occur in a bounded paragraph/window. A lone link/contact,
    price, crypto token, sports term or homophone is never sufficient.
    """
    content = message.get("text") or message.get("caption") or ""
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
