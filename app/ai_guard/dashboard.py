"""Read-only AI overview for the existing dashboard; no model credentials."""
import html
import json
import sqlite3
from datetime import datetime

from .dialogue import DEFAULT_MODE, MODES
from .store import DEFAULTS, MODERATION_MODES, stored_settings
from . import deep, independent, unified


def render(db,cid,tz):
    esc=lambda value:html.escape(str(value),quote=True)
    chat=db.execute('SELECT title,settings FROM chats WHERE chat_id=?',(cid,)).fetchone()
    if not chat: return None
    body=f'<p><a href="/group?id={cid}">← 返回群组</a></p><h2>🧠 AI 智能群管 · {esc(chat[0])}</h2>'
    body+='<p>只读概览。修改配置、复核或解禁，请在 Telegram 私聊的 AI 智能群管页面操作。</p>'
    try:
        row=db.execute('SELECT config FROM ai_settings WHERE chat_id=?',(cid,)).fetchone()
        config={**DEFAULTS,**(stored_settings(row[0]) if row else {})}
        config=unified.screening(config)
        mode = "仅检测" if config["observe_only"] or json.loads(chat[1]).get("observe_only") else (
            "仅删除" if unified.delete_only(config) else
            ("删除并累计禁言" if independent.repeat_active(config) else "仅删除（累计暂停）")
            if config["penalty_mode"]=="repeat" else "自动处罚")
        day=datetime.now(tz).date().isoformat()
        usage=db.execute('SELECT COUNT(*),COALESCE(SUM(charged),0),COALESCE(SUM(estimated),0) FROM ai_requests WHERE chat_id=? AND day=?',(cid,day)).fetchone()
        stats=dict(db.execute("SELECT name,count FROM stats WHERE chat_id=? AND day=?",(cid,day)))
        repeat="关闭"
        if config["ai_repeat_mute"]:
            duration=f"{config['ai_repeat_minutes']} 分钟"
            if config["ai_repeat_ladder"]:
                duration="阶梯 "+" → ".join("永久禁言" if n==0 else f"{n//1440} 天" if n%1440==0 else f"{n} 分钟"
                                            for n in config["ai_repeat_steps"])
            repeat=f"{config['ai_repeat_hours']} 小时 / {config['ai_repeat_count']} 条 / {duration}"
            if config["ai_repeat_ladder"] and config["ai_repeat_single"]:
                repeat="首轮 "+repeat+" · 解禁后再犯 1 条即升档"
            if not independent.repeat_active(config) or mode=="仅检测":
                repeat="暂停 · "+repeat
        body+='<div class="grid">'
        for label,value in (('今日AI请求',usage[0]),('记账Token',usage[1]),('含估算请求',usage[2]),
                            ('AI 与原规则','旧版统一防护 · '+unified.PRESETS[config['unified_mode']][0] if unified.active(config) else '独立运行'),
                            ('AI 管理模式', deep.MODES[config['management_mode']][0]),
                            ('上下文上限 / 跨账号门槛', f"{config['context_limit']} 条 / {config['cross_authors']} 人"),
                            ('今日批量送审 / 复用', f"{stats.get('deep_posts',0)} / {stats.get('sweep_reused',0)}"),
                            ('广告审核模式',MODERATION_MODES[config['ad_mode']][0]),
                            ('AI 独立判定',independent.MODES[config["decision_mode"]][0]),
                            ('实时转批查 / 新证据再查', f"{stats.get('proactive_fallback',0)} / {stats.get('proactive_reopened',0)}"),
                            ('相似线索 / 自动重试', f"{stats.get('proactive_related',0)} / {stats.get('proactive_retry',0)}"),
                            ('独立删除',stats.get("guard_independent_deleted",0)),
                            ('AI 累计禁言',repeat),
                            ('今日累计禁言',stats.get("guard_repeat_mutes",0)),
                            ('二审请求',stats.get("guard_verify_requests",0)),
                            ('同广告回删成功',stats.get('guard_backfill_ok',0)),('刷屏确认广告',stats.get('guard_window_ads',0)),
                            ('进入群管',stats.get('guard_checked',0)),('广告送审请求',stats.get('guard_model',0)),
                            ('复核判为正常',stats.get('guard_reviewed_normal',0)),('合并处罚',stats.get('guard_merged',0)),
                            ('执行模式',mode if config['enabled'] else '未开启'),
                            ('模型配置',config.get('profile','default')),('处罚阈值',config.get('threshold',.95))):
            body+=f'<div class="card"><div class="metric">{esc(value)}</div><p>{esc(label)}</p></div>'
        body+='</div><h2>开关与策略</h2><div class="card">'
        if unified.active(config):
            for key,(label,_) in unified.OPTIONS.items():
                body+=f'<p>{esc(label)}：{"开启" if config[key] else "关闭"}</p>'
        for key,label in (('enabled','总开关'),('local_enabled','本地规则'),('semantic_enabled','AI语义'),('images_enabled','图片识别'),
                          ('second_review','争议内容复核'),('risk_enabled','近期风险评分'),
                          ('ad_edits','编辑后重新检测'),('flexible_rotation','不定时检测'),
                          ('qa','Ollama 问答'),('questions','主动答疑'),('review','群规复核'),('digest','总结采样'),('daily','自动日报')):
            body+=f'<p>{label}：{"开启" if config.get(key,False) else "关闭"}</p>'
        if config["history_enabled"] and not config["enabled"]:
            body+='<p>历史消息深度筛查 · AI 已关闭，暂停缓存和筛查</p>'
        elif config["history_enabled"]:
            interval=config["history_auto_hours"]
            schedule="关闭"
            if interval:
                cleanup=(config["history_auto_cleanup"] and config["sweep_cleanup"] and mode!="仅检测"
                         and config["decision_mode"]!="conservative"
                         and (not unified.active(config) or config["unified_history"]))
                schedule=f'每 {esc(interval)} 小时 · '+("智能增量" if config["history_incremental"] else "全量复查")
                schedule+=" · 自动补删" if cleanup else " · 仅记录"
            body+=f'<p>历史消息深度筛查 · 保留 24 小时 · 手动 {esc(config["history_hours"])} 小时 · 自动深查 {schedule}</p>'
            body+=f'<p>今日深查 {esc(stats.get("history_checked",0))} 条 · 补删广告 {esc(stats.get("history_ad_deleted",0))} · 刷屏 {esc(stats.get("history_flood_deleted",0))}</p>'
        trigger="关闭"
        if config["sweep_minutes"]:
            trigger=esc(config["sweep_minutes"])+" 分钟"
            if config["sweep_count"]:
                trigger+=" 或 "+esc(config["sweep_count"])+" 条"
            trigger+=" · 缓存 "+esc(config["sweep_capacity"])+" 条"
            if config["sweep_behavior"]:
                trigger+=" · 广告与刷屏联查"
        missed=stats.get("sweep_overflow",0)+stats.get("sweep_expired",0)
        body+=f'<p>定时广告筛查：{trigger} · 今日已查 {esc(stats.get("sweep_checked",0))} · 超限或过期遗漏 {esc(missed)}</p>'
        body+='<p>回复格式：'+('自动排版' if config.get('rich_replies',True) else '纯文本')+'</p>'
        if config.get('qa') and config.get('dialogue', True):
            limits = ' · '.join(esc(config.get(key, default)) + unit for key, default, unit in (
                ('dialogue_turns', 5, ' 轮'), ('dialogue_minutes', 30, ' 分钟'), ('dialogue_chars', 4000, ' 字')))
            mode=MODES[config.get('dialogue_mode',DEFAULT_MODE)][0]
            body+='<p>对话记忆：'+esc(mode)+' · '+limits+' · 直接续聊：'+('开启' if config.get('followups',True) else '关闭')+'</p>'
        else:
            body+='<p>对话记忆：未启用</p>'
        body+='<p>禁言分钟阶梯（0为永久）：'+esc(config.get('mute_minutes',[1440,10080,0]))+'</p></div>'
        for table,title,columns,query in (
            ('ai_cases','最近判定和处罚',('编号','用户','结果','原因'),
             "SELECT id,user_id,status,reason FROM ai_cases WHERE chat_id=? ORDER BY id DESC LIMIT 20"),
            ('ai_memory','已确认的广告记忆',('编号','片段','确认者','状态'),
             "SELECT id,substr(text,1,100),actor,active FROM ai_memory WHERE chat_id=? ORDER BY id DESC LIMIT 20"),
            ('ai_lists','黑白名单',('类型','值','操作人','时间'),
             "SELECT kind,value,actor,created_at FROM ai_lists WHERE chat_id=? AND kind<>'normal_fingerprint' ORDER BY kind LIMIT 40")):
            body+=f'<h2>{title}</h2><div class="card table-wrap"><table><tr>'+''.join(f'<th>{esc(c)}</th>' for c in columns)+'</tr>'
            for item in db.execute(query,(cid,)):
                body+='<tr>'+''.join(f'<td>{esc(v)}</td>' for v in item)+'</tr>'
            body+='</table></div>'
    except sqlite3.OperationalError:
        body+='<p>AI模块尚未初始化。请先更新并启动机器人。</p>'
    body+='<p>Token包含供应商实际值和保守估算；服务失败时仍可能计费。这里不显示任何模型或管理密钥。</p>'
    return body
