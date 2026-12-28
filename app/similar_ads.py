"""Local, conservative fingerprints for cross-account promotional text."""
from array import array
from difflib import SequenceMatcher
from hashlib import sha256
import re

from .ai_guard.rules import _CTA, _SELL, _QUESTION, _WARNING
from .moderation import _LINK, _MENTION, _entities, _entity_text, compact
from .promotion import detect


_DISCUSSION = re.compile(
    r"别信|勿信|诈骗|骗子|避雷|举报|辟谣|不要|切勿|样本|示例|测试|截图|转述|有人发|"
    r"教程|求助|求推荐|谁知道|能否|有没有|是不是|靠谱吗|是真的吗|问问|吗[啊呀呢]?(?:$|[?？\s])|"
    r"开源|源码|固件|报错|故障|配置文件|说明文档|使用说明|复现|求教|不建议|别买|别点|别加|"
    r"仓库|技术交流|安装包|参数设置|讨论群|交流群|互助群|[?？](?:\s|$)|"
    r"\b(?:scam|warning|spam report|example|is this|can anyone|open source|firmware)\b")
_OFFER = re.compile(r"福利|红包|免费|返利|包赚|日入|推广|特惠|限时|招募|代理招商|\b(?:bonus|promo|free)\b")
_INVITE = re.compile(r"联系客服|立即加入|点击加入|点击链接|马上加入|联系我|欢迎加入")
_TAIL = re.compile(r"(\d{1,8})$")
_END = re.compile(r"(?:福利|领取|下单|加入|进群|加群|联系我|私聊|私信|加我|咨询|抢购|报名|推广|客服|点击这里|"
                  r"联系|名额有限|机会难得|手慢无|先到先得|等你来|错过不再|活动详情|详情|链接|红包|好礼|"
                  r"进来看看|立即体验|免费试用|点击查看|点击进入|欢迎光临|速来|私我|找我|有惊喜|大礼包|"
                  r"优惠活动|专属优惠|优惠券|推广消息|广告信息|广告文案|包邮|有意者|私聊我|私信我)$")
_BILLING = re.compile(r"月付|年付|季付|月租|年费|每天|每月|每年|每小时|售价|原价|现价|报价|价格|折扣|日赚")
_PROTECTED = re.compile(
    r"(?i)[a-z_0-9]+(?:[.:/-][a-z_0-9]+)*|[$¥€£%]|(?<=\d)(?:元|块|折|天|月|年|万|千|个|人|小时|分钟)|"
    r"[零一二三四五六七八九十百千万亿两]{1,12}(?:元|块|折|天|月|年)")


def _strip_tail(text):
    # Trim decoration first. Never interpret a handle, a URL path, a decimal
    # or an arbitrary amount as a counter. Only drop one bounded digit run.
    end = len(text)
    while end and not text[end-1].isalnum() and text[end-1] not in "%$¥€£_":
        end -= 1
    body = text[:end]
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
    """Return hard constraints, a canonical digest and a short comparison sketch."""
    reply = message.get("reply_to_message") or {}
    if (len(text) < minimum or text.startswith("/") or message.get("quote")
            or reply and reply.get("message_id") != message.get("message_thread_id")):
        return None
    body = _strip_tail(text)
    core = compact(body)
    if (len(core) < minimum or _QUESTION.search(text) or _WARNING.search(text)
            or _QUESTION.search(core) or _WARNING.search(core)
            or _DISCUSSION.search(text) or _DISCUSSION.search(core)):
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
            or ("能量" in body or "包赢" in body or "稳赚" in body) and detect(message)):
        return None
    # Match destinations, ASCII identifiers, monetary amounts and version
    # numbers separately. Long ads can match a cleaned suffix, never a prefix.
    raw = message.get("text") or message.get("caption") or ""
    raw_urls = [m[0] for m in _LINK.finditer(raw)]
    hard = (metadata, contacts, links, raw_urls, entities, _PROTECTED.findall(body), _BILLING.findall(body))
    digest = sha256(core.encode()).digest()
    sketch = array("q", map(hash, core)) if len(core) <= 256 else None
    return hard, digest, sketch


def close_enough(a, b, threshold):
    if a is None or b is None or threshold == 100:
        return False
    if 200 * min(len(a), len(b)) < threshold * (len(a) + len(b)):
        return False
    matcher = SequenceMatcher(None, a, b, autojunk=False)
    return matcher.quick_ratio() * 100 >= threshold and matcher.ratio() * 100 >= threshold
