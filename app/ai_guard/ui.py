"""Private controls reuse existing Telegram auth and message editing.

New AI-specific copy is Chinese/English, with English fallback for other UI
locales; existing 26-language menus continue through the original i18n layer.
"""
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
        if tab=='home':
            if not models:
                lines.append(tr('🔒 本群仅可本地检测。调用模型需机器人所有者在授权管理中放行。',
                                '🔒 Local checks only. Ask the bot owner to grant model access.'))
            mode=tr('仅检测，不处罚','Detect only') if conf['observe_only'] else tr('自动删除并阶梯禁言','Delete + escalating mute')
            lines += [mode,tr('广告审核只提交可疑内容。问答、群规审核和总结可单独开启。','Only suspected ads go to ad review. Q&A, rule review and summaries are opt-in.'),
                      tr('此模块不替代原有防护；原链接拦截仍可能删技术链接。','Existing guards remain independent; legacy link blocking may still delete tech URLs.')]
            if models:
                kb.append([b(tr('🏠 Ollama 本地助手','🏠 Ollama assistant'),route('view','assistant'))])
            for key,cn,en in (('enabled','AI 群管总开关','Master switch'),('local_enabled','本地组合与广告记忆','Local rules and memory'),
                              ('semantic_enabled','AI 语义识别','AI semantics'),('images_enabled','图片与二维码识别','Images and QR')):
                if key=='semantic_enabled' and not models:
                    continue
                kb.append([b(('✅ ' if conf[key] else '⭕ ')+tr(cn,en),route('toggle',key))])
            kb += [[b(tr('🔎 仅检测','🔎 Detect only'),route('mode','observe')),b(tr('⚖️ 自动处罚','⚖️ Automatic penalties'),route('mode','enforce'))],
                   [b(tr('⚙️ 模型与策略','⚙️ Models and policy'),route('view','config')),b(tr('📊 今日用量','📊 Usage'),route('view','usage'))],
                   [b(tr('📋 违规处理记录','📋 Cases'),route('view','cases')),b(tr('🧠 广告记忆库','🧠 Memory'),route('view','memory'))],
                   [b(tr('👥 黑白名单','👥 Lists'),route('view','lists')),b(tr('🧪 测试本地规则','🧪 Test local rules'),route('edit','test'))]]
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
            kb.append([b(('✅ ' if conf['enabled'] else '⭕ ')+tr('AI 群管总开关','Master switch'),route('toggle','enabled'))])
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
            lines += [tr('自动处罚阈值：','Auto-action threshold: ')+str(conf['threshold']),
                      tr('每日 Token 上限：','Daily token cap: ')+str(conf['daily_tokens']),
                      tr('禁言阶梯（分钟，0为永久）：','Mute ladder (minutes, 0 = permanent): ')+str(conf['mute_minutes']),
                      tr('密钥与模型地址只在服务器配置文件/环境变量中管理，不要发送到 Telegram。','Manage secrets and endpoints in the server config/environment; never send keys to Telegram.')]
            from .images import capabilities
            lines.append(tr('本地图片工具：','Local image tools: ')+', '.join(name+(' ✅' if ready else ' ⭕') for name,ready in capabilities().items()))
            for name in ai.config.profiles if models else ():
                token=self.choice(uid,cid,name)
                kb.append([b(('✅ ' if conf['profile']==name else '')+name,route('profile',token))])
            for form,cn,en in (('policy','⏱️ 修改禁言阶梯','⏱️ Mute ladder'),('threshold','🎯 修改阈值','🎯 Threshold'),
                               ('budget','💰 每日额度','💰 Daily cap'),('patterns','📝 本地正则规则','📝 Local patterns')):
                if form=='budget' and not models:
                    continue
                kb.append([b(tr(cn,en),route('edit',form))])
        elif tab=='usage':
            usage=ai.repo.usage(cid)
            for name,cn,en in (('requests','AI请求','AI requests'),('tokens','记账Token','Charged tokens'),('estimated_requests','含估算的请求','Estimated requests'),
                               ('failures','失败请求','Failed requests'),('ads','广告判定','Ad verdicts'),
                               ('deleted','成功删除','Successful deletions'),('mutes','成功禁言','Successful mutes')):
                lines.append(tr(cn,en)+': '+str(usage[name]))
            lines += [usage['day'],tr('未知费用的失败请求保留预留估算；具体以供应商账单为准。','Failed calls with unknown usage retain their reservation estimate; provider billing is authoritative.')]
        elif tab=='cases':
            for case in ai.repo.cases(cid,10):
                lines.append(f"#{case['id']} · {case['label']} {case['confidence']:.2f} · {case['status']} · user {case['user_id']}\n{case['reason'][:160]}\n{case['text'][:100]}")
                if case['source']=='rule':
                    if case['status']=='needs_review':
                        kb.append([b(tr('标记误判','Dismiss')+f" #{case['id']}",route('dismiss',case['id']))])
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
        kb += [[{'text':tr('📖 功能说明与配置','📖 Guide and setup'),'url':guide}],
               [b(tr('🔄 刷新','🔄 Refresh'),route('view',tab))]]
        if tab!='home': kb.append([b(tr('⬅️ 返回AI群管','⬅️ AI moderation'),route('view','home'))])
        return '\n\n'.join(lines)[:3900],kb

    def show(self,uid,cid,tab='home',mid=None):
        text,kb=self.page(uid,cid,tab)
        kb.append([self.bot._button(self.text(uid,'⬅️ 返回设置','⬅️ Settings'),f'g:{cid}')])
        return self.bot._edit_or_send(uid,mid,text,kb)

    def preview(self,uid,cid,op,data,mid):
        nonce=secrets.token_hex(8)
        self.drafts[uid]={'cid':cid,'op':op,'data':data,'nonce':nonce,'expires':time.monotonic()+600,'mid':mid}
        while len(self.drafts)>200: self.drafts.popitem(last=False)
        tr=lambda cn,en:self.text(uid,cn,en)
        if op=='configure':
            labels={**OPTIONS,**DIALOGUE_LABELS,'digest_hour':('日报整点','Daily hour'),'watch':('额外审核词','Extra risk words'),
                    'enabled':('AI 群管总开关','Master switch'),'local_enabled':('本地组合与广告记忆','Local rules and memory'),
                    'semantic_enabled':('AI语义识别','AI semantics'),'images_enabled':('图片与二维码识别','Images and QR'),
                    'profile':('模型配置','Model profile'),'threshold':('自动处罚阈值','Action threshold'),
                    'daily_tokens':('每日Token额度','Daily token cap'),'mute_minutes':('禁言阶梯','Mute ladder'),
                    'local_patterns':('本地正则规则','Local patterns')}
            lines=[]
            for key,value in data['changes'].items():
                if key=='dialogue_mode':
                    lines += [tr('记忆模式','Sharing mode')+' · '+tr(*MODES[value]),tr(*MODE_HELP[value])]
                    continue
                if key=='rich_replies':
                    lines.append(tr('回复格式 · ','Reply format · ')+tr(*REPLY_FORMATS['rich' if value else 'plain']))
                    lines.append(tr('仅影响之后的问答、总结和日报。','Only affects future answers, summaries and daily posts.'))
                    continue
                if key=='observe_only':
                    lines.append(tr('执行模式：','Mode: ')+(tr('仅检测，不处罚','Detect only') if value else tr('自动删除并阶梯禁言','Delete and escalate mute')))
                    continue
                label=tr(*labels.get(key,(key,key)))
                if key=='mute_minutes': value=' → '.join(tr('永久','Permanent') if n==0 else str(n)+tr('分钟',' minutes') for n in value)
                elif isinstance(value,bool): value=tr('开启','On') if value else tr('关闭','Off')
                elif isinstance(value,list): value='\n'.join(value) or tr('清空','Clear')
                lines.append(label+': '+str(value))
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
        elif op=='dismiss_rule':
            description=tr('仅标记本次群规误判，不加入广告记忆。','Dismiss this finding only. No advertising memory.')+' #'+str(data['id'])
        elif op in ('feedback','unmute'):
            case=self.bot.ai.repo.case(cid,data['case_id'])
            effect=(tr('确认广告并加入记忆；本次不追罚。','Confirm ad and remember it; no retroactive punishment.') if data.get('label')=='ad' else
                    tr('纠正为正常，停用相关记忆并尝试撤回本模块禁言。','Mark normal, disable related memory and try reversing this module’s mute.') if op=='feedback' else
                    tr('仅恢复仍由本模块拥有的禁言，保留其他管理员后续改动。','Reverse only a mute still owned by this module; preserve later administrator changes.'))
            description=effect+f"\n#{case['id']} · {tr('成员','Member')} {case['user_id']}\n{case['text'][:300]}"
        elif op=='list':
            description=(tr('移除名单条目','Remove list entry') if data.get('remove') else tr('添加名单条目','Add list entry'))+': '+data['kind']+' / '+str(data['value'])
        else:
            description=tr('移除广告记忆','Remove ad memory')+' #'+str(data['id'])
        text=self.text(uid,'🔎 AI群管操作预览；确认后持续生效。本次确认10分钟内有效。','🔎 AI moderation preview. Settings persist after confirmation; this request expires in 10 minutes.')+'\n'+description
        back='dialogue' if op=='clear_dialogues' or set(data.get('changes',{})) & SETTINGS else 'home'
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
                draft=self.drafts.pop(uid,None)
                if (not draft or draft['cid']!=cid or draft.get('nonce')!=arg or draft['mid']!=mid or draft['expires']<time.monotonic()):
                    raise ValueError('stale_confirmation')
                self.bot.ai.control(uid,cid,draft['op'],draft['data'],request_id=draft['nonce'])
                self.bot.answer(qid,self.text(uid,'已保存','Saved'))
                tab='home'
                changed=draft['data'].get('changes',{})
                if (draft['op']=='set_rules' or set(changed) & {*FEATURES,'digest_hour','watch','rich_replies'}
                        or 'profile' in changed and local_model(self.bot.ai.config.profiles.get(changed['profile']))):
                    tab='assistant' if self.bot.access.models(cid) else 'home'
                if draft['op']=='dismiss_rule': tab='cases'
                if draft['op']=='clear_dialogues' or set(changed) & SETTINGS: tab='dialogue'
                return self.show(uid,cid,tab,mid)
            self.drafts.pop(uid,None)
            conf=self.bot.ai.repo.config(cid)
            if (action in ('run','format','dialog') or arg in ('assistant','routes','watch','rules','digest_hour','dialogue','dialogue_help',*FEATURES)) and not self.bot.access.models(cid):
                raise ValueError('model_access_denied')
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
                if arg=='probe': helper.enqueue(cid,'probe',actor=uid)
                elif arg=='summary': helper.summary(cid,uid)
                else: raise ValueError('invalid_action')
                return self.bot.answer(qid,self.text(uid,'已排队，结果将私聊发送。','Queued. Results will arrive privately.'))
            if action=='view':
                if arg not in ('home','config','usage','cases','memory','lists','assistant','routes','rules','dialogue','dialogue_help'): raise ValueError('invalid_page')
                self.bot.answer(qid); return self.show(uid,cid,arg,mid)
            if action=='edit':
                hints={'rules':('发送新群规。每行一条，最多30条，每条400字以内，合计最多1500字。','Send one rule per line. Up to 30 lines, 400 characters each, 1500 total.'),
                       'watch':('发送额外审核触发词，每行一个，最多30个，每个40字。发送 - 清空。','Extra risk keywords, one per line, 30 maximum, 40 characters each. Send - to clear.'),
                       'digest_hour':('发送日报整点 0 到 23。时区 ','Send a daily hour 0 to 23. Time zone '),
                       'policy':('输入禁言分钟阶梯，英文逗号分隔，例如1440,10080,0。0表示永久。','Enter comma-separated mute minutes, e.g. 1440,10080,0. Zero means permanent.'),
                       'threshold':('输入自动处罚阈值0.80–1.00。','Enter automatic action threshold 0.80–1.00.'),
                       'budget':('输入每日Token上限，0为不调用AI。','Enter daily token cap; 0 disables AI calls.'),
                       'patterns':('每行一条安全正则；不支持分组、回溯或无限量词。发送“-”清空。','One safe pattern per line; no groups, backreferences or unbounded repetition. Send - to clear.'),
                       'test':('发送待分析文字；只分析本地特征，不调用AI、不执行处罚。','Send text to inspect local signals; no AI call or punishment.'),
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
        messages={'stale_confirmation':('确认已失效，请重新打开页面。','Confirmation expired; reopen the page.'),
                  'local_model_required':('请先在模型与策略选择本地 Ollama。','Select a local Ollama profile in Models and policy.'),
                  'no_samples':('至少需要3条可用消息，请先开启总结采样。','Enable excerpts and wait for at least three messages.'),
                  'queue_full':('任务已提交或队列已满。','Already queued or queue full.'),
                  'please_wait':('请稍后再试。','Try again shortly.'),
                  'feature_disabled':('请先开启总开关和对应功能。','Enable the master switch and feature first.'),
                  'model_access_denied':('请先让机器人所有者授权模型调用。','Ask the bot owner to grant model access first.'),
                  'stale_settings':('设置已变化，请重新预览。','Settings changed; preview again.'),
                  'missing_permissions':('需要超级群，以及机器人删除消息和限制成员权限。','Requires a supergroup and bot delete/restrict permissions.'),
                  'restriction_changed_or_not_owned':('禁言已变化或由其他管理员设置，未覆盖。','Restriction changed or belongs to another administrator; no override.'),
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
            if form=='rules':
                if not text or len(text)>1500 or len(text.splitlines())>30 or any(len(s)>400 for s in text.splitlines()) or SECRET.search(text):
                    raise ValueError('invalid_policy')
                self.preview(uid,cid,'set_rules',{'before':draft['before'],'text':text},None)
                return True
            if form=='test':
                result=self.bot.ai.control(uid,cid,'analyze',{'text':text})
                local=result['data']['local']
                status=self.text(uid,'明确的广告组合','Clear advertising combination') if local.get('local_ad') else (
                    self.text(uid,'疑似推广，需要进一步判断','Suspicious promotion; further review needed') if local.get('suspect') else self.text(uid,'未命中疑似组合','No suspicious combination'))
                self.bot.send(uid,status+'\n'+self.text(uid,'本次未调用AI，也未执行处罚。','No AI call or punishment was performed.')); return True
            if form in ('user_white','domain_white','domain_black'):
                op='list'; data={'kind':form,'value':text}
            else:
                if form=='policy': changes={'mute_minutes':[int(x.strip()) for x in text.split(',')]}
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
