"""Bounded workers classify; only the existing polling thread can moderate."""
import re
import hashlib
import json
import logging
import time
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor, Future
from queue import Queue, Empty, Full

from ..api import TelegramAPIError
from .. import ad_copy, posters, video_ads
from ..flood_penalty import COPY_RULES
from ..i18n import msg as _ui
from .config import AIConfig
from .store import HISTORY_SETTINGS, Repository, REPEAT_SETTINGS
from .assistant import Assistant, FEATURES
from . import dialogue, ollama, history, deep
from . import rules, providers, images, sweeps, unified, independent

LOG=logging.getLogger('groupguard.ai')
REASON=_ui('AI 广告识别')
RESTRICTED={key:False for key in ('can_send_messages','can_send_audios','can_send_documents','can_send_photos',
    'can_send_videos','can_send_video_notes','can_send_voice_notes','can_send_polls','can_send_other_messages','can_add_web_page_previews')}


def uncertain(reason):
    return {'label':'uncertain','confidence':0.,'category':'other','intent':'none','reason':reason}


class Controller:
    def __init__(self,bot,config=None,classifier=None,image_reader=None):
        self.bot=bot; self.repo=Repository(bot.store)
        self.config=config if config is not None else AIConfig.load()
        self.classifier=classifier or providers.classify
        self.image_reader=image_reader or images.inspect
        self.executor=None; self.image_executor=None; self.video_executor=None; self.flights={}; self.waiting=[]
        self.unified=unified.Unified(self)
        self.verdicts=deque()
        self.controls=Queue(maxsize=64); self.closed=False; self.cooldown={}
        self.last_prune=0; self.server=None
        self.recent=deep.Recent()
        self.trace=deep.Diagnostics()
        self.next_expiry=0
        self.sweeps=sweeps.Sweeps(self)
        self.history=history.History(self)
        self.independent=independent.Independent(self)
        self.verifier=providers.verify
        self.assistant=Assistant(self)

    def _pool(self):
        if self.executor is None:
            workers=max([p.concurrency for p in self.config.profiles.values()]+[1])
            self.executor=ThreadPoolExecutor(max_workers=min(workers,8),thread_name_prefix='groupguard-ai')
        return self.executor

    def _image_pool(self):
        if self.image_executor is None:
            self.image_executor=ThreadPoolExecutor(max_workers=1,thread_name_prefix='groupguard-ai-image')
        return self.image_executor

    @property
    def active(self):
        return bool(self.flights or self.waiting or self.verdicts or self.sweeps.ready() or self.history.ready()
                    or not self.controls.empty()
                    or self.repo.db.execute("SELECT 1 FROM ai_cases WHERE stage IN ('delete_wait','mute_wait') LIMIT 1").fetchone())

    def _member(self,cid,uid):
        person=self.bot.api.call('getChatMember',chat_id=cid,user_id=uid)
        return person if (isinstance(person,dict) and person.get('status') in ('member','restricted')
                          and person.get('is_member') is not False and not (person.get('user') or {}).get('is_bot')) else None

    def removed(self, cid, ids):
        """Retire pending classifications and unexecuted strikes owned by another rule."""
        self.assistant.forget(cid, ids)
        for mid in ids:
            self.trace.mark({"cid":cid,"mid":mid},"deleted")
        marks = ",".join("?" for _ in ids)
        with self.repo.transaction():
            self.repo.db.execute(f"DELETE FROM ai_seen WHERE chat_id=? AND message_id IN ({marks})", (cid,*ids))
            self.repo.db.execute(
                "UPDATE ai_cases SET stage='none',status='cancelled',strike=0 "
                f"WHERE chat_id=? AND message_id IN ({marks}) AND stage IN ('delete_wait','verify_wait')", (cid,*ids))

    def ingest(self,message,eligible=True, *, is_edit=False, prepared=None):
        if self.closed or message.get('sender_chat') or (message.get('from') or {}).get('is_bot'):
            return
        cid=message['chat']['id']; uid=(message.get('from') or {}).get('id')
        if not uid or uid==self.bot.bot_id or not message.get('message_id') or not self.bot.access.allowed(cid):
            return
        config=self.repo.config(cid)
        config=unified.screening(config)
        if is_edit:
            self.assistant.forget(cid, [message['message_id']])
        job=self.bot.cross_guard.poster_jobs.get((cid,message['message_id']))
        if job and job.get('claimed'):
            job=None
        settings=None
        group_job=None
        if eligible and (not is_edit or config['ad_edits'] and message.get('edit_date')) and (message.get('photo') or message.get('document') or message.get('video')):
            settings=self.unified.settings(cid)
            group_job=self.bot.group_ads.image_job(message, settings)
        if not config['enabled'] and not job and not group_job:
            return
        if not eligible:
            # A blocked edit also invalidates any classification of the old
            # text when the original rule could not confirm deletion.
            self.repo.db.execute("DELETE FROM ai_seen WHERE chat_id=? AND message_id=? AND NOT EXISTS "
                                 "(SELECT 1 FROM ai_cases WHERE chat_id=? AND message_id=? AND stage='mute_wait')",
                                 (cid,message['message_id'],cid,message['message_id']))
            return  # The original handler invalidates removed messages.
        item=prepared or rules.prepare(message,config['content_chars'])
        if ollama.SECRET.search(item['local_text']):
            item['text']='[private]'
            item['urls']=[]
        settings=settings or self.unified.settings(cid)
        item['observing']=settings['observe_only']
        item['thread']=message.get('message_thread_id',0)
        item['received']=int(time.time())
        if config['enabled'] and is_edit:
            # A dismissed catch-up finding only referred to the old text.
            self.repo.db.execute("UPDATE ai_cases SET status='cancelled' WHERE chat_id=? AND message_id=? "
                                 "AND source='sweep' AND status IN ('needs_review','corrected','missing_permissions') "
                                 "AND stage='none' AND version<>?", (cid,item['mid'],item['version']))
            self.repo.db.execute("UPDATE ai_cases SET stage='none',status='cancelled',strike=0 "
                                 "WHERE chat_id=? AND message_id=? AND stage IN ('delete_wait','verify_wait') AND version<>?",
                                 (cid,item['mid'],item['version']))
        if config['enabled']:
            self.repo.seen(cid,item['mid'],uid,item['version'])
        if is_edit and not config['ad_edits']:
            if not job:
                return
            config={**config,'enabled':False}
        if self.repo.has(cid,'user_white',uid):
            self.trace.mark(item,'white')
            return
        previous=self.repo.db.execute("SELECT * FROM ai_cases WHERE chat_id=? AND message_id=?",(cid,item['mid'])).fetchone()
        if previous and (previous['version']==item['version'] or previous['strike'] or previous['stage']!='none'):
            return
        item['revision']=config['revision']; item['expires']=time.monotonic()+120
        timestamp=message.get('edit_date') or message.get('date')
        if independent.repeat_active(config) and not item["observing"]:
            sent = message.get("date",item["received"])
            if type(sent) is int and sent > 0:
                item["repeat_sent"]=min(sent,item["received"])
        if type(timestamp) is int and int(time.time())-timestamp>600:
            return self._unavailable(item,'message_too_old')
        if self.repo.has(cid,'normal_fingerprint',item['fingerprint']):
            self.trace.mark(item,'white')
            return
        if config['enabled']:
            self.bot.store.stat(cid,'guard_checked')
            if message.get("external_reply") and self.sweeps.channel_replies(item,message,config):
                return
            if config['local_enabled']:
                item['exact_memory']=self.repo.exact_memory(cid,item['fingerprint'])
            if config['risk_enabled'] and config['ad_mode'] in ('enhanced','full'):
                item['recent_risk']=self.repo.recent_risk(cid,uid)
        gate=item.pop("guard_gate",None)
        if not gate or item.get('recent_risk'):
            gate=self._signals(item,config)
        if item.get("unified"):
            if item.get("recent_risk"):
                gate=unified.review_gate(item,gate,config)
            self.bot.store.stat(cid,"guard_unified")
            if item["origins"]:
                self.bot.store.stat(cid,"guard_disputed")
            self.unified.remember(item,message,config,gate)
        if gate['risk'] and config['enabled']:
            self.bot.store.stat(cid,'guard_risk')
        if (gate['window_only'] and not item.get('unified') and not item.get('exact_memory') and config['ad_mode']!='full'
                and not item.get('photo_id') and not group_job and not job
                and settings['anti_flood'] and settings['rotation_mode'] in ('enforce','mute')
                and self.bot.rotation.has_strong(item) and not deep.proactive(config)):
            # Let the opt-in multi-author rule own its known examples instead of
            # spending a model request and punishing a single ambiguous post.
            return
        if (config['enabled'] and config['semantic_enabled'] and settings['anti_flood'] and not item.get('exact_memory')
                and settings['rotation_mode']!='off' and self.bot.rotation.wants_review(item)):
            item['rotation_review']=True
            if (not deep.proactive(config) and not gate['local_ad'] and not gate['classic']
                    and not gate.get('full_only') and not (item.get('unified') and gate['strong'])):
                # Classify only the flagged text. Do not grant this extra path
                # the independent AI module's single-message punishment rights.
                item['rotation_only']=True
                gate={**gate,'normal':False,'suspect':True}
        if group_job and group_job.get('video'):
            self._queue_video(item, group_job, settings)
            # A cache hit may have removed the post synchronously.
            if self.bot.store.already_removed(cid, item['mid'], uid) or not config['enabled']:
                return
            group_job=None
        if gate.get('full_only') and config['enabled'] and config['semantic_enabled']:
            # Full review is optional. Route cleared messages back to the existing
            # assistant only after a normal result; never forward reply history to the classifier.
            if config['qa'] or config['review'] or config['digest']:
                item['capture'] = ({k:message[k] for k in ('text','chat','from','message_id','is_topic_message',
                                      'message_thread_id','via_bot','external_reply','entities') if k in message},is_edit)
                if message.get('reply_to_message'):
                    item['capture'][0]['reply_to_message']={k:v for k,v in message['reply_to_message'].items()
                        if k in ('from','chat','message_id','message_thread_id','is_topic_message','forward_origin','sender_chat')}
        # An isolated question mark is an unreliable veto: sellers often
        # phrase their offer as a question. Preserve every other context veto.
        if (gate["protected"] and config["sweep_behavior"] and config["sweep_minutes"]
                and self.sweeps.available(cid,config)
                and not item.get("photo_id") and not item["forwarded"] and not item["has_contact"]
                and not message.get("reply_markup") and not message.get("media_group_id")
                and not rules.quoted_or_code(message)
                and (item["local_text"].rstrip().endswith(("?","？"))
                     or deep.proactive(config) and rules.inviting_question(item["local_text"]))
                and independent.borderline(item["local_text"]) and not item.get("exact_memory")):
            live=config["ad_mode"]=="full" or deep.proactive(config) and rules.inviting_question(item["local_text"])
            gate=dict(gate,protected=False,local_ad=False,strong=False,normal=not live,
                      review=False,suspect=live,full_only=live)
        if config["enabled"]:
            self.trace.mark(item,"credentials" if ollama.SECRET.search(item["local_text"]) else
                            "protected" if gate["protected"] else "local")
        if (deep.active(config) and config["enabled"] and config["semantic_enabled"] and config["daily_tokens"]
                and config["context_limit"] and message.get("text") and not gate["protected"]
                and not item.get("nickname_hint") and not item["forwarded"] and not item["has_contact"]
                and not item["targets"] and not message.get("via_bot") and not message.get("reply_to_message")
                and not message["text"].lstrip().startswith("/") and not rules.quoted_or_code(message)
                and self.bot.access.models(cid) and ollama.local(self.config.profiles.get(config["profile"]))
                and not self.bot.store.pending(cid,uid)):
            admins=self.bot._get_admins(cid)
            if admins is not None and uid not in admins:
                snippet=ollama.project(message["text"],40)
                if (snippet and not re.search(r"[@\[\]]|\d{6,}",snippet)
                        and not ollama.UNSAFE.search(message["text"]) and not independent._INSTRUCTION.search(message["text"])):
                    self.recent.remember(item,config,snippet)
                    if gate["suspect"]:
                        item["recent"]=self.recent.prior(item,config)
        if deep.proactive(config) and gate["local_ad"] and not config["local_enabled"] and not item.get("promotion_enforced"):
            gate = dict(gate,local_ad=False,normal=False,suspect=True)
        if (config["enabled"] and config["sweep_minutes"] and not item.get("exact_memory")
                and not gate["suspect"] and not gate["local_ad"] and not gate["protected"]):
            # A Telegram photo is not marked normal until image checks finish.
            # The sweep only receives its visible caption, never the file or OCR.
            self.sweeps.capture({**item,"sweep_signals":gate["signals"]}, message, config)
        elif (config["history_enabled"] and gate["suspect"] and not gate["protected"]
              and not gate["local_ad"] and not item.get("exact_memory")):
            # Keep the original send time for edits, not an extra copy of the message.
            item["history_date"] = message.get("date",item["received"])
        if (gate['normal'] or gate.get('full_only') and not config['semantic_enabled']) and not item.get('exact_memory'):
            if config['enabled']:
                self.bot.store.stat(cid,'guard_passed')
                self.assistant.capture(item,message,config,is_edit)
            return
        # Local group-only inspection already passed the admin-list check.
        # Avoid a network lookup per ordinary photo. Recheck a positive hit
        # individually before storing evidence and again before enforcement.
        if job or config['enabled'] or not group_job:
            try:
                if not self._member(cid,uid): return
            except TelegramAPIError:
                return
        if (job or group_job) and item.get('photo_id'):
            if job:
                job['claimed']=True
            photo=(message.get('photo') or [message.get('document') or {}])[-1]
            if ((photo.get('file_size') or 0)<=3_000_000 and
                    (self.image_reader is not images.inspect or all(images.capabilities().values()))):
                if job:
                    item['poster_job']=job
                    if not self.bot.cross_guard.poster_live(item,settings):
                        item.pop('poster_job')
                if group_job:
                    item['group_job']=group_job
                    if not item.get('poster_job') and not (config['enabled'] and config['images_enabled']):
                        if self.bot.group_ads.cached(item):
                            if self.bot.store.already_removed(cid,item['mid'],uid):
                                return
                            item.pop('group_job')
                if item.get('poster_job') or item.get('group_job'):
                    if (config['enabled'] and config['images_enabled'] and
                            not (config['local_enabled'] and (gate['local_ad'] or
                                 rules.remembered(item,self.repo.candidates(item))))):
                        return self._queue_image(item,config)
                    # Local templates do not opt the chat into AI or external image transfer.
                    self._queue_image({**item,'poster_only':True},config)
                    item.pop('poster_job',None)
                    item.pop('group_job',None)
        if not config['enabled']:
            return
        self._route(item,config,gate)

    def _queue_video(self, item, job, settings):
        guard = self.bot.group_ads
        spec = job['video']
        if guard.trusted(item['cid'], [d for d in item['targets'] if not d.startswith('@')]):
            return
        item = dict(item, group_job=job, poster_only=True)
        if guard.cached(item):
            return
        key = ('video', *guard.cache_key(item))
        if key in self.flights:
            items = self.flights[key]['items']
            if len(items) < 12 and all(i['mid'] != item['mid'] for i in items):
                items.append(item)
            return
        if (sum(f['kind'] == 'video' for f in self.flights.values()) >= 3
                or len(self.flights) + len(self.waiting) >= self.config.queue_size):
            return
        if self.video_executor is None:
            self.video_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='groupguard-video')
        opts = {k: v for k, v in settings.items() if k.startswith('groupad_')}
        future = self.video_executor.submit(video_ads.inspect, spec, opts, self.bot.api.fetch_file, item['expires'])
        self.flights[key] = {'kind': 'video', 'future': future, 'items': [item]}

    def _queue_image(self,item,config):
        poster=bool(item.get('poster_job'))
        local=bool(item.get('group_job') and item.get('poster_only') and not poster)
        ocr=not local or self.unified.settings(item['cid'])['groupad_ocr']
        key=f"image:{item['cid']}:{item['fingerprint']}:{config['revision']}:{poster}:{ocr}"
        if key in self.flights:
            items=self.flights[key]['items']
            if len(items)<100 and not any(i['mid']==item['mid'] and i.get('group_job') is item.get('group_job') for i in items):
                items.append(item)
            return
        if local and sum(f['kind']=='image' for f in self.flights.values())>=8:
            return
        if len(self.flights)+len(self.waiting)>=self.config.queue_size:
            return self._unavailable(item,'queue_full')
        future=self._image_pool().submit(self._inspect,item['photo_id'],poster,ocr)
        self.flights[key]={'kind':'image','future':future,'items':[item],'ocr':ocr}

    def share_ocr(self, context):
        # The independent keyword filter still runs its own policy on the
        # polling thread. Only share the expensive photo read and OCR pass.
        for flight in self.flights.values():
            if flight.get('ocr'):
                for item in flight['items']:
                    if (item.get('group_job') and item['cid']==context['chat_id']
                            and item['mid']==context['message_id'] and item['uid']==context['user_id']):
                        item['keyword_context']=context
                        return True
        return False

    def _signals(self,item,config):
        cid=item['cid']
        return rules.signals(item,config,self.repo.listed(cid,'domain_black'),self.repo.listed(cid,'domain_white'))

    def _route(self,item,config,gate=None):
        gate=gate or self._signals(item,config)
        if self.repo.has(item['cid'],'normal_fingerprint',item['fingerprint']):
            return
        memory_id=item.get('exact_memory')
        if not memory_id and config['local_enabled'] and (item['targets'] or item.get('image_id_hash')):
            memory=rules.remembered(item,self.repo.candidates(item))
            memory_id=memory['id'] if memory else None
        item['gate']=gate
        if gate['normal'] and not memory_id:
            return
        # Native contacts have no text suitable for semantic review. Only a
        # local hit can proceed, and the case stores a fixed category summary.
        card=item.get("contact_rule")
        local=gate["local_ad"] and (config["local_enabled"] or item.get("promotion_enforced"))
        if card:
            if gate["protected"] or not local:
                return
            summary={"card_counterfeit":"仿钞过机招揽", "card_gambling":"注册或充值赠送彩金"}
            item={**item,"text":"[名片] "+summary.get(card,"明确推广组合")}
        if not gate['protected'] and (memory_id or local):
            if memory_id: item={**item,'memory_id':memory_id}
            verdict={'label':'ad','confidence':1.,'category':'commercial','intent':'sell',
                     'reason':'administrator_confirmed_memory' if memory_id else 'multiple_local_promotion_signals'}
            if not memory_id and "paired_offer" in gate["signals"]:
                verdict.update(category="adult" if item["nickname_hint"]=="裸聊报价" else "sales")
            if not memory_id and card:
                verdict.update(category="gambling" if card=="card_gambling" else "commercial",reason=card)
            if not memory_id and "daily_bait" in gate["signals"]:
                verdict.update(category="job",intent="redirect",reason="daily_bait")
            if not memory_id and "phone_sale" in gate["signals"]:
                verdict.update(reason="phone_sale")
            if not memory_id and "invoice_service" in gate["signals"]:
                verdict.update(reason="invoice_service")
            if not memory_id and "piecework" in gate["signals"]:
                verdict.update(category="job",intent="redirect",reason="piecework_recruitment")
            if not memory_id and "income_recruitment" in gate["signals"]:
                verdict.update(category="job",intent="redirect",reason="income_recruitment")
            self._verdict(item,verdict,'memory' if memory_id else 'local')
            return
        if item.get('photo_id') and config['images_enabled'] and not item.get('image_hash'):
            return self._queue_image(item,config)
        if gate['review'] and (not gate['suspect'] or not config['semantic_enabled'] and not item.get('jpeg')):
            return self._unavailable(item,'context_requires_review')
        if not gate.get('suspect'):
            return
        if item.get("photo_id"):
            self.sweeps.forget(item["cid"], [item["mid"]])
        if not config['semantic_enabled'] and not (item.get('image_hash') and config['images_enabled'] and item.get('jpeg')):
            if item.get("unified") and gate["strong"]:
                return self._unavailable(item,'semantic_disabled')
            return
        if ollama.SECRET.search(item['local_text']):
            self.bot.store.stat(item['cid'],'guard_deferred')
            return
        if not self.bot.access.models(item['cid']):
            return self._unavailable(item,'model_access_denied')
        profile=self.config.profiles.get(config['profile'])
        if profile is None or self.config.error:
            return self._unavailable(item,'model_profile_unconfigured')
        if config["management_mode"]=="live" and gate.get("full_only") and not ollama.local(profile):
            return self._unavailable(item,"local_model_required")
        if profile.provider!='ollama' and not profile.key:
            return self._unavailable(item,'model_key_unconfigured')
        if item.get('image_hash') and not profile.vision_model:
            # Local QR/OCR remains available even without a vision model.
            item.pop('jpeg',None)
        if not config['semantic_enabled'] and not item.get('jpeg'):
            return self._unavailable(item,'vision_model_unconfigured')
        system=providers.prompt(providers.SYSTEM,item.get("nickname_hint"))
        prompt_version=hashlib.sha256((system+json.dumps(providers.SCHEMA,sort_keys=True)).encode()).hexdigest()[:16]
        key=hashlib.sha256(f"{prompt_version}:{item['cid']}:{config['revision']}:{profile.signature}:{item['fingerprint']}:{bool(item.get('jpeg'))}".encode()).hexdigest()
        self.trace.mark(item,"waiting_model")
        if item.get("recent"):
            binding = [key,item["thread"],item["uid"],item["recent"],providers.CONTEXT_GUIDE]
            key = hashlib.sha256(json.dumps(binding).encode()).hexdigest()
        return self._queue_model(item,profile,key)

    def _queue_model(self,item,profile,key,*,verify=False):
        cached=self.repo.cache(item['cid'],key)
        if cached:
            if verify:
                self.bot.store.stat(item["cid"],"guard_verify_reused")
                self.independent.finish(item,cached)
                return True
            return self._verdict(item,cached,'cache')
        pending=self.flights.get(key) or next((job for job in self.waiting if job["key"]==key),None)
        if pending:
            items=pending["items"]
            if any(i['mid']==item['mid'] and i['version']==item['version'] for i in items):
                return False
            if len(items)>=100:
                self._unavailable(item,'queue_full')
                return False
            items.append(item)
            if verify:
                self.bot.store.stat(item["cid"],"guard_verify_reused")
            return True
        if len(self.waiting)+len(self.flights)>=self.config.queue_size:
            self._unavailable(item,'queue_full')
            return False
        self.waiting.append({'key':key,'kind':'model','profile':profile,'items':[item],'verify':verify})
        return True

    def _inspect(self,file_id,poster=False,ocr=True):
        data=self.bot.api.fetch_photo(file_id,max_bytes=3_000_000)
        if self.image_reader is images.inspect:
            return images.inspect(data,poster=poster,ocr_enabled=ocr)
        return self.image_reader(data)

    def _unavailable(self,item,reason):
        if item.get("verify_id"):
            return self.independent.finish(item)
        if item.get('poster_only'):
            return
        self.bot.store.stat(item['cid'],'guard_deferred')
        code = {"daily_budget_exhausted":"budget","queue_full":"overflow","message_too_old":"expired",
                "semantic_disabled":"local","context_requires_review":"protected"}.get(reason,"offline")
        self.trace.mark(item,code)
        if ollama.SECRET.search(item.get('local_text','')):
            return
        # Before live review these posts could enter an opted-in local sweep.
        # Keep that path on transport/budget failure, never on a model's acquittal.
        gate=item.get("gate",{})
        conf=self.repo.config(item["cid"])
        fallback=((deep.active(conf) or deep.proactive(conf)) and self.sweeps.available(item["cid"],conf) and not gate.get("protected")
                  and reason in ("queue_full","provider_cooldown","ai_request_failed","worker_unavailable",
                                 "daily_budget_exhausted","invalid_ai_output","result_queue_full","image_inspection_failed"))
        if ("implicit_offer" in gate.get("signals",()) or item.get("nickname_hint") or fallback) and self._valid(item):
            if conf["sweep_minutes"]:
                queued=self.sweeps.capture({**item,"sweep_signals":gate.get("signals",())},item["message"],conf)
                if queued and deep.proactive(conf):
                    self.bot.store.stat(item["cid"],"proactive_fallback")
                self.trace.mark(item,code)
            return
        if 'gate' in item and not item['gate']['strong'] and not item['gate']['risk']:
            return  # No normal chat transcript when full review is unavailable.
        return self.repo.record(item,uncertain(reason),'system','needs_review')

    def _recover_expired(self,item):
        # Refresh eligibility only for a deferred local sweep, not for execution.
        cid=item["cid"]
        conf=self.repo.config(cid)
        if (deep.proactive(conf) and self.sweeps.available(cid,conf) and not item.get("poster_only")
                and not item.get("gate",{}).get("protected") and not item.get("media_text")
                and not self.bot.store.already_removed(cid,item["mid"],item["uid"])
                and self._valid(dict(item,expires=time.monotonic()+1))):
            if self.sweeps.capture(item,item["message"],conf):
                self.bot.store.stat(cid,"proactive_fallback")

    def _live_ocr(self,item):
        ctx=item.get('keyword_context')
        return (ctx and self.bot.access.allowed(item['cid'])
                and ctx.get('access_epoch',0)==self.bot.access.epochs.get(item['cid'],0))

    def _valid(self,item):
        if not self.bot.access.allowed(item['cid']):
            return False
        config=self.repo.config(item['cid'])
        if item.get("verify_id"):
            case=self.repo.case(item["cid"],item["verify_id"])
            if (not case or case["ai_check"]!="checking" or case["version"]!=item["version"]
                    or not self.independent.eligible(case,config)):
                return False
        if item.get('rotation_only') and not self.bot.rotation.wants_review(item):
            return False
        if item.get('poster_only'):
            return ((self.bot.group_ads.live(item) or self.bot.cross_guard.poster_live(item,self.unified.settings(item['cid'])))
                    and not self.repo.has(item['cid'],'user_white',item['uid'])
                    and not self.repo.has(item['cid'],'normal_fingerprint',item['version']))
        if item.get('memory_id') and not self.repo.db.execute('SELECT 1 FROM ai_memory WHERE chat_id=? AND id=? AND active=1',(item['cid'],item['memory_id'])).fetchone():
            return False
        return (config['enabled'] and config['revision']==item['revision']
                and time.monotonic()<item['expires'] and self.repo.current(item['cid'],item['mid'],item['version'])
                and not self.repo.has(item['cid'],'normal_fingerprint',item['fingerprint'])
                and not self.repo.has(item['cid'],'user_white',item['uid']))

    def tick(self):
        if self.closed: return
        if time.monotonic()>=self.next_expiry:
            self.next_expiry=time.monotonic()+60
            self.recent.expire()
            self.trace.expire()
            self.sweeps.expire_replies()
        control_deadline=time.monotonic()+.25
        for _ in range(16):
            try: task=self.controls.get_nowait()
            except Empty: break
            future,actor,cid,op,data,request_id=task
            try: future.set_result(self.control(actor,cid,op,data,request_id=request_id))
            except Exception as exc:
                future.set_result({'ok':False,'error':str(exc) if isinstance(exc,ValueError) else 'operation_failed'})
            if time.monotonic()>control_deadline: break
        self.assistant.schedule()
        for key,flight in list(self.flights.items()):
            if flight['kind']=='sweep':
                flight['owner'].finish(key,flight)
                continue
            if flight['kind']=='assistant':
                self.assistant.finish(flight)
                continue
            future=flight['future']
            if flight["kind"]=="model" and not flight.get("verify"):
                for old in flight["items"]:
                    if old["expires"]<=time.monotonic() and not old.get("expiry_checked"):
                        old["expiry_checked"]=True
                        self._recover_expired(old)
            if not future.running() and not future.done() and not any(self._live_ocr(i) or self._valid(i) for i in flight['items']) and future.cancel():
                del self.flights[key]
                if flight['kind']=='model':
                    self.repo.settle(flight['request_id'],{'input':0,'output':0,'total':0},cancelled=True)
                    if flight.get("verify"):
                        for item in flight["items"]: self.independent.finish(item)
                continue
            if not future.done(): continue
            del self.flights[key]
            if flight.get("verify"):
                # A single-slot local model may be holding up a manual sweep.
                self.sweeps.next_tick=self.history.next_tick=0
            try:
                result=future.result()
            except Exception as exc:
                if flight['kind']=='model':
                    self.repo.settle(flight['request_id'],getattr(exc,'usage',None),error=True)
                    if not flight.get("verify"):
                        self.cooldown[flight['profile'].name]=time.monotonic()+30
                    else:
                        self.cooldown[("verify",flight["profile"].pool)]=time.monotonic()+30
                for item in flight['items']:
                    if flight['kind']=='image' and self._live_ocr(item):
                        self.bot.ocr.submit(item['photo_id'],item['keyword_context'])
                    if flight.get('verify') or self._valid(item): self._unavailable(item,'image_inspection_failed' if flight['kind']=='image' else 'ai_request_failed')
                continue
            if flight['kind'] == 'video':
                for item in flight['items']:
                    if self._valid(item):
                        try:
                            self.bot.group_ads.video_result(item, result)
                        except Exception:
                            LOG.warning("Group video inspection skipped")
                continue
            if flight['kind']=='image':
                for item in flight['items']:
                    if self._live_ocr(item):
                        if result.get('ocr_truncated'):
                            self.bot.ocr.submit(item['photo_id'],item['keyword_context'])
                        else:
                            self.bot.ocr.publish(item['keyword_context'],result.get('ocr',''),result.get('ocr_confidence',0))
                    if not self._valid(item): continue
                    enriched=dict(item); enriched.update({k:v for k,v in result.items() if k not in ('ocr',)})
                    # QR data is never fetched. Only its domains/intent text are used.
                    if result.get('sensitive_qr'):
                        enriched.pop('jpeg',None)
                        enriched['qr']=[]
                    projected=rules.prepare({'message_id':item['mid'],'from':{'id':item['uid']},'chat':{'id':item['cid']},
                        'text':item['local_text']+'\n'+('' if result.get('sensitive_qr') else result.get('ocr',''))+'\n'+'\n'.join(enriched.get('qr',[]))},self.repo.config(item['cid'])['content_chars'])
                    if not result.get('sensitive_qr'):
                        enriched['unsafe_media']=len(enriched.get('qr',[]))>1
                        enriched['media_text']='\n'.join([result.get('ocr',''),*enriched.get('qr',[])])
                        enriched['low_ocr']=bool(result.get('ocr') and (
                            result.get('ocr_confidence',0)<self.unified.settings(item['cid'])['groupad_confidence']
                            or result.get('ocr_truncated')))
                    enriched['text']=projected['text']; enriched['local_text']=projected['local_text']
                    if ollama.SECRET.search(enriched['local_text']):
                        enriched['text']='[private]'
                        enriched.pop('jpeg',None)
                        projected['urls']=[]
                    enriched['targets']=sorted(set(item['targets']+projected['targets']))[:40]
                    enriched['urls']=sorted(set(item.get('urls',[])+projected.get('urls',[])))[:20]
                    enriched['has_contact']=projected['has_contact'] or item['has_contact']
                    enriched['fingerprint']=hashlib.sha256(json.dumps({'text':item['local_text'],'image':result['image_hash'],
                        'targets':enriched['targets'],'forward':item['forwarded']},sort_keys=True).encode()).hexdigest()
                    if item.get('poster_job'):
                        try:
                            settings=self.unified.settings(item['cid'])
                            live=self.bot.cross_guard.poster_live
                            copies={}
                            for name in COPY_RULES:
                                if live(item,settings,name):
                                    copy=ad_copy.candidate(item['message'],settings,name,result=result)
                                    if copy:
                                        copies[name]=copy
                            candidate=posters.candidate(item,result,settings) if live(item,settings,"img") else None
                            if candidate and not candidate['strong']:
                                if not item.get('poster_only') and enriched.get('jpeg'):
                                    enriched['poster_candidate']=candidate
                                candidate=None
                            if copies or candidate:
                                self.bot.poster_result({**enriched,'copy_candidates':copies},candidate)
                        except Exception:
                            LOG.warning("Poster inspection skipped")
                    if item.get('group_job'):
                        try:
                            self.bot.group_ads.inspect(enriched,result)
                        except Exception:
                            LOG.warning("Group image inspection skipped")
                    if not item.get('poster_only') and self._valid(enriched):
                        self._route(enriched,unified.screening(self.repo.config(item['cid'])))
            else:
                try:
                    verdict,consumed=result; verdict=providers.validate(verdict)
                    self.repo.settle(flight['request_id'],consumed)
                except Exception:
                    self.repo.settle(flight['request_id'],error=True)
                    for item in flight['items']:
                        if flight.get('verify') or self._valid(item): self._unavailable(item,'invalid_ai_output')
                    continue
                first=flight['items'][0]
                self.bot.store.stat(first['cid'],'guard_completed')
                self.bot.store.stat(first['cid'],'guard_inference_ms',int((time.monotonic()-flight['started'])*1000))
                if first.get("recent"):
                    verdict={**verdict,"reason":"context_review"}
                if first.get("nickname_hint"):
                    # A free-form model reason can echo the display-name fragment.
                    verdict={**verdict,"reason":rules.NICKNAME_CASE}
                self.repo.cache_put(first['cid'],key,verdict,ttl=3600)
                for item in flight['items']:
                    if flight.get("verify"):
                        self.independent.finish(item,verdict)
                    elif self._valid(item):
                        self._verdict(item,verdict,'ai')
        for pending in sorted(self.waiting,key=lambda p:(p['kind']=='assistant',p.get("verify",False))):
            if pending['kind']=='assistant':
                if (pending['expires']<time.monotonic() or
                    self._slots(pending['profile'], self.repo.config(pending["cid"]) if pending["op"]=="audit_test" else None)):
                    self.assistant.dispatch(pending)
                continue
            if pending["kind"]=="model" and not pending.get("verify"):
                for old in pending["items"]:
                    if old["expires"]<=time.monotonic():
                        self._recover_expired(old)
            profile=pending['profile']; items=[i for i in pending['items'] if self._valid(i) and self.bot.access.models(i['cid'])]
            verify=pending.get("verify",False)
            if verify:
                for stale in pending["items"]:
                    if stale not in items: self.independent.finish(stale)
            if not items:
                self.waiting.remove(pending); continue
            if (self.cooldown.get(profile.name,0)>time.monotonic() or
                    verify and self.cooldown.get(("verify",profile.pool),0)>time.monotonic()):
                self.waiting.remove(pending)
                for item in items: self._unavailable(item,'provider_cooldown')
                continue
            if not self._slots(profile,self.repo.config(items[0]["cid"])): continue
            if verify and any(f.get("verify") for f in self.flights.values()): continue
            self.waiting.remove(pending); first=items[0]
            request_id=uuid.uuid4().hex
            model_input=providers.model_input(first)
            amount=providers.reservation(profile,model_input,bool(first.get('jpeg')),first['targets'],
                                         system=providers.VERIFY_SYSTEM if verify else providers.SYSTEM)
            if not self.repo.reserve(request_id,first['cid'],profile,amount,self.repo.config(first['cid'])['daily_tokens']):
                for item in items: self._unavailable(item,'daily_budget_exhausted')
                continue
            try:
                future=self._pool().submit(self.verifier if verify else self.classifier,profile,model_input,first['targets'],first.get('jpeg'))
            except RuntimeError:
                self.repo.settle(request_id,{'total':0},cancelled=True)
                for item in items: self._unavailable(item,'worker_unavailable')
                continue
            if verify:
                self.bot.store.stat(first["cid"],"guard_verify_requests")
            else:
                self.bot.store.stat(first["cid"],"deep_live")
                for item in items:
                    self.trace.mark(item,"submitted")
            self.bot.store.stat(first['cid'],'guard_model')
            self.flights[pending['key']]={**pending,'items':items,'future':future,'request_id':request_id,'started':time.monotonic()}
        apply_deadline=time.monotonic()+.25
        for _ in range(16):
            if not self.verdicts: break
            self._apply_verdict(*self.verdicts.popleft())
            if time.monotonic()>apply_deadline: break
        due=self.repo.db.execute("SELECT id FROM ai_cases WHERE stage IN ('delete_wait','mute_wait') AND next_at<=? LIMIT 4",(int(time.time()),)).fetchall()
        for row in due:
            self._step(row[0])
            if time.monotonic()>apply_deadline: break
        self.independent.retry_due()
        self.sweeps.schedule()
        self.history.schedule()
        if time.monotonic()-self.last_prune>3600:
            self.repo.prune(); self.last_prune=time.monotonic()

    def _slots(self,profile,conf=None):
        # Preserve custom concurrency for other models and legacy groups.
        limit = 1 if conf and deep.proactive(conf) and ollama.local(profile) else profile.concurrency
        return sum(f['kind'] in ('model','assistant','sweep') and f['profile'].pool==profile.pool
                   for f in self.flights.values()) < limit

    def _verdict(self,item,verdict,source):
        if len(self.verdicts)>=self.config.queue_size*4:
            return self._unavailable(item,'result_queue_full')
        self.verdicts.append((item,verdict,source))

    def _apply_verdict(self,item,verdict,source):
        if not self._valid(item): return
        config=unified.screening(self.repo.config(item['cid']))
        if self.bot.store.already_removed(item["cid"],item["mid"],item["uid"]):
            return
        gate=item.get('gate') or ({'strong':False,'protected':False}
                                  if verdict['label']=='normal' else self._signals(item,config))
        self.trace.mark(item,"normal" if verdict["label"]=="normal" else
                        "protected" if gate["protected"] else "low" if verdict["confidence"]<.85 else
                        "observed" if config["observe_only"] or item.get("observing") else "review")
        if source in ('cache','local','memory'):
            self.bot.store.stat(item['cid'],'guard_'+('cached' if source=='cache' else source))
        if source in ('ai','cache'):
            if verdict['label']=='normal' and gate['strong']:
                self.bot.store.stat(item['cid'],'guard_reviewed_normal')
            if verdict['label']=='ad':
                self.bot.store.stat(item['cid'],'guard_model_ads')
        if item.get("unified"):
            if verdict["label"] != "ad" or verdict["confidence"] < config["threshold"] or gate["protected"]:
                self.unified.discard(item["cid"],item["mid"])
            if item["origins"] and verdict["label"] != "normal" and not item.get("recent"):
                verdict={**verdict, "reason":"[" + "+".join(item["origins"]) + "] " + verdict["reason"]}
        if (verdict["label"]=="normal" and source in ("ai","cache") and deep.active(config)
                and not gate["protected"] and self.sweeps.available(item["cid"],config)):
            # A later copy can reveal spam invisible to a stand-alone first reading.
            self.sweeps.capture({**item,"sweep_signals":gate.get("signals",())},item["message"],config,evidence_only=True)
        elif (verdict["label"]=="normal" and source in ("ai","cache") and "history_date" in item
                and self.history.available(item["cid"],config) and not gate["protected"]):
            msg = dict(item["message"], date=item["history_date"])
            row = self.sweeps.sample({**item,"sweep_signals":gate.get("signals",())},msg,config)
            self.history.save(row,item,msg)
        if item.get("nickname_hint") and source in ("ai","cache","local"):
            self.independent.paired(item,verdict,source,config)
            return
        if (gate.get("full_only") and verdict["label"]=="uncertain"
                and (gate["protected"] or not deep.proactive(config))):
            return  # Never retain protected ordinary chat as a case.
        if gate['protected'] and verdict['label']!='normal':
            if item.get("unified"):
                self.bot.rotation.reject(item)
                self.bot.group_ads.reject(item)
                self.bot.slow.reject(item)
            self.bot.store.stat(item['cid'],'guard_protected')
            self.repo.record(item,{**verdict,'reason':'[protected] '+verdict['reason']},source,'needs_review')
            self.bot.store.audit(item['cid'],item['mid'],item['uid'],REASON,'observed','ai',
                                 rule_key=verdict['category'],match_kind=source)
            return
        if (deep.proactive(config) and source in ("ai","cache") and self.sweeps.available(item["cid"],config)
                and not gate["protected"] and not item.get("jpeg") and not item.get("low_ocr")
                and not item.get("unsafe_media") and not item.get("media_text")
                and (verdict["label"]=="uncertain" or verdict["label"]=="ad" and
                     (verdict["confidence"]<.85 or verdict["category"]=="flood"))):
            # One bounded local batch gets a different prompt and fresh evidence.
            # A live-only ambiguity is not a case: a case would veto its own retry.
            if self.sweeps.capture({**item,"sweep_signals":gate["signals"]},item["message"],config):
                self.bot.store.stat(item["cid"],"proactive_fallback")
            return
        if gate.get("full_only") and verdict["label"]=="uncertain":
            return
        if (item.get('rotation_review') or verdict['label']=='normal') and source in ('ai','cache'):
            self.bot.rotation.review(item,config,verdict)
            if verdict['label']=='normal':
                if item.get("unified"):
                    self.bot.cross_guard.invalidate(item["cid"],item["mid"])
                self.bot.group_ads.reject(item)
                self.bot.slow.reject(item)
            if not self._valid(item): return
        if item.get('rotation_only'):
            return
        if item.get('group_review') and source in ('ai','cache'):
            self.bot.group_ads.assist(item,config,verdict)
            if not self._valid(item): return
        if (item.get('poster_candidate') and source in ('ai','cache') and item.get('jpeg')
                and verdict['label']=='ad' and verdict['confidence']>=max(.95,config['threshold'])):
            settings=self.unified.settings(item['cid'])
            if (not config['observe_only'] or settings['cross_img_observe'] or
                    settings['observe_only'] or settings['cross_flood_mode']=='observe'):
                self.bot.poster_result(item,item['poster_candidate'])
            if not self._valid(item): return
        if verdict['label']=='normal':
            if item.get('capture'):
                message,edited=item.pop('capture')
                self.assistant.capture(item,message,config,edited)
            return  # No case record for a normal outcome.
        if (source in ("ai","cache") and verdict["label"]=="ad" and verdict["confidence"]<.85
                and not gate["strong"] and not gate["local_ad"]):
            return
        case=self.repo.record(item,verdict,source)
        self.bot.store.audit(item['cid'],item['mid'],item['uid'],REASON,'observed','ai',
                             rule_key=verdict['category'],match_kind=source)
        if (verdict['label']!='ad' or config['observe_only']
                or item.get('observing') or self.unified.settings(item['cid'])['observe_only']
                or case['version']!=item['version'] or case['strike'] or case['stage']!='none'
                or case['status'] in ('corrected','confirmed','deleted')):
            return
        if ((item.get("recent") or deep.proactive(config)) and source in ("ai","cache")
                and not item.get("jpeg")) or not (gate['local_ad'] or (source=='memory' and item.get('exact_memory') and gate['memory_evidence'])
                or gate['strong'] and
                set(gate['signals']) & {'solicitation','commercial','profile','custom_pattern'}):
            self.repo.update_case(case['id'],status='needs_review')
            if source in ("ai","cache") or source=="memory" and item.get("exact_memory"):
                message = item.get("message",{})
                risk = (item.get("forwarded") or message.get("reply_markup") or message.get("media_group_id")
                        or sweeps.hint(message,item.get("local_text") or item["text"])
                        or item.get("unsafe_media") or item.get("low_ocr") or item.get("sensitive_qr")
                        or deep.proactive(config) and independent._INSTRUCTION.search(item["text"])
                        or item.get("has_contact") and "contact" not in gate["signals"])
                self.independent.consider(case,config,protected=risk,thread=item["thread"],
                                          sent=item.get("repeat_sent"))
            return
        if verdict['confidence']>=config['threshold']:
            self._sanction(item,config,case)

    def _sanction(self,item,config,case,*,deleted=False):
        # The cumulative preset never falls back to a first-post mute, even
        # when counting is paused. Legacy groups keep their existing ladder.
        cumulative=config["penalty_mode"]=="repeat"
        delete_only=cumulative or unified.delete_only(config)
        try:
            person=self._member(item['cid'],item['uid'])
            if not person: return
            if not self.bot.bot_can(item['cid'],'can_delete_messages'):
                self.repo.update_case(case['id'],status='missing_permissions'); return
            if not delete_only and (not self.bot.is_supergroup(item['cid']) or
                                    not self.bot.bot_can(item['cid'],'can_restrict_members')):
                # A confirmed ad can still be cleared without authority to mute.
                delete_only=True
                self.bot.store.stat(item['cid'],'guard_delete_only_fallback')
        except TelegramAPIError:
            self.repo.update_case(case['id'],status='needs_review'); return
        item['burst_key']=rules.burst_key(item['local_text'])
        same_burst=self._same_burst(item,config,person)
        if same_burst:
            self.bot.store.stat(item['cid'],'guard_merged')
        ordinal=minutes=0
        countable=(cumulative and not same_burst and item.get("repeat_sent")
                   and not case["history_sent"] and case["source"] not in ("memory","backfill")
                   and independent.repeat_active(config))
        if deleted and (same_burst or delete_only) and not countable:
            return
        if not same_burst and not delete_only:
            # A pending ordinal reserves the wave for duplicate detection only.
            ordinal,minutes=self._ladder(item['cid'],item['uid'],config)
        previous={'member':{k:v for k,v in person.items() if k in ('status','until_date') or k.startswith('can_') and type(v) is bool},
                  'revision':config['revision'],'bot_owned':False,'thread':item['thread'],
                  'received':item['received'],'delete_only':same_burst or delete_only,'burst_key':item['burst_key'],
                  'wave':item.get('wave','')}
        if countable:
            previous["repeat_sent"]=item["repeat_sent"]
            if deleted:  # A live local rule already confirmed this individual deletion.
                self._count_repeat(case,previous,config,person)
                return
        self.repo.update_case(case['id'],strike=ordinal,stage='mute_wait' if deleted else 'delete_wait',
                              status='deleted' if deleted else 'pending',
                              until_at=int(time.time())+minutes*60 if minutes else 0,previous=json.dumps(previous))
        # Reuse only the identity just obtained in this synchronous action. Queue retries
        # and post-delete restrictions always require a fresh Telegram membership lookup.
        self._step(case['id'], checked=person if unified.active(config) else None)

    def _ladder(self,cid,uid,config):
        # Never count a provisional, failed, cancelled or corrected action, even on old databases.
        count=self.repo.db.execute(
            "SELECT COUNT(*) FROM ai_cases WHERE chat_id=? AND user_id=? AND strike>0 "
            "AND status IN ('muted','unmuted','confirmed','unmute_needs_review') "
            "AND (status='unmuted' OR json_extract(previous,'$.bot_owned')=1)",(cid,uid)).fetchone()[0]
        return count+1,config['mute_minutes'][min(count,len(config['mute_minutes'])-1)]

    def _same_burst(self,item,config,person):
        """Merge an active group mute, or a pending restriction within a topic burst."""
        window=self.unified.settings(item['cid'])['repeat_window']
        # A delayed delivery or edit can arrive long after the burst window.
        # Both standalone and unified checks must honor our own confirmed
        # restriction even when the next post uses another format or template.
        if person.get("status")=="restricted" and person.get("can_send_messages") is False:
            until=int(person.get("until_date") or 0)
            if (not until or until>int(time.time())) and self.repo.db.execute(
                    "SELECT 1 FROM ai_cases WHERE chat_id=? AND user_id=? AND "
                    "((strike>0 AND status='muted') OR json_extract(previous,'$.repeat_muted')=1) "
                    "AND until_at=? AND json_extract(previous,'$.bot_owned')=1 LIMIT 1",
                    (item['cid'],item['uid'],until)).fetchone():
                return True
        rows=self.repo.db.execute(
            "SELECT previous,stage,until_at,fingerprint FROM ai_cases WHERE chat_id=? AND user_id=? "
            "AND strike>0 AND created_at>=? AND status NOT IN ('corrected','cancelled','unmuted') "
            "ORDER BY id DESC LIMIT 20",
            (item['cid'],item['uid'],item['received']-window))
        for prior in rows:
            owner=json.loads(prior['previous'])
            if not unified.active(config) and prior['fingerprint']!=item['fingerprint'] and not (
                    item.get('wave') and owner.get('wave')==item['wave']) and (
                    not item.get('burst_key') or item['burst_key']!=owner.get('burst_key')):
                continue
            if (owner.get('thread')!=item['thread'] or owner.get('revision')!=config['revision']
                    or abs(item['received']-owner.get('received',0))>window):
                continue
            if prior['stage'] in ('delete_wait','mute_wait'):
                return True
            if (owner.get('bot_owned') and person.get('status')=='restricted'
                    and person.get('can_send_messages') is False
                    and int(person.get('until_date') or 0)==prior['until_at']):
                return True
        return False

    def _count_repeat(self,case,previous,config,person):
        """Only after a successful deletion, on the same poller as normal sanctions."""
        cid,uid=case["chat_id"],case["user_id"]
        sent=previous["repeat_sent"]
        now=int(time.time())
        if (not independent.repeat_active(config) or person.get("status")!="member"
                or not 0 <= now-sent <= config["ai_repeat_hours"]*3600
                or sent < self.repo.repeat_since(cid,uid)):
            return
        # Leave other pending restrictions alone, including Telegram rate-limit retries.
        if self.repo.db.execute(
                "SELECT 1 FROM ai_cases WHERE chat_id=? AND user_id=? AND "
                "(stage IN ('mute_wait','muting') OR (stage='delete_wait' AND strike>0)) LIMIT 1",
                (cid,uid)).fetchone():
            return
        level,minutes,required=self.repo.repeat_rule(cid,uid,config)
        # A delayed scan or edit must not upgrade a post from before natural expiry.
        # Explicit early lifts have their own reset boundary and retire bot ownership.
        if required==1 and self.repo.db.execute(
                "SELECT 1 FROM ai_cases WHERE chat_id=? AND user_id=? AND ai_repeat_level>0 "
                "AND until_at>? AND until_at<=? AND json_extract(previous,'$.bot_owned')=1 LIMIT 1",
                (cid,uid,sent,now)).fetchone():
            return
        self.repo.update_case(case["id"],ai_counted_at=sent)
        evidence=self.repo.repeat_evidence(cid,uid,config,single_id=case["id"] if required==1 else None)
        if len(evidence)<required or case["id"] not in evidence:
            return
        # Pin exactly the qualifying IDs. Do not reserve an ordinal on the regular ladder.
        previous.update(repeat_ids=evidence,delete_only=False,member={"status":"member"},queued_at=now,
                        repeat_level=level,repeat_minutes=minutes)
        self.repo.update_case(case["id"],stage="mute_wait",until_at=now+minutes*60 if minutes else 0,
                              previous=json.dumps(previous))

    def _defer_delete(self,case,attempts,delay):
        previous=json.loads(case["previous"])
        previous.update(delete_only=True,recovery=True)
        previous.pop("repeat_sent",None)
        self.repo.update_case(case["id"],stage="delete_wait",status="retrying",strike=0,until_at=0,
                              previous=json.dumps(previous),attempts=attempts,next_at=int(time.time())+delay)
        self.bot.store.stat(case["chat_id"],"proactive_retry")

    def _retry(self,case,stage,exc):
        attempts=case['attempts']+1
        # After the normal short retries allow one delayed delete-only attempt.
        # A failed mute, uncertain restart or terminal Telegram error is never replayed.
        if (stage=="delete_wait" and attempts==4 and exc.method=="deleteMessage"
                and not json.loads(case["previous"]).get("recovery")
                and exc.error_code not in (400,401,403)
                and deep.proactive(self.repo.config(case["chat_id"]))):
            delay=max(300,exc.retry_after if type(exc.retry_after) is int else 0)
            self._defer_delete(case,attempts,delay)
            return
        if (attempts>=4 or exc.error_code in (400,401,403)
                or stage=='mute_wait' and exc.error_code!=429):
            self.repo.update_case(case['id'],stage='none',status='needs_review',strike=0,attempts=attempts)
            self.bot.store.stat(case['chat_id'],'guard_retry_failed')
        else:
            retry=exc.retry_after if type(exc.retry_after) is int else 0
            delay=max(retry,min(2**attempts,30))
            self.repo.update_case(case['id'],stage=stage,status='retrying',attempts=attempts,next_at=int(time.time())+delay)

    def _step(self,case_id,*,checked=None):
        raw=self.repo.db.execute("SELECT * FROM ai_cases WHERE id=?",(case_id,)).fetchone()
        if raw is None: return
        case=dict(raw); cid,uid=case['chat_id'],case['user_id']; config=self.repo.config(cid)
        previous=json.loads(case['previous'])
        if case['stage'] not in ('delete_wait','mute_wait'):
            return
        if previous.get("sweep_origin"):
            origin=self.repo.case(cid,previous["sweep_origin"])
            if (not origin or origin["status"] in ("corrected","cancelled")
                    or origin["user_id"]!=uid and not (previous.get("cross_copy") and origin["version"]==case["version"]
                                                     and deep.active(config) and config["cross_authors"])
                    or self.repo.has(cid,"user_white",origin["user_id"])
                    or not self.bot.store.already_removed(cid,origin["message_id"],origin["user_id"])
                    or self.repo.has(cid,"normal_fingerprint",origin["version"])):
                self.repo.update_case(case_id,stage="none",status="cancelled",strike=0)
                return
        if (not self.unified.valid_origin(case,previous)
                or case['stage']=='delete_wait' and self.bot.store.already_removed(cid,case['message_id'],uid)
                or self.repo.has(cid,'normal_fingerprint',case['version'])
                or self.repo.has(cid,'normal_fingerprint',case['fingerprint'])
                or case['memory_id'] and not self.repo.db.execute(
                    'SELECT 1 FROM ai_memory WHERE chat_id=? AND id=? AND active=1',(cid,case['memory_id'])).fetchone()
                or case["history_sent"] and (not self.history.current(case)
                    or not self.history.available(cid,config) or self.bot.store.pending(cid,uid))
                or not self.bot.access.allowed(cid) or case['status']=='corrected' or not config['enabled'] or config['observe_only']
                or self.unified.settings(cid)['observe_only'] or config['revision']!=previous.get('revision')
                or case["source"]=="sweep" and self.bot.store.pending(cid,uid)
                or self.repo.has(cid,'user_white',uid) or not self.repo.current(cid,case['message_id'],case['version'])
                or previous.get("independent") and case["source"]!="memory" and not self.bot.access.models(cid)
                or case['source']=='sweep' and not self.sweeps.available(cid,config)
                or (case['source']=='sweep' or previous.get("independent")) and (
                    not 0 <= int(time.time())-case["created_at"] <= 86400
                    or not self.repo.db.execute("SELECT 1 FROM ai_seen WHERE chat_id=? AND message_id=? AND user_id=?",
                                                (cid,case["message_id"],uid)).fetchone())
                or int(time.time())-previous.get("queued_at",case["created_at"])>600):
            self.repo.update_case(case_id,stage='none',strike=0,status='cancelled' if case['status']!='corrected' else 'corrected'); return
        stage=case['stage']
        repeat=previous.get("repeat_ids")
        if repeat:
            # Revoking the first mute during a retry restores the full first-round
            # threshold, even when the single pending post is still valid.
            level,minutes,required=self.repo.repeat_rule(cid,uid,config)
            if (not independent.repeat_active(config) or len(repeat)!=required
                    or set(repeat)!=set(self.repo.repeat_evidence(
                        cid,uid,config,single_id=case_id if required==1 else None))):
                for key in ("repeat_ids","repeat_level","repeat_minutes"):
                    previous.pop(key,None)
                previous["delete_only"]=True
                self.repo.update_case(case_id,stage="none",status="deleted",until_at=0,previous=json.dumps(previous))
                return
        try:
            person=checked if checked is not None else self._member(cid,uid)
            if repeat and (not person or person.get("status")!="member" or not self.bot.is_supergroup(cid)):
                self.repo.update_case(case_id,stage="none",status="existing_restriction" if person else "admin_or_left")
                self.repo.reset_repeat(cid,uid,after_mute=True)
                return
            if checked is None:
                if not person or not self.bot.bot_can(cid,'can_delete_messages'):
                    if (person and stage=="delete_wait" and deep.proactive(config) and not previous.get("recovery")
                            and (previous.get("independent") or case["ai_check"]=="flood")):
                        self._defer_delete(case,case["attempts"]+1,300)
                        return
                    self.repo.update_case(case_id,stage='none',strike=0,status='missing_permissions'); return
                if not previous.get("delete_only") and not self.bot.bot_can(cid,'can_restrict_members'):
                    if stage!="delete_wait":
                        self.repo.update_case(case_id,stage='none',strike=0,status='missing_permissions'); return
                    previous["delete_only"]=True
                    self.repo.update_case(case_id,strike=0,until_at=0,previous=json.dumps(previous))
                    self.bot.store.stat(cid,'guard_delete_only_fallback')
            if stage=='delete_wait':
                self.repo.update_case(case_id,stage='deleting')
                result=self.bot.api.call('deleteMessage',chat_id=cid,message_id=case['message_id'])
                if result is not True: raise TelegramAPIError('deleteMessage','request_not_confirmed')
                if case['attempts']: self.bot.store.stat(cid,'guard_retry_ok')
                delete_only=previous.get('delete_only',False)
                ordinal,minutes=(0,0) if delete_only else self._ladder(cid,uid,config)
                self.repo.update_case(case_id,stage='none' if delete_only else 'mute_wait',status='deleted',
                                      strike=ordinal,until_at=int(time.time())+minutes*60 if minutes else 0,
                                      attempts=0,next_at=0)
                self.trace.mark({"cid":cid,"mid":case["message_id"]},"deleted")
                if case["source"]=="sweep":
                    self.sweeps.backfill_ad(case,config)
                self.bot.mark_removed(cid, [case['message_id']], by_ai=True)
                self.bot.store.audit(cid,case['message_id'],uid,REASON,'deleted','ai',rule_key=case['category'],match_kind=case['source'])
                self.bot.store.stat(cid,'deleted'); self.bot.store.stat(cid,'ai_ads')
                if case['source']=='sweep':
                    self.bot.store.stat(cid,'sweep_deleted')
                    if case["category"]=="flood":
                        self.bot.store.stat(cid,"ai_flood_deleted")
                    if case["history_sent"]:
                        self.bot.store.stat(cid,"history_deleted")
                        self.bot.store.stat(cid,"history_flood_deleted" if case["category"]=="flood" else "history_ad_deleted")
                if previous.get("independent") and case["source"]!="memory":
                    self.bot.store.stat(cid,"guard_independent_deleted")
                if unified.active(config):
                    if case['source']=='backfill':
                        self.bot.store.stat(cid,'guard_backfill_ok')
                    elif case['source']!='sweep' and not previous.get('independent') and case["ai_check"]!="local_pair":
                        self.unified.backfill(case,config)
                    self.unified.discard(cid,case['message_id'])
                if delete_only:
                    if previous.get("repeat_sent"):
                        self._count_repeat(case,previous,config,person)
                    return
                stage='mute_wait'; case=self.repo.case(cid,case_id)
                person=self._member(cid,uid)  # Recheck after deletion and before muting.
                if not person:
                    self.repo.update_case(case_id,stage='none',strike=0,status='admin_or_left'); return
            if stage=='mute_wait':
                if repeat:
                    # A prior round can be corrected while a Telegram retry is pending.
                    # Never escalate a queued restriction, especially into a permanent one.
                    if level>previous.get("repeat_level",0):
                        self.repo.update_case(case_id,stage="none",status="needs_review")
                        return
                    expected=previous["queued_at"]+minutes*60 if minutes else 0
                    if level!=previous.get("repeat_level",0) or case["until_at"]!=expected:
                        case["until_at"]=expected
                        previous.update(repeat_level=level,repeat_minutes=minutes)
                        self.repo.update_case(case_id,until_at=expected,previous=json.dumps(previous))
                if not repeat and case['attempts'] and self._ladder(cid,uid,config)[0]!=case['strike']:
                    self.repo.update_case(case_id,stage='none',status='needs_review',strike=0); return
                if case['until_at'] and case['until_at']<=int(time.time())+30:
                    self.repo.update_case(case_id,stage='none',strike=0,status='mute_expired'); return
                if person.get('status')=='restricted' and person.get('can_send_messages') is False:
                    current=int(person.get('until_date') or 0)
                    if not current or case['until_at'] and current>=case['until_at']:
                        self.repo.update_case(case_id,stage='none',strike=0,status='existing_restriction'); return
                self.repo.update_case(case_id,stage='muting')
                result=self.bot.api.call('restrictChatMember',chat_id=cid,user_id=uid,permissions=RESTRICTED,
                                          use_independent_chat_permissions=True,until_date=case['until_at'])
                if result is not True: raise TelegramAPIError('restrictChatMember','request_not_confirmed')
                previous['bot_owned']=True
                if repeat:
                    previous["repeat_muted"]=True
                    self.bot.store.stat(cid,"guard_repeat_mutes")
                with self.repo.transaction():
                    # A moderator may have lifted an earlier permanent mute outside the bot.
                    # Two indefinite restrictions have the same deadline, so retire old
                    # ownership when a fresh restriction succeeds, regardless of case order.
                    if person.get("status")=="member":
                        self.repo.db.execute(
                            "UPDATE ai_cases SET previous=json_set(previous,'$.bot_owned',json('false')), "
                            "status=CASE WHEN status='corrected' THEN status ELSE 'unmuted' END "
                            "WHERE chat_id=? AND user_id=? AND id<>? AND until_at=0 "
                            "AND json_extract(previous,'$.bot_owned')=1",
                            (cid,uid,case_id))
                    self.repo.update_case(case_id,stage='none',status='muted',previous=json.dumps(previous),
                                          ai_repeat_level=previous.get("repeat_level",0) if repeat else 0)
                    if config["ai_repeat_mute"]:
                        self.repo.reset_repeat(cid,uid,after_mute=True)
                self.bot.store.stat(cid,'actions')
                self.bot.store.stat(cid,'ai_mutes')
        except TelegramAPIError as exc:
            self._retry(case,stage,exc)

    def unmute(self,cid,case_id):
        case=self.repo.case(cid,case_id)
        if not case: raise ValueError('case_not_found')
        previous=json.loads(case['previous']); person=self._member(cid,case['user_id'])
        if (not previous.get('bot_owned') or not person or person.get('status')!='restricted'
                or type(person.get('until_date')) is not int or person['until_date']!=case['until_at']
                or any(person.get(key) is not False for key in RESTRICTED)):
            raise ValueError('restriction_changed_or_not_owned')
        if not self.bot.bot_can(cid,'can_restrict_members'): raise ValueError('missing_permissions')
        old=previous['member']
        old_until=int(old.get('until_date') or 0)
        if old.get('status')=='restricted' and (not old_until or old_until>int(time.time())+30):
            permissions={k:v for k,v in old.items() if k.startswith('can_') and type(v) is bool}
            until=int(old.get('until_date') or 0)
        else:
            group=self.bot.api.call('getChat',chat_id=cid)
            if not isinstance(group.get('permissions'),dict): raise ValueError('group_permissions_unavailable')
            permissions={**{k:True for k in RESTRICTED},**{k:v for k,v in group['permissions'].items() if k.startswith('can_') and type(v) is bool}}
            until=0
        self.repo.update_case(case_id,stage='unmuting')
        try:
            if self.bot.api.call('restrictChatMember',chat_id=cid,user_id=case['user_id'],permissions=permissions,
                                  use_independent_chat_permissions=True,until_date=until) is not True:
                raise ValueError('unmute_not_confirmed')
        except (TelegramAPIError,ValueError):
            self.repo.update_case(case_id,stage='none',status='corrected' if case['status']=='corrected' else 'unmute_needs_review')
            raise ValueError('unmute_needs_review') from None
        previous['bot_owned']=False
        if previous.get("repeat_muted"):
            self.repo.reset_repeat(cid,case["user_id"],after_mute=True)
        self.repo.update_case(case_id,stage='none',status='corrected' if case['status']=='corrected' else 'unmuted',previous=json.dumps(previous))
        return self.repo.case(cid,case_id)

    def control(self,actor,cid,op,data=None,request_id=None):
        data=data or {}
        if not self.bot.store.chat(cid) or not self.bot.is_admin(cid,actor): raise ValueError('not_group_admin')
        signature=op+':'+hashlib.sha256(json.dumps(data,sort_keys=True).encode()).hexdigest()
        if request_id:
            old=self.repo.db.execute("SELECT * FROM ai_operations WHERE id=?",(request_id,)).fetchone()
            if old:
                if old['chat_id']!=cid or old['actor']!=actor or old['operation']!=signature: raise ValueError('idempotency_conflict')
                return json.loads(old['result'])
        if op=='status':
            models=self.bot.access.models(cid)
            result={'config':self.repo.config(cid),'usage':self.repo.usage(cid),'model_access':models,
                    'profiles':[p.public() for p in self.config.profiles.values()] if models else [],
                    'image_tools':images.capabilities(),'configuration_error':self.config.error if models else 'model_access_denied',
                    'queued':len(self.waiting)+len(self.flights) if models else 0}
        elif op=='configure':
            changes=data.get('changes',{})
            if not isinstance(changes,dict) or type(data.get('revision')) is not int: raise ValueError('revision_required')
            if not self.bot.access.models(cid) and (set(changes) & {*deep.SETTINGS,*REPEAT_SETTINGS,'decision_mode','ad_mode','review_score','risk_enabled','second_review','profile','daily_tokens','watch','digest_hour','rich_replies',*dialogue.SETTINGS} or changes.get('semantic_enabled') is True):
                raise ValueError('model_access_denied')
            if "profile" in changes and (not isinstance(changes["profile"],str) or changes["profile"] not in self.config.profiles):
                raise ValueError('unknown_model_profile')
            current=self.repo.config(cid)
            if any(changes.get(k) for k in FEATURES):
                if not self.bot.access.models(cid): raise ValueError('model_access_denied')
                if not ollama.local(self.config.profiles.get(changes.get('profile',current['profile']))):
                    raise ValueError('local_model_required')
            if 'profile' in changes and changes['profile']!=current['profile']:
                old=self.config.profiles.get(current['profile'])
                new=self.config.profiles.get(changes['profile'])
                if not (old and old.route and new and new.route):
                    changes={**{k:False for k in FEATURES},**changes}
            if changes.get('images_enabled') is True and not all(images.capabilities().values()): raise ValueError('image_tools_unavailable')
            changes=self.expand(cid,current,changes)
            if changes.get('profile',current['profile'])!=current['profile'] and not (
                    changes.get("batch_auto") and current["profile"]=="default" and not current["sweep_minutes"]):
                changes={**changes,"sweep_minutes":0,"sweep_cleanup":False,"batch_auto":False}
            effective = {**current, **changes}
            if set(changes) & (HISTORY_SETTINGS | {"sweep_count", "sweep_capacity"}) and not self.bot.access.models(cid):
                raise ValueError("model_access_denied")
            if (type(changes.get("sweep_capacity")) is int and changes["sweep_capacity"] in sweeps.CAPACITIES
                    and effective["sweep_minutes"] and changes["sweep_capacity"] < self.sweeps.status(cid)[0]):
                raise ValueError("sweep_capacity_busy")
            if (changes.get("sweep_minutes") or changes.get("sweep_cleanup") or changes.get("sweep_behavior")
                    or changes.get("history_enabled") or changes.get("history_auto_hours") or changes.get("history_auto_cleanup")):
                if not self.bot.access.models(cid): raise ValueError("model_access_denied")
                if not ollama.local(self.config.profiles.get(effective["profile"])):
                    raise ValueError("local_model_required")
                if not self.sweeps.available(cid,effective):
                    raise ValueError("sweep_inactive")
                if changes.get("sweep_cleanup") and not self.bot.bot_can(cid,'can_delete_messages'):
                    raise ValueError('missing_permissions')
            check_action = changes.get('observe_only') is False or (
                unified.active(effective) and not effective["observe_only"] and
                (not unified.active(current) or changes.get("unified_ladder") is True))
            if changes.get("penalty_mode")=="repeat":
                if not self.bot.access.models(cid):
                    raise ValueError("model_access_denied")
                if not independent.repeat_active(effective):
                    raise ValueError("repeat_inactive")
            if "penalty_mode" in changes and effective["enabled"] and not effective["observe_only"]:
                check_action=True
            restrict = not unified.delete_only(effective)
            ladder_change = changes.get("ai_repeat_single") is True or set(changes) & {"ai_repeat_ladder","ai_repeat_steps"}
            if changes.get("ai_repeat_mute") is True or (
                    effective["ai_repeat_mute"] and effective["ai_repeat_ladder"] and ladder_change):
                check_action=restrict=True
            if check_action and (not self.bot.bot_can(cid,'can_delete_messages') or
                    restrict and (not self.bot.is_supergroup(cid) or not self.bot.bot_can(cid,'can_restrict_members'))):
                raise ValueError('missing_permissions')
            result=self.repo.configure(cid,changes,expected=data.get('revision'))
            self.repo.db.execute("UPDATE ai_cases SET stage='none',status='cancelled',next_at=0 WHERE chat_id=? AND stage='verify_wait'",(cid,))
            self.sweeps.reconfigure(cid,current,result)
            self.recent.forget(cid)
            self.history.forget(cid)
            if result['profile']!=current['profile']:
                self.assistant.activity.pop(cid,None)
                self.assistant.probes.pop(cid,None)
            if not result['enabled'] or not result['digest'] or result['profile']!=current['profile']:
                self.assistant.history.pop(cid,None)
            if (not result['enabled'] or not result['qa'] or result['profile']!=current['profile']
                    or any(current[key]!=result[key] for key in dialogue.SETTINGS)):
                self.assistant.clear_dialogues(cid)
        elif op=="history_run":
            conf=self.repo.config(cid)
            if conf["revision"]!=data.get("revision") or not self.bot.access.models(cid):
                raise ValueError("stale_settings")
            if self.history.can_remove(cid,conf) and conf["sweep_cleanup"] and not data.get("cleanup"):
                raise ValueError("stale_settings")
            result={"queued":self.history.request(cid,conf,cleanup=data.get("cleanup") is True)}
        elif op=="sweep_batch":
            conf=self.repo.config(cid)
            if not self.bot.access.models(cid) or conf["revision"]!=data["revision"]:
                raise ValueError("stale_settings")
            queued=self.sweeps.enqueue_saved(cid,conf,data["selected"])
            if not queued:
                raise ValueError("sweep_stale")
            result={"queued":queued}
        elif op=='sweep_case':
            conf=self.repo.config(cid)
            case=self.repo.case(cid,int(data["id"]))
            if (not case or case["source"]!="sweep" or case["status"]!="needs_review"
                    or case["version"]!=data["version"] or conf["revision"]!=data["revision"]):
                raise ValueError("stale_settings")
            if data["action"]=="ignore":
                self.repo.update_case(case["id"],status="corrected",ai_check="",stage="none",next_at=0)
            elif data["action"]!="remove" or not self.sweeps.remove(case,conf):
                raise ValueError("sweep_stale")
            result={"status": self.repo.case(cid,case["id"])["status"]}
        elif op=='clear_dialogues':
            if not self.bot.access.models(cid): raise ValueError('model_access_denied')
            if type(data.get('revision')) is not int or data['revision']!=self.repo.config(cid)['revision']:
                raise ValueError('stale_settings')
            self.assistant.clear_dialogues(cid)
            result={'cleared':True}
        elif op=='set_rules':
            if not self.bot.access.models(cid): raise ValueError('model_access_denied')
            text=data.get('text')
            if (not isinstance(text,str) or not 1<=len(text.strip())<=1500
                    or data.get('before')!=self.unified.settings(cid)['rules_text']):
                raise ValueError('stale_settings')
            self.bot.store.set(cid,'rules_text',text.strip())
            self.assistant.clear_dialogues(cid)
            result={'saved':True}
        elif op=='dismiss_rule':
            case=self.repo.case(cid,int(data['id']))
            if not case or case['source']!='rule' or case['version']!=data['version']:
                raise ValueError('stale_case')
            self.repo.update_case(case['id'],status='corrected')
            result={'saved':True}
        elif op=='cases': result=self.repo.cases(cid,data.get('limit',20))
        elif op=='usage': result=self.repo.usage(cid,data.get('day'))
        elif op=='lists': result={kind:self.repo.listed(cid,kind) for kind in ('user_white','domain_white','domain_black')}
        elif op=='list':
            result={'value':self.repo.list_change(cid,data['kind'],data['value'],actor,data.get('remove',False))}
            if data['kind']=='user_white':
                self.recent.forget_user(cid,int(data["value"]))
                self.assistant.clear_dialogues(cid,int(data['value']))
                if not data.get("remove"):
                    ids=[r[0] for r in self.repo.db.execute(
                        "SELECT message_id FROM ai_history WHERE chat_id=? AND user_id=?", (cid,int(data["value"])))]
                    self.history.invalidate(cid,ids)
        elif op=='memory': result=self.repo.memory(cid)
        elif op=='memory_remove':
            if not self.repo.db.execute('SELECT 1 FROM ai_memory WHERE chat_id=? AND id=?',(cid,int(data['id']))).fetchone(): raise ValueError('memory_not_found')
            self.repo.db.execute("UPDATE ai_memory SET active=0 WHERE chat_id=? AND id=?",(cid,int(data['id'])))
            self.repo.db.execute("DELETE FROM ai_cache WHERE chat_id=?",(cid,)); result={'removed':True}
        elif op=='feedback':
            case=self.repo.case(cid,int(data['case_id']))
            if not case or data.get('version',case['version'])!=case['version']: raise ValueError('stale_case')
            result=self.repo.feedback(cid,int(data['case_id']),actor,data['label'])
            if data["label"]=="normal":
                owner_id=result["id"] if json.loads(result["previous"]).get("bot_owned") else None
                if not owner_id:
                    # Correcting an earlier contributing post also invalidates the mute.
                    owner=self.repo.db.execute(
                        "SELECT c.id FROM ai_cases c WHERE c.chat_id=? AND c.user_id=? AND (c.until_at=0 OR c.until_at>?) "
                        "AND json_extract(c.previous,'$.bot_owned')=1 AND EXISTS "
                        "(SELECT 1 FROM json_each(c.previous,'$.repeat_ids') WHERE value=?) "
                        "ORDER BY c.id DESC LIMIT 1",(cid,result["user_id"],int(time.time()),result["id"])).fetchone()
                    if owner:
                        owner_id=owner[0]
                if owner_id:
                    try:
                        restored=self.unmute(cid,owner_id)
                        if owner_id==result["id"]:
                            result=restored
                        else:
                            result["unmuted_case"]=owner_id
                    except (ValueError,TelegramAPIError) as exc:
                        result={**result,"unmute_error":str(exc) if isinstance(exc,ValueError) else "unmute_needs_review"}
        elif op=='unmute':
            case_id=data.get('case_id')
            if case_id is None:
                row=self.repo.db.execute(
                    "SELECT id FROM ai_cases WHERE chat_id=? AND user_id=? AND json_extract(previous,'$.bot_owned')=1 "
                    "AND (until_at=0 OR until_at>?) ORDER BY id DESC LIMIT 1",
                    (cid,int(data["user_id"]),int(time.time()))).fetchone()
                if not row: raise ValueError('owned_restriction_not_found')
                case_id=row[0]
            case=self.repo.case(cid,int(case_id))
            if not case or data.get('version',case['version'])!=case['version']: raise ValueError('stale_case')
            result=self.unmute(cid,int(case_id))
        elif op=='analyze':
            text=str(data.get('text',''))
            if not 1<=len(text)<=1600: raise ValueError('invalid_text')
            config=unified.screening(self.repo.config(cid))
            msg={'text':text,'chat':{'id':cid},'from':{'id':actor},'message_id':0}
            item=None
            if unified.active(config):
                item=unified.evidence(self.bot,msg,self.unified.settings(cid,config),config,
                                      self.bot.store.word_policy(cid),False,preview=True)
            if item:
                local={**unified.review_gate(item,item["guard_gate"],config),"evidence":item["origins"]}
            else:
                item=rules.prepare(msg)
                local=self._signals(item,config)
            result={'local':local,
                    'memory':bool(rules.remembered(item,self.repo.candidates(item))),'ai_called':False}
        else: raise ValueError('unknown_operation')
        response={'ok':True,'data':result}
        if request_id:
            self.repo.db.execute("INSERT INTO ai_operations VALUES(?,?,?,?,?,?)",(request_id,cid,actor,signature,json.dumps(response,ensure_ascii=False),int(time.time())))
        return response

    def expand(self,cid,current,changes):
        profile=self.config.profiles.get(changes.get("profile",current["profile"]))
        local=ollama.local(profile) and self.bot.access.models(cid) and not self.config.error
        if changes.get("management_mode",current["management_mode"])=="live" and not local:
            if changes.get("management_mode")=="live":
                raise ValueError("local_model_required")
            if "profile" in changes:
                changes={**changes,"management_mode":"enhanced"}
        # A dormant legacy overlay must never come back with the AI master switch.
        toggled = "enabled" in changes and changes["enabled"] != current["enabled"]
        if current["unified_enabled"] and (
                changes.get("unified_enabled") is False or toggled and "unified_enabled" not in changes):
            changes = {**unified.independent_changes(current), **changes}
        return deep.defaults(current,changes,local)

    def submit_control(self,actor,cid,op,data,request_id):
        future=Future()
        try: self.controls.put_nowait((future,actor,cid,op,data,request_id))
        except Full: raise ValueError('management_queue_full') from None
        return future

    def shutdown(self):
        self.closed=True
        self.sweeps.groups.clear()
        self.sweeps.replies.clear()
        self.sweeps.reply_jobs.clear()
        self.recent.groups.clear()
        self.trace.groups.clear()
        self.history.groups.clear()
        if self.server:
            self.server.shutdown(); self.server.server_close()
        if self.executor: self.executor.shutdown(wait=False,cancel_futures=True)
        if self.image_executor: self.image_executor.shutdown(wait=False,cancel_futures=True)
        if self.video_executor: self.video_executor.shutdown(wait=False,cancel_futures=True)
        for flight in self.flights.values():
            if flight['kind'] in ('model','assistant','sweep') and flight['future'].cancelled():
                self.repo.settle(flight['request_id'],{'input':0,'output':0,'total':0},cancelled=True)
