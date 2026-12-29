"""Conservative local gates and privacy projection; no network access."""
import hashlib
import json
import re
from urllib.parse import urlsplit, urlunsplit
from difflib import SequenceMatcher
from functools import lru_cache

from ..moderation import normalize, compact, extract_domains, obfuscated_domains, _MENTION, _entities, _LINK
from ..promotion import detect as promotion_detect, quoted_or_reply
from ..variants import aliases, simplify, join_short_gaps

_CTA = re.compile(r"私聊|私信|加我|加群|进群|入群|扫码|联系(?:我|客服)|立即(?:购买|下单)|领取|欢迎订阅|加入.{0,8}群|\b(?:dm me|pm me|buy now|join us|contact me)\b", re.I)
_SELL = re.compile(r"出售|售卖|另售|接单|代购|购买|下单|折扣|优惠|现货|订阅套餐|低价|促销|特价|出租|租赁|包赢|稳赚|日赚|返佣|兼职|裸聊|上门服务|\b(?:sale|discount|selling|offer)\b",re.I)
_PRICE = re.compile(r"(?:\d{1,7}(?:\.\d{1,4})?\s*(?:元|块|usdt|trx|cny|usd|月付|年付)|\$\s*\d{1,7})",re.I)
_QUESTION = re.compile(r"如何|怎么|为什么|求助|报错|请问|有没有人遇到|配置教程|源码分析|技术讨论|文档说明|\b(?:how to|error|help with|documentation)\b",re.I)
_WARNING = re.compile(r"警惕|谨防|反诈|骗局|不要相信|不要参与|诈骗示例|广告样本|风险提示|举报此|\b(?:scam warning|beware|do not trust)\b",re.I)
_TECH = re.compile(r"vpn|openwrt|github|vps|ollama|ai\b|软路由|代理|机场|节点|docker|debian|linux",re.I)
_OFFER = re.compile(r"出售|售卖|另售|接单|现货|欢迎订阅|限时促销|出租|租赁|\b(?:for sale|selling|buy now)\b",re.I)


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
            'targets':targets,'urls':sorted(set(urls))[:20],'photo_id':photo.get('file_id'),'image_id':photo_id,
            'image_id_hash':hashlib.sha256(photo_id.encode()).hexdigest() if photo_id else '',
            'forwarded':body['forward'],'has_contact':bool(mentions or domains or any(e.get('type') in ('text_link','text_mention') for _,e in _entities(message))),
            # Preserve the quote/reply veto locally without copying another user's message.
            'message':{'text':original,'caption':message.get('caption',''),'entities':message.get('entities',[]),
                       'quote':quoted_or_reply(message),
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


def signals(item, config, black=(), white=()):
    text=aliases().rewrite(join_short_gaps(simplify(item.get('local_text') or item['text'])))
    if _WARNING.search(text):
        return {'normal':True,'signals':[],'local_ad':False}
    contact=item.get('has_contact') or bool(item.get('qr'))
    cta=bool(_CTA.search(text)); sell=bool(_SELL.search(text)); price=bool(_PRICE.search(text))
    if _QUESTION.search(text) and not cta and not (bool(_OFFER.search(text)) and contact):
        return {'normal':True,'signals':[],'local_ad':False}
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
    # A URL, forwarding origin, sport or tech term alone does not reach this gate.
    suspect=len(labels)>=2 and any(v in labels for v in ('solicitation','commercial','custom_pattern','blacklisted_domain'))
    known_combination=bool(promotion_detect(item['message']))
    local_ad=not _QUESTION.search(text) and (known_combination or cta and bool(_OFFER.search(text)) and (price or contact))
    suspect=suspect or known_combination
    return {'normal':not suspect and not local_ad and not item.get('photo_id'),'signals':labels,'suspect':suspect,'local_ad':local_ad}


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
