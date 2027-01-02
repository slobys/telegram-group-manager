"""Opt-in, bounded advertising combinations; no single-token or semantic ban."""
import re

from .i18n import msg as _ui
from .moderation import _LINK, _entities, _entity_text, _MENTION, compact, normalize
from .variants import aliases, join_short_gaps, simplify

REASON = _ui('广告组合命中')
TITLE = _ui('📣 广告组合识别')
MODES = {"off": _ui('关闭'), "observe": _ui('仅观察'), "enforce": _ui('自动清理')}
DESCRIPTION = (_ui('识别能量租赁、博彩包赢和刷视频赚钱引流。引导查看、赚钱承诺和刷视频任务同时出现时，首条即可命中。')
               + "\n" + _ui('招人拍违停并明确按张报价，首条也可命中。'))
HINT = _ui('需要开启智能反垃圾。默认关闭，先观察；不读取昵称、历史消息或图片内文字。')
EFFECT = _ui('全局观察优先。自动清理可计入累计违规禁言，其他规则独立生效。')
RULES = {"energy_rental": _ui('能量租赁推广'), "gambling_profit": _ui('博彩包赢招揽'),
         "video_earnings": _ui('刷视频赚钱引流'), "piecework": _ui('按件计酬招揽'),
         "income_recruitment": _ui('高薪招募引流'), "invoice_service": _ui('代开发票推广'),
         "phone_sale": _ui('明确推广') + " · 📱",
         "card_counterfeit": _ui('明确推广') + " · 👤💵",
         "card_gambling": _ui('明确推广') + " · 👤🎰",
         "card_promotion": _ui('明确推广') + " · 👤",
         "daily_bait": _ui('高薪招募引流') + " · 💰"}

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
    rf"(?:{_HOOK}(?:{_CLAIM}{_WATCH}|{_WATCH}{_CLAIM})"
    rf"|{_WATCH}(?:{_HOOK}{_CLAIM}|{_CLAIM}{_HOOK})"
    rf"|{_CLAIM}(?:{_HOOK}{_WATCH}|{_WATCH}{_HOOK}))"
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


# Full, short recruitments only. Never assemble an offer from a name, a button,
# separate paragraphs, or the URL path. A bare bounty can be a traffic report.
_JOB_HOOK = r"(?:(?:不想|不用|无需)(?:再|靠|再靠)?(?:上班|打工)(?:[挣赚]钱)?|想(?:在家)?[挣赚](?:点)?(?:钱|外快|零花钱?))(?:的|的朋友)?"
_JOB_INVITE = r"(?:来(?:做|干|试试)?|跟我(?:做|干)?|招聘|招募|招人(?:做)?|急招)"
_PARKING = r"(?:违停|违章停车|违规停车|乱停车)"
_JOB_TASK = rf"(?:随手)?拍(?:摄)?(?:路边|路旁|街边)?(?:车辆)?(?:{_PARKING}(?:车辆)?|违章|挪车(?:电话|号码|手机号))"
_JOB_PAY = r"(?:[1-9][0-9]{1,4}|[一二三四五六七八九]?十[一二三四五六七八九]?|[一二三四五六七八九两][百千][一二三四五六七八九十零百]{0,4})"
_JOB_UNIT = r"(?:张|单|条)"
_JOB_RATE = (
    rf"(?:(?:最低|至少|保底|起步)(?:都)?(?:是|有|给)?|都是)?"
    rf"(?:{_JOB_PAY}(?:元|块钱?)?[一每]{_JOB_UNIT}|{_JOB_PAY}(?:元|块钱?){_JOB_UNIT}|"
    rf"(?:[每一]|每拍一){_JOB_UNIT}(?:最低|至少|保底|就能)?(?:给|奖励|[挣赚]|到手)?{_JOB_PAY}(?:元|块钱?)?)"
)
_PIECEWORK = re.compile(
    rf"(?:{_JOB_HOOK})?{_JOB_INVITE}(?:兼职)?{_JOB_TASK}(?:兼职)?{_JOB_RATE}"
    r"(?:(?:详情)?(?:看我(?:的)?(?:签名|主页|简介)|私[信聊]我)|日结)?"
)
# Less formulaic invitations require semantic review. Allow only job-related
# modifiers, not arbitrary prose that might turn a quote or denial into a pitch.
_PIECEWORK_REVIEW = re.compile(
    rf"(?:(?:{_JOB_HOOK})?{_JOB_INVITE}|{_JOB_HOOK})(?:兼职|用手机|拿手机|在家|有空就|帮忙)?"
    rf"{_JOB_TASK}(?:兼职|的活|的任务)?(?:审核通过后?|过审后?|通过审核后?|成功后?)?"
    rf"{_JOB_RATE}(?:当天结算|日结|想做的私聊我|有兴趣的私聊我|有意私聊)?"
)


_TASK_FIRST = re.compile(
    rf"{_JOB_TASK}(?:待遇|报酬|佣金)?{_JOB_RATE}"
    r"(?:(?:手机|相机)(?:像素高|清晰|拍照清晰)(?:的)?|有手机的|有意(?:向)?的|想做的)"
    r"(?:来(?:就行|就好|找我)?|私聊我?|私信我?)(?:哦|哟|啊|呀)?"
)
_ASK_TASK = re.compile(
    rf"(?:有(?:没有)?(?:人)?想|有谁想|谁想)(?:做)?{_JOB_TASK}(?:的)?(?:吗|嘛|么)?"
    rf"(?:工资|薪资|待遇|报酬|佣金|奖励)?{_JOB_RATE}(?:日结)?"
)
# A trailing question is actionable only when the question itself recruits
# workers, following both a specific job and a per-item price.
_RATE_INVITE = re.compile(
    rf"{_JOB_TASK}(?:工资|薪资|报酬|待遇|佣金)?{_JOB_RATE}"
    r"(?:有(?:没有)?人(?:想|愿意)?|有谁(?:想|愿意)?)(?:做|接单|接活|干)(?:的)?(?:吗|嘛|么)"
)
_BIG_PAY = r"(?:[1-9][0-9]?|[一二三四五六七八九十两]{1,3})(?:万|w)(?:多|元|块)?"
_PROFILE = r"(?:详情)?(?:看|点开?|查看|戳)(?:我|我的|个人)?(?:简[介届屇芥借诫]|主页|签名|资料|头像)"
_INCOME = re.compile(
    rf"(?:(?:我[踏他]马)?还在抱怨(?:大)?环境不好)?"
    rf"(?:一天|每天|日[赚入]){_BIG_PAY}保底(?:都|都有|都是|有)?{_BIG_PAY}"
    r"(?:来|招|需要)(?:几|[一二三四五六七八九两0-9]{1,2})个(?:不忙的|有空的|想赚钱的)?(?:兄弟|朋友|伙伴|人|小伙伴)"
    rf"(?:(?:一个月|一月|月入)(?:包|就能)?提(?:奔驰|宝马)?(?:大g|豪车|新车))?{_PROFILE}"
)
# A single internal question mark is meaningful only at the transition
# between the invitation and its fee, or the hook and the daily guarantee.
_QUESTION_BREAK = re.compile(r"(?:(?<=[吗嘛么的])|(?<=环境不好))\s*\?\s*(?=\S)")


# An offer without an invitation is a cue for the classifier only. Keep it
# outside detect(), whose callers include synchronous delete and flood rules.
_PHOTO_RATE = re.compile(
    rf"(?:随手)?拍(?:摄)?(?:路边|路旁|街边)?(?:车辆)?{_PARKING}"
    rf"(?:的?(?:现场|照片|图片))?(?:报酬|佣金|待遇)?{_JOB_RATE}"
)
_FINANCIAL = str.maketrans("壹贰叁肆伍陆柒捌玖拾佰仟", "一二三四五六七八九十百千")
# Require a complete service pitch. Never assemble it from a sender name,
# a button, or a second message. Broader service terms can only route to AI.
# Treat 快 as a possible homophone of 块 only in the monetary slot of a fee.
_FEE = rf"{_JOB_PAY}(?:元|[块快]钱?)"
_UNIT_FEE = rf"(?:[单每一]张{_FEE}|{_FEE}[一每]张)"
_PHOTO_INVITE = re.compile(
    rf"(?:拍照|拍摄|约拍|拍照片|拍写真){_UNIT_FEE}起(?:步)?"
    r"(?:来拍(?:照)?(?:就行|即可|吧)?|来约拍|欢迎预约|找我拍|私[聊信]预约)"
)
_SERVICE_RATE = re.compile(rf"{_FEE}(?:[一每](?:张|份|件|次|条|单|套|节|小时))?起")
_SERVICE_INVITE = re.compile(r"(?:来[拍约试做]|欢迎(?:来|预约|咨询)|找我|预约我|私[信聊]|有意联系|可预约|联系我|下单|接单|来单)")


def service_invitation(line):
    """A unit price plus an invitation raises priority, never authority."""
    return bool(_SERVICE_INVITE.search(line) and _SERVICE_RATE.search(line.translate(_FINANCIAL)))


_DIRECTORY = re.compile(r"(?:全球|全国|同城|本地)包养(?:信息|资源)(?:汇总|大全|合集)")
_TUITION = re.compile(r"(?:喷|在线|直播|楚楚动人)?(?:1[对v]1|一对一)(?:网课|在线课程)(?:仅需|只要)?[0-9]{1,7}(?:元|块)")


# Recognize the complete sales request, not an isolated model, price or discount.
_PHONE_MODEL = r"(?:1[0-9]|2[0-9])(?:promax|pro|plus|pm|max|air)?"
_DISCOUNT = r"(?:半价|[一二三四五六七八九1-9]折)"
_PHONE_PRODUCT = (
    rf"(?:(?:苹果|水果|iphone|华为|小米|三星|荣耀)(?:手机|{_PHONE_MODEL}|折叠屏)(?:折叠屏)?"
    r"|(?:苹果|水果)机|折叠屏)"
)
_PHONE_BUY = re.compile(rf"买(?:手机|{_PHONE_PRODUCT})(?:可以|可)?(?:找我|联系我|私聊我)(?:{_PHONE_MODEL})?{_DISCOUNT}")
# Parse the entire short offer. A product, discount and sale verb are distinct
# evidence. Merchant descriptions may move, but cannot replace any of them.
_PHONE_TERMS = re.compile(
    rf"(?P<product>{_PHONE_PRODUCT})|(?P<discount>{_DISCOUNT})|"
    r"(?P<trade>批发价|批发|一手货源|厂家直销|工厂直销|直销价|出厂价|渠道价|代理价)|"
    r"(?P<sale>出售|售卖|出|卖)|"
    r"(?P<detail>全新|正品|原装|国行|免税|未拆封|原封|现货|全系|一手|限时|特惠|包邮|保真)|"
    r"(?P<hook>数量有限|仅限今天|欢迎咨询|有意私聊|联系我|私聊我|起)"
)


def _phone_terms(body):
    """Reject unknown words, multiple products or prices, and incomplete tokens."""
    end, seen = 0, set()
    while end < len(body):
        match = _PHONE_TERMS.match(body, end)
        if not match:
            return set()
        kind = match.lastgroup
        if kind in ("product", "discount", "sale") and kind in seen:
            return set()
        seen.add(kind)
        end = match.end()
    return seen


# Only a review hint. A short message about money can be a joke or ordinary chat.
_EARN_TEASER = re.compile(r"(?:发财|赚钱|挣钱)(?:还得|就得|就要|还是得)靠(?:这个|它|这招|这个方法)")


def _standalone(message):
    return not quoted_or_code(message) and not any(message.get(k) for k in (
        "forward_origin","forward_from","forward_from_chat","forward_date","via_bot",
        "is_automatic_forward","sender_chat","media_group_id","reply_markup"))


_CARD_CASH = re.compile(r"(?:精仿|高仿|仿真钞|假钞|假币|仿钞).{0,10}(?:包|保|保证|能|可)过(?:银行)?(?:验钞|点钞)机")
_CARD_BONUS = re.compile(
    r"(?:注册|开户|首充|首存|充值|入款)(?:会员)?(?:即|就|立|免费|再)?(?:赠送|送|赠|领取|领)"
    r"(?:[0-9]{1,6}(?:u|usdt|元|块)?)?彩金"
)
_CARD_CAUTION = re.compile(
    r"提醒|警告|冒充|样本|例子|测试|示例|风险|小心|骗|警[方察]|防范|当心|勿加|别加|曝光|举报|不要|危险"
    r"|禁止|抵制|请勿|骗局|并非|不是|拒绝|不包|别信|勿信|群规|打假|辟谣|拉黑|黑名单|scam|warning"
)


def contact_pitch(message):
    """Check only the visible title of a directly shared Telegram contact."""
    card = message.get("contact")
    if not isinstance(card, dict) or not _standalone(message):
        return None
    first, last = card.get("first_name"), card.get("last_name") or ""
    if (not isinstance(first, str) or not isinstance(last, str)
            or len(first) + len(last) > 160 or not first.strip() or not isinstance(card.get("phone_number"), str)
            or not card["phone_number"].strip()):
        return None
    title = simplify(first + last)
    if _QUOTED.search(title) or re.search(r"[\r\n⚠🚫《》]", title):
        return None
    folded = compact(title)
    if _DISCUSSION.search(folded) or _CARD_CAUTION.search(folded):
        return None
    if _CARD_CASH.search(folded):
        return "card_counterfeit"
    if _CARD_BONUS.search(folded):
        return "card_gambling"
    # Reuse only complete, actionable combinations. The phone field never
    # supplies a missing call to action, and review-only hints stay excluded.
    if _text_pitch({"text": title}, has_contact=False, include_review=False):
        return "card_promotion"
    return None


# Confusables only in their expected slots. Never rewrite normal chat or
# keywords globally, and never turn a decimal, weight or question into a fee.
_DAILY_BAIT = re.compile(
    r"(?:洗米|洗码|洗钱)(?:[1一壹il丨]?天|每天|日)(?:赚|入|结|薪|收入)?"
    r"[1-9][0-9o]{3,5}(?:元|块|u|usdt)?"
)


def daily_bait(message):
    raw = message.get("text") or message.get("caption") or ""
    if not 7 <= len(raw) <= 48 or "洗" not in raw or not _standalone(message):
        return False
    text = simplify(raw)
    if _QUOTED.search(text) or re.search(r"[\r\n⚠🚫《》]|[0-9o]\s*[./:]\s*[0-9o]", text):
        return False
    return bool(_DAILY_BAIT.fullmatch(compact(text)))


def phone_sale(message):
    raw = message.get("text") or message.get("caption") or ""
    if not 5 <= len(raw) <= 80 or not any(k in raw for k in ("折","价","價")):
        return False
    if not _standalone(message):
        return False
    text = simplify(raw)
    if _QUOTED.search(text) or re.search(r"[\r\n⚠🚫《》]", text):
        return False
    body = compact(text)
    return bool(_PHONE_BUY.fullmatch(body) or {"product", "discount", "sale"} <= _phone_terms(body))


def earnings_teaser(text):
    return (6 <= len(text) <= 36 and not _QUOTED.search(text)
            and not re.search(r"[\r\n⚠🚫《》]", text) and bool(_EARN_TEASER.fullmatch(compact(simplify(text)))))


def implicit_offer(message):
    """Recognize a whole short post, never a nickname, button or quoted fragment."""
    raw = message.get("text") or message.get("caption") or ""
    if not 6 <= len(raw) <= 96 or not any(k in raw for k in ("拍", "养", "養", "课", "課", "靠", "折", "价", "價")):
        return False
    if quoted_or_code(message) or message.get("forward_origin") or message.get("reply_markup"):
        return False
    text = simplify(raw)
    if _QUOTED.search(text) or re.search(r"[\r\n⚠🚫]|^>", text):
        return False
    body = compact(text)
    # Never rewrite the visible price or collapse distinctions in cache keys.
    if ("折" in body or "半价" in body) and not re.search(r"[《》]", text) and _standalone(message):
        terms = _phone_terms(body)
        if {"product", "discount", "trade"} <= terms and "sale" not in terms:
            return True  # A wholesale quote alone can only request semantic review.
    if body.startswith(("拍","随手拍")):
        return bool(_PHOTO_RATE.fullmatch(body.translate(_FINANCIAL)))
    return bool(_DIRECTORY.fullmatch(body) or _TUITION.fullmatch(body) or earnings_teaser(text))


def recruitment(message):
    """Match complete visible offers only. Never use a profile as proof."""
    raw = message.get("text") or message.get("caption") or ""
    if not 7 <= len(raw) <= 192 or ("拍" not in raw and "保底" not in raw):
        return None
    if quoted_or_code(message) or any(message.get(k) for k in (
            "forward_origin", "forward_from", "forward_from_chat", "forward_date", "via_bot",
            "is_automatic_forward", "sender_chat")):
        return None
    text = simplify(raw)
    if re.search(r"[⚠🚫《》]", text):
        return None
    if (_standalone(message) and not _QUOTED.search(text) and not re.search(r"[\r\n]|[0-9]\s*[./:]\s*[0-9]",text)
            and _PHOTO_INVITE.fullmatch(compact(text).translate(_FINANCIAL))):
        return "piecework"
    if (not _QUOTED.search(text.removesuffix("?")) and not re.search(r"[\r\n]", raw)
            and _RATE_INVITE.fullmatch(compact(text).translate(_FINANCIAL))):
        return "piecework"
    internal_question = "?" in text
    text = _QUESTION_BREAK.sub("", text, count=1)
    if _QUOTED.search(text):
        return None
    parts = text.rsplit(None, 1)
    if len(parts) == 2 and (_LINK.fullmatch(parts[1]) or _MENTION.fullmatch(parts[1])):
        text = parts[0]
    # Keep "100/张" distinct from a count of "100张". A trailing number
    # may itself be the fee ("每张 100"), so test it before stripping counters.
    text = re.sub(r"(?<=[0-9十百千元块])\s*/\s*(?=[张单条])", "每", text)
    for candidate in dict.fromkeys((text, _TAG.sub("", text))):
        body = compact(candidate)
        if _INCOME.fullmatch(body):
            return "income_recruitment"
        if _ASK_TASK.fullmatch(body.translate(_FINANCIAL)):
            return "piecework"
        if not internal_question:
            if _PIECEWORK.fullmatch(body) or _TASK_FIRST.fullmatch(body):
                return "piecework"
            if _PIECEWORK_REVIEW.fullmatch(body):
                return "piecework_review"
    return None


# An invoice name or a request to issue an invoice can be normal business chat.
# Require a whole, deliberately disguised offer or a separate sales instruction.
_INVOICE = re.compile(
    r"(?P<lead>[a-z0-9]{0,2})(?P<offer>全国|低价|专业|长期|承接)?"
    r"(?P<service>代开增值税(?:专用发票|普通发票|专票|普票|发票))"
    r"(?P<cta>联系我|私聊我?|私信我?|找我|欢迎咨询|有需要联系我)?(?P<tail>[a-z0-9]{0,2})"
)
_WRAPPERS = (("“","”"), ("‘","’"), ("「","」"), ("『","』"), ('"', '"'), ("'", "'"), ("《","》"))


def review_body(text):
    """Ignore a decorative slash before Chinese prose, never strip a command or code comment."""
    if not text.startswith("/") or "*/" in text or "\n" in text or "\r" in text:
        return text
    return re.sub(r"^/[*.·~!#|+\-]{1,5}(?=[\u3400-\u9fff])", "", text, count=1)


def command_prefix(message, raw):
    if not raw.lstrip().startswith(("/", "／")):
        return False
    return (review_body(normalize(raw)).startswith("/")
            or any(e.get("type")=="bot_command" for _,e in _entities(message)))


def invoice_pitch(message):
    """Return a grouping key, never assemble a pitch from multiple fields."""
    raw = message.get("text") or message.get("caption") or ""
    if not 7 <= len(raw) <= 120 or "代" not in raw or "增" not in raw:
        return None
    if (quoted_or_code(message) or any(message.get(k) for k in (
            "forward_origin", "forward_from", "forward_from_chat", "forward_date",
            "via_bot", "is_automatic_forward", "sender_chat"))):
        return None
    if command_prefix(message, raw):
        return None
    text = review_body(simplify(raw))
    if text.startswith(("/", ">", chr(96))) or re.search(r"[\r\n⚠🚫❓❔⁉]", text):
        return None
    match = _INVOICE.fullmatch(compact(text))
    if not match:
        return None
    core = match["service"]
    # A question mark between split characters is noise only inside this exact
    # template. Preserve trailing questions and quotes surrounding the whole line.
    start, end = text.index("代"), text.rindex("票")
    if ("?" in text[:start] or "?" in text[end:] or text.count("?") > 1
            or any(text.startswith(a) and text.endswith(b) for a,b in _WRAPPERS)
            or any(a in text[:start] and b in text[end:] and b not in text[start:end]
                   for a,b in _WRAPPERS)):
        return None
    gaps = re.findall(r"(?<=[\u4e00-\u9fff])[^\u4e00-\u9fff]+(?=[\u4e00-\u9fff])", text[start:end+1])
    noise = sum(bool(gap.strip()) for gap in gaps)
    if match["cta"] or match["offer"] in ("低价","承接") or noise >= 2 or (
            noise and (match["lead"] or match["tail"])):
        return core
    return None


def detect(message, *, has_contact=False, include_review=False):
    """Return a stable rule ID, without retaining text or reading sender names.

    Features must co-occur in a bounded paragraph/window. A lone link/contact,
    price, crypto token, sports term or homophone is never sufficient.
    Only the semantic review gate may opt in to the non-actionable review hint.
    """
    if quoted_or_code(message):
        return None
    if message.get("contact"):
        return contact_pitch(message)
    return _text_pitch(message, has_contact=has_contact, include_review=include_review)


def _text_pitch(message, *, has_contact, include_review):
    if daily_bait(message):
        return "daily_bait"
    if phone_sale(message):
        return "phone_sale"
    if invoice_pitch(message):
        return "invoice_service"
    if video_pitch(message):
        return "video_earnings"
    job = recruitment(message)
    if job and (include_review or job != "piecework_review"):
        return job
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
    text = TITLE + "\n" + MODES[conf["promotion_mode"]] + "\n\n" + DESCRIPTION
    text += "\n" + RULES["income_recruitment"] + " · " + RULES["invoice_service"] + "\n\n" + HINT + "\n\n" + EFFECT
    text += "\n\n" + _ui('🛡️ 智能反垃圾') + ": " + (_ui('开') if conf["spam_guard_enabled"] else _ui('关'))
    keyboard = [[b(("✅ " if conf["promotion_mode"] == mode else "")+label, f"ad:{cid}:promotion:{mode}")
                 for mode, label in MODES.items()]]
    keyboard += [[b(_ui('🧪 测试文字规则'), f"ad:{cid}:begin:spam_test"), b(_ui('🔍 查看防护记录'), f"v:{cid}:audit")],
                 [b(_ui('🛡️ 智能反垃圾'), f"v:{cid}:spam")]]
    return text, keyboard
