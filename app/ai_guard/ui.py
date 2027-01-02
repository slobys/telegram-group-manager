"""Private controls reuse existing Telegram auth and message editing.

New AI-specific copy is Chinese/English, with English fallback for other UI
locales; existing 26-language menus continue through the original i18n layer.
"""
import json
import secrets
import time
from datetime import datetime
from collections import OrderedDict

from ..i18n import render, msg
from .management import safe_error
from .assistant import FEATURES, FAILURES
from .dialogue import MODES, PRESETS, SETTINGS
from .ollama import local as local_model, SECRET
from .config import ROUTES
from .store import MODERATION_MODES, REPEAT_SETTINGS, REPEAT_CHOICES, REPEAT_STEPS, validate_repeat_steps
from . import deep as management
from . import history, independent, panel, rules, sweeps, unified

REVIEW_OPTIONS = {
    'second_review': ('争议内容 AI 复核', 'AI second review'),
    'risk_enabled': ('近期违规风险评分', 'Recent violation signals'),
    'ad_edits': ('编辑后重新检测', 'Review edited ads'),
    'flexible_rotation': ('跨账号不定时检测', 'Irregular rotations'),
}
SWEEP_LABELS = {"sweep_minutes": ("定时广告筛查（分钟）", "Scheduled review (minutes)"),
                "sweep_count": ("触发条数", "Message trigger"),
                "sweep_capacity": ("缓存容量", "Queue capacity"),
                "sweep_behavior": ("广告与刷屏联查", "Ads and repeat spam"),
                "sweep_cleanup": ("高置信补删", "High-confidence cleanup")}
HISTORY_LABELS = {"history_enabled": ("历史消息缓存","Message history cache"),
                  "history_hours": ("手动范围（小时）","Manual window (hours)"),
                  "history_auto_hours": ("自动深查周期","Automatic review interval"),
                  "history_incremental": ("自动深查范围","Automatic review scope"),
                  "history_auto_cleanup": ("自动深查处理","Automatic review action")}
SWEEP_STATE = {"waiting": ("等待中", "Waiting"), "running": ("筛查中", "Reviewing"),
               "done": ("本轮完成", "Finished"), "offline": ("暂不可用，稍后重试", "Unavailable, retrying later"),
               "budget": ("额度不足，稍后重试", "Insufficient budget, retrying later")}
REVIEW_KEYS = {'ad_mode','review_score',*REVIEW_OPTIONS}


ROUTE_LABELS={
    'ssh':('🔐 SSH 反向隧道','🔐 SSH reverse tunnel'),
    'tailscale':('Tailscale','Tailscale'),
    'wg':('WireGuard','WireGuard'),
    'https':('HTTPS 认证','HTTPS + Bearer'),
}

OPTIONS={
    'qa':('💬 指定问答','💬 Ask the bot'),
    'questions':('🙋 主动答疑','🙋 Answer questions automatically'),
    'review':('⚖️ 群规审核','⚖️ Rule review'),
    'digest':('🗒 总结采样','🗒 Collect excerpts'),
    'daily':('📅 自动日报','📅 Daily group post'),
}
REPLY_FORMATS={
    'rich':('自动排版','Formatted'),
    'plain':('纯文本','Plain text'),
}
DIALOGUE_LABELS={
    'dialogue':('🧠 对话记忆','🧠 Conversation memory'),
    'dialogue_mode':('记忆模式','Sharing mode'),
    'followups':('💬 直接续聊（无需问号）','💬 Continue without a question mark'),
    'dialogue_turns':('记忆轮数','Turns'),
    'dialogue_minutes':('有效期（分钟）','Lifetime in minutes'),
    'dialogue_chars':('历史字数上限','History characters'),
}
MODE_HELP={
    'personal':('只有提问者回复自己的 AI 答案才能接上前文。','Only the asker can continue by replying to their AI answer.'),
    'reply':('任何成员都能回复 AI 答案继续讨论。各条回复分开，单独提问另起对话。','Anyone can reply to an AI answer. Replies branch separately. Standalone questions start fresh.'),
    'topic':('在 Telegram 话题中，单独发 /ask 或 @机器人 会接上最近的指定问答。手动回复优先，主动答疑不改变主讨论。普通群按回复共享。','In a forum topic, /ask or a mention continues the latest explicit Q&A. Replies take priority. Auto-answers do not redirect the discussion. Other chats use shared replies.'),
}

DOC='https://slobys.github.io/telegram-group-manager/moderation/ai-guard.html'


_PITCH_LABELS = {
    "card_counterfeit": ("名片广告 · 仿钞招揽", "Contact ad · counterfeit cash"),
    "card_gambling": ("名片广告 · 博彩彩金", "Contact ad · gambling bonus"),
    "card_promotion": ("名片广告 · 明确推广组合", "Contact ad · explicit promotion"),
    "daily_bait": ("暗语高薪招揽", "Coded daily pay pitch"),
}


class GuardUI:
    def __init__(self,bot):
        self.bot=bot; self.drafts=OrderedDict(); self.choices=OrderedDict()

    def text(self,uid,cn,en):
        locale=self.bot.store.ui_language(uid)
        if locale=='zh-CN': return cn
        translated=render(msg(cn),locale)
        return translated if translated!=cn else en

    def choice(self,uid,cid,value):
        token=secrets.token_hex(5); self.choices[token]=(uid,cid,time.monotonic()+600,value)
        while len(self.choices)>500: self.choices.popitem(last=False)
        return token

    def get_choice(self,uid,cid,token):
        value=self.choices.get(token)
        if not value or value[:2]!=(uid,cid) or value[2]<time.monotonic(): raise ValueError('stale_choice')
        return value[3]

    def page(self,uid,cid,tab='home'):
        ai=self.bot.ai; conf=ai.repo.config(cid); b=self.bot._button
        models=self.bot.access.models(cid)
        tr=lambda cn,en:self.text(uid,cn,en)
        kb=[]; lines=[tr('🧠 AI 智能群管','🧠 AI group moderation')]
        route=lambda action,arg:f'ag:{cid}:{action}:{arg}'
        profile=ai.config.profiles.get(conf['profile']) if models else None
        def route_name(p):
            if not p or not p.route: return tr('未选快捷线路','No quick route')
            return (tr('默认 · ','Default · ') if p.name=='home' else '')+tr(*ROUTE_LABELS[p.route])
        choice=tr(*independent.MODES[conf["decision_mode"]])
        repeat_label=tr("🔇 AI 累计禁言","🔇 Repeat ad mute")
        repeat_state=tr("关闭","Off")
        if conf["ai_repeat_mute"]:
            repeat_state=tr("开启","On") if independent.repeat_active(conf) and not self.bot.store.settings(cid)["observe_only"] else tr("暂停","Paused")
        repeat_button=b(repeat_label+" · "+repeat_state,route("view","repeat"))
        decision_button=b(tr("🧠 AI 独立判定 · ","🧠 AI decisions · ")+choice,route("view","decision"))
        manage_button=b(tr("🧭 管理模式 · ","🧭 Management · ")+tr(*management.MODES[conf["management_mode"]]),route("view","manage"))
        diagnostic_button=b(tr("🔍 漏删原因诊断","🔍 Missed deletions"),route("view","diagnostic"))
        if tab in ("manage","diagnostic","models") and not models:
            raise ValueError("model_access_denied")
        if tab=="manage":
            lines += [tr("🧭 当前模式 · ","🧭 Current mode · ")+tr(*management.MODES[conf["management_mode"]]),
                      tr("节能少送审，增强实时查疑点。深度再分批查普通消息。实时会逐条送审可审核文字，消耗最高。",
                         "Economy sends fewer posts. Enhanced checks suspects. Deep adds batches. Live sends eligible text immediately at the highest cost."),
                      tr("上下文仅供本地 Ollama 参考。每次只看同人同话题之前的脱敏片段。跨账号按同话题 3 小时内重复人数判断，仍需 AI 高置信确认。",
                         "Local Ollama only. Prior masked snippets from this author and topic. Coordinated spam requires repeated posts in one topic within 3h and a high-confidence hit.")]
            if local_model(profile) and conf["enabled"] and not unified.active(conf):
                kb.append([b(tr("⭐ 应用 AI 主动审核推荐参数","⭐ Apply proactive AI settings"),route("quick","recommended"))])
                lines.append(tr("推荐使用主动审核。普通文字和说明无需命中关键词，1 分钟或 10 条先到先查。处罚方式单独设置。",
                                "Proactive checks eligible text and captions without keywords every 1 min or 10 posts. Actions stay separate."))
            if not local_model(profile):
                lines.append(tr("普通消息批量与上下文只用本地 Ollama。当前按原实时规则处理疑点。","Batch and context require local Ollama. Only live suspects are reviewed."))
            if not ai.sweeps.available(cid,conf):
                lines.append(tr("批量审核未运行。检查总开关、语义识别、本地 Ollama、额度与定时筛查。",
                                "Batch review inactive. Check master, semantics, local Ollama, quota and timer."))
            else:
                count=conf["sweep_count"]
                lines.append(tr("批量审核 · ","Batch · ")+str(conf["sweep_minutes"])+tr(" 分钟"," min")+
                             ((tr(" 或 "," or ")+str(count)+tr(" 条"," posts")) if count else ""))
            if not conf["sweep_behavior"] or conf["management_mode"] not in management.ACTIVE:
                lines.append(tr("上下文和跨账号联查暂停。需选深度或实时，并打开广告与刷屏联查。",
                                "Context and coordination paused. Select Deep or Live and enable repeat spam checks."))
            if self.bot.store.settings(cid)["cross_flood_mode"]=="observe":
                lines.append(tr("原跨账号防刷屏正在观察，跨账号联查不会批量删除。","Cross-account guard in observation. No coordinated cleanup."))
            if not conf["sweep_cleanup"] or not ai.sweeps.can_remove(cid,conf):
                lines.append(tr("当前批量筛查不删帖。需要自动处罚及高置信补删。","Review only. Cleanup requires enforcement and high-confidence cleanup."))
            opts=[b(("✅ " if conf["management_mode"]==k else "")+tr(*v),route("manage",k))
                  for k,v in management.MODES.items() if k!="legacy"]
            kb.extend([opts[:2],opts[2:]])
            for key,prefix,unit in (("context_limit","ctx",tr("上下文","Context")),("cross_authors","cross",tr("账号","Users"))):
                kb.append([b(("✅ " if conf[key]==n else "")+unit+" "+(str(n) if n else tr("关","off")),route("manage",prefix+str(n)))
                           for n in management.LIMITS[key]])
            kb += [[b(tr("🕒 定时广告筛查","🕒 Scheduled review"),route("view","sweep")),
                    b(tr("🗂 历史深查","🗂 History"),route("view","history"))],[decision_button],[diagnostic_button]]
        elif tab=="diagnostic":
            stats=self.bot.store.stats(cid)
            usage=ai.repo.usage(cid)
            pending,_,_,_,state,_=ai.sweeps.status(cid)
            lines += [tr("🔍 漏删原因诊断 · 今日","🔍 Missed deletions · Today"),
                      tr("进入审核 ","Reviewed ")+str(usage["checked"])+tr(" · 实时送审 "," · Live ")+str(stats.get("deep_live",0))+
                      tr(" · 批量送审 "," · Batch ")+str(stats.get("deep_posts",0))+tr(" · 复用 "," · Reused ")+str(stats.get("sweep_reused",0)+usage["cached"]),
                      tr("筛查疑点 ","Sweep hits ")+str(stats.get("sweep_hits",0))+tr(" · AI 已删 "," · AI deleted ")+str(usage["deleted"])+
                      tr(" · 待复核 "," · Review ")+str(usage["pending_review"]),
                      tr("请求 ","Requests ")+str(usage["requests"])+tr(" · 失败 "," · Failed ")+str(usage["failures"])+
                      f' · Tokens {usage["tokens"]}/{conf["daily_tokens"]}',
                      tr("待查 ","Queued ")+str(pending)+tr(" · 过期或超限 "," · Expired/full ")+str(stats.get("sweep_overflow",0)+stats.get("sweep_expired",0))]
            if not management.proactive(conf):
                lines.append(tr("未使用主动审核。需要扩大覆盖时，请在防护模式查看推荐参数。",
                                "Proactive review is off. See Protection for recommended coverage."))
            elif not ai.sweeps.available(cid,conf):
                lines.append(tr("主动审核未能批量送审，请检查自动筛查和本地模型。",
                                "Proactive batches are unavailable. Check the schedule and local model."))
            if management.proactive(conf):
                queued=len(ai.sweeps.groups.get(cid,{}).get("held",{}))
                lines.append(tr(f"主动审核 · 暂留 {queued} 条，等新证据再查",f"Proactive · {queued} held for new evidence"))
                lines.append(tr("实时转批查 ","Fallback ")+str(stats.get("proactive_fallback",0))+
                             tr(" · 相似线索 "," · Related ")+str(stats.get("proactive_related",0))+
                             tr(" · 再查 "," · Reopened ")+str(stats.get("proactive_reopened",0))+
                             tr(" · 自动重试 "," · Retried ")+str(stats.get("proactive_retry",0)))
            if not conf["enabled"] or not conf["semantic_enabled"] or not profile or ai.config.error:
                lines.append(tr("⚠️ 请检查 AI 总开关、语义识别与模型配置。","⚠️ Check the master switch, semantics and profile."))
            if conf["observe_only"] or self.bot.store.settings(cid)["observe_only"]:
                lines.append(tr("⚠️ 仅检测，不执行自动删除。","⚠️ Detection only."))
            if conf["decision_mode"]=="conservative":
                lines.append(tr("⚠️ 保守模式下，模型独立判断仅供复核。","⚠️ Conservative mode. Model-only hits require review."))
            if conf["enabled"]:
                if self.bot.bot_can(cid,"can_delete_messages"):
                    lines.append(tr("✅ 已确认删除消息权限","✅ Delete permission confirmed"))
                else:
                    lines.append(tr("⚠️ 无法确认删除权限，请检查机器人管理员权限。","⚠️ Could not verify delete permission. Check bot admin rights."))
            if usage["tokens"]>=conf["daily_tokens"]:
                lines.append(tr("⚠️ 今日群额度已用完或为零。","⚠️ Group budget exhausted or zero."))
            if models and profile and conf["enabled"] and conf["semantic_enabled"]:
                left=max(0,conf["daily_tokens"]-usage["tokens"])
                needed=ai.sweeps.groups.get(cid,{}).get("needed",0) if state=="budget" and pending else 0
                used=ai.repo.db.execute("SELECT coalesce(sum(charged),0) FROM ai_requests WHERE profile=? AND day=?",
                                        (profile.pool,usage["day"])).fetchone()[0]
                if needed:
                    lines.append(tr(f"单条预留约 {needed} Token，本群剩余 {left}。预留量不等于实际用量。",
                                    f"One post needs a reservation of ~{needed} tokens. Group remaining {left}. Actual usage may differ."))
                if left < max(1,needed):
                    lines.append(tr("本群额度不足，可调高额度或等次日重试。","Insufficient group budget. Raise the cap or wait until tomorrow."))
                    kb.append([b(tr("💰 每日额度","💰 Daily cap"),route("edit","budget"))])
                if profile.daily_tokens-used < max(1,needed):
                    lines.append(tr("⚠️ 模型共享额度不足，请联系部署者。","⚠️ Shared model budget insufficient. Contact the operator."))
            if not ai.sweeps.available(cid,conf) or not conf["sweep_cleanup"]:
                lines.append(tr("⚠️ 批量补删未运行。","⚠️ Batch cleanup inactive."))
            if not conf["sweep_behavior"] or conf["management_mode"] not in management.ACTIVE or not conf["cross_authors"]:
                lines.append(tr("跨账号 AI 联查已暂停。","Coordinated AI checks paused."))
            if state in ("offline","budget"):
                lines.append(tr(*management.REASONS[state]))
            lines.append(tr("最近处理 · 只显示消息编号和结果。批量含历史复查，次数可重复。","Recent outcomes by message ID. Counts include history and repeat checks."))
            ids=list(ai.trace.groups.get(cid,{}))[-10:]
            if not ids:
                ids=[r["message_id"] for r in reversed(ai.repo.cases(cid,10))]
            lines += [f"#{mid} · "+tr(*management.REASONS[ai.trace.reason(ai.repo,cid,mid)]) for mid in reversed(ids)]
            if models and local_model(profile) and conf["enabled"] and conf["semantic_enabled"]:
                kb.append([b(tr("🧪 模型识别自测 · 1 次请求","🧪 Model check · 1 request"),route("run","audit_test"))])
            kb += [[b(tr("🔎 按消息编号查询","🔎 Look up message ID"),route("edit","diagnose"))],
                   [b(tr("📋 筛查记录","📋 Findings"),route("view","findings")),b(tr("📋 违规处理记录","📋 Cases"),route("view","cases"))],[manage_button]]
        elif tab=="home":
            summary,kb=panel.home(ai,cid,conf,models,profile,tr,b,route)
            return lines[0]+"\n\n"+summary,kb
        elif tab=="penalty":
            lines.append(tr("⚖️ 处罚设置 · ","⚖️ Actions · ")+panel.penalty(conf,tr))
            if not conf["enabled"]:
                lines.append(tr("总开关已关闭。请先开启防护。","Enable protection first."))
            if self.bot.store.settings(cid)["observe_only"]:
                lines.append(tr("全局观察中。要执行处罚，请到「智能反垃圾」关闭「仅观察内容过滤」。",
                                "Global observation is on. Turn it off in Anti-spam before enforcement."))
            if not unified.active(conf):
                lines.append(tr("这里只调整 AI 处罚。原反垃圾、违禁词、防刷屏仍按各自规则执行。",
                                "AI only. Independent spam and flood penalties still apply."))
            if conf["penalty_mode"]=="repeat":
                lines.append(self.repeat_summary(uid,conf))
            elif conf["penalty_mode"]=="legacy" and not unified.delete_only(conf):
                lines.append(tr("旧版 AI 禁言阶梯 · ","Legacy AI ladder · ")+" → ".join(self.repeat_duration(uid,n) for n in conf["mute_minutes"]))
                if conf["ai_repeat_mute"]:
                    lines.append(tr("AI 独立判定 · ","AI only · ")+self.repeat_summary(uid,conf))
            lines.append(tr("仅检测只记结果。只删除不禁言。累计禁言只统计成功自动删除的新广告，普通刷屏和历史补删不计。",
                            "Detect only logs results. Delete only never mutes. Only new, automatically deleted ads count. Floods and historical cleanup do not."))
            if not conf["sweep_cleanup"] and conf["sweep_minutes"]:
                lines.append(tr("定时筛查仅记录，补删需在「自动筛查」单独开启。","Scheduled checks only report. Enable cleanup under Auto review."))
            if models and conf["penalty_mode"]!="repeat":
                target={**conf,**panel.repeat_changes(conf)}
                lines.append(tr("选择累计禁言后 · ","If enabled · ")+self.repeat_summary(uid,target))
            current="observe" if conf["observe_only"] else conf["penalty_mode"]
            for action,labels in panel.ACTIONS.items():
                if action=="repeat" and not models: continue
                if action=="legacy": continue
                prefix="✅ " if current==action else ""
                kb.append([b(prefix+tr(*labels),route("quick",action))])
            if models:
                kb.append([b(tr("⚙️ 累计次数与禁言时长","⚙️ Repeat settings"),route("view","repeat"))])
            if conf["penalty_mode"]=="legacy":
                kb.append([b(tr("⏱️ 修改旧版 AI 禁言阶梯","⏱️ Legacy AI mute ladder"),route("edit","policy"))])
        elif tab=="advanced":
            lines.append(tr("⚙️ 高级设置","⚙️ Advanced settings"))
            selected=tr(*MODERATION_MODES[conf["ad_mode"]])
            if conf["enabled"] and (conf["penalty_mode"]!="legacy" or conf["observe_only"]):
                kb.append([b(tr("↩️ 使用旧版 AI 处罚","↩️ Use legacy AI actions"),route("quick","legacy"))])
            if unified.active(conf):
                kb.append([b(tr("🛡 旧版统一防护","🛡 Legacy protection"),route("view","unified"))])
            elif models and conf["enabled"]:
                kb.append([b(tr("✨ 应用 AI 推荐参数","✨ Apply AI preset"),route("quick","recommended"))])
            if models:
                kb.append([b(tr("🏠 Ollama 本地助手","🏠 Ollama assistant"),route("view","assistant")),
                           b(tr("🗂 历史深查","🗂 History"),route("view","history"))])
            kb.append([b(tr("🛡 审核模式与防误伤 · ","🛡 Ad policy · ")+selected,route("view","adpolicy"))])
            if models:
                kb.append([decision_button])
            for key,cn,en in (("local_enabled","本地组合与广告记忆","Local rules and memory"),
                              ("semantic_enabled","AI 语义识别","AI semantics"),("images_enabled","图片与二维码识别","Images and QR")):
                if key=="semantic_enabled" and not models: continue
                kb.append([b(("✅ " if conf[key] else "⭕ ")+tr(cn,en),route("toggle",key))])
            kb += [[b(tr("⚙️ 模型与策略","⚙️ Models and policy"),route("view","config")),b(tr("🧠 广告记忆库","🧠 Memory"),route("view","memory"))],
                   [b(tr("👥 黑白名单","👥 Lists"),route("view","lists")),b(tr("🧪 测试本地规则","🧪 Test local rules"),route("edit","test"))]]
        elif tab=="decision":
            lines += [tr("🧠 AI 独立判定 · ","🧠 Independent AI decisions · ")+choice,
                      tr("本地证据不足时，实时审核、定时和立即筛查共用此设置。默认只删对应消息。可单独开启累计禁言，不增加模型请求。",
                         "Applies to live and scheduled or manual reviews without local evidence. Delete only by default. Optional repeat mute uses no extra model calls."),
                      tr("保守 · 需要本地证据\n智能增强 · 98% 直接删，95% 起二审\n严格 · 95% 直接删，90% 起二审\n主动审核 · 95% 可删，85% 起二审，70% 起结合新证据再查",
                         "Conservative · requires local evidence\nEnhanced · 98% delete, 95% verify\nStrict · 95% delete, 90% verify\nProactive · 95% delete, 85% verify, 70% revisit with fresh evidence")]
            if conf["decision_mode"]!="conservative":
                lines.append(tr("昵称与短句联合判断 · 只向本群模型提供相关昵称词组和正文。确认广告自动删此条，不需人工确认。",
                                "Short availability posts use only a matching name fragment and text. Confirmed ads are removed automatically."))
                direct, check=independent.cutoffs(conf)
                levels=tr(f"本群实际门槛 · {direct:.0%} 起直接删",f"Effective · delete at {direct:.0%}")
                if check<direct:
                    levels+=tr(f"，{check:.0%} 起二审，两次都达标才删。",f", verify from {check:.0%}. Both reviews must pass.")
                if conf["decision_mode"]=="proactive":
                    levels+=tr(f' 复审至少 {max(check,unified.screening(conf)["threshold"]):.0%}。', f' Final vote ≥ {max(check,unified.screening(conf)["threshold"]):.0%}.')
                    if not (management.active(conf) and ai.sweeps.available(cid,conf)):
                        lines.append(tr("新证据再查需本地 Ollama、深度或实时管理，并开启自动筛查和广告与刷屏联查。",
                                        "New evidence requires local Ollama, Deep or Live, scheduled and repeat checks."))
                lines.append(levels+tr(" 群阈值和统一预设从严。"," Higher group or unified thresholds apply."))
                lines.append(tr("类别为「其他」的高分广告也要二审。二审占用额度，分歧或失败时不删。","High scores marked Other also need verification. Checks use budget. No deletion on disagreement or failure."))
            if (not (conf["enabled"] and conf["semantic_enabled"] and profile and conf["daily_tokens"])
                    or ai.config.error or profile.provider!="ollama" and not profile.key):
                lines.append(tr("⚠️ 请检查 AI 总开关、语义识别、模型和额度。","Check master switch, semantics, model and budget."))
            if conf["observe_only"] or self.bot.store.settings(cid)["observe_only"]:
                lines.append(tr("🔎 仅检测或全局观察中，不执行删除。","Detect only or global observation. No deletion."))
            if not (conf["sweep_minutes"] and conf["sweep_cleanup"]):
                lines.append(tr("🕒 要补删漏网广告，请开启定时筛查和高置信补删。","Enable scheduled review and high-confidence cleanup to catch missed ads."))
            elif ai.sweeps.available(cid,conf) and not (conf["observe_only"] or self.bot.store.settings(cid)["observe_only"]):
                lines.append(tr("✅ 已开启定时筛查和高置信补删。","Scheduled review and high-confidence cleanup are active."))
            stats=self.bot.store.stats(cid)
            removed=stats.get("guard_independent_deleted",0)
            checks=stats.get("guard_verify_requests",0)
            lines.append(tr(f"今日独立删除 {removed} · 二审请求 {checks}",f"Today · AI-only deletes {removed} · verification requests {checks}"))
            for key,labels in independent.MODES.items():
                kb.append([b(("✅ " if key==conf["decision_mode"] else "")+tr(*labels),route("decision",key))])
            kb.append([repeat_button])
            kb += [[b(tr("🕒 定时广告筛查","🕒 Scheduled review"), route("view","sweep")),
                    b(tr("📋 违规处理记录","📋 Cases"),route("view","cases"))],
                   [b(tr("⚙️ 模型与策略","⚙️ Models and policy"),route("view","config"))]]
        elif tab=="repeat":
            lines.append(repeat_label+" · "+repeat_state)
            lines.append(self.repeat_summary(uid,conf))
            if conf["penalty_mode"]=="repeat":
                lines.append(tr("本群按账号合并累计新广告，含本地确认与 AI 独立判定。只算成功自动删除的消息。",
                                "New automatically deleted ads count per member, including confirmed local and model-only decisions."))
            else:
                lines.append(tr("原策略下只累计本群同账号新发、AI 独立判定且自动删除成功的广告。实时、定时和立即筛查共用次数。",
                                "The original policy counts new automatic AI-only deletions. Live, scheduled and manual scans share the counter."))
            lines.append(tr("仅删此条、历史补删和待复核不计。成功禁言或修改累计设置后重新累计，不影响原禁言阶梯。只支持超级群。",
                            "Manual deletions, older findings and pending reviews never count. Muting or changing these settings resets the count. Separate from the mute ladder. Supergroups only."))
            if not independent.repeat_active({**conf,"ai_repeat_mute":True}) or self.bot.store.settings(cid)["observe_only"]:
                lines.append(tr("⚠️ 请在「处罚设置」启用累计禁言，并开启 AI 总开关和语义识别。AI 独立判定需选智能增强或严格，并关闭全局观察。",
                                "Requires AI, semantics, Enhanced or Strict, enforcement and global observation off. Unified delete-only pauses this feature."))
            total=self.bot.store.stats(cid).get("guard_repeat_mutes",0)
            lines.append(tr(f"今日累计禁言 {total} 次",f"Repeat mutes today · {total}"))
            kb.append([b(tr("关闭累计禁言","Disable repeat mute") if conf["ai_repeat_mute"] else
                         tr("开启累计禁言","Enable repeat mute"),route("repeat","toggle"))])
            ladder=conf["ai_repeat_ladder"]
            single=ladder and conf["ai_repeat_single"]
            kb.append([b(("✅ " if not ladder else "")+tr("固定时长","Fixed duration"),route("repeat","fixed")),
                       b(("✅ " if ladder else "")+tr("阶梯处罚","Escalating mutes"),route("repeat","ladder"))])
            if ladder:
                kb.append([b(("✅ " if not single else "")+tr("每轮累计","Count each round"),route("repeat","each")),
                           b(("✅ " if single else "")+tr("再犯 1 条","1 ad after unmute"),route("repeat","single"))])
                lines.append(tr("「每轮累计」每次都要达到设定条数。「再犯 1 条」只在首次累计，解禁后每次再发 1 条广告就升档，最高为第三档。",
                                "Choose whether to count a full set of ads each round or just one new ad after the first mute. Tier 3 is the maximum."))
                lines.append(tr("仅成功禁言计一轮。手动解禁保留轮次，误判纠正撤销该轮。",
                                "Only successful ladder mutes count. Unmuting keeps a round, correcting it removes it."))
            for key,options in REPEAT_CHOICES.items():
                if ladder and key=="ai_repeat_minutes":
                    continue
                def label(n):
                    if key=="ai_repeat_count":
                        if single: return tr(f"首轮 {n} 条",f"First · {n} posts")
                        return tr(f"{n} 次",f"{n} posts")
                    if key=="ai_repeat_hours": return tr(f"{n} 小时内",f"In {n}h")
                    if n==10080: return tr("禁 7 天","Mute 7d")
                    return tr(f"禁 {n} 分",f"Mute {n}m") if n<60 else tr(f"禁 {n//60} 小时",f"Mute {n//60}h")
                buttons=[b(("✅ " if conf[key]==n else "")+label(n),route("repeat",key+"="+str(n))) for n in options]
                width=2 if len(options)==4 else 3
                kb.extend(buttons[i:i+width] for i in range(0,len(buttons),width))
            if ladder:
                kb.append([b(tr("⏱ 修改三档时长","⏱ Edit three tiers"),route("edit","repeat_steps")),
                           b(tr("恢复默认阶梯","Default tiers"),route("repeat","defaults"))])
            kb += [[b(tr("📋 违规处理记录","📋 Cases"),route("view","cases"))],[decision_button]]
        elif tab=="sweep":
            if models:
                kb.append([manage_button,diagnostic_button])
            minutes=conf["sweep_minutes"]
            count,capacity=conf["sweep_count"],conf["sweep_capacity"]
            pending,checked,hits,_,state,eta=ai.sweeps.status(cid)
            stats=self.bot.store.stats(cid)
            missed=stats.get("sweep_overflow",0)+stats.get("sweep_expired",0)
            ready=ai.sweeps.available(cid,conf)
            auto=conf["sweep_cleanup"] and not (conf["observe_only"] or self.bot.store.settings(cid)["observe_only"])
            lines += [tr("🕒 定时广告筛查","🕒 Scheduled ad review"),
                      tr("只补查初筛放过的文字和媒体说明。每批最多 8 条，仅发给本地 Ollama。待查内容保留在内存中，最长 7 小时。",
                         "Local Ollama rechecks passed text and captions in batches of up to 8. Pending excerpts stay in RAM for up to 7h."),
                      tr("本地模板至少 95%，明确招揽至少 98%。模型独立判定的新消息可按设置累计禁言。",
                         "Local templates require 95%, explicit offers 98%. New AI-only findings use the optional repeat mute policy.")]
            kb.append([decision_button])
            if conf["ai_repeat_mute"]:
                kb.append([repeat_button])
            if not local_model(profile):
                lines.append(tr("请先在「模型设置」选择本地 Ollama。","Select local Ollama first."))
            elif not ready and (minutes or not (conf["semantic_enabled"] and conf["enabled"] and conf["daily_tokens"])):
                lines.append(tr("请开启 AI 群管和语义识别，检查每日额度。","Enable AI moderation and semantics and check budget."))
            if ready and unified.screening(conf)["ad_mode"]=="full":
                lines.append(tr("全量审核已送审普通文字。建议改用智能增强搭配定时筛查。",
                                "Full review already sends ordinary text. Use Enhanced with scheduled review instead."))
            if ready and management.active(conf) and conf["cross_authors"]:
                lines.append(tr(f'跨账号联查 · {conf["cross_authors"]} 人 · 上下文 {conf["context_limit"]} 条',
                                f'Distinct authors {conf["cross_authors"]} · Context {conf["context_limit"]}'))
            if minutes and conf["sweep_behavior"]:
                lines.append(tr("联查中 · 短广告二审。3 小时内同人同话题重复 3 条，AI 确认刷屏后可一起补删。",
                                "Review short pitches twice. AI-confirmed spam from 3 copies by one sender in a topic within 3h can be removed together."))
            if ready and management.proactive(conf) and management.active(conf) and conf["local_enabled"]:
                lines.append(tr("外部频道同帖同短评 · 30 分钟内同人 3 次","Same external post and reply · 3 times by one member in 30 min")
                             +(tr("，或两人各 2 次"," or twice each by two members") if conf["cross_authors"] else "")
                             +tr("。只补删，不禁言。"," · Delete only."))
                lines.append(tr("同频道换帖换短评也联查。疑似引流仅送匿名短评给本地模型，按条复核。",
                                "Checks changing posts and replies too. Only short comments go to local AI, never the quote."))
            if minutes:
                trigger=tr(f"{minutes} 分钟",f"{minutes} min")
                if count:
                    trigger+=tr(f" 或 {count} 条，先到先查",f" or {count} posts, whichever comes first")
                lines.append(tr("触发条件 · ","Trigger · ")+trigger)
            else:
                lines.append(tr("当前关闭，确认开启后开始收集。","Off. Collection starts after confirmation."))
            if ready:
                lines += [f"{profile.model} · "+(tr("高置信补删","High-confidence cleanup") if auto else tr("仅复核","Review only")),
                          tr(*SWEEP_STATE[state])+tr(f" · 待查 {pending}/{capacity} · 本轮已查 {checked} · 疑点 {hits}",
                                                     f" · Pending {pending}/{capacity} · Checked {checked} · Findings {hits}")]
                if auto:
                    lines.append(tr("立即筛查还会复查近 24 小时的实时和筛查疑点，最多 20 条。达标才补删。",
                                    "Review now also rechecks up to 20 live and scheduled findings from the last 24h. Only eligible posts are deleted."))
                elif conf["sweep_cleanup"]:
                    lines.append(tr("⚠️ 仅检测或全局观察生效中，已暂停补删。","⚠️ Detect-only or global observation pauses cleanup."))
                if pending and state in ("offline","budget"):
                    lines.append(tr(f"约 {eta} 分钟后重试，积压消息保留。",f"Retry in ~{eta} min. Backlog retained."))
                elif pending and state!="running":
                    remaining=tr(f" 或再收 {count-pending} 条",f" or {count-pending} more posts") if count>pending else ""
                    lines.append(tr(f"约 {eta} 分钟后",f"In ~{eta} min")+remaining if eta else tr("已达到条件，等待模型空闲","Ready, waiting for model"))
                if pending*5 >= capacity*4:
                    lines.append(tr("⚠️ 队列已达八成，请检查模型连接和额度。","⚠️ Queue at least 80% full. Check model and budget."))
            total=stats.get("sweep_checked",0)
            reused=stats.get("sweep_reused",0)
            findings=stats.get("sweep_hits",0)
            lines.append(tr(f"今日已查 {total} · 疑点 {findings} · 去重复用 {reused} · 超限或过期遗漏 {missed}",
                            f"Today · Checked {total} · Findings {findings} · Reused {reused} · Overflow/expired {missed}"))
            if ready:
                counts=ai.sweeps.summary(cid)
                queued=counts.get("pending",0)+counts.get("retrying",0)
                reviews=counts.get("needs_review",0)
                removed=stats.get("sweep_deleted",0)
                lines.append(tr(f"今日已补删 {removed} · 近 24 小时待复核 {reviews} · 排队或重试 {queued}",
                                f"Deleted today {removed} · Last 24h: to review {reviews} · queued/retrying {queued}"))
                if counts.get("missing_permissions"):
                    lines.append(tr("⚠️ 有消息因权限不足或成员保护未删除，见筛查记录。",
                                    "⚠️ Some messages were protected or could not be removed. See findings."))
            if not minutes or (minutes,count,capacity)!=(30,80,500):
                kb.append([b(tr("⭐ 推荐省资源 · 30 分钟或 80 条 · 缓存 500","⭐ 30 min or 80 posts · capacity 500"), route("sweep","preset"))])
            choices=[]
            for n in sweeps.INTERVALS:
                label=tr("关闭","Off") if not n else (str(n)+tr(" 分钟"," min") if n<60 else str(n//60)+tr(" 小时"," h"))
                choices.append(b(("✅ " if n==minutes else "")+label,route("sweep",n)))
            kb.extend(choices[i:i+3] for i in range(0,len(choices),3))
            if minutes:
                triggers=[b(("✅ " if n==count else "")+(tr(f"满 {n} 条",f"At {n}") if n else tr("仅计时","Timer only")),
                            route("sweep",f"count{n}")) for n in sweeps.COUNTS]
                kb.extend([triggers[:3],triggers[3:]])
                kb.append([b(("✅ " if n==capacity else "")+tr(f"缓存 {n}",f"Cap {n}"),
                             route("sweep",f"cap{n}")) for n in sweeps.CAPACITIES])
                kb.append([b(("✅ " if conf["sweep_behavior"] else "⭕ ")+tr("广告与刷屏联查","Ads and repeat spam"),route("sweep","behavior"))])
                kb.append([b(("✅ " if conf["sweep_cleanup"] else "⭕ ")+tr("高置信补删","High-confidence cleanup"),route("sweep","cleanup"))])
            if ready:
                label=tr("立即筛查并补删","Review and clean up now") if auto else tr("立即筛查","Review now")
                kb.append([b(label,route("sweep","now"))])
            if models:
                kb.append([b(tr("🗂 历史消息深度筛查","🗂 Deep history review"),route("view","history"))])
            kb.append([b(tr("📋 筛查记录","📋 Review findings"),route("view","findings"))])
        elif tab=="history" and models:
            enabled, hours = conf["history_enabled"], conf["history_hours"]
            ready = ai.sweeps.available(cid,conf)
            auto = conf["sweep_cleanup"] and ai.history.can_remove(cid,conf)
            interval = conf["history_auto_hours"]
            smart, clean = conf["history_incremental"], conf["history_auto_cleanup"]
            total, eligible = ai.history.counts(cid,hours)
            pending, checked, hits, dropped, state, eta = ai.history.status(cid)
            lines += [tr("🗂 历史消息深度筛查","🗂 Deep history review"),
                      tr(f"近 24 小时缓存 {total}/{history.CAPACITY} 条 · 手动 {hours} 小时内候选 {eligible} 条",
                         f"Cached in 24h {total}/{history.CAPACITY} · Candidates in {hours}h · {eligible}"),
                      tr("只查开启后保留的文字和媒体说明，包括之前判为正常的消息。不能读取 Telegram 旧聊天。",
                         "Review passed text and captions saved since enabling. No Telegram history download."),
                      tr("本地 Ollama 每批最多 8 条，30 分钟内不重复深查。补删不计次、不禁言。",
                         "Local Ollama · Up to 8 per batch. No repeat deep check for 30 min. No strikes or mutes.")]
            if not ready:
                lines.append(tr("先开启定时广告筛查，检查本地 Ollama、语义识别和额度。",
                                "Enable scheduled review and check local Ollama, semantics and budget."))
            if enabled and not conf["enabled"]:
                lines.append(tr("AI 已关闭。历史深查已暂停，保留设置，不缓存消息。",
                                "AI is off. History preferences are saved but no messages are cached."))
            elif enabled:
                if interval:
                    times = ai.history.timing(cid)
                    def display_time(stamp):
                        return (datetime.fromtimestamp(stamp,self.bot.store.tz).strftime("%m-%d %H:%M")
                                if stamp else tr("暂无","—"))
                    running = ai.history.groups.get(cid,{}).get("interval")
                    due = (tr("本轮进行中","In progress") if running else
                           tr("到期等待中","Due, waiting") if times and times[1] <= time.time() else
                           display_time(times[1] if times else 0))
                    lines.append(tr(f"⏱ 自动深查 · 每 {interval} 小时",f"⏱ Automatic review · Every {interval}h")
                                 + " · " + (tr("智能增量","Incremental") if smart else tr("全量复查","Full review"))
                                 + " · " + (tr("自动补删","Cleanup") if auto and clean else tr("仅记录","Report only"))
                                 + "\n" + tr("上次完成 ","Last finished ") + display_time(times[0] if times else 0)
                                 + tr(" · 下次 "," · Next ") + due + f" ({self.bot.store.tz})")
                else:
                    lines.append(tr("⏸ 自动深查已关闭，仍可手动复查。","⏸ Automatic review is off. Manual review is available."))
                lines.append(tr("手动补删可用。广告二审通过才删，刷屏须有重复证据。",
                                "Manual cleanup available. Ads require a second vote. Floods require repeat evidence.") if auto else
                             tr("仅记录。补删需开启高置信补删、自动处罚，关闭全局观察，选非保守模式。统一防护还需允许历史回删。",
                                "Report only. Enable cleanup and enforcement, disable observation, choose a non-conservative mode and allow unified backfill."))
                if state=="budget":
                    lines.append(tr("深查批次最多用到群或模型日额度的 80%，余量留给实时审核和二审。",
                                    "Deep batches stop at 80% of group or model budget to leave room for live checks and verification."))
                if not conf["sweep_behavior"]:
                    lines.append(tr("刷屏联查已关闭，可返回定时广告筛查开启。","Repeat spam checks are off. Enable under scheduled review."))
                lines.append(tr(*SWEEP_STATE[state])+tr(f" · 待查 {pending} · 已查 {checked} · 疑点 {hits} · 过期 {dropped}",
                                                       f" · Pending {pending} · Checked {checked} · Findings {hits} · Expired {dropped}"))
                if state in ("offline","budget"):
                    lines.append(tr(f"约 {eta} 分钟后重试",f"Retry in ~{eta} min"))
            stats = self.bot.store.stats(cid)
            deletions, ads, floods, reviewed, skipped = (stats.get("history_"+k,0) for k in
                                                         ("deleted","ad_deleted","flood_deleted","checked","skipped"))
            lines.append(tr(f"今日深查已补删 {deletions} 条 · 广告 {ads} · 刷屏 {floods}\n已查 {reviewed} · 增量跳过 {skipped} 次",
                            f"Removed by deep review today · {deletions} · Ads {ads} · Flood {floods}\nReviewed {reviewed} · Incremental skips {skipped}"))
            if ready or enabled:
                kb.append([b(("✅ " if enabled else "⭕ ")+tr(*HISTORY_LABELS["history_enabled"]),route("history","toggle"))])
            if enabled:
                picks = [b(("✅ " if h==hours else "")+tr(f"{h} 小时",f"{h}h"),route("history",h)) for h in history.HOURS]
                if pending:
                    kb.append([b(tr("停止后续筛查","Stop remaining checks"),route("history","stop"))])
                elif ready:
                    def choice(arg, selected, zh, en):
                        return b(("✅ " if selected else "")+tr(zh,en),route("history",arg))
                    intervals = [choice(f"every{h}",h==interval,f"每 {h} 小时",f"Every {h}h")
                                 for h in history.INTERVALS if h]
                    kb.extend([intervals[:3],intervals[3:],
                               [choice("every0",not interval,"关闭自动深查","Turn off automatic review")]])
                    if interval:
                        kb.extend([[choice("smart",smart,"智能增量","Incremental"),
                                    choice("full",not smart,"全量复查","Full review")],
                                   [choice("report",not clean,"仅记录","Report only"),
                                    choice("clean",clean,"自动补删" if auto else "补删受限","Cleanup" if auto else "Cleanup blocked")]])
                    kb.extend([picks[:3],picks[3:]])
                    label = tr("深度筛查并补删","Review and clean up") if auto else tr("开始深度筛查","Start deep review")
                    kb.append([b(label,route("history","run"))])
            kb += [[b(tr("📋 筛查记录","📋 Review findings"),route("view","findings"))],
                   [b(tr("⬅️ 定时广告筛查","⬅️ Scheduled review"),route("view","sweep"))]]
        elif tab=='unified' and not unified.active(conf):
            lines.append(tr("AI 与原规则独立运行。请返回 AI 智能群管使用总开关。",
                            "AI and original filters run separately. Use the master switch in AI moderation."))
        elif tab=='unified':
            if models: kb.append([decision_button])
            base=self.bot.store.settings(cid)
            preset=unified.PRESETS[conf["unified_mode"]]
            label=tr(*preset[:2])
            if conf["observe_only"] or base["observe_only"]:
                mode=tr("全局观察中" if base["observe_only"] else "仅检测，不处罚","Detect only")
            else:
                mode=panel.penalty(conf,tr)
            lines += [tr("🛡 统一智能防护 · ","🛡 Unified protection · ")+label+"\n"+mode,
                      tr("宽松 / 均衡更省资源，严格扩大送审，智能增强兼顾识别和误伤。批量和实时送审按管理模式执行。",
                         "Relaxed and Balanced save resources. Strict reviews more. Management mode sets batch and live coverage."),
                      tr("补充送审 ","Review score ")+str(preset[2])+tr(" · 处罚门槛 "," · Threshold ")+
                      f"{max(preset[3],conf['threshold']):.0%}"+
                      (tr(" · 同人同话题回删 "," · Same author/topic ")+str(preset[4])+tr(" 分钟"," min") if conf["unified_history"] else ""),
                      tr("单个词或网址不直接删帖。普通刷屏仅清理。联动会启用批量提及、已有词库与个人防刷屏。增强和严格还会检查文字轮发。原设置保留。",
                         "Single words and URLs alone do not delete posts. Ordinary floods are deletion-only. Linked checks include mentions, words and rate limits. Enhanced and Strict include text rotations. Original settings are preserved.")]
            levels = " → ".join(str(n) + tr(" 分钟", " min") if n else tr("永久", "permanent") for n in conf["mute_minutes"])
            if conf["penalty_mode"]=="repeat":
                lines.append(self.repeat_summary(uid,conf))
            if conf["penalty_mode"]=="legacy" and conf["unified_ladder"]:
                lines.append(tr("禁言阶梯 · ", "Mute ladder · ") + levels)
            if conf["unified_review"] and not conf["second_review"]:
                lines.append(tr("争议内容复核已关闭，词库和链接不会追加送审。",
                                "Second review is off. Words and links will not prompt extra reviews."))
            if not models or not profile or not conf["semantic_enabled"] or not conf["daily_tokens"]:
                lines.append(tr("语义送审不可用时只做本地判断，疑点待复核。","When AI is offline, local checks continue. Uncertain cases stay for review."))
            def toggle(key):
                on=conf[key]
                return b(("✅ " if on else "⭕ ")+tr(*unified.OPTIONS[key]),route("unify",key))
            opts=[b(("✅ " if key==conf["unified_mode"] else "")+tr(*value[:2]),route("unify",key))
                  for key,value in unified.PRESETS.items()]
            kb += [[b(tr("🔀 切换为独立运行","🔀 Separate AI and filters"),route("separate","rules"))],opts[:2],opts[2:],
                   [toggle("unified_review"),toggle("unified_history")],
                   [b(tr("⚖️ 处罚设置","⚖️ Actions"),route("view","penalty")),toggle("unified_windows")],
                   [b(tr("模型与额度","Models and cap"),route("view","config")),
                    b(tr("违规与误判纠正","Cases and appeals"),route("view","cases"))],
                   [b(tr("🧪 测试本地规则","🧪 Test local rules"),route("edit","test")),
                    b(tr("👥 黑白名单","👥 Lists"),route("view","lists"))],
                   [b(tr("📊 今日统计","📊 Statistics"),route("view","usage")),
                    b(tr("🚦 防刷屏","🚦 Flood controls"),f"v:{cid}:flood")]]
            if conf["penalty_mode"]=="legacy":
                kb.append([toggle("unified_ladder")])
            if models:
                kb += [[manage_button],[diagnostic_button]]
        elif tab=='adpolicy':
            if models:
                kb.append([manage_button])
            if models: kb.append([decision_button])
            settings=ai.unified.settings(cid,conf)
            lines += [tr('🛡 审核模式与防误伤','🛡 Ad review and safeguards'),
                      tr('节能查明显组合。均衡增加强引流。智能增强兼顾隐晦广告与近期违规。全量还送审普通文字，消耗更多额度。',
                         'Economy checks combinations. Balanced adds strong redirects. Enhanced covers subtle pitches and recent risk. Full includes ordinary text and costs more.'),
                      tr('补充送审分数越低，送审越多。它不会降低处罚门槛。举报、引用和技术求助受保护。',
                         'Lower scores expand review, never lower the action threshold. Reports, quotes and help requests are protected.'),
                      tr('自动处罚阈值 ','Action threshold ')+f"{conf['threshold']:.0%} · "+tr('每日上限 ','Daily limit ')+str(conf['daily_tokens'])+' Tokens',
                      tr('同轮相似广告只罚一次。限流后复查权限。','One sanction per similar burst. Permissions rechecked on retry.')]
            if unified.active(conf):
                lines.append(tr("统一防护已接管。此页审核档位与分数在退出统一防护后生效。",
                                "Unified protection overrides this page’s mode and review score until disabled."))
                kb.append([b(tr("🛡 统一智能防护","🛡 Unified protection"),route("view","unified"))])
            if not models or not conf['semantic_enabled'] or not conf['enabled']:
                lines.append(tr('语义审核未启用。切换模式不会开启模型或处罚。','Model review inactive. Mode selection enables neither calls nor penalties.'))
            if (settings['observe_only'] or conf['observe_only']) and not unified.active(conf):
                lines.append(tr('当前 AI 只检测。独立防刷屏按其设置处理。','AI is detect-only. Flood controls have separate policies.'))
            if models:
                choices=[b(('✅ ' if conf['ad_mode']==k else '')+tr(*v),route('review',k))
                         for k,v in MODERATION_MODES.items()]
                kb.extend([choices[:2],choices[2:]])
                kb.append([b(('✅ ' if conf['review_score']==n else '')+tr('送审 ','Review ')+str(n),
                             route('review',str(n))) for n in (40,60,80)])
            for key,label in REVIEW_OPTIONS.items():
                if models or key in ('ad_edits','flexible_rotation'):
                    kb.append([b(('✅ ' if conf[key] else '⭕ ')+tr(*label),route('review',key))])
            for key,cn,en,dest in (
                    ('rotation_mode','跨账号低频广告','Rotations','rotation'),
                    ('groupad_mode','全群广告行为检测','Group-wide ads','groupads')):
                flag='✅ ' if settings['anti_flood'] and settings[key]!='off' else '⭕ '
                kb.append([b(flag+tr(cn,en)+' ›',f'v:{cid}:{dest}')])
            kb += [[b(tr('🎬 视频广告设置 ›','🎬 Video settings ›'),f'v:{cid}:groupvideo'),
                    b(tr('🚦 防刷屏 ›','🚦 Flood settings ›'),f'v:{cid}:flood')],
                   [b(tr('🎯 处罚阈值与额度','🎯 Threshold and budget'),route('view','config')),
                    b(tr('📊 今日统计','📊 Statistics'),route('view','usage'))]]
        elif tab=='assistant' and models:
            helper=ai.assistant
            profile=ai.config.profiles.get(conf['profile'])
            lines.append(tr('🏠 本地助手 · ','🏠 Local assistant · ')+
                         (profile.model if local_model(profile) else tr('请选择 Ollama 配置','Select an Ollama profile')))
            if profile and profile.route:
                lines.append(tr('当前线路 · ','Route · ')+route_name(profile))
            lines.append((tr('总开关已开启','Master switch on') if conf['enabled'] else tr('总开关已关闭，功能暂停','Master switch off. Services paused.'))+
                         ' · '+str(len(helper.sample(cid)))+tr(' 条摘要素材',' excerpts'))
            activity=helper.activity.get(cid)
            if activity:
                status=tr(*FAILURES[activity[1]]) if activity[1] in FAILURES else activity[1]
                lines.append(tr('最近一次任务 ','Last task ')+datetime.fromtimestamp(activity[0],self.bot.store.tz).strftime('%m-%d %H:%M')+' · '+status)
            lines += [tr('群内发送 /ask 问题 或 @机器人。主动答疑还会回答部分带问号的提问。','Use /ask or mention the bot. Auto-answer also matches selected questions.'),
                      tr('群规审核只记录疑点，不自动处罚。按行编号，结合风险词触发。','Review uses numbered rules and risk words. No automatic penalties.'),
                      tr('总结只在内存中保留最近24小时最多60段。立即总结仅发给你，日报发到群里。仅检测模式不阻止问答和日报。','Up to 60 excerpts in memory for 24h. Manual summaries are private. Daily posts and answers are public even in detect-only mode.')]
            kb.append([b(tr('🔀 连接线路','🔀 Connections'),route('view','routes')),
                       b(tr('🔌 连接测试与预热','🔌 Test and warm up'),route('run','probe'))])
            kb.append([b(tr('⚙️ 模型与策略','⚙️ Models and policy'),route('view','config'))])
            if conf['qa'] and conf['dialogue']:
                lines.append(tr(*MODE_HELP[conf['dialogue_mode']]))
            mode=tr(*MODES[conf['dialogue_mode']]) if conf['dialogue'] else tr('关闭','Off')
            kb.append([b(tr(*DIALOGUE_LABELS['dialogue'])+' · '+mode,route('view','dialogue'))])
            for key,labels in OPTIONS.items():
                if key=='questions' and not conf['qa'] or key=='daily' and not conf['digest']: continue
                kb.append([b(('✅ ' if conf[key] else '⭕ ')+tr(*labels),route('toggle',key))])
            lines.append(tr('回复格式适用于问答、总结和日报。自动排版会加粗重点，并用等宽字体显示菜单项。纯文本保留分段和列表。',
                            'Reply format applies to answers, summaries and daily posts. Formatted uses bold and monospace. Plain text keeps paragraphs and lists.'))
            kb.append([b(('✅ ' if conf['rich_replies']==(key=='rich') else '')+tr(*labels),route('format',key))
                       for key,labels in REPLY_FORMATS.items()])
            kb += [[b(tr('📖 查看群规','📖 Rules'),route('view','rules')),b(tr('📝 编辑群规','📝 Edit rules'),route('edit','rules'))],
                   [b(tr('🔍 审核提示词','🔍 Risk keywords'),route('edit','watch')),b(tr('📋 违规记录','📋 Cases'),route('view','cases'))]]
            if conf['digest']:
                kb.append([b(tr('📑 立即总结','📑 Summarize now'),route('run','summary')),
                           b(f"🕘 {conf['digest_hour']:02}:00 {self.bot.store.tz}",route('edit','digest_hour'))])
            kb.append([{'text':tr('📖 Windows 接入教程','📖 Windows setup'),'url':DOC.replace('ai-guard.html','ollama.html')}])
        elif tab=='dialogue' and models:
            lines.append(tr('🧠 对话记忆 · 仅本群','🧠 Conversation memory · This group'))
            if not (conf['enabled'] and conf['qa'] and local_model(profile)):
                lines.append(tr('当前未运行。请在本地助手选择模型，打开总开关和指定问答。','Inactive. Select Ollama and enable the master switch and Ask the bot.'))
            if conf['dialogue']:
                mode=conf['dialogue_mode']
                lines += [tr(*MODES[mode]),tr(*MODE_HELP[mode])]
            else:
                lines.append(tr('记忆已关闭，每次单独回答。','Memory is off. Each question stands alone.'))
            lines.append(tr('不跨群或话题读取问答。回答在群内公开。/new 另起对话，/forget 清除你的本群记忆。',
                            'No context crosses groups or topics. Answers are public. /new starts fresh, /forget clears your memory in this group.'))
            lines.append(tr('每轮为一问一答。仅存内存，到期或重启后清除。更改下方设置会清空本群问答记忆。',
                            'One turn is a question and answer. In RAM only, lost on expiry or restart. Changing these settings clears group Q&A memory.'))
            for key in ('dialogue','followups'):
                if key=='followups' and not conf['dialogue']: continue
                kb.append([b(('✅ ' if conf[key] else '⭕ ')+tr(*DIALOGUE_LABELS[key]),route('dialog',key))])
            if conf['dialogue']:
                for key,label in MODES.items():
                    kb.append([b(('✅ ' if key==conf['dialogue_mode'] else '')+tr(*label),route('dialog','dialogue_mode='+key))])
                for key,options in PRESETS.items():
                    kb.append([b(tr(*DIALOGUE_LABELS[key])+' · '+str(conf[key]),route('view','dialogue'))])
                    kb.append([b(('✅ ' if conf[key]==n else '')+str(n),route('dialog',f'{key}={n}')) for n in options])
            kb += [[b(tr('🧹 清除本群问答记忆','🧹 Clear group Q&A memory'), route('dialog','clear'))],
                   [b(tr('📖 功能说明','📖 How it works'),route('view','dialogue_help'))],
                   [b(tr('🏠 返回本地助手','🏠 Back to assistant'),route('view','assistant'))]]
        elif tab=='dialogue_help' and models:
            lines.extend(tr(*label)+'\n'+tr(*MODE_HELP[key]) for key,label in MODES.items())
            lines += [tr('关闭直接续聊后，请在回复中加问号或使用 /ask。关闭记忆后只做单轮回答。普通聊天不加入上下文。',
                         'With direct follow-ups off, use a question mark or /ask in your reply. Memory off means single answers. Ordinary chats are excluded.'),
                      tr('/new 清除你当前话题的记忆，下次单独提问从头开始。/forget 清除你在本群所有话题的记忆。依赖这些内容的追问也会失效。',
                         '/new clears your current topic and starts fresh. /forget clears your memory across this group. Dependent branches expire too.'),
                      tr('不回读聊天记录。历史按轮数、时长和字数限制，额度不足时优先舍弃较早的内容。清除不删除群消息，不影响广告记忆和总结。',
                         'No chat history fetch. Context is bounded by turns, age, size and budget. Clearing does not delete messages or affect ad memory or summaries.')]
            kb.append([b(tr('⬅️ 返回对话记忆','⬅️ Back to conversation memory'),route('view','dialogue'))])
        elif tab=='routes' and models:
            lines.append(tr('🔀 本群线路 · ','🔀 Group route · ')+route_name(profile))
            lines.append(tr('home 跟随服务器默认线路。固定线路只影响本群。故障时继续本地过滤，不自动改投其他线路。',
                            'home follows the server default. Pin a route for this group. Outages use local checks only.'))
            for name in ('home',*('home-'+k for k in ROUTES)):
                candidate=ai.config.profiles.get(name)
                if not candidate or not candidate.route: continue
                kb.append([b(('✅ ' if name==conf['profile'] else '')+route_name(candidate)+' · '+candidate.model[:32],
                             route('profile',self.choice(uid,cid,name)))])
            lines.append(tr('缺少线路时请在服务器运行 gg ollama。测速只用测试数据。SSH RTT 是隧道往返，TCP 是连接耗时，接口包含模型查询。',
                            'Add routes with gg ollama. Synthetic tests show tunnel RTT or TCP connect time plus the model lookup.'))
            if cid in ai.assistant.probes:
                stamp,last=ai.assistant.probes[cid]
                lines.append(tr('最近测速 ','Last test ')+datetime.fromtimestamp(stamp,self.bot.store.tz).strftime('%m-%d %H:%M')+'\n'+last)
            if local_model(profile):
                kb.append([b(tr('⏱ 线路测速与模型预热','⏱ Test and warm up'),route('run','probe'))])
                if ai.cooldown.get(profile.name,0)>time.monotonic():
                    lines.append(tr('⚠️ 近期请求失败，暂停自动调用。可重新测速。','⚠️ Recent failure. Automatic calls paused. Try testing again.'))
            kb += [[{'text':tr('📖 线路与配对教程','📖 Connection guide'),'url':DOC.replace('ai-guard.html','ollama.html')}],
                   [b(tr('🏠 返回本地助手','🏠 Back to assistant'),route('view','assistant'))]]
        elif tab=='rules' and models:
            lines += [tr('📖 当前群规 · /rules','📖 Current rules · /rules'),
                      str(self.bot.store.content_text(cid,'rules_text')),
                      tr('额外审核词','Extra risk words')+' · '+(', '.join(conf['watch']) or '—')]
            kb += [[b(tr('📝 编辑群规','📝 Edit rules'),route('edit','rules')),
                    b(tr('🏠 本地助手','🏠 Assistant'),route('view','assistant'))]]
        elif tab=='models' and models:
            lines.append(tr("🏠 模型设置","🏠 Models"))
            if profile:
                lines.append(f"{profile.name} · {profile.provider} · {profile.model}")
            if not ai.config.profiles or ai.config.error:
                lines.append(tr("在服务器运行 gg ollama 配置本地线路。请勿把密钥发给机器人。",
                                "Run gg ollama on the server. Never send keys to the bot."))
            else:
                lines.append(tr("AI 推荐参数需要本地 Ollama。home 跟随服务器默认线路。更换前请核对预览。",
                                "The preset needs local Ollama. home follows the server default. Review before switching."))
            for name,p in ai.config.profiles.items():
                token=self.choice(uid,cid,name)
                kb.append([b(("✅ " if conf['profile']==name else "")+name+" · "+p.model,route("profile",token))])
            if local_model(profile):
                kb.append([b(tr("🔌 连接测试与预热","🔌 Test and warm up"),route("run","probe"))])
            kb.append([b(tr("🏠 Ollama 本地助手","🏠 Ollama assistant"),route("view","assistant")),
                       b(tr("⚙️ 模型与策略","⚙️ Models and policy"),route("view","config"))])
        elif tab=='config':
            if models:
                profile=ai.config.profiles.get(conf['profile'])
                lines.append(tr('模型配置：','Profile: ')+conf['profile'])
                if profile:
                    lines += [f'💬 {profile.provider} · {profile.model}',
                              tr('🖼 图片模型：','🖼 Vision: ')+(profile.vision_model or tr('未配置','Off')),
                              tr('并发上限 ','Concurrency ')+str(profile.concurrency)+' · '+
                              tr('超时 ','Timeout ')+str(profile.timeout)+'s',
                              tr('配置共享日额度：','Shared daily cap: ')+str(profile.daily_tokens)+' Tokens']
                    if not profile.public()['key_configured']:
                        lines.append(tr('⚠️ 服务器尚未配置模型密钥。','⚠️ Missing provider key on server.'))
                else:
                    lines.append(tr('尚未选好模型。可在服务器运行 gg ollama，成功后在下方选 home。','Run gg ollama on your server, then select home below.'))
            else:
                lines.append(tr('🔒 未授权模型调用，仅本地检测。','🔒 No model access. Local checks only.'))
            if unified.active(conf):
                lines.append(tr("统一防护实际门槛 · ","Effective threshold · ")+f"{unified.screening(conf)['threshold']:.0%}")
            lines += [tr('自动处罚阈值：','Auto-action threshold: ')+str(conf['threshold']),
                      tr('每日 Token 上限：','Daily token cap: ')+str(conf['daily_tokens']),
                      tr('处罚方式 · ','Action · ')+panel.penalty(conf,tr),
                      tr('密钥与模型地址只在服务器配置文件/环境变量中管理，不要发送到 Telegram。','Manage secrets and endpoints in the server config/environment; never send keys to Telegram.')]
            from .images import capabilities
            lines.append(tr('本地图片工具：','Local image tools: ')+', '.join(name+(' ✅' if ready else ' ⭕') for name,ready in capabilities().items()))
            if models:
                kb.append([b(tr("🏠 Ollama 本地助手","🏠 Ollama assistant"),route("view","assistant"))])
                if local_model(profile):
                    kb.append([b(tr("🔌 连接测试与预热","🔌 Test and warm up"),route("run","probe"))])
            for name in ai.config.profiles if models else ():
                token=self.choice(uid,cid,name)
                kb.append([b(('✅ ' if conf['profile']==name else '')+name,route('profile',token))])
            kb.append([b(tr("⚖️ 处罚设置","⚖️ Actions"),route("view","penalty"))])
            for form,cn,en in (('threshold','🎯 修改阈值','🎯 Threshold'),
                               ('budget','💰 每日额度','💰 Daily cap'),('patterns','📝 本地正则规则','📝 Local patterns')):
                if form=='budget' and not models:
                    continue
                kb.append([b(tr(cn,en),route('edit',form))])
        elif tab=='usage':
            usage=ai.repo.usage(cid)
            lines.append(tr('📊 今日广告审核 · ','📊 Daily ad review · ')+usage['day'])
            for name,cn,en in (('checked','进入 AI 群管','Screened'),('passed','初筛放行','Passed locally'),
                               ('unified','统一防护检查','Unified checks'),('disputed','规则合并判断','Content findings'),
                               ('delete_only_fallback','缺少禁言条件，改为仅删除','Mute unavailable, deletion only'),
                               ('window_ads','刷屏确认广告','Window ads'),('backfill_queued','同广告回删排队','Queued copies'),
                               ('backfill_ok','同广告回删成功','Removed copies'),('local','本地广告','Local ad matches'),('memory','记忆命中','Memory matches'),
                               ('model','广告送审请求','Model ad requests'),('cached','复用模型缓存','Cached verdicts'),
                               ('independent_deleted','AI 独立删除','AI-only deletes'),
                               ('repeat_mutes','AI 累计禁言','Repeat ad mutes'),
                               ('verify_requests','二审请求','Verification requests'),
                               ('verify_reused','二审复用','Verification reused'),
                               ('verify_failed','未完成二审的消息','Unverified posts'),
                               ('model_ads','模型判为广告（含缓存）','Model ads incl. cache'),
                               ('reviewed_normal','复核判为正常','Cleared by model'),('risk','近期风险加分','Risk boosts'),
                               ('protected','保护拦下的处罚候选','Protected findings'),
                               ('pending_review','观察与待复核','Observed or pending review'),
                               ('merged','合并处罚','Merged sanctions'),('deferred','审核降级','Unavailable checks'),
                               ('retry_ok','重试删帖成功','Recovered deletes'),('avg_ms','平均送审耗时 ms','Average review ms'),
                               ('requests','AI请求（含助手）','AI requests incl. assistant'),('tokens','记账Token','Charged tokens'),('estimated_requests','含估算的请求','Estimated requests'),
                               ('failures','失败请求','Failed requests'),('ads','广告判定','Ad verdicts'),
                               ('deleted','AI 与统一防护删除成功','AI and unified deletions'),('mutes','成功禁言','Successful mutes'),
                               ('accounts','已处罚账号','Sanctioned users'),('bulk_requested','防刷屏批量回删申请（条）','Flood bulk deletes requested')):
                lines.append(tr(cn,en)+': '+str(usage[name]))
            if models:
                lines.append(tr('本群每日额度 ','Daily group cap ')+str(conf['daily_tokens'])+' Tokens')
            lines += [tr('未知费用的失败请求保留预留估算；具体以供应商账单为准。','Failed calls with unknown usage retain their reservation estimate; provider billing is authoritative.')]
        elif tab in ('cases','findings'):
            if tab=='findings':
                kb.append([b(tr("⬅️ 定时广告筛查","⬅️ Scheduled ad review"),route("view","sweep"))])
                matches=ai.sweeps.matches(cid,conf) if models else []
                if matches:
                    kb.append([b(tr(f"🧹 批量补删 · 预览 {len(matches)} 条",f"🧹 Preview cleanup · {len(matches)}"),
                                 route("sweep","batch"))])
                lines.append(tr("近 24 小时的历史记录可手动补删，手动删除不计次。","Delete eligible posts from the last 24h without muting."))
            for case in ai.repo.cases(cid,10, sweeps_only=tab=='findings'):
                check=case["ai_check"]
                detail=tr(*independent.STATES[check]) if check in independent.STATES else ""
                if case["stage"]=="verify_wait":
                    detail=tr("复核暂时失败，等待自动重试","Verification delayed, retry pending")
                if case["check_score"] is not None:
                    detail+=f" {case['check_score']:.0%}"
                previous=json.loads(case["previous"])
                if previous.get("repeat_ids"):
                    ids=" · ".join("#"+str(i) for i in previous["repeat_ids"])
                    state=tr("已删除，未禁言","Deleted, no mute")
                    if case["status"]=="corrected":
                        state=tr("已纠正","Corrected")
                    elif case["stage"]=="mute_wait":
                        state=tr("已删除，等待重试禁言","Deleted, retrying mute") if case["attempts"] else tr("已删除，禁言排队中","Deleted, mute queued")
                    elif case["status"]=="unmuted":
                        state=tr("已解除禁言","Unmuted")
                    elif case["status"]=="missing_permissions":
                        state=tr("已删除，禁言权限不足","Deleted, missing permissions")
                    elif case["status"] in ("needs_review","unmute_needs_review"):
                        state=tr("已删除，禁言需核查","Deleted, check mute status")
                    elif previous.get("repeat_muted"):
                        state=(tr("永久禁言","Muted indefinitely") if not case["until_at"] else
                               tr("已禁言","Muted") if case["until_at"]>int(time.time()) else tr("禁言已到期","Mute expired"))
                    level=previous.get("repeat_level")
                    if level:
                        state+=tr(f" · 第 {level} 档",f" · Tier {level}")
                        if level>1 and len(previous["repeat_ids"])==1:
                            state+=tr(" · 再犯 1 条"," · 1 ad after unmute")
                        if previous.get("repeat_muted") and not case["ai_repeat_level"]:
                            state+=tr(" · 本轮已撤销"," · Round revoked")
                        elif previous["repeat_minutes"]:
                            state+=" · "+self.repeat_duration(uid,previous["repeat_minutes"])
                    lines.append(f"#{case['id']} · "+repeat_label+" · "+state+f" · {case['confidence']:.0%}\n"
                                 +tr("依据 ","Based on ")+ids+f"\nID {case['user_id']} · msg {case['message_id']}\n{case['text'][:90]}")
                    controls=[]
                    if previous.get("bot_owned") and (not case["until_at"] or case["until_at"]>int(time.time())):
                        controls.append(b(tr("🔓 解除禁言","🔓 Unmute")+f" #{case['id']}",route("undo",case["id"])))
                    if case["status"]!="corrected":
                        controls.append(b(tr("误判正常","Mark normal")+f" #{case['id']}",route("normal",case["id"])))
                    if controls:
                        kb.append(controls)
                    continue
                if case["ai_counted_at"]:
                    tier,minutes,required=ai.repo.repeat_rule(cid,case["user_id"],conf)
                    count=min(required,len(ai.repo.repeat_evidence(cid,case["user_id"],conf)))
                    progress=tr("当前累计 ","Current count ")+f"{count}/{required}"
                    if tier and count:
                        progress+=tr(f" · 达标后第 {tier} 档 ",f" · Next tier {tier} ")+self.repeat_duration(uid,minutes)
                    lines.append(f"#{case['id']} · "+progress)
                if case["reason"]==rules.NICKNAME_CASE:
                    state={"observed":tr("未执行","No action"),"pending":tr("已排队","Queued"),
                           "deleted":tr("已删除","Deleted"),"corrected":tr("已纠正","Corrected"),
                           "cancelled":tr("已失效","Expired"),"retrying":tr("等待重试","Retrying"),
                           "missing_permissions":tr("权限不足或管理员保护","Permission or admin protection"),
                           "needs_review":tr("自动二审中","Verifying") if check=="checking" else tr("未删除","Not deleted")}
                    title=tr("昵称与短句联合判断","Name and short text")
                    score=tr("本地匹配","Local match") if case["source"]=="local" else f"{case['confidence']:.0%}"
                    lines.append(f"#{case['id']} · {title} · {score} · {state.get(case['status'],case['status'])}"
                                 +(" · "+detail if detail else "")+f"\nID {case['user_id']} · msg {case['message_id']}\n{case['text'][:72]}")
                    if case["status"] not in ("corrected","cancelled"):
                        kb.append([b(tr("误判正常","Mark normal")+f" #{case['id']}",route("normal",case['id']))])
                    continue
                if case["source"]=="sweep":
                    why={"sweep_copy":tr("先前发布的同内容广告","Earlier copy of a confirmed ad"),
                         "context_review":tr("上下文审核","Context review"),
                         "channel_campaign":tr("同一外部频道轮换引流","Repeated promotion of one external channel"),
                         "external_flood":tr("重复引用同一外部频道帖","Repeated external channel replies"),
                         "sweep_flood":tr("AI 识别重复刷屏","AI-detected repeated spam"),
                         "bait":tr("昵称与短句组合","Name and short text"),
                         "project":tr("疑似主页引流","Possible profile redirect")}.get(case["reason"],
                         tr("模型提示","Model finding"))
                    if not case["text"] and case["reason"] in ("sweep_copy","sweep_flood"):
                        why+=tr(" · 仅留指纹"," · Fingerprint only")
                    template=ai.sweeps.confirmed_template(case,conf)
                    if template:
                        why=tr("代开发票推广","Invoice service promotion") if template=="invoice_service" else tr("明确广告模板","Verified ad template")
                    if detail and case["text"]: why=detail
                    state={"confirmed":tr("已确认并记忆","Remembered"), "needs_review":tr("待复核","Needs review"),"corrected":tr("已忽略","Ignored"),
                           "pending":tr("已排队","Queued"), "deleted":tr("已删除","Deleted"),"cancelled":tr("已失效","Expired"),
                           "missing_permissions":tr("权限不足或管理员保护","Missing permission or admin protected"),
                           "retrying":tr("等待重试","Retrying")}.get(case["status"],case["status"])
                    score=f" · {case['confidence']:.0%}" if case["confidence"] else ""
                    origin = tr("历史深查","Deep review") if case["history_sent"] else tr("定时筛查","Scheduled review")
                    if case["reason"] in ("external_flood","channel_campaign"):
                        origin=tr("AI 联查","AI check") if score else tr("本地联查","Local check")
                    lines.append(f"#{case['id']} · "+origin+f" · {why} · {state}{score}"+f"\nID {case['user_id']} · msg {case['message_id']}\n{case['text'][:180]}")
                    if case["status"]=="needs_review":
                        if case["stage"]!="verify_wait" and (case["attempts"] or case["previous"]!="{}"):
                            lines.append(tr("删除失败，请检查权限和消息状态。","Deletion failed. Check permissions and message status."))
                        elif not detail and not template and case["reason"] in ("sweep_review","context_review"):
                            lines.append(tr("证据或分数不足，需人工确认。","Insufficient evidence or score. Check manually."))
                        controls=[b(tr("忽略","Ignore")+f" #{case['id']}",route("ignore",case["id"]))]
                        if ai.sweeps.can_remove(cid,conf) and ai.sweeps.eligible(case):
                            controls.insert(0,b(tr("仅删此条","Delete only")+f" #{case['id']}",route("removehit",case["id"])))
                        kb.append(controls)
                    if (case["reason"] in ("sweep_review","context_review","sweep_flood","sweep_copy","external_flood","channel_campaign")
                            and case["status"] in ("needs_review","deleted","confirmed") and case["stage"] in ("none","verify_wait")):
                        feedback=[b(tr("误判正常","Mark normal")+f" #{case['id']}",route("normal",case["id"]))]
                        if ai.sweeps.can_memorize(case):
                            feedback.insert(0,b(tr("确认并记忆","Remember ad")+f" #{case['id']}",route("ad",case["id"])))
                        kb.append(feedback)
                    continue
                if detail: lines.append(detail)
                if case['reason'].startswith('[protected]'):
                    lines.append(tr('🛡 上下文保护 · 仅复核','🛡 Context protected · review only'))
                if case['source'] in ('unified','backfill'):
                    reason=tr("历史副本，只回删","Earlier copy, deletion only") if case['source']=='backfill' else {
                        "campaign": tr("跨账号广告","Cross-account campaign"), "slow": tr("低频广告","Low-frequency ads"),
                        "rotation": tr("跨账号低频广告","Rotating ads"), "groupad": tr("全群广告","Group-wide ads")
                    }.get(case["reason"],tr("多规则命中","Multiple rules"))
                    lines.append(f"#{case['id']} · {reason} · {case['status']} · user {case['user_id']} · msg {case['message_id']}")
                else:
                    reason=case['reason'][:160]
                    if case["source"]=="local":
                        for key, label in _PITCH_LABELS.items():
                            if reason.endswith(key):
                                reason=tr(*label)
                                break
                    if case["source"]=="local" and reason.endswith("invoice_service"):
                        reason=tr("代开发票推广","Invoice service promotion")
                    if case["source"]=="local" and reason.endswith("phone_sale"):
                        reason=tr("手机折扣招揽","Phone sale pitch")
                    if case["source"]=="local" and reason.endswith("piecework_recruitment"):
                        reason=tr("按件计酬招揽","Paid task recruitment")
                    if case["source"]=="local" and reason.endswith("income_recruitment"):
                        reason=tr("高薪招募引流","High-income recruitment pitch")
                    if detail:
                        result={"pending":tr("已排队","Queued"),"retrying":tr("等待重试","Retrying"),
                                "needs_review":tr("待复核","Needs review"),"deleted":tr("已删除","Deleted"),
                                "corrected":tr("已纠正","Corrected"),"cancelled":tr("已失效","Cancelled"),
                                "confirmed":tr("已记忆","Remembered"),
                                "missing_permissions":tr("权限不足或管理员保护","Permission or admin protection")}
                        lines.append(f"#{case['id']} · {result.get(case['status'],case['status'])} · {case['confidence']:.1%} · msg {case['message_id']}\nID {case['user_id']} · {case['text'][:120]}")
                    else:
                        lines.append(f"#{case['id']} · {case['label']} {case['confidence']:.2f} · {case['status']} · user {case['user_id']}\n{reason}\n{case['text'][:100]}")
                if case['source']=='rule':
                    if case['status']=='needs_review':
                        kb.append([b(tr('标记误判','Dismiss')+f" #{case['id']}",route('dismiss',case['id']))])
                    continue
                if detail:
                    kb.append([b(tr('✅ 确认广告','✅ Confirm ad')+f" #{case['id']}",route('ad',case['id'])),
                               b(tr('❌ 误判正常','❌ Mark normal')+f" #{case['id']}",route('normal',case['id']))])
                    continue
                kb.append([b(tr('✅ 确认广告','✅ Confirm ad'),route('ad',case['id'])),
                           b(tr('❌ 误判正常','❌ Mark normal'),route('normal',case['id'])),b(tr('🔓 解除禁言','🔓 Unmute'),route('undo',case['id']))])
            if len(lines)==1: lines.append(tr('暂无记录','No records'))
        elif tab=='memory':
            for memory in ai.repo.memory(cid)[:10]:
                lines.append(f"#{memory['id']} · {memory['text'][:120]} · {memory['fingerprint'][:12]}")
                kb.append([b(tr('移除记忆','Remove memory')+f" #{memory['id']}",route('forget',memory['id']))])
            lines.append(tr('仅管理员确认的广告进入持久记忆；低置信度结果不会自动加入。','Only administrator-confirmed ads enter persistent memory; low-confidence results never add themselves.'))
        elif tab=='lists':
            for kind,cn,en in (('user_white','用户白名单','User allowlist'),('domain_white','域名白名单','Domain allowlist'),('domain_black','疑似网址黑名单','Suspicious domain list')):
                values=ai.repo.listed(cid,kind)
                lines.append(tr(cn,en)+': '+', '.join(values[:20]))
                kb.append([b('+ '+tr(cn,en),route('edit',kind))])
                for value in values[:5]:
                    token=self.choice(uid,cid,{'kind':kind,'value':value,'remove':True})
                    kb.append([b('− '+value[:30],route('remove',token))])
            lines.append(tr('单个黑名单网址只作为疑似信号，不会单独触发封禁；白名单只影响AI模块。','One blocked domain is only a suspicion signal, never a standalone ban; allowlists affect this module only.'))
        guide=DOC.replace('ai-guard.html','ollama.html#多轮对话记忆') if tab in ('dialogue','dialogue_help') else DOC
        if tab in ("manage","diagnostic"):
            guide=DOC+("#ai-深度管理" if tab=="manage" else "#漏删原因诊断")
        if tab in ("sweep","findings"):
            guide=DOC+"#定时广告筛查"
        if tab=="history":
            guide=DOC+"#历史消息深度筛查"
        if tab=="decision":
            guide=DOC+"#ai-独立判定"
        if tab=="penalty":
            guide=DOC+"#处罚设置"
        if tab=="repeat":
            guide=DOC+"#ai-累计禁言"
        if tab=="unified":
            guide=DOC.replace("ai-guard.html","unified.html")
        kb += [[{'text':tr('📖 功能说明与配置','📖 Guide and setup'),'url':guide}],
               [b(tr('🔄 刷新','🔄 Refresh'),route('view',tab))]]
        if tab!='home': kb.append([b(tr('⬅️ 返回AI群管','⬅️ AI moderation'),route('view','home'))])
        return '\n\n'.join(lines)[:3900],kb

    def show(self,uid,cid,tab='home',mid=None):
        text,kb=self.page(uid,cid,tab)
        kb.append([self.bot._button(self.text(uid,'⬅️ 返回设置','⬅️ Settings'),f'g:{cid}')])
        return self.bot._edit_or_send(uid,mid,text,kb)

    def repeat_duration(self,uid,minutes):
        if not minutes:
            return self.text(uid,"永久禁言","Indefinite mute")
        if minutes>1440 and not minutes%1440:
            return self.text(uid,f"{minutes//1440} 天",f"{minutes//1440}d")
        if not minutes%60:
            return self.text(uid,f"{minutes//60} 小时",f"{minutes//60}h")
        return self.text(uid,f"{minutes} 分钟",f"{minutes} min")

    def repeat_summary(self,uid,conf):
        hours,count=conf["ai_repeat_hours"],conf["ai_repeat_count"]
        if conf["ai_repeat_ladder"]:
            levels=" → ".join(self.repeat_duration(uid,n) for n in conf["ai_repeat_steps"])
            if conf["ai_repeat_single"]:
                return self.text(uid,f"首轮 {hours} 小时内累计 {count} 条，解禁后再发 1 条广告即升档\n阶梯处罚 · ",
                                 f"First round · {count} ads in {hours}h. One new ad after each unmute\nEscalating mutes · ")+levels
            return self.text(uid,f"每轮 {hours} 小时内累计 {count} 条\n阶梯处罚 · ",f"Each round · {count} posts in {hours}h\nEscalating mutes · ")+levels
        return self.text(uid,f"{hours} 小时内累计 {count} 条 → 禁言 ",f"{count} posts in {hours}h → mute for ")+self.repeat_duration(uid,conf["ai_repeat_minutes"])

    def shortcut(self,uid,cid,mid,qid,conf,arg):
        tr=lambda cn,en:self.text(uid,cn,en)
        if arg=="recommended":
            data=panel.recommended(self.bot.ai,cid,conf)
            if all(conf[k]==v for k,v in data["changes"].items()):
                return self.bot.answer(qid,tr("已使用 AI 推荐参数","Already using AI preset"))
            token=secrets.token_hex(8)
            self.bot.ai.assistant.enqueue(cid,"probe",actor=uid,preview_token=token)
            self.drafts[uid]={"cid":cid,"mid":mid,"checking":token,"data":data,"expires":time.monotonic()+200}
            while len(self.drafts)>200: self.drafts.popitem(last=False)
            self.bot.answer(qid,tr("正在测试本群模型，成功后显示预览。","Testing the model before preview."))
            result=self.bot._edit_or_send(uid,mid,
                tr("🔌 正在检查本群 Ollama 连接，仅发送测试数据。设置尚未更改。","🔌 Checking Ollama with test data only. Nothing has changed."),
                [[self.bot._button(tr("❌ 取消","❌ Cancel"),f"ag:{cid}:view:home")]])
            if isinstance(result,dict):
                self.drafts[uid]["mid"]=result.get("message_id",mid)
            return result
        changes=panel.penalties(self.bot,cid,conf,arg)
        if all(conf[k]==v for k,v in changes.items()):
            return self.bot.answer(qid,tr("已选用此设置","Already selected"))
        self.bot.answer(qid)
        return self.preview(uid,cid,"configure",dict(changes=changes,revision=conf["revision"],shortcut=arg),mid)

    def probe_result(self,task,reason=None):
        uid,cid=task["actor"],task["cid"]
        draft=self.drafts.get(uid)
        if not draft or draft.get("checking")!=task["preview_token"] or draft["cid"]!=cid:
            return
        self.drafts.pop(uid,None)
        mid=draft["mid"]
        # Successful probes already passed the assistant's current revision and admin checks.
        if not self.bot.access.allowed(cid) or (reason and not self.bot.is_admin(cid,uid)):
            return
        if reason:
            hint=self.text(uid,*FAILURES[reason]) if reason in FAILURES else self.error(uid,ValueError(reason))
            return self.bot._edit_or_send(uid,mid,
                self.text(uid,"⚠️ 未更改设置。","⚠️ No changes. ")+hint,
                [[self.bot._button(self.text(uid,"⬅️ 返回AI群管","⬅️ AI moderation"),f"ag:{cid}:view:home")]])
        return self.preview(uid,cid,"configure",draft["data"],mid)

    def shortcut_summary(self,uid,cid,conf,data,tr):
        target={**conf,**data["changes"]}
        group=self.bot.store.chat(cid)
        lines=[tr("群组 · ","Group · ")+str(group["title"])[:60]+f" ({cid})"]
        if data["shortcut"]=="recommended":
            checked=data["checked"]
            profile=self.bot.ai.config.profiles[target["profile"]]
            lines.extend([
                "✅ Ollama · "+profile.model,
                tr("只调整本群 AI 参数。开启 AI 本地组合、语义审核和复核。原反垃圾、违禁词和防刷屏独立运行，原处罚不变。",
                   "Only AI settings change. Enables AI local checks, semantic review and verification. Original filters and penalties remain independent."),
                tr("AI 主动审核 · 最多 10 条上下文，跨账号联查 3 人。每 1 分钟或满 10 条筛查，每 3 小时增量深查。",
                   "Proactive · 10 context snippets, 3 authors. Check every 1 min or 10 posts, incremental review every 3h."),
                tr("外部频道同帖同短评，30 分钟内同人 3 次或两人各 2 次，按补删设置处理，不禁言。",
                   "Repeated endorsements of one external post in 30 min (3 by one member or 2 each by two) follow cleanup settings. No mute."),
                tr("请先告知群成员。普通文字和说明也会分批发给本地 Ollama。脱敏片段在服务器最多保存 24 小时，可能随库备份。",
                   "Notify members first. Ordinary text and captions also go to local Ollama. Masked excerpts are stored up to 24h and may enter backups."),
                tr("✅ 图片与二维码识别","✅ Images and QR") if all(checked["tools"].values()) else
                tr("⚠️ 图片工具不全，跳过图片与二维码设置。","⚠️ Missing tools. Image and QR settings unchanged."),
                tr("✅ 已检查删帖权限，高置信补删随处罚方式生效。","✅ Delete permission checked. Cleanup follows the action policy.") if checked["delete"] else
                tr("⚠️ 缺少删帖权限，暂不能补删。","⚠️ No delete permission. Cleanup unavailable."),
            ])
            direct, check = independent.cutoffs(target)
            lines.append(tr(f"明确推广 {direct:.0%} 可删，{check:.0%} 起独立复核。短句和历史需复核，低分不直接删除。",
                            f"Clear offers at {direct:.0%} may be deleted. Verify from {check:.0%}. Short and historic posts require verification."))
            if not checked["mute"]:
                lines.append(tr("⚠️ 禁言需要超级群和限制成员权限。","⚠️ Muting requires a supergroup and restrict rights."))
            if not target["observe_only"] and not checked["observing"]:
                lines.append(tr("⚠️ 正在自动处理。新增检查与历史复查也可删帖。","⚠️ Enforcement is on. New checks and history may also delete posts."))
        else:
            lines.append(tr("只改处罚方式，防护模式和筛查频率不变。","Only actions change. Review mode and schedule stay the same."))
            if not unified.active(target):
                lines.append(tr("原反垃圾、违禁词、防刷屏仍按各自设置处理。","Separate spam and flood rules can still act."))
            if data["shortcut"]=="legacy":
                lines.append(tr("恢复旧版 AI 处罚并退出仅检测。请核对 AI 禁言设置。","Resume legacy AI actions. Check the AI mute settings."))
            if not target["observe_only"] and target["sweep_cleanup"]:
                lines.append(tr("已开启的高置信补删将生效，删除无法撤回。","Configured cleanup takes effect. Deletions are irreversible."))
        lines.append(tr("确认后 · ","After confirmation · ")+panel.penalty(target,tr))
        if self.bot.store.settings(cid)["observe_only"]:
            lines.append(tr("全局观察中，AI 仅检测。","Global observation overrides enforcement."))
        if not target["observe_only"] and not unified.delete_only(target):
            if target["penalty_mode"]=="repeat":
                lines.append(self.repeat_summary(uid,target))
                lines.append(tr("合并累计成功自动删除的新广告。历史补删、人工删除和普通刷屏不计。","Count new automatic ad deletions. Historical, manual and flood removals are excluded."))
            else:
                lines.append(" → ".join(self.repeat_duration(uid,n) for n in target["mute_minutes"]))
                if target["ai_repeat_mute"]:
                    lines.append(tr("AI 独立判定 · ","AI only · ")+self.repeat_summary(uid,target))
        if data["shortcut"]!="recommended":
            lines.append(tr("仅本群。切换处罚会重新计数，已生效的禁言和阶梯轮次保留。",
                            "This group only. Action changes reset counts, not active mutes or completed tiers."))
        return "\n".join(lines)

    def preview(self,uid,cid,op,data,mid):
        nonce=secrets.token_hex(8)
        self.drafts[uid]={'cid':cid,'op':op,'data':data,'nonce':nonce,'expires':time.monotonic()+600,'mid':mid}
        while len(self.drafts)>200: self.drafts.popitem(last=False)
        tr=lambda cn,en:self.text(uid,cn,en)
        if op=="configure" and data.get("shortcut"):
            current=self.bot.ai.repo.config(cid)
            description=self.shortcut_summary(uid,cid,current,data,tr)
        elif op=='configure':
            current=self.bot.ai.repo.config(cid)
            data={**data,"changes":self.bot.ai.expand(cid,current,data["changes"])}
            labels={"context_limit":("上下文条数","Context count"),"cross_authors":("跨账号人数","Distinct authors"),**unified.OPTIONS,**SWEEP_LABELS,**HISTORY_LABELS,**OPTIONS,**DIALOGUE_LABELS,**REVIEW_OPTIONS,'review_score':('补充送审分数','Review score'),'digest_hour':('日报整点','Daily hour'),'watch':('额外审核词','Extra risk words'),
                    'enabled':('AI 群管总开关','Master switch'),'local_enabled':('本地组合与广告记忆','Local rules and memory'),
                    'semantic_enabled':('AI语义识别','AI semantics'),'images_enabled':('图片与二维码识别','Images and QR'),
                    'profile':('模型配置','Model profile'),'threshold':('自动处罚阈值','Action threshold'),
                    'daily_tokens':('每日Token额度','Daily token cap'),'mute_minutes':('禁言阶梯','Mute ladder'),
                    'local_patterns':('本地正则规则','Local patterns')}
            lines=[]
            for key,value in data['changes'].items():
                if key=="batch_auto":
                    continue
                if key=="management_mode":
                    lines.append(tr("管理模式 · ","Management · ")+tr(*management.MODES[value]))
                    continue
                if key in REPEAT_SETTINGS:
                    target={**self.bot.ai.repo.config(cid),**data["changes"]}
                    lines.append(tr("AI 累计禁言 · 开启","Repeat mute · On") if target["ai_repeat_mute"] else tr("AI 累计禁言 · 关闭","Repeat mute · Off"))
                    lines.append(self.repeat_summary(uid,target))
                    if target["ai_repeat_ladder"] and (target["ai_repeat_mute"] or key!="ai_repeat_mute"):
                        lines.append(tr("固定时长的禁言不升档。已成功执行的阶梯轮次会保留。","Fixed mutes are excluded. Previous successful ladder rounds are kept."))
                        if target["ai_repeat_single"]:
                            lines.append(tr("已有有效阶梯记录的成员，解禁后新发 1 条广告就会触发下一档。",
                                            "Members with a prior valid ladder mute need only one new ad after release to trigger the next tier."))
                        if not target["ai_repeat_steps"][-1]:
                            lines.append(tr("⚠️ 第三轮及以后永久禁言，需管理员手动解除。","⚠️ From round three, a moderator must lift the indefinite mute."))
                    if target["penalty_mode"]=="repeat":
                        lines.append(tr("仅累计成功自动删除的新广告，条数重新累计，阶梯轮次和已生效的禁言不变。",
                                        "Restarts counting new automatic ad deletions. Existing tiers and mutes stay."))
                    else:
                        lines.append(tr("本群广告条数重新累计，阶梯轮次和已生效的禁言不变。仅统计新消息的 AI 独立自动删帖。",
                                        "Starts a fresh post count. Existing tiers and mutes stay. Counts only new AI-only automatic deletions."))
                    continue
                if key=="decision_mode":
                    lines.append(tr("AI 独立判定 · ","AI decisions · ")+tr(*independent.MODES[value]))
                    if value=="conservative":
                        lines.append(tr("没有本地推广证据时仅复核。","No action without local evidence."))
                    else:
                        direct, check = independent.cutoffs({**self.bot.ai.repo.config(cid),"decision_mode":value})
                        lines.append(tr(f"自动处罚时，本群模型独立判定达到 {direct:.0%} 可直接删除，可选累计禁言。",f"In enforcement mode, auto-delete at {direct:.0%}."))
                        if check<direct:
                            lines.append(tr(f"{check:.0%} 起追加一次复核，两次均达标才删。",f"From {check:.0%} a second review must agree."))
                    lines.append(tr("适用于实时、定时和立即筛查。不会开启处罚或补删开关。","Live, scheduled and manual checks. Does not enable enforcement or cleanup."))
                    continue
                if key in ("history_auto_hours","history_incremental","history_auto_cleanup"):
                    continue
                if key=="unified_mode":
                    preset=unified.PRESETS[value]
                    lines.append(tr("防护预设 · ","Protection preset · ")+tr(*preset[:2])+
                                 tr(" · 送审 "," · Review ")+str(preset[2]))
                    continue
                if key=='ad_mode':
                    if "management_mode" not in data["changes"] and current["management_mode"]!="legacy":
                        lines.append(tr("切换回原审核设置，暂停深度上下文与跨账号联查。","Switch to legacy policy. Pause context and coordinated checks."))
                    lines.append(tr('审核模式 · ','Ad mode · ')+tr(*MODERATION_MODES[value]))
                    if value=='full':
                        lines.append(tr('⚠️ 会将普通群聊文字也提交给选定模型。请先告知群成员，核对服务商和额度。',
                                        '⚠️ Ordinary group text will also go to the selected model. Inform members and check the provider and budget first.'))
                    continue
                if key=='flexible_rotation':
                    lines.append(tr('仅在增强或全量、AI 自动处罚和跨账号低频检测同时开启时，允许明确同类广告间隔不同。',
                                    'Requires Enhanced or Full, automatic AI action and rotations. Only strong pitches may have irregular timing.'))
                if key=='ad_edits':
                    lines.append(tr('影响 AI 及三个低频窗口。关闭后仍作废旧记录。','Affects AI and all three long windows. Old versions are always invalidated.'))
                if key=='dialogue_mode':
                    lines += [tr('记忆模式','Sharing mode')+' · '+tr(*MODES[value]),tr(*MODE_HELP[value])]
                    continue
                if key=='rich_replies':
                    lines.append(tr('回复格式 · ','Reply format · ')+tr(*REPLY_FORMATS['rich' if value else 'plain']))
                    lines.append(tr('仅影响之后的问答、总结和日报。','Only affects future answers, summaries and daily posts.'))
                    continue
                if key=="penalty_mode":
                    lines.append(tr("AI 处罚 · ","AI action · ")+tr(*panel.ACTIONS[value]))
                    continue
                if key=='observe_only':
                    if not set(data['changes']) & unified.KEYS and not self.bot.ai.repo.config(cid)["unified_enabled"]:
                        lines.append(tr('执行模式：','Mode: ')+(tr('仅检测，不处罚','Detect only') if value else tr('自动删除并阶梯禁言','Delete and escalate mute')))
                    continue
                label=tr(*labels.get(key,(key,key)))
                if key=='mute_minutes': value=' → '.join(tr('永久','Permanent') if n==0 else str(n)+tr('分钟',' minutes') for n in value)
                elif isinstance(value,bool): value=tr('开启','On') if value else tr('关闭','Off')
                elif isinstance(value,list): value='\n'.join(value) or tr('清空','Clear')
                lines.append(label+': '+str(value))
            if set(data["changes"]) & unified.KEYS or (
                    set(data["changes"]) & {"observe_only","enabled"} and self.bot.ai.repo.config(cid)["unified_enabled"]):
                current=self.bot.ai.repo.config(cid)
                effective={**current,**data["changes"]}
                if unified.active(effective):
                    observing=effective["observe_only"] or self.bot.store.settings(cid)["observe_only"]
                    effect=tr("仅检测，不自动删除或禁言","Detect only. No deletion or restriction.") if observing else panel.penalty(effective,tr)
                    lines += [effect,tr("接管原词库和链接规则。原自动禁言与刷屏处罚暂停，普通刷屏仅清理。切换会重新计数。",
                                        "Word and link rules are reviewed together. Independent sanctions pause. Flood windows reset.")]
                    if effective["unified_windows"]:
                        lines.append(tr("启用批量提及、原词库和个人防刷屏。智能增强和严格还检查文字轮发。",
                                        "Includes mentions, existing words and rate limits. Enhanced and Strict also check text rotations."))
                    if not current["enabled"]:
                        lines.append(tr("同时启用 AI 群管。已配置的模型可收到疑似广告，已开通的助手功能也将恢复。",
                                        "Also enables AI moderation. Configured models can receive suspicious content and previously enabled assistant features resume."))
                elif unified.active(current):
                    lines.append(tr("恢复独立规则，原有删帖和处罚设置立即生效，防刷屏重新计数。","Restore original rules and actions immediately. Flood windows restart."))
                    if effective["enabled"]:
                        lines.append(tr("AI 群管仍开启。AI 处罚 · ","AI stays on. AI action · ")+panel.penalty(effective,tr))
                        if effective["ad_mode"] == "full":
                            lines.append(tr("⚠️ 将恢复全量审核，普通文字也可能送审。","⚠️ Full review resumes, including ordinary text."))
            changes=data["changes"]
            if changes.get("enabled") and current["history_enabled"]:
                lines.append(tr("历史深查将从新消息重新开始，脱敏文字和媒体说明最多保留 24 小时。请先告知群成员。",
                                "History resumes for new messages. Masked text and captions are kept up to 24h. Notify members first."))
            if changes.get("history_enabled"):
                lines.append(tr("请先告知群成员。脱敏文字和媒体说明在服务器 SQLite 中保留最多 24 小时，随数据库备份。仅本地 Ollama 复查，关闭即清空在线缓存。",
                                "Notify members first. Masked text and captions stay in SQLite for up to 24h and may be backed up. Local Ollama only. Turning off clears the active cache."))
            elif self.bot.ai.repo.config(cid)["history_enabled"] and (
                    any(k in changes and not changes[k] for k in ("history_enabled","sweep_minutes","enabled","semantic_enabled","daily_tokens"))
                    or "profile" in changes and changes["profile"] != self.bot.ai.repo.config(cid)["profile"]):
                lines.append(tr("将停止历史深查并清空本群历史消息缓存。","Stops deep review and clears this group's history cache."))
            if changes.get("history_enabled") or changes.keys() & {"history_auto_hours","history_incremental","history_auto_cleanup"}:
                target = {**self.bot.ai.repo.config(cid),**changes}
                interval = target["history_auto_hours"]
                if interval:
                    lines.append(tr(f"自动深查 · 每 {interval} 小时 · 最近 24 小时",f"Automatic review · Every {interval}h · Last 24h"))
                    lines.append(tr("智能增量只查新增和有新线索的相关消息。","Incremental checks new and newly relevant posts.")
                                 if target["history_incremental"] else
                                 tr("全量复查会重审符合条件的缓存，模型用量较高。","Full review revisits eligible posts and uses more tokens."))
                    if target["history_auto_cleanup"] and target["sweep_cleanup"] and self.bot.ai.history.can_remove(cid,target):
                        lines.append(tr("将自动补删二审通过的广告和证据充分的刷屏。不可恢复，不禁言、不计次。",
                                        "Deletes confirmed ads and verified floods. Irreversible. No mutes or strikes."))
                    else:
                        lines.append(tr("当前自动深查仅记录，不自动删帖。","Automatic review currently reports only."))
                else:
                    lines.append(tr("关闭自动深查，保留缓存与手动深查。","Automatic review off. Cache and manual review remain available."))
            if "history_hours" in changes:
                lines.append(tr("只调整手动复查范围，自动深查仍覆盖最近 24 小时。","Only the manual scope changes. Automatic review covers 24h."))
            target={**current,**data["changes"]}
            if "management_mode" in data["changes"] and target["sweep_minutes"] and target["management_mode"] in ("economy","enhanced"):
                lines.append(tr("已保留自定义批量筛查。要停止批量送审，请在定时广告筛查里关闭。",
                                "Custom batch review stays active. Disable it on the scheduled review page."))
            if "management_mode" in data["changes"] and not target["sweep_minutes"]:
                lines.append(tr("此设置下定时筛查未开启。","Scheduled review will be off."))
            if management.active(target) and set(data["changes"]) & (management.SETTINGS|{"enabled","sweep_behavior","profile","semantic_enabled"}):
                lines.append(tr(f'仅本地 Ollama。上下文最多 {target["context_limit"]} 条，内存保留最多 3 小时。跨账号门槛 {target["cross_authors"]} 人，0 表示关闭。',
                                f'Local Ollama. Up to {target["context_limit"]} snippets in RAM for 3h. Cross-account minimum {target["cross_authors"]}. Zero disables.'))
            if set(data["changes"]) & sweeps.LIMITS.keys():
                settings={**self.bot.ai.repo.config(cid),**data["changes"]}
                cap=settings["sweep_capacity"]
                if settings["sweep_minutes"]:
                    count=settings["sweep_count"]
                    trigger=tr(f"或满 {count} 条，先到先查。",f"or {count} posts, whichever comes first.") if count else tr("仅按时间筛查。","Timer only.")
                    lines.append(tr(f'每 {settings["sweep_minutes"]} 分钟',f'Every {settings["sweep_minutes"]} min ')+trigger)
                    lines.append(tr(f"请先告知群成员。本地 Ollama 将分批复查普通文字和媒体说明。内存最多 {cap} 条，最长 7 小时。关闭后清空待查内容。",
                                    f"Inform members first. Local Ollama reviews text and captions. Up to {cap} in memory for 7h. Turning off clears pending samples."))
                else:
                    lines.append(tr("关闭后清空待查内容，同时停用高置信补删。","Disabling clears pending messages and disables cleanup."))
            if data["changes"].get("sweep_behavior") or (data["changes"].get("sweep_minutes")
                    and data["changes"].get("sweep_behavior",self.bot.ai.repo.config(cid)["sweep_behavior"])):
                lines.append(tr("联查会复核短广告和招揽问句。3 小时内同人同话题重复至少 3 条，AI 高置信确认刷屏后可补删最多 20 条，不禁言。仅检测时不删除。",
                                "Checks short pitches and invitations. At least 3 repeated posts by one author in one topic within 3h and high AI confidence allow deleting up to 20 copies. No mute. Detect-only never deletes."))
            if data["changes"].get("sweep_cleanup"):
                lines.append(tr("仅在自动处罚模式补删。按 AI 独立判定和本地证据处理。立即筛查还会重新检查近 24 小时疑点。二审会使用额度。新消息按累计禁言设置执行，历史补删不计次。",
                                "Enforcement only. Applies AI decisions and local checks. Review now rechecks the last 24h. Verification uses tokens. Only new posts may count toward repeat mutes."))
            if "enabled" in changes and not unified.active(current):
                lines.append(tr("原反垃圾、违禁词、防刷屏独立运行，开关与处罚保持不变。",
                                "Original spam, word and flood filters keep their own switches and actions."))
            if changes.get("enabled") is False:
                lines.append(tr("AI 审核、问答和总结暂停。保留偏好，清空待查内容和对话记忆。",
                                "AI review, Q&A and summaries pause. Preferences remain. Pending samples and chat memory are cleared."))
            if changes.get("enabled") and not current["enabled"] and not unified.active(target):
                lines.append(tr("恢复本群已保存的审核和助手设置。处罚方式 · ","Resume saved checks and assistant settings. Action · ")+panel.penalty(target,tr))
            if data["changes"].get("profile") and self.bot.ai.repo.config(cid)["sweep_minutes"]:
                lines.append(tr("更换模型配置会关闭定时广告筛查并清空待查内容。","Changing profile disables scheduled review and clears its buffer."))
            if data['changes'].get('digest'):
                lines.append(tr('请先告知群成员。内存保留24小时内最多60条脱敏片段，生成总结时发送给本地模型。','Notify members first. Up to 60 masked excerpts in RAM for 24h, sent to your local model for summaries.'))
            if any(data['changes'].get(x) for x in ('qa','questions','daily')):
                lines.append(tr('机器人会在群内发言，仅检测模式下也会发送。','Public messages may be sent even in detect-only mode.'))
            if data['changes'].get('qa') or data['changes'].get('dialogue'):
                current=self.bot.ai.repo.config(cid)
                if data['changes'].get('dialogue',current['dialogue']):
                    mode=current['dialogue_mode']
                    lines += [tr(*MODES[mode]),tr(*MODE_HELP[mode])]
            if 'profile' in data['changes']:
                lines.append(tr('切换配置会清空摘要素材和问答记忆。快捷线路间切换保留助手开关，随后请测试连接。切换其他模型会关闭助手功能。',
                                'Switching clears excerpts and Q&A memory. Quick routes keep assistant switches. Test after switching. Other profile changes turn features off.'))
            if set(data['changes']) & SETTINGS:
                lines.append(tr('将清空本群所有人的问答记忆，并取消未发出的问答。','Clears all Q&A memory and pending answers in this group.'))
            lines.append(tr('仅影响本群。','Only this group changes.'))
            description='\n'.join(lines)
        elif op=='clear_dialogues':
            description=tr('清除本群所有成员的问答记忆，并取消未发出的问答。群消息、广告记忆库和群聊总结不变。',
                           'Clear Q&A memory and pending answers for everyone in this group. Messages, ad memory and summaries stay unchanged.')
        elif op=='set_rules':
            description=tr('替换全群 /rules 和审核依据，每行一条。','Replace /rules and review criteria. One rule per line.')+'\n'+data['text']
        elif op=="history_run":
            hours=data["hours"]
            description=tr(f"用本地 Ollama 分批复查近 {hours} 小时的缓存消息，消耗本群额度。确认时重新核对候选。",
                           f"Review cached posts from the last {hours}h using local Ollama and this group's budget. Candidates are refreshed on confirmation.")
            description+=tr(" 高置信广告和符合联查条件的刷屏会自动删除，不禁言、不计次。删除后无法恢复。",
                            " Eligible ads and repeat spam will be permanently deleted. No strikes or mutes.") if data["cleanup"] else tr(" 仅记录，不删除。"," Report only. No deletion.")
        elif op=="sweep_batch":
            rows=[self.bot.ai.repo.case(cid,ref["id"]) for ref in data["selected"]]
            description=tr(f"确认补删以下 {len(rows)} 条广告？只删除列出的消息，不禁言。已编辑或受保护的消息会跳过。",
                           f"Delete these {len(rows)} ads only? No mutes. Edited or protected posts are skipped.")
            for case in rows:
                description+=f"\n#{case['id']} · msg {case['message_id']} · {case['confidence']:.0%} · {case['text'][:120]}"
        elif op=="sweep_case":
            case=self.bot.ai.repo.case(cid,data["id"])
            effect=tr("只删除这条消息，不禁言，不加入广告记忆。","Delete this message only. No mute or memory.") if data["action"]=="remove" else tr("仅忽略这次提示。","Dismiss only this alert.")
            description=effect+f"\n#{case['id']} · ID {case['user_id']} · msg {case['message_id']}\n{case['text']}"
        elif op=='dismiss_rule':
            description=tr('仅标记本次群规误判，不加入广告记忆。','Dismiss this finding only. No advertising memory.')+' #'+str(data['id'])
        elif op in ('feedback','unmute'):
            case=self.bot.ai.repo.case(cid,data['case_id'])
            effect=(tr('确认广告并加入记忆；本次不追罚。','Confirm ad and remember it; no retroactive punishment.') if data.get('label')=='ad' else
                    tr('纠正为正常，停用相关记忆并尝试撤回本模块禁言。','Mark normal, disable related memory and try reversing this module’s mute.') if op=='feedback' else
                    tr('仅恢复仍由本模块拥有的禁言，保留其他管理员后续改动。','Reverse only a mute still owned by this module; preserve later administrator changes.'))
            if case["ai_repeat_level"] and op=="unmute":
                effect+=tr(" 手动解禁会保留这轮处罚。若为误判，请改选「误判正常」。"," Manual lifts keep this round. For a false positive, choose Mark normal.")
            description=effect+f"\n#{case['id']} · {tr('成员','Member')} {case['user_id']}\n{case['text'][:300]}"
        elif op=='list':
            description=(tr('移除名单条目','Remove list entry') if data.get('remove') else tr('添加名单条目','Add list entry'))+': '+data['kind']+' / '+str(data['value'])
        else:
            description=tr('移除广告记忆','Remove ad memory')+' #'+str(data['id'])
        text=self.text(uid,'🔎 AI群管操作预览；确认后持续生效。本次确认10分钟内有效。','🔎 AI moderation preview. Settings persist after confirmation; this request expires in 10 minutes.')+'\n'+description
        back='dialogue' if op=='clear_dialogues' or set(data.get('changes',{})) & SETTINGS else 'home'
        if set(data.get("changes",{})) & {"images_enabled","local_enabled","semantic_enabled"}: back="advanced"
        if set(data.get("changes",{})) & unified.KEYS:
            back="home" if data["changes"].get("unified_enabled") is False else "unified"
        if set(data.get("changes",{})) & SWEEP_LABELS.keys(): back="sweep"
        if set(data.get("changes",{})) & management.SETTINGS: back="manage"
        if "decision_mode" in data.get("changes",{}): back="decision"
        if set(data.get("changes",{})) & REPEAT_SETTINGS: back="repeat"
        if set(data.get("changes",{})) & HISTORY_LABELS.keys(): back="history"
        if "enabled" in data.get("changes",{}): back="home"
        if data.get("shortcut"):
            back="advanced" if data["shortcut"]=="recommended" else "penalty"
        if op=="history_run":
            text=tr("🔎 本次深查预览，10 分钟内有效。","🔎 Deep review. Confirm within 10 minutes.")+"\n"+description
            back="history"
        if op in ("sweep_case","sweep_batch"):
            text=tr("🔎 本次操作预览，10 分钟内有效。","🔎 One-time action. Confirm within 10 minutes.")+"\n"+description
            back="findings"
        result=self.bot._edit_or_send(uid,mid,text,[[self.bot._button(self.text(uid,'✅ 确认执行','✅ Confirm'),f'ag:{cid}:confirm:{nonce}')],
            [self.bot._button(self.text(uid,'❌ 取消','❌ Cancel'),f'ag:{cid}:view:{back}')]])
        if isinstance(result,dict): self.drafts[uid]['mid']=result.get('message_id',mid)
        return result

    def callback(self,query,cid,parts):
        uid=query['from']['id']; mid=query['message'].get('message_id'); qid=query['id']
        try:
            if len(parts)!=4: raise ValueError('invalid_callback')
            action,arg=parts[2:]
            if action=='confirm':
                draft=self.drafts.get(uid)
                if (not draft or draft['cid']!=cid or draft.get('nonce')!=arg or draft['mid']!=mid or draft['expires']<time.monotonic()):
                    raise ValueError('stale_confirmation')
                self.drafts.pop(uid)
                data=draft["data"]
                shortcut=data.get("shortcut")
                if shortcut:
                    current=self.bot.ai.repo.config(cid)
                    if current["revision"]!=data["revision"]:
                        raise ValueError("stale_settings")
                    if shortcut=="recommended":
                        if panel.recommended(self.bot.ai,cid,current)!=data:
                            raise ValueError("stale_settings")
                    elif panel.penalties(self.bot,cid,current,shortcut)!=data["changes"]:
                        raise ValueError("stale_settings")
                result=self.bot.ai.control(uid,cid,draft['op'],draft['data'],request_id=draft['nonce'])
                queued=result["data"]["queued"] if draft["op"] in ("sweep_batch","history_run") else 0
                if draft["op"]=="feedback" and result["data"].get("unmute_error"):
                    self.bot.answer(qid,self.text(uid,"已纠正，解除禁言未确认，请核查成员状态。","Corrected. Check the member's mute status."),alert=True)
                else:
                    self.bot.answer(qid,self.text(uid,f"已提交 {queued} 条处理，请刷新查看结果",f"{queued} submitted. Refresh for results.")
                                    if queued else self.text(uid,'已保存','Saved'))
                tab='home'
                changed=draft['data'].get('changes',{})
                if (draft['op']=='set_rules' or set(changed) & {*FEATURES,'digest_hour','watch','rich_replies'}
                        or 'profile' in changed and local_model(self.bot.ai.config.profiles.get(changed['profile']))):
                    tab='assistant' if self.bot.access.models(cid) else 'home'
                if set(changed) & {"images_enabled","local_enabled","semantic_enabled"}: tab="advanced"
                if "decision_mode" in changed: tab="decision"
                if set(changed) & REPEAT_SETTINGS: tab="repeat"
                if set(changed) & REVIEW_KEYS: tab='adpolicy'
                if set(changed) & SWEEP_LABELS.keys(): tab="sweep"
                if set(changed) & HISTORY_LABELS.keys() or draft["op"]=="history_run": tab="history"
                if draft["op"] in ("sweep_case","sweep_batch"): tab="findings"
                if set(changed) & management.SETTINGS: tab="manage"
                if set(changed) & unified.KEYS:
                    tab="home" if changed.get("unified_enabled") is False else "unified"
                if "enabled" in changed: tab="home"
                if draft['op']=='dismiss_rule': tab='cases'
                if draft['op']=='clear_dialogues' or set(changed) & SETTINGS: tab='dialogue'
                if shortcut:
                    tab="home" if shortcut=="recommended" else "penalty"
                return self.show(uid,cid,tab,mid)
            if (action=="quick" and arg=="recommended" and self.drafts.get(uid,{}).get("checking")
                    and self.drafts[uid]["cid"]==cid and self.drafts[uid]["expires"]>time.monotonic()):
                return self.bot.answer(qid,self.text(uid,"正在检查，请稍候。","Check in progress."))
            self.drafts.pop(uid,None)
            conf=self.bot.ai.repo.config(cid)
            if action=="separate" and arg=="rules":
                if not unified.active(conf):
                    raise ValueError("stale_settings")
                self.bot.answer(qid)
                return self.preview(uid,cid,"configure",dict(changes=unified.independent_changes(conf),
                                                              revision=conf["revision"]),mid)
            if action=="quick":
                return self.shortcut(uid,cid,mid,qid,conf,arg)
            if (action in ('run','format','dialog') or arg in ('models','assistant','routes','watch','rules','digest_hour','dialogue','dialogue_help',*FEATURES)) and not self.bot.access.models(cid):
                raise ValueError('model_access_denied')
            if action=="manage" or arg in ("manage","diagnostic","diagnose"):
                if not self.bot.access.models(cid): raise ValueError("model_access_denied")
                if action=="manage":
                    choices={"ctx"+str(n):{"context_limit":n} for n in management.LIMITS["context_limit"]}
                    choices.update({"cross"+str(n):{"cross_authors":n} for n in management.LIMITS["cross_authors"]})
                    choices.update({m:{"management_mode":m} for m in management.MODES if m!="legacy"})
                    if arg not in choices: raise ValueError("invalid_policy")
                    self.bot.answer(qid)
                    return self.preview(uid,cid,"configure",{"changes":choices[arg],"revision":conf["revision"]},mid)
            if action=="repeat" or (action=="view" and arg=="repeat"):
                if not self.bot.access.models(cid): raise ValueError("model_access_denied")
                if action=="repeat":
                    if arg=="toggle":
                        key,value="ai_repeat_mute",not conf["ai_repeat_mute"]
                    elif arg in ("fixed","ladder"):
                        key,value="ai_repeat_ladder",arg=="ladder"
                    elif arg in ("each","single"):
                        if not conf["ai_repeat_ladder"]: raise ValueError("stale_settings")
                        key,value="ai_repeat_single",arg=="single"
                    elif arg=="defaults" and conf["ai_repeat_ladder"]:
                        key,value="ai_repeat_steps",list(REPEAT_STEPS)
                    else:
                        key,_,number=arg.partition("=")
                        if key=="ai_repeat_minutes" and conf["ai_repeat_ladder"]:
                            raise ValueError("stale_settings")
                        if key not in REPEAT_CHOICES or number not in {str(n) for n in REPEAT_CHOICES[key]}:
                            raise ValueError("invalid_policy")
                        value=int(number)
                    if conf[key]==value:
                        return self.bot.answer(qid,self.text(uid,"已选用此设置","Already selected"))
                    self.bot.answer(qid)
                    return self.preview(uid,cid,"configure",{"changes":{key:value},"revision":conf["revision"]},mid)
            if action=="decision" or (action=="view" and arg=="decision"):
                if not self.bot.access.models(cid): raise ValueError("model_access_denied")
                if action=="decision":
                    if arg not in independent.MODES: raise ValueError("invalid_policy")
                    if arg==conf["decision_mode"]:
                        return self.bot.answer(qid,self.text(uid,"已选用此设置","Already selected"))
                    self.bot.answer(qid)
                    return self.preview(uid,cid,"configure",{"changes":{"decision_mode":arg},"revision":conf["revision"]},mid)
            if action=="history" or action=="view" and arg=="history":
                if not self.bot.access.models(cid): raise ValueError("model_access_denied")
                if action=="history":
                    if not self.bot.is_admin(cid,uid): raise ValueError("not_group_admin")
                    deep=self.bot.ai.history
                    if arg=="stop":
                        deep.stop(cid)
                        self.bot.answer(qid,self.text(uid,"已停止后续筛查，已提交的处理继续执行","Stopped. Previously queued actions continue."))
                        return self.show(uid,cid,"history",mid)
                    if arg=="toggle":
                        changes={"history_enabled":not conf["history_enabled"]}
                    elif not deep.available(cid,conf):
                        raise ValueError("sweep_inactive")
                    elif deep.status(cid)[0]:
                        raise ValueError("sweep_busy")
                    elif arg=="run":
                        hours=conf["history_hours"]
                        if not deep.counts(cid,hours)[1]: raise ValueError("history_empty")
                        data={"revision":conf["revision"],"hours":hours,"cleanup":conf["sweep_cleanup"] and deep.can_remove(cid,conf)}
                        self.bot.answer(qid)
                        return self.preview(uid,cid,"history_run",data,mid)
                    elif arg in {f"every{h}" for h in history.INTERVALS}:
                        changes={"history_auto_hours":int(arg[5:])}
                    elif arg in ("smart","full","report","clean") and conf["history_auto_hours"]:
                        changes=({"history_incremental":arg=="smart"} if arg in ("smart","full")
                                 else {"history_auto_cleanup":arg=="clean"})
                    elif arg in {str(h) for h in history.HOURS}:
                        changes={"history_hours":int(arg)}
                    else: raise ValueError("invalid_action")
                    self.bot.answer(qid)
                    return self.preview(uid,cid,"configure",{"changes":changes,"revision":conf["revision"]},mid)
            if action=="sweep":
                if not self.bot.access.models(cid): raise ValueError("model_access_denied")
                if arg=="now":
                    if not self.bot.is_admin(cid,uid): raise ValueError("not_group_admin")
                    queued=self.bot.ai.sweeps.request(cid,conf)
                    if queued:
                        notice=self.text(uid,f"已提交 {queued} 条处理，请刷新查看结果",f"{queued} submitted. Refresh for results.")
                    elif self.bot.ai.sweeps.status(cid)[4]=="budget":
                        notice=self.text(uid,"等待额度，请查看漏删诊断","Waiting for budget. See Diagnostics.")
                    else:
                        notice=self.text(uid,"已排队，请稍后刷新","Queued. Refresh shortly.")
                    self.bot.answer(qid,notice)
                    return self.show(uid,cid,"sweep",mid)
                if arg=="batch":
                    if not self.bot.is_admin(cid,uid): raise ValueError("not_group_admin")
                    selected=self.bot.ai.sweeps.matches(cid,conf)
                    if not selected: raise ValueError("sweep_stale")
                    self.bot.answer(qid)
                    return self.preview(uid,cid,"sweep_batch",{"selected":selected,"revision":conf["revision"]},mid)
                if arg=="preset":
                    changes={"sweep_minutes":30,"sweep_count":80,"sweep_capacity":500}
                elif conf["sweep_minutes"] and arg=="behavior":
                    changes={"sweep_behavior":not conf["sweep_behavior"]}
                elif arg=="cleanup":
                    changes={"sweep_cleanup":not conf["sweep_cleanup"]}
                elif conf["sweep_minutes"] and arg in {f"count{n}" for n in sweeps.COUNTS}:
                    changes={"sweep_count":int(arg[5:])}
                elif conf["sweep_minutes"] and arg in {f"cap{n}" for n in sweeps.CAPACITIES}:
                    changes={"sweep_capacity":int(arg[3:])}
                elif arg in {str(x) for x in sweeps.INTERVALS}:
                    changes={"sweep_minutes":int(arg)}
                else: raise ValueError("invalid_action")
                if all(conf[k]==v for k,v in changes.items()):
                    return self.bot.answer(qid,self.text(uid,"已选用此设置","Already selected"))
                if "sweep_capacity" in changes and changes["sweep_capacity"] < self.bot.ai.sweeps.status(cid)[0]:
                    raise ValueError("sweep_capacity_busy")
                self.bot.answer(qid)
                return self.preview(uid,cid,"configure",{"changes":changes,"revision":conf["revision"]},mid)
            if action in ("ignore","removehit"):
                case=self.bot.ai.repo.case(cid,int(arg))
                if not case or case["source"]!="sweep" or case["status"]!="needs_review":
                    raise ValueError("sweep_stale")
                self.bot.answer(qid)
                return self.preview(uid,cid,"sweep_case",{"id":case["id"],"version":case["version"],
                    "action":"remove" if action=="removehit" else "ignore","revision":conf["revision"]},mid)
            if action=="unify":
                if not unified.active(conf):
                    raise ValueError("stale_settings")
                if arg in unified.PRESETS:
                    changes={"unified_mode":arg}
                elif arg=="unified_enabled":
                    changes=unified.independent_changes(conf)
                elif arg in unified.OPTIONS:
                    changes={arg:not conf[arg]}
                elif arg in ("observe","enforce") and unified.active(conf):
                    changes={"unified_enabled":True,"observe_only":arg=="observe"}
                else:
                    raise ValueError("feature_disabled")
                self.bot.answer(qid)
                return self.preview(uid,cid,"configure",{"changes":changes,"revision":conf["revision"]},mid)
            if action=='review':
                if arg in MODERATION_MODES:
                    key,value='ad_mode',arg
                elif arg in ('40','60','80'):
                    key,value='review_score',int(arg)
                elif arg in REVIEW_OPTIONS:
                    key,value=arg,not conf[arg]
                else:
                    raise ValueError('invalid_policy')
                if key not in ('ad_edits','flexible_rotation') and not self.bot.access.models(cid):
                    raise ValueError('model_access_denied')
                if conf[key]==value:
                    return self.bot.answer(qid,self.text(uid,'已选用此设置','Already selected'))
                self.bot.answer(qid)
                return self.preview(uid,cid,'configure',{'changes':{key:value},'revision':conf['revision']},mid)
            if action=='dialog':
                data={'revision':conf['revision']}
                if arg=='clear':
                    self.bot.answer(qid)
                    return self.preview(uid,cid,'clear_dialogues',data,mid)
                key,sep,number=arg.partition('=')
                if not sep and key in ('dialogue','followups'):
                    value=not conf[key]
                elif key=='dialogue_mode' and number in MODES:
                    value=number
                elif key in PRESETS and number in {str(n) for n in PRESETS[key]}:
                    value=int(number)
                else:
                    raise ValueError('invalid_policy')
                if key!='dialogue' and not conf['dialogue']: raise ValueError('feature_disabled')
                if conf[key]==value:
                    return self.bot.answer(qid,self.text(uid,'已选用此设置','Already selected'))
                self.bot.answer(qid)
                data['changes']={key:value}
                return self.preview(uid,cid,'configure',data,mid)
            if action=='run':
                helper=self.bot.ai.assistant
                if arg in ('probe','audit_test'): helper.enqueue(cid,arg,actor=uid)
                elif arg=='summary': helper.summary(cid,uid)
                else: raise ValueError('invalid_action')
                return self.bot.answer(qid,self.text(uid,'已排队，结果将私聊发送。','Queued. Results will arrive privately.'))
            if action=='view':
                if arg not in ('home','advanced','penalty','models','manage','diagnostic','decision','repeat','sweep','history','findings','unified','adpolicy','config','usage','cases','memory','lists','assistant','routes','rules','dialogue','dialogue_help'): raise ValueError('invalid_page')
                self.bot.answer(qid); return self.show(uid,cid,arg,mid)
            if action=='edit':
                if arg=="repeat_steps":
                    if not self.bot.access.models(cid): raise ValueError("model_access_denied")
                    if not conf["ai_repeat_ladder"]: raise ValueError("stale_settings")
                hints={'diagnose':('发送群消息编号。可复制消息链接，取末尾数字。无需发送正文。','Send just the numeric message ID at the end of the message link.'),
                       'rules':('发送新群规。每行一条，最多30条，每条400字以内，合计最多1500字。','Send one rule per line. Up to 30 lines, 400 characters each, 1500 total.'),
                       'watch':('发送额外审核触发词，每行一个，最多30个，每个40字。发送 - 清空。','Extra risk keywords, one per line, 30 maximum, 40 characters each. Send - to clear.'),
                       'digest_hour':('发送日报整点 0 到 23。时区 ','Send a daily hour 0 to 23. Time zone '),
                       'repeat_steps':('依次输入三档分钟数，用逗号分隔。默认 1440,10080,0，第三档 0 表示永久。要改为 30 天可填 1440,10080,43200。有限时长须递增，范围 30 至 525600 分钟。',
                                       'Enter three increasing durations in minutes (30–525600). Example 1440,10080,0. Only the final 0 means indefinite. Use 43200 for 30 days.'),
                       'policy':('输入禁言分钟阶梯，英文逗号分隔，例如1440,10080,0。0表示永久。','Enter comma-separated mute minutes, e.g. 1440,10080,0. Zero means permanent.'),
                       'threshold':('输入自动处罚阈值0.80–1.00。','Enter automatic action threshold 0.80–1.00.'),
                       'budget':('输入每日Token上限，0为不调用AI。','Enter daily token cap; 0 disables AI calls.'),
                       'patterns':('每行一条安全正则；不支持分组、回溯或无限量词。发送“-”清空。','One safe pattern per line; no groups, backreferences or unbounded repetition. Send - to clear.'),
                       'test':('发送文字或直接分享一张测试名片。请使用虚构号码。只测本地规则，不调用 AI、不执行处罚。','Send text or share a test contact with a dummy number. Local check only, no AI or penalty.'),
                       'user_white':('发送一个成员数字ID。','Send one numeric member ID.'),
                       'domain_white':('发送一个允许的域名。','Send one allowed domain.'),'domain_black':('发送一个疑似广告域名。','Send one suspicious advertising domain.')}
                if arg not in hints: raise ValueError('invalid_form')
                self.drafts[uid]={'cid':cid,'form':arg,'expires':time.monotonic()+600,'revision':conf['revision']}
                if arg=='rules': self.drafts[uid]['before']=self.bot.store.settings(cid)['rules_text']
                while len(self.drafts)>200: self.drafts.popitem(last=False)
                suffix=str(self.bot.store.tz) if arg=='digest_hour' else ''
                self.bot.answer(qid); return self.bot.send(uid,self.text(uid,*hints[arg])+suffix+'\n/cancel')
            if action=='dismiss':
                case=self.bot.ai.repo.case(cid,int(arg))
                if not case or case['source']!='rule': raise ValueError('stale_case')
                self.bot.answer(qid)
                return self.preview(uid,cid,'dismiss_rule',{'id':case['id'],'version':case['version']},mid)
            if action=='format':
                if arg not in REPLY_FORMATS: raise ValueError('invalid_action')
                if conf['rich_replies']==(arg=='rich'):
                    return self.bot.answer(qid,self.text(uid,'已选用此格式','Already selected'))
                self.bot.answer(qid)
                return self.preview(uid,cid,'configure',{'changes':{'rich_replies':arg=='rich'},'revision':conf['revision']},mid)
            if action=='toggle' and arg in FEATURES and not conf[arg] and not local_model(self.bot.ai.config.profiles.get(conf['profile'])):
                raise ValueError('local_model_required')
            self.bot.answer(qid)
            if action=='toggle':
                if arg not in ('enabled','local_enabled','semantic_enabled','images_enabled',*FEATURES): raise ValueError('invalid_toggle')
                return self.preview(uid,cid,'configure',{'changes':{arg:not conf[arg]},'revision':conf['revision']},mid)
            if action=='mode':
                if arg not in ('observe','enforce'): raise ValueError('invalid_mode')
                return self.preview(uid,cid,'configure',{'changes':{'observe_only':arg=='observe'},'revision':conf['revision']},mid)
            if action=='profile':
                profile=self.get_choice(uid,cid,arg)
                if profile==conf["profile"]:
                    return self.show(uid,cid,"models",mid)
                return self.preview(uid,cid,'configure',{'changes':{'profile':profile},'revision':conf['revision']},mid)
            if action=='remove': return self.preview(uid,cid,'list',self.get_choice(uid,cid,arg),mid)
            if action=='forget': return self.preview(uid,cid,'memory_remove',{'id':int(arg)},mid)
            if action in ('ad','normal','undo'):
                case=self.bot.ai.repo.case(cid,int(arg))
                if not case: raise ValueError('case_not_found')
                data={'case_id':case['id'],'version':case['version']}
                if action!='undo': data['label']='ad' if action=='ad' else 'normal'
                return self.preview(uid,cid,'unmute' if action=='undo' else 'feedback',data,mid)
            raise ValueError('invalid_action')
        except (ValueError,KeyError,TypeError) as exc:
            self.bot.answer(qid,self.error(uid,exc),alert=True)

    def error(self,uid,exc):
        code=safe_error(exc)
        messages={"repeat_inactive":("请先开启语义识别，在高级设置中将 AI 独立判定设为智能增强或严格。","Enable semantics and choose Enhanced or Strict in Advanced > AI decisions."),
                  "global_observation":("请先在智能反垃圾中关闭「仅观察内容过滤」。","Turn off global observation in Anti-spam first."),
                  "daily_budget_exhausted":FAILURES["daily_budget_exhausted"],
                  'sweep_empty':('没有新消息或可自动补删的记录，请查看筛查记录。','No new messages or eligible automatic deletions. Check findings.'),
                  'history_empty':('没有可复查的缓存。近期深查过的消息 30 分钟内跳过。','No eligible posts. Deep checks have a 30-minute cooldown.'),
                  'history_busy':('已有多个群深查中，请稍后重试。','Several groups are reviewing. Try later.'),
                  'sweep_capacity_busy':('待查条数超过新容量，请先筛查或选择更大容量。','Review the backlog first or choose a larger capacity.'),
                  'sweep_busy':('已排队或正在等待重试，请稍后刷新。','Queued or waiting to retry. Refresh later.'),
                  'sweep_inactive':('请检查定时筛查、AI 群管、语义识别、本地模型和额度。','Check scheduled review, AI, semantics, local model and budget.'),
                  'sweep_stale':('状态已变化或仍在观察，请刷新筛查记录。','State changed or detect-only. Refresh findings.'),
                  'stale_confirmation':('确认已失效，请重新打开页面。','Confirmation expired; reopen the page.'),
                  'local_model_required':('请先到「模型设置」选择本地 Ollama。没有可选模型时在服务器运行 gg ollama。','Select local Ollama under Models. Run gg ollama on the server if missing.'),
                  'no_samples':('至少需要3条可用消息，请先开启总结采样。','Enable excerpts and wait for at least three messages.'),
                  'queue_full':('任务已提交或队列已满。','Already queued or queue full.'),
                  'please_wait':('请稍后再试。','Try again shortly.'),
                  'separate_first':('请先在 AI 群管切换为独立运行。','Separate AI and filters in AI moderation first.'),
                  'feature_disabled':('请先开启总开关和对应功能。','Enable the master switch and feature first.'),
                  'model_access_denied':('请先让机器人所有者授权模型调用。','Ask the bot owner to grant model access first.'),
                  'stale_settings':('设置已变化，请重新预览。','Settings changed; preview again.'),
                  'missing_permissions':('需要超级群，以及机器人删除消息和限制成员权限。','Requires a supergroup and bot delete/restrict permissions.'),
                  'restriction_changed_or_not_owned':('禁言已变化或由其他管理员设置，未覆盖。','Restriction changed or belongs to another administrator; no override.'),
                  'invalid_repeat_steps':('请填写三档递增的分钟数，范围 30 至 525600，仅最后一档可填 0 表示永久。','Enter three increasing durations (30–525600 minutes). Only the last tier can be 0 for indefinite.'),
                  'invalid_policy':('数值不在允许范围，请按输入提示重试。','Value outside the allowed range; follow the input prompt.'),
                  'unsafe_local_pattern':('正则超出安全语法，请去掉分组或无限重复。','Pattern outside safe syntax; remove groups or unbounded repetition.')}
        messages['image_tools_unavailable']=('图片工具尚未安装；请按功能说明设置WITH_AI_IMAGES=1并重建镜像。','Image tools are missing; set WITH_AI_IMAGES=1 and rebuild as described in the guide.')
        return self.text(uid,*messages[code]) if code in messages else code

    def input(self,message):
        uid=(message.get('from') or {}).get('id'); draft=self.drafts.get(uid)
        if not draft or 'form' not in draft: return False
        text=(message.get('text') or '').strip()
        if text.startswith('/'):
            self.drafts.pop(uid,None)
            if text=='/cancel': self.bot.send(uid,self.text(uid,'已取消','Cancelled')); return True
            return False
        self.drafts.pop(uid,None); cid=draft['cid']
        try:
            if draft['expires']<time.monotonic() or not self.bot.is_admin(cid,uid): raise ValueError('stale_form')
            form=draft['form']; op='configure'
            if form=="diagnose":
                if not self.bot.access.models(cid): raise ValueError("model_access_denied")
                if not text.isascii() or not text.isdigit() or not 0<len(text)<=15: raise ValueError("invalid_policy")
                ai=self.bot.ai
                code=ai.trace.reason(ai.repo,cid,int(text))
                self.bot.send(uid,"#"+text+" · "+self.text(uid,*management.REASONS[code]))
                return True
            if form=='rules':
                if not text or len(text)>1500 or len(text.splitlines())>30 or any(len(s)>400 for s in text.splitlines()) or SECRET.search(text):
                    raise ValueError('invalid_policy')
                self.preview(uid,cid,'set_rules',{'before':draft['before'],'text':text},None)
                return True
            if form=='test':
                if message.get("contact"):
                    code=rules.contact_pitch(message)
                    label=_PITCH_LABELS.get(code,("未命中名片广告组合","No contact ad match"))
                    status=self.text(uid,*label)
                    if not code:
                        status+="\n"+self.text(uid,"仅检查直接分享的名片，转发和引用受保护。","Only directly shared contacts are checked. Forwards and quotes are protected.")
                    self.bot.send(uid,status+"\n"+self.text(uid,"本次未调用AI，也未执行处罚。","No AI call or punishment was performed."))
                    return True
                result=self.bot.ai.control(uid,cid,'analyze',{'text':text})
                local=result['data']['local']
                status=self.text(uid,'明确的广告组合','Clear advertising combination') if local.get('local_ad') else (
                    self.text(uid,'疑似推广，需要进一步判断','Suspicious promotion; further review needed') if local.get('suspect') else self.text(uid,'未命中疑似组合','No suspicious combination'))
                if local['protected']: status=self.text(uid,'已保护，仅供复核','Protected from automatic action')
                if "daily_bait" in local["signals"]:
                    status+=" · "+self.text(uid,*_PITCH_LABELS["daily_bait"])
                if "invoice_service" in local["signals"]:
                    status+=" · "+self.text(uid,"代开发票推广","Invoice service promotion")
                if "phone_sale" in local["signals"]:
                    status+=" · "+self.text(uid,"手机折扣招揽","Phone sale pitch")
                if "piecework" in local["signals"]:
                    status+=" · "+self.text(uid,"按件计酬招揽","Paid task recruitment")
                if "income_recruitment" in local["signals"]:
                    status+=" · "+self.text(uid,"高薪招募引流","High-income recruitment pitch")
                if result['data']['memory']: status+=' · '+self.text(uid,'广告记忆命中','Memory match')
                if local.get("evidence"):
                    labels={"word":("关键词","keyword"), "word_observe":("观察词","observe-only keyword"),
                            "link":("链接","link"), "promotion":("广告组合","promotion")}
                    status+="\n"+self.text(uid,"合并证据 · ","Evidence · ")+", ".join(
                        self.text(uid,*labels[k]) for k in local["evidence"])
                if rules.offer_candidates(text):
                    status+="\n"+self.text(uid,"此处只测正文。群内还会核对发送者昵称与促销短句的组合。","Text-only test. In groups, seller-name patterns are also checked against short offers.")
                status+='\n'+self.text(uid,'本地送审分数 ','Local review score ')+str(local['score'])+'/100'
                self.bot.send(uid,status+'\n'+self.text(uid,'本次未调用AI，也未执行处罚。','No AI call or punishment was performed.')); return True
            if form in ('user_white','domain_white','domain_black'):
                op='list'; data={'kind':form,'value':text}
            else:
                if form=='policy': changes={'mute_minutes':[int(x.strip()) for x in text.split(',')]}
                elif form=='repeat_steps':
                    parts=text.replace("，",",").split(",")
                    if len(parts)!=3 or any(not part.strip().isdecimal() or len(part.strip())>6 for part in parts):
                        raise ValueError("invalid_repeat_steps")
                    steps=[int(x) for x in parts]
                    validate_repeat_steps(steps)
                    changes={"ai_repeat_steps":steps}
                elif form=='watch': changes={'watch':[] if text=='-' else list(dict.fromkeys(x.strip() for x in text.splitlines() if x.strip()))}
                elif form=='digest_hour': changes={'digest_hour':int(text)}
                elif form=='threshold': changes={'threshold':float(text)}
                elif form=='budget': changes={'daily_tokens':int(text)}
                else: changes={'local_patterns':[] if text=='-' else text.splitlines()}
                # Validate on a copy without mutating configuration.
                from .rules import compile_patterns
                if form=='patterns': compile_patterns(changes['local_patterns'])
                data={'changes':changes,'revision':draft['revision']}
            self.preview(uid,cid,op,data,None)
        except (ValueError,KeyError,TypeError) as exc:
            self.bot.send(uid,self.error(uid,exc))
        return True
