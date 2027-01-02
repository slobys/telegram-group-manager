"""Conservative local gates and privacy projection; no network access."""
import hashlib
import json
import re
from urllib.parse import urlsplit, urlunsplit
from difflib import SequenceMatcher
from functools import lru_cache

from ..moderation import normalize, compact, extract_domains, obfuscated_domains, _MENTION, _entities, _LINK
from ..promotion import command_prefix, review_body, detect as promotion_detect, contact_pitch, implicit_offer, service_invitation, quoted_or_code, _PHONE_MODEL, _DISCOUNT
from . import deep
from ..variants import aliases, simplify, join_short_gaps

_CTA = re.compile(r"私聊|私信|加我|加群|进群|入群|扫码|联系(?:我|客服)|立即(?:购买|下单)|领取|欢迎订阅|加入.{0,8}群|\b(?:dm me|pm me|buy now|join us|contact me)\b", re.I)
_SELL = re.compile(r"出售|售卖|另售|接单|代购|购买|下单|折扣|优惠|现货|订阅套餐|低价|促销|特价|出租|租赁|包赢|稳赚|日赚|返佣|兼职|裸聊|上门服务|\b(?:sale|discount|selling|offer)\b",re.I)
_PRICE = re.compile(r"(?:\d{1,7}(?:\.\d{1,4})?\s*(?:元|块|usdt|trx|cny|usd|月付|年付)|\$\s*\d{1,7})",re.I)
_QUESTION = re.compile(r"如何|怎么|为什么|求助|报错|请问|有没有人遇到|配置教程|源码分析|技术讨论|文档说明|\b(?:how to|error|help with|documentation)\b",re.I)
_WARNING = re.compile(r"警惕|谨防|反诈|骗局|不要相信|不要参与|诈骗示例|广告样本|风险提示|举报此|\b(?:scam warning|beware|do not trust)\b",re.I)
_TECH = re.compile(r"vpn|openwrt|github|vps|ollama|ai\b|软路由|代理|机场|节点|docker|debian|linux",re.I)
_OFFER = re.compile(r"出售|售卖|另售|接单|现货|欢迎订阅|限时促销|出租|租赁|\b(?:for sale|selling|buy now)\b",re.I)


_REPORT = re.compile(
    r'(?:求个|求一[个款份]|求推荐|求分享|求资源|有没有|想找|推荐一[个款]).{0,32}(?:别发?广告|不要广告|无广告|不带广告|拒绝广告|别推广)|'
    r'(?:有人|别人|骗子|收到|群里).{0,16}(?:发|私聊|私信|广告|说|骗)|我被私聊|原文是|'
    r'举报|别信|勿信|不要相信|不要参与|诈骗(?:吗|么|示例)|是不是(?:骗子|骗局|诈骗)|'
    r'真假|真的假的|避雷|靠谱吗|广告样本|反诈|我(?:买过|用过|试过|之前买|刚买|上次买)|'
    r'\b(?:is this a scam|scam warning|do not trust|reported spam)\b', re.I)
_PITCH = re.compile(r'高薪|日结|佣金|赚钱|保本|高收益|理财|副业|兼职|返利|躺赚|代理节点|机场|套餐|招聘|稳赚|福利|代充|接单')
_ENTRY = re.compile(r'(?:点|看|见|查|进|在|详情|戳|移步).{0,6}(?:主页|简介|头像|签名|个人页)|(?:主页|简介|头像).{0,6}(?:入口|链接|联系|有群|领取)')
_BILLING = re.compile(r'(?:月付|年付|每月|每年|仅需|低至|价格|只要)\s*[￥¥$]?\s*\d')
_RETURN = re.compile(r'保本|高收益|高薪|日结|躺赚|返利|稳赚|日入|日赚')
_SUFFIX = re.compile(r'(?<!\d)\d{1,8}[\W_]*$')
_DEST = re.compile(r'@[a-z0-9_]{4,32}|(?:https?://|t\.me/)[^\s，。]+', re.I)

# Only the matching descriptor is supplied to a model. Never serialize the
# sender's free-form name, handle, links or ID as part of a classification.
_NAME_DESCRIPTOR = re.compile(r"(?:软萌|清纯)(?:甜心|甜妹)")
_AVAILABILITY = re.compile(r"(?:(?:当前|现在|今天|今晚)(?:有空|空闲|可约)|随时可约)")
NICKNAME_CASE = "nickname_availability"
# A finite descriptor, never arbitrary profile text. Require a seller identity
# AND a matching standalone offer. Neither may supply words for the other.
_PHONE_NAME = re.compile(
    rf"(?:正品|全新|免税|原装|国行)(?:(?:苹果|水果|iphone|华为|三星|小米)(?:{_PHONE_MODEL})?手机|(?:苹果|水果|iphone){_PHONE_MODEL}|(?:苹果|水果)机)"
    r"(?:全系|批发|专卖|直销|一手货源|一手(?=$|点我|看我|私聊|批发|直供))"
)
_PHONE_LINE = re.compile(
    rf"(?:免税(?:苹果|水果|iphone)?{_PHONE_MODEL}[一二三四五六七八九1-9][折哲]|"
    rf"(?:苹果|水果|iphone)?折叠屏(?:只要|仅需|低至){_DISCOUNT}|"
    rf"(?:苹果|水果|iphone)?{_PHONE_MODEL}(?:只要|仅需|低至)(?:[1-9][0-9]?k|[1-9][0-9]{{2,4}}元)|"
    r"(?:诚寻|寻|诚招)(?:手机店|手机商家)(?:合作|代理))"
)
_ADULT_NAME = re.compile(r"(?:裸聊|裸陪)(?:只要|仅需)?[0-9]{1,5}(?:元|块)?(?![0-9])")
_COURSE_LINE = re.compile(r"(?:楚楚动人|甜美|清纯|在线|直播|喷)?(?:1[对v]1|一对一)网课(?:仅需|只要)?[0-9]{1,6}(?:元|块)")
PAIRED_OFFERS = {"手机全系销售": (_PHONE_LINE, _PHONE_NAME), "裸聊报价": (_COURSE_LINE, _ADULT_NAME)}


def offer_body(text):
    if not 5 <= len(text) <= 48 or re.search(r"""[\r\n/<>?❓❔⁉"'‘’“”「」『』《》⚠🚫\x60]""", normalize(text)):
        return ""
    return compact(simplify(text))


def offer_candidates(text):
    if not 5 <= len(text) <= 48 or not re.search(r"[税稅价價折寻尋招要需至课課]",text):
        return ()
    body=offer_body(text)
    return tuple((hint,name) for hint,(line,name) in PAIRED_OFFERS.items() if line.fullmatch(body))


def valid_pair(text, hint):
    if hint in PAIRED_OFFERS:
        return bool(PAIRED_OFFERS[hint][0].fullmatch(offer_body(text)))
    return bool(availability(text) and _NAME_DESCRIPTOR.fullmatch(hint))


def availability(text):
    return (0 < len(text) <= 32 and not re.search(r"""[\r\n/<>?？❓❔⁉"'‘’“”「」『』《》]""", normalize(text))
            and bool(_AVAILABILITY.fullmatch(compact(simplify(text)))))


def nickname_hint(message):
    text=message.get("text") or ""
    available=availability(text)
    pairs=() if available else offer_candidates(text)
    if not available and not pairs:
        return ""
    if (quoted_or_code(message)
            or any(message.get(k) for k in ("forward_origin","forward_from","forward_from_chat","forward_date",
                "via_bot","is_automatic_forward","sender_chat","media_group_id","reply_markup","photo","video","document"))
            or any(e.get("type") in ("bot_command","text_link","text_mention","url","mention")
                   for _,e in _entities(message))):
        return ""
    sender=message.get("from") or {}
    if not sender.get("id") or sender.get("is_bot"):
        return ""
    name=compact(simplify("".join(str(sender.get(k) or "")[:80] for k in ("first_name","last_name"))))
    if _REPORT.search(name) or _WARNING.search(name) or re.search(r"警示|提醒|不是|请勿|勿扰|防骗|别买|小心|曝光|举报|禁止|抵制|拒绝|打假|诈骗|骗子",name):
        return ""
    if available:
        # Discard inserted measurements, never send them or the surrounding name.
        name=re.sub(r"((?:清纯|软萌))[2-4]\d[a-h](?=甜心|甜妹)",r"\1",name)
        match=_NAME_DESCRIPTOR.search(name)
        return match[0] if match else ""
    return next((hint for hint,pattern in pairs if pattern.search(name)),"")


def burst_key(text):
    """One-way grouping key for penalties only. Never use it to decide deletion."""
    body = _DEST.sub(' ', normalize(text))
    body = compact(_SUFFIX.sub('', body))
    return hashlib.sha256(body.encode()).hexdigest() if len(body) >= 6 else ''


def protected_context(message, text):
    return bool(quoted_or_code(message) or _REPORT.search(text) or re.search(r'[“”‘’「」『』]',text))


@lru_cache(maxsize=128)
def _compile(pattern):
    # Deliberately small regex subset: no groups, alternation, backreferences,
    # unbounded quantifiers or nested quantifiers. At most two bounded gaps.
    if (not isinstance(pattern,str) or not 2<=len(pattern)<=80 or any(c in pattern for c in '*+()|')
            or re.search(r"\\(?:[1-9]|g|k)",pattern) or '?' in pattern):
        raise ValueError('unsafe_local_pattern')
    bounds=re.findall(r'\{(\d+)(?:,(\d+))?\}',pattern)
    if len(bounds)>2 or any(int(a)>16 or b and (int(b)>16 or int(b)<int(a)) for a,b in bounds):
        raise ValueError('unsafe_local_pattern')
    if '{' in re.sub(r'\{\d+(?:,\d+)?\}','',pattern):
        raise ValueError('unsafe_local_pattern')
    try:
        return re.compile(pattern,re.I)
    except re.error:
        raise ValueError('invalid_local_pattern') from None


def compile_patterns(patterns):
    if not isinstance(patterns,list) or len(patterns)>20:
        raise ValueError('invalid_local_patterns')
    return tuple(_compile(p) for p in patterns)


def external_post(message):
    """Only Telegram-supplied channel post IDs. Never infer a target from a title or quote."""
    external=message.get("external_reply") or {}
    origin=external.get("origin") or {}
    if origin.get("type")!="channel":
        return None
    chat=origin.get("chat") or {}
    channel,post=chat.get("id"),origin.get("message_id")
    actual=external.get("chat",chat) or {}
    if (chat.get("type")!="channel" or type(channel) is not int or channel>=0
            or channel==message["chat"]["id"] or type(post) is not int or post<=0
            or actual.get("type")!="channel" or actual.get("id")!=channel
            or external.get("message_id",post)!=post):
        return None
    return channel,post


def prepare(message, limit=800, *, fingerprint_only=False):
    original=str(message.get('text') or message.get('caption') or '')[:4096]
    buttons=[b for row in (message.get('reply_markup') or {}).get('inline_keyboard',[])[:20]
             for b in row[:8] if isinstance(b,dict)]
    text=normalize('\n'.join([original]+[str(b.get('text') or '')[:80] for b in buttons]))
    domains=extract_domains(message)+obfuscated_domains(text)
    domains += [normalize_domain(b.get('url','')) for b in buttons if b.get('url')]
    domains += [normalize_domain(e.get('url','')) for _,e in _entities(message) if e.get('url')]
    mentions=_MENTION.findall(text)
    targets=sorted(set(d for d in domains if d) | {m.lower() for m in mentions})[:40]
    photo=(message.get('photo') or [{}])[-1]
    document=message.get('document') or {}
    if not photo and document.get('mime_type') in ('image/jpeg','image/png','image/webp') and int(document.get('file_size') or 0)<=3_000_000:
        photo=document
    photo_id=photo.get('file_unique_id') or photo.get('file_id') or ''
    body={'text':text,'targets':targets,'image':photo_id,'forward':bool(message.get('forward_origin') or message.get('forward_from'))}
    # No phone number, vCard, contact ID or display name in the item. Bind
    # corrections to the specific ad title, never to all textless updates.
    card=message.get("contact")
    card_rule=contact_pitch(message) if card else None
    if card:
        body["contact"]=[card_rule,normalize(card["first_name"]),normalize(card.get("last_name") or "")] if card_rule else True
    nickname=nickname_hint(message)
    if nickname:
        # Isolate reviews, edited versions, corrections and cache entries by
        # sender and descriptor. Existing unqualified fingerprints stay stable.
        body["nickname_context"]=[message["from"]["id"],nickname]
    # A changed destination on the same host invalidates queued actions and cached verdicts.
    # Only the final digest is stored, never the private query string or URL here.
    links = [b["url"] for b in buttons if b.get("url")]
    links.extend(e["url"] for _, e in _entities(message) if e.get("url"))
    if links:
        body["destinations"] = links
    # A formatting-only edit can turn a pitch into a quoted report. Invalidate
    # old results without recording another member's text or changing plain IDs.
    if quoted_or_code(message):
        body['quoted']=True
    if post:=external_post(message):
        # Bind edits and corrections to one destination. Only the digest survives.
        body["external_post"]=[*post,message.get("message_thread_id",0)]
    if message.get('media_group_id'):
        body['album']=True
    if any(message.get(k) for k in ('forward_from_chat','forward_date','is_automatic_forward','via_bot')):
        body['forward']=True
    if any(e.get('type')=='text_mention' for _,e in _entities(message)):
        body['mention']=True
    video=message.get('video')
    if video:
        body['video']=video.get('file_unique_id') or video.get('file_id')
    fingerprint=hashlib.sha256(json.dumps(body,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    if fingerprint_only:
        return fingerprint
    raw_urls=[m[0] for m in _LINK.finditer(text)]
    raw_urls += [e.get('url','') for _,e in _entities(message) if e.get('url')]
    raw_urls += [b.get('url','') for b in buttons if b.get('url')]
    urls=[]
    for value in raw_urls[:40]:
        try:
            parsed=urlsplit(value if '://' in value else 'https://'+value)
            host=normalize_domain(value)
            if host and parsed.scheme in ('http','https'):
                urls.append(urlunsplit((parsed.scheme,host,parsed.path[:256],'','')))
        except ValueError:
            pass
    projected=project_text(text,limit)
    return {'cid':message['chat']['id'],'mid':message['message_id'],'uid':message['from']['id'],
            'version':fingerprint,'fingerprint':fingerprint,'text':projected,'local_text':text,
            'nickname_hint':nickname,'contact_rule':card_rule,
            'targets':targets,'urls':sorted(set(urls))[:20],'photo_id':photo.get('file_id'),'image_id':photo_id,
            'image_id_hash':hashlib.sha256(photo_id.encode()).hexdigest() if photo_id else '',
            'forwarded':body['forward'],'has_contact':bool(mentions or domains or any(e.get('type') in ('text_link','text_mention') for _,e in _entities(message))),
            # Preserve the quote/reply veto locally without copying another user's message.
            'message':{'text':original,'caption':message.get('caption',''),'entities':message.get('entities',[]),
                       'quote':body.get('quoted',False),'forward_origin':body['forward'],
                       'media_group_id':body.get('album',False),
                       'caption_entities':message.get('caption_entities',[]),'reply_markup':message.get('reply_markup',{})}}


def project_text(text, limit):
    """Mask sensitive fields before truncation, including in flood review samples."""
    projected=re.sub(r'https?://[^\s<>]+',lambda m:'[link:'+normalize_domain(m[0])+']',text,flags=re.I)
    projected=_MENTION.sub('@contact',projected)
    projected=re.sub(r'(?<!\w)\+?\d[\d -]{7,}\d(?!\w)','[phone]',projected)
    projected=re.sub(r'(?<![a-zA-Z0-9_-])[A-Za-z0-9_-]{32,}(?![a-zA-Z0-9_-])','[identifier]',projected)
    if len(projected)>limit:
        projected=projected[:limit//2]+' … '+projected[-limit//2:]
    return projected


def normalize_domain(value):
    from ..moderation import normalize_domain as domain
    return domain(value)


def inviting_question(text):
    """A hook followed by the author's own invitation. Still requires independent review."""
    head,sep,tail=normalize(text).partition("?")
    return bool(sep and len(compact(head)) >= 3 and "?" not in tail
                and re.match(r"^(?:来问|来找|找我|联系我|私聊我|私信我|扫码|加我|戳我|咨询我|立即下单|点我)",tail.strip())
                and not re.search(r"哪里|谁能|哪家|有人|请教|求助|哪款|哪个|能不能|还是|是否|靠谱吗",head)
                and not re.search(r"来问(?:下|一下|各位|大家|群友)|哪款|哪个|怎么|请教|[吗么呢]$",tail))


def offer_intent(text):
    """Paired clues prioritize live classification only, never local proof or a strike."""
    if len(text)>240:
        return False
    line=compact(text)
    return bool(
        service_invitation(line)
        or re.search(r"找我|联系我|我接单|找我约|预约我",line)
        and re.search(r"[零一二两三四五六七八九十百千万0-9]{1,8}(?:元|块)钱?起",line)
        or re.search(r"出售|售卖|转让|出货|批发|抛售",line) and re.search(r"大量|低价|现货|保真|长期|特价|优惠",line)
        or re.search(r"教|带你|培训|指导",line) and re.search(r"包回收|保底|高价收|包变现|保证收益",line)
        or re.search(r"下单|订购|拿货|购买",line) and re.search(r"来问|找我|联系我|私信|戳我|咨询我",line)
        or re.search(r"有货|现货|到货|拿货",line) and re.search(r"线下验|面交|约线下|到店验|当面交易",line))


def signals(item, config, black=(), white=()):
    text=aliases().rewrite(join_short_gaps(simplify(item.get('local_text') or item['text'])))
    mode=config.get('ad_mode','enhanced')
    live_caption=config.get("management_mode")=="live" and bool((item["message"].get("caption") or "").strip())
    full=(mode=='full' and (bool((item['message'].get('text') or '').strip()) or live_caption)
          and not command_prefix(item["message"], item.get("local_text") or item["text"])
          and (not item.get('photo_id') or live_caption))
    prose=_LINK.sub(' ',text)
    warning=bool(_WARNING.search(prose))
    question=bool(_QUESTION.search(prose) or re.search(r'[?？]',prose))
    protected=protected_context(item['message'], prose)
    contact=item.get('has_contact') or bool(item.get('qr'))
    cta=bool(_CTA.search(prose)); sell=bool(_SELL.search(prose)); price=bool(_PRICE.search(prose))
    price=price or bool(_BILLING.search(prose))
    entry=bool(_ENTRY.search(prose))
    pitch=bool(_PITCH.search(prose))
    benefit=bool(_RETURN.search(prose))
    labels=[]
    if cta: labels.append('solicitation')
    if sell: labels.append('commercial')
    if price: labels.append('price')
    target_domains=[d for d in item['targets'] if not d.startswith('@')]
    def listed(d,values): return any(d==v or d.endswith('.'+v) for v in values)
    if contact and (not target_domains or not all(listed(d,white) for d in target_domains)):
        labels.append('contact')
    if any(listed(d,black) for d in target_domains): labels.append('blacklisted_domain')
    if item.get('qr'): labels.append('qr')
    if any(p.search(text[:512]) for p in compile_patterns(config['local_patterns'])): labels.append('custom_pattern')
    # Local score is a routing hint, never the model's confidence or punishment authority.
    classic=len(labels)>=2 and any(v in labels for v in ('solicitation','commercial','custom_pattern','blacklisted_domain'))
    combination=item.get('contact_rule') or promotion_detect(item['message'], include_review=True)
    job_review=combination == "piecework_review"
    known=bool(combination) and not job_review
    if not known and config.get("unified_enabled") and contact:
        # Accept one trailing contact only after an independently complete short pitch.
        from ..promotion import video_pitch
        raw = item["message"].get("text") or item["message"].get("caption") or ""
        parts = raw.rsplit(None, 1)
        if len(parts) == 2 and (_LINK.fullmatch(parts[1]) or _MENTION.fullmatch(parts[1])):
            known = bool(video_pitch({**item["message"], "text": parts[0]}))
    if not known and item.get('media_text'):
        media_rule=promotion_detect({'text':item['media_text']}, has_contact=contact)
        if media_rule:
            combination,known,job_review=media_rule,True,False
    direct=bool(known or cta and _OFFER.search(prose) and (price or contact))
    if entry: labels.append('profile')
    if benefit: labels.append('benefit')
    if pitch: labels.append('offer')
    if known: labels.append('combination')
    if combination in ("phone_sale", "daily_bait") or item.get("contact_rule"):
        labels.extend((combination,"commercial"))
    if combination == "invoice_service":
        labels.extend(("invoice_service", "commercial"))
        # invoice_pitch already rejects wrapped quotations, replies and questions.
        # Only ignore punctuation inside a verified standalone body, never metadata.
        if not item["message"].get("reply_markup") and not item.get("media_text"):
            protected = bool(quoted_or_code(item["message"]) or _REPORT.search(prose))
            question = False
    if combination in ("piecework", "income_recruitment") or job_review:
        labels.append("piecework" if job_review else combination)
        # Only these complete pitches can use an internal rhetorical question.
        # Never waive a quote, explicit report, warning or a question in a button.
        if known and not item['message'].get('reply_markup') and not item.get("media_text"):
            question=False
        if "solicitation" not in labels:
            labels.append("solicitation")
    score=min(100, 30*sell + 30*cta + 35*entry + 20*price + 20*benefit +
              15*pitch + 15*('contact' in labels) + 40*('custom_pattern' in labels)
              + 40*('blacklisted_domain' in labels) + 80*known + 65*job_review)
    expanded=bool(job_review or (entry and (pitch or benefit or sell or price)) or
                  (benefit and (cta or contact)) or (pitch and cta and price))
    risk=bool(item.get('recent_risk') and (cta or entry or sell or benefit or 'custom_pattern' in labels))
    if risk: score=min(100, score+25)
    strong=direct or classic or expanded
    if warning and not (re.search(r'谨防(?:假冒|仿冒|冒充|假货)',prose) and cta and (contact or price) and (sell or benefit)):
        protected=True
    if question or (_TECH.search(prose) and re.search(r'排查|问题|故障|测评|体验|评测|教程|配置|求推荐|有没有|交流',prose)):
        protected=True
    if item.get('low_ocr') or item.get('unsafe_media'): protected=True
    ambiguous=protected or warning or question
    local_ad=direct and not ambiguous
    suspect=classic or direct
    if mode=='balanced':
        suspect=suspect or expanded and score>=max(75,config.get('review_score',60))
    if mode in ('enhanced','full'):
        suspect=suspect or (expanded or risk) and score>=config.get('review_score',60)
    if item.get("nickname_hint") and not ambiguous:
        labels.append(NICKNAME_CASE)
        if item["nickname_hint"] in PAIRED_OFFERS and config["local_enabled"] and config["decision_mode"]!="conservative":
            # Keep names out of general strike, history and fuzzy matching paths.
            labels.append("paired_offer")
            local_ad=True
        score=max(score,75)
        suspect=suspect or mode=="full" or (mode in ("balanced","enhanced") and score>=config.get("review_score",60))
    # Route the offer, but do not grant local deletion, a strike, or a
    # cross-message cleanup. The independent model policy still decides.
    if (not suspect and not strong and not ambiguous and not item.get('forwarded')
            and not item.get('photo_id') and not item['message'].get('media_group_id')
            and mode in ('balanced','enhanced') and implicit_offer(item['message'])):
        labels.append('implicit_offer')
        score=max(score,75)
        suspect=score>=config.get('review_score',60)
    if question and not cta and not entry and not direct and not (sell and contact):
        suspect=False
    if (deep.proactive(config) and mode in ("enhanced","full") and not suspect and not ambiguous and not item.get("forwarded")
            and not quoted_or_code(item["message"]) and not item.get("photo_id")
            and not command_prefix(item["message"], item.get("local_text") or item["text"])
            and offer_intent(prose)):
        labels.append("offer_intent")
        suspect=True
    # Without model access or review the ambiguous case still cannot be auto-penalised.
    review=bool(ambiguous and suspect)
    if review and not config.get('second_review',True):
        suspect=False
    full_only=bool(full and not suspect and not local_ad and (not item.get('photo_id') or live_caption))
    suspect=bool(suspect or full_only)
    return {'normal':not suspect and not local_ad and not item.get('photo_id'),
            'signals':labels,'suspect':suspect,'local_ad':local_ad,'protected':protected,
            'review':review,'strong':strong,'score':score,'risk':risk,'classic':classic,
            'memory_evidence':bool((entry or cta) and (pitch or sell or benefit or price)),
            'full_only':full_only,
            'window_only':bool(expanded and entry and not (classic or direct or cta or price or risk)
                               and not re.search(r'高薪|稳赚|保本|日入|日赚',prose))}


def remembered(item, memories):
    for memory in memories:
        if item.get('image_id_hash') and item['image_id_hash']==memory.get('image_id_hash'):
            return memory
        if memory['fingerprint']==item['fingerprint']:
            return memory
        if item.get('image_hash') and item['image_hash']==memory['image_hash']:
            return memory
        # Similarity alone is insufficient: require the same nonempty targets.
        targets=json.loads(memory['domains'])
        if not item['targets'] or targets!=item['targets']:
            continue
        a,b=compact(item['text']),compact(memory['text'])
        if min(len(a),len(b))>=16 and SequenceMatcher(None,a[:1600],b[:1600],autojunk=False).ratio()>=0.94:
            return memory
        if item.get('perceptual') and memory['perceptual'] and len(a)>=8 and a==b:
            if (int(item['perceptual'],16)^int(memory['perceptual'],16)).bit_count()<=3:
                return memory
    return None
