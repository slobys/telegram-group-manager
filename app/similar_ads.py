"""Local, conservative fingerprints for cross-account promotional text."""
from array import array
from difflib import SequenceMatcher
from hashlib import sha256
from functools import lru_cache
import re

from .ai_guard.rules import _CTA, _SELL, _QUESTION, _WARNING, _PRICE
from .moderation import _LINK, _MENTION, _entities, _entity_text, compact
from .promotion import _GUARANTEE, detect, invoice_pitch, phone_sale, video_pitch
from .variants import aliases, simplify, join_short_gaps
from .mixed_pinyin import readings


_DISCUSSION = re.compile(
    r"别信|勿信|请勿|诈骗|骗子|骗人|被骗|避雷|举报|辟谣|不要|切勿|样本|示例|测试|截图|转述|有人发|"
    r"谁用过|谁试过|有没有用过|帮忙(?:看|识别|判断)|(?:这[种个条]|是|疑似|看到|收到)广告|"
    r"(?:拦截|过滤|屏蔽|去除?|识别|清理|检测)广告|广告(?:拦截|过滤|屏蔽|识别|清理|检测|规则)|"
    r"教程|求助|求推荐|谁知道|能否|有没有|是不是|靠谱吗|是真的吗|问问|吗[啊呀呢]?(?:$|[?？\s])|"
    r"开源|源码|固件|报错|故障|配置文件|说明文档|使用说明|复现|求教|不建议|别买|别点|别加|"
    r"仓库|技术交流|安装包|参数设置|讨论群|互助群|[?？](?:\s|$)|"
    r"\b(?:scam|warning|spam report|example|is this|can anyone|open source|firmware)\b")
_OFFER = re.compile(r"福利|红包|免费|返利|包赚|日入|推广|特惠|限时|招募|代理招商|\b(?:bonus|promo|free)\b")
_INVITE = re.compile(r"联系客服|立即加入|点击加入|点击链接|马上加入|联系我|欢迎加入")
_PITCH = re.compile(r"博彩|投注|下注|棋牌|赌场|裸聊|成人福利|成人视频|同城约炮|上门服务|刷单|代投|带单|资金盘|投资理财|兼职")
_PROMISE = re.compile(r"包赢|包赚|稳赚|保本|返佣|返利|日赚|日结|零风险|高回报|高收益|送彩金|充值送|翻倍")
_DIRECT = re.compile(r"出售|售卖|出租|接单|代购|限时优惠|特价|促销|现货|低价|折扣|订阅套餐|另售|裸聊|\b(?:for sale|selling|discount)\b",re.I)
_TAIL = re.compile(r"(\d{1,8})$")
_END = re.compile(r"(?:福利|领取|下单|加入|进群|加群|联系我|私聊|私信|加我|咨询|抢购|报名|推广|客服|点击这里|"
                  r"联系|名额有限|机会难得|手慢无|先到先得|等你来|错过不再|活动详情|详情|链接|红包|好礼|"
                  r"进来看看|立即体验|免费试用|点击查看|点击进入|欢迎光临|速来|私我|找我|有惊喜|大礼包|"
                  r"优惠活动|专属优惠|优惠券|推广消息|广告信息|广告文案|包邮|有意者|私聊我|私信我|"
                  r"(?:私聊|私信)(?:购买|订阅|了解|详询))$")
_BILLING = re.compile(r"月付|年付|季付|月租|年费|每天|每月|每年|每小时|售价|原价|现价|报价|价格|折扣|日赚")
_PROTECTED = re.compile(
    r"(?i)[a-z_0-9]+(?:[.:/-][a-z_0-9]+)*|[$¥€£%]|(?<=\d)(?:元|块|折|天|月|年|万|千|个|人|小时|分钟)|"
    r"[零一二三四五六七八九十百千万亿两]{1,12}(?:元|块|折|天|月|年)")


_CODE = re.compile(r"^(?:[$#>]\s+|(?:sudo\s+)?(?:docker(?:-compose)?|git|ssh|curl|wget|opkg|apt(?:-get)?|npm|systemctl|pip3?|uci|ip|ping|lsblk|df|python3?)\s+|/[\w_]+(?:@\w+)?$|"+chr(96)*3+r")")
_TECH = re.compile(r"(?<![a-z0-9_])(?:openwrt|github|vps|vpn|linux|debian|ollama|docker|ai)(?![a-z0-9_])|软路由|节点|机场|固件|路由器|交流群", re.I)
_ERROR = re.compile(r"connection (?:timed out|refused)|failed to connect|permission denied|traceback|no such file|command not found|fatal:|error:|超时|连接失败")
_GAIN = re.compile(r"(?:日赚|日入|月入|每天赚|每日赚)\d{1,7}[千万亿]?([^\w/.:%$¥€£]+)(\d{1,8})$")


def protected(message, text, settings, *, strict=False):
    if settings["cross_stickers"] and message.get("sticker") and not text:
        return True
    if (strict or settings["cross_code"]) and (_CODE.search(text) or any(
            e.get("type") in ("code", "pre") and e.get("length", 0) >= len(text) * .75
            for _, e in _entities(message))):
        return True
    if not strict and not settings["cross_tech"]:
        return False
    folded = simplify(text)
    return bool(_WARNING.search(folded) or _QUESTION.search(folded) or _ERROR.search(folded)
                or _DISCUSSION.search(folded) or _TECH.search(folded)
                and not _commercial(_fold(folded)))


@lru_cache(maxsize=1)
def _phrases():
    # Only fold known solicitation phrases. Never rewrite arbitrary identifiers.
    table = readings()
    values = {}
    for phrase in ("限时", "优惠", "领取", "进群", "加群", "福利", "联系", "私聊", "私信",
                   "包赢", "稳赚", "日赚", "博彩", "加我", "低价", "促销", "返佣", "兼职"):
        a,b = phrase
        for match in (table[a]+b, a+table[b], table[a]+table[b]):
            values[match] = phrase
    return re.compile(r"(?<![a-z0-9_@])(?:"+"|".join(values)+r")(?![a-z0-9_])"), values


def _fold(text):
    if not text.strip():
        return text
    prefix = " " if text[0].isspace() else ""
    suffix = " " if text[-1].isspace() else ""
    folded = aliases().rewrite(join_short_gaps(simplify(text)))
    pattern, values = _phrases()
    folded = pattern.sub(lambda m: values[m[0]], folded)
    # Ambiguous substitutions require another independent promotion signal below.
    for alias, word in (("进裙","进群"), ("加裙","加群"), ("私撩","私聊"), ("优蕙","优惠"),
                        ("包嬴","包赢"), ("领娶","领取"), ("返拥","返佣")):
        folded = folded.replace(alias,word)
    return prefix+folded+suffix


def _commercial(text):
    invite = _CTA.search(text) or _INVITE.search(text)
    rest = text[:invite.start()] + " " + text[invite.end():] if invite else text
    sales = _SELL.search(rest)
    contact = _MENTION.search(text) or _LINK.search(text)
    return bool(sales and (invite or contact)
                or invite and contact and _OFFER.search(rest))


def first_signals(message, *, has_contact=False):
    """Classify the original candidate, never a later author's near-copy."""
    text = message.get("text") or message.get("caption") or ""
    folded = _fold(text)
    if (
        message.get("quote")
        or _WARNING.search(folded)
        or _QUESTION.search(folded)
        or _DISCUSSION.search(folded)
        or _ERROR.search(folded)
        or re.search(
            r"求购|想买|我买|我购买|购买过|有人用过|值得买吗|别上当|当心|提醒大家|帮忙看|[?？](?:\s|$)",
            folded,
        )
    ):
        return None
    # Never count a word inside an @handle or URL as a sales pitch.
    contact = has_contact or bool(
        _MENTION.search(folded)
        or _LINK.search(folded)
        or any(e.get("type") in ("text_link", "text_mention") for _, e in _entities(message))
        or any(
            b.get("url")
            for row in (message.get("reply_markup") or {}).get("inline_keyboard", [])
            for b in row
            if isinstance(b, dict)
        )
    )
    prose = _LINK.sub(" ", _MENTION.sub(" ", folded))
    if invoice_pitch(message) or video_pitch(message) or phone_sale(message) or (("能量" in folded or _GUARANTEE.search(folded))
                                and detect(message, has_contact=has_contact)):
        return True
    for line in re.split(r"\n\s*\n", prose):
        invite = _CTA.search(line) or _INVITE.search(line)
        rest = line[: invite.start()] + " " + line[invite.end() :] if invite else line
        pitch, promise = _PITCH.search(rest), _PROMISE.search(rest)
        if (
            (_DIRECT.search(rest) and (contact or invite or _PRICE.search(rest)))
            or pitch
            and (promise or invite or contact and _PRICE.search(rest))
            or promise
            and (invite or contact)
            or invite
            and ("优惠" in rest or "推广" in rest or contact and _OFFER.search(rest))
        ):
            return True
    return False


def _strip_tail(text):
    # Trim decoration first. Never interpret a handle, a URL path, a decimal
    # or an arbitrary amount as a counter. Only drop one bounded digit run.
    end = len(text)
    while end and not text[end-1].isalnum() and text[end-1] not in "%$¥€£_":
        end -= 1
    body = text[:end]
    gain = _GAIN.search(body)
    if gain and not _BILLING.search(body[:gain.start()]) and ("包赢" in body or "稳赚" in body):
        return body[:gain.start(1)]
    tail = _TAIL.search(body)
    if tail:
        prefix = body[:tail.start()]
        pos = len(prefix)
        while pos and not prefix[pos-1].isalnum() and prefix[pos-1] not in "/%$¥€£_":
            pos -= 1
        stem = prefix[:pos]
        after_contact = stem != prefix and _MENTION.fullmatch(stem[stem.rfind("@"):])
        after_link = prefix[pos:].isspace() and any(m.end() == pos for m in _LINK.finditer(stem))
        if _END.search(stem) or after_contact or after_link:
            return stem
    return body


def candidate(message, text, minimum, metadata):
    """Return hard constraints, a digest, a bounded sketch and the cleaned length."""
    reply = message.get("reply_to_message") or {}
    if (text.startswith("/") or message.get("quote")
            or reply and reply.get("message_id") != message.get("message_thread_id")):
        return None
    # Keep URL paths, handles, versions and prices literal even when their
    # characters look like pinyin. Only fold prose between those spans.
    spans = sorted([m.span() for regex in (_LINK, _MENTION) for m in regex.finditer(text)])
    pos, parts = 0, []
    for a,b in spans:
        if a >= pos:
            parts.extend((_fold(text[pos:a]), text[a:b]))
            pos = b
    parts.append(_fold(text[pos:]))
    folded = "".join(parts)
    body = _strip_tail(folded)
    core = compact(body)
    pitch = invoice_pitch(message) or video_pitch(message)
    if pitch:
        # Only verified whole pitches may discard padding or fold homophones.
        body = core = pitch
    known = pitch or phone_sale(message) or (detect(message) if "能量" in body or "包赢" in body or "稳赚" in body else None)
    if (len(core) < minimum
            or _QUESTION.search(text) or _WARNING.search(text)
            or _QUESTION.search(core) or _WARNING.search(core)
            or _DISCUSSION.search(text) or _DISCUSSION.search(core)):
        return None
    if "交流群" in core and not _commercial(body):
        return None
    contacts = _MENTION.findall(body)
    links = [match[0] for match in _LINK.finditer(body)]
    entities = [(entity["type"], _entity_text(original, entity)) for original, entity in _entities(message)
                if entity.get("type") in ("url", "email", "phone_number")]
    contact = bool(contacts or links or metadata[2] or any(b[1] for row in metadata[1] for b in row))
    invite = _CTA.search(body) or _INVITE.search(body)
    # "立即下单" contains "下单". Do not count one phrase as two signals.
    rest = body[:invite.start()] + " " + body[invite.end():] if invite else body
    offer = _SELL.search(rest) or _OFFER.search(rest)
    if not ((offer and invite) or (contact and (invite or _SELL.search(body)))
            or known):
        return None
    # Match destinations, ASCII identifiers, monetary amounts and version
    # numbers separately. Long ads can match a cleaned suffix, never a prefix.
    raw = message.get("text") or message.get("caption") or ""
    raw_urls = [m[0] for m in _LINK.finditer(raw)]
    hard = (metadata, contacts, links, raw_urls, entities, _PROTECTED.findall(body), _BILLING.findall(body))
    return sketch_for(hard, core)


def sketch_for(hard, core):
    digest = sha256(core.encode()).digest()
    sketch = array("q", map(hash, core)) if len(core) <= 256 else None
    return hard, digest, sketch, len(core)


def close_enough(a, b, threshold):
    if a is None or b is None or threshold == 100:
        return False
    if 200 * min(len(a), len(b)) < threshold * (len(a) + len(b)):
        return False
    matcher = SequenceMatcher(None, a, b, autojunk=False)
    return matcher.quick_ratio() * 100 >= threshold and matcher.ratio() * 100 >= threshold
