"""Group-local AI panel presets. Rendering and previews never write settings."""
import time
from datetime import datetime

from . import deep, images, independent, ollama, unified
from .store import DEFAULTS, REPEAT_SETTINGS

ACTIONS = {
    "observe": ("🔎 仅检测", "🔎 Detect only"),
    "delete": ("🗑 只删除", "🗑 Delete only"),
    "repeat": ("🔇 删除并累计禁言", "🔇 Delete + repeat mute"),
    "legacy": ("沿用旧版 AI 处罚", "Legacy AI policy"),
}


def penalty(conf, tr):
    if conf["observe_only"]:
        return tr(*ACTIONS["observe"])
    if unified.delete_only(conf):
        return tr(*ACTIONS["delete"])
    if conf["penalty_mode"] == "repeat":
        if not independent.repeat_active(conf):
            return tr("只删除（累计暂停）", "Delete only (counting paused)")
        return tr(*ACTIONS["repeat"])
    return tr("旧版 AI 处罚 · 确认广告按阶梯禁言", "Legacy AI · confirmed ad ladder")


def repeat_changes(conf):
    # Seed the ladder only for an unconfigured counter. Resuming after delete-only
    # must reuse the group's thresholds, including a custom fixed duration.
    changes = {"ai_repeat_mute": True}
    if conf["penalty_mode"] != "repeat" and all(conf[k] == DEFAULTS[k] for k in REPEAT_SETTINGS):
        changes.update(ai_repeat_ladder=True, ai_repeat_single=True)
    return changes


def penalties(bot, cid, conf, action):
    if action not in ACTIONS:
        raise ValueError("invalid_action")
    if action == "observe":
        return {"observe_only": True}
    if not conf["enabled"]:
        raise ValueError("feature_disabled")
    if bot.store.settings(cid)["observe_only"]:
        raise ValueError("global_observation")
    result = {"observe_only": False, "penalty_mode": action}
    if action == "repeat":
        if not bot.access.models(cid):
            raise ValueError("model_access_denied")
        if not conf["semantic_enabled"] or conf["decision_mode"] == "conservative":
            raise ValueError("repeat_inactive")
        result.update(repeat_changes(conf))
    return result


def recommended(ai, cid, conf):
    """Require a selected local model. Never silently reroute a group's messages."""
    bot = ai.bot
    if not conf["enabled"]:
        raise ValueError("feature_disabled")
    if unified.active(conf):
        raise ValueError("separate_first")
    if not bot.access.models(cid):
        raise ValueError("model_access_denied")
    profile = ai.config.profiles.get(conf["profile"])
    if ai.config.error or not ollama.local(profile) or not profile.public()["key_configured"]:
        raise ValueError("local_model_required")
    if not conf["daily_tokens"] or not profile.daily_tokens:
        raise ValueError("daily_budget_exhausted")
    tools = images.capabilities()
    can_delete = bot.bot_can(cid, "can_delete_messages")
    can_mute = bot.is_supergroup(cid) and bot.bot_can(cid, "can_restrict_members")
    changes = dict(local_enabled=True, semantic_enabled=True, second_review=True, risk_enabled=True,
                   management_mode="deep", decision_mode="proactive", context_limit=10, cross_authors=3,
                   **deep.FAST, sweep_behavior=True,
                   history_enabled=True, history_hours=24, history_incremental=True,
                   history_auto_hours=3, history_auto_cleanup=True)
    if all(tools.values()):
        changes["images_enabled"] = True
    if can_delete:
        changes["sweep_cleanup"] = True
    if not conf["observe_only"]:
        if not can_delete or not can_mute and not unified.delete_only({**conf, **changes}):
            raise ValueError("missing_permissions")
    return dict(changes=changes, revision=conf["revision"], shortcut="recommended",
                checked=dict(profile=profile.signature, tools=tools, delete=can_delete, mute=can_mute,
                             observing=bot.store.settings(cid)["observe_only"]))


def home(ai, cid, conf, models, profile, tr, button, route):
    stats = ai.bot.store.stats(cid)
    enabled = conf["enabled"]
    if not enabled:
        status = tr("⭕ 总开关已关闭", "⭕ Master switch off")
    elif not models:
        status = tr("🔒 仅本地检测，未授权模型", "🔒 Local only · no model access")
    elif not conf["semantic_enabled"]:
        status = tr("AI 语义送审未开启", "Semantic review off")
    elif not profile or ai.config.error or not profile.public()["key_configured"]:
        status = tr("⚠️ 请先选择可用模型", "⚠️ Select a configured model")
    elif not conf["daily_tokens"] or not profile.daily_tokens:
        status = tr("⚠️ 每日额度为 0", "⚠️ Daily cap is zero")
    elif ai.cooldown.get(profile.name, 0) > time.monotonic():
        status = tr("⚠️ 模型暂不可用", "⚠️ Model temporarily unavailable")
    else:
        status = tr("✅ AI 语义送审已开启", "✅ Semantic review enabled")
    if enabled and models and profile and conf["semantic_enabled"] and not ai.config.error and conf["daily_tokens"] and profile.daily_tokens:
        day = datetime.now(ai.bot.store.tz).date().isoformat()
        if any(ai.repo.db.execute(f"SELECT coalesce(sum(charged),0) FROM ai_requests WHERE {field}=? AND day=?",
                                  (key, day)).fetchone()[0] >= limit for field, key, limit in (
                    ("chat_id", cid, conf["daily_tokens"]), ("profile", profile.pool, profile.daily_tokens))):
            status = tr("⚠️ 今日模型额度已用完", "⚠️ Daily model budget used up")
        elif ai.sweeps.status(cid)[4]=="budget" and ai.sweeps.groups[cid]["rows"]:
            status = tr("⚠️ 批量审核等待额度，请查看漏删诊断", "⚠️ Batch review needs budget. See Diagnostics")
    mode = penalty(conf, tr)
    if ai.bot.store.settings(cid)["observe_only"]:
        mode = tr("全局观察中，AI 仅检测", "Global observation · detect only")
    if not enabled:
        mode += tr("（未生效）", " (inactive)")
    schedule = tr("关闭", "Off")
    if models and ai.sweeps.available(cid, conf):
        schedule = str(conf["sweep_minutes"]) + tr(" 分钟", " min")
        if conf["sweep_count"]:
            schedule += tr(" 或 ", " or ") + str(conf["sweep_count"]) + tr(" 条", " posts")
        if conf["history_enabled"] and conf["history_auto_hours"]:
            schedule += tr(" · 深查每 ", " · History every ") + str(conf["history_auto_hours"]) + tr(" 小时", "h")
    elif conf["sweep_minutes"]:
        schedule = tr("暂停", "Paused")
    info = [status]
    if models:
        info += [tr("模型 · ", "Model · ") + (profile.model if profile else tr("未选择", "Not selected")),
                 tr("防护 · ", "Protection · ") + tr(*deep.MODES[conf["management_mode"]])]
    info.append(tr("处罚 · ", "Action · ") + mode)
    if models:
        info.append(tr("筛查 · ", "Review · ") + schedule)
        if deep.proactive(conf) and enabled:
            info.append(tr("主动审核 · ", "Proactive · ") + (
                tr("批量达标后补删", "Batch cleanup on") if conf["sweep_cleanup"] and ai.sweeps.can_remove(cid,conf)
                else tr("批量不删帖，请核对处罚与补删", "No batch deletion. Check actions and cleanup.")))
    removed, mutes = stats.get("ai_ads", 0), stats.get("ai_mutes", 0)
    floods = stats.get("ai_flood_deleted", 0)
    info.append(tr(f"今日 AI 已删 {removed} 条 · 其中刷屏 {floods} 条 · 禁言 {mutes} 次",
                   f"Today · {removed} AI deletions including {floods} flood posts · {mutes} mutes"))
    if not models:
        info.append(tr("需要模型时，请联系机器人所有者授权。", "Ask the owner for model access."))
    if unified.active(conf):
        info.append(tr("旧版统一防护仍在接管原规则。切换为独立运行或关闭 AI 后，原规则和处罚将恢复。",
                       "Legacy protection is active. Separating or disabling AI restores original rules and actions."))
    else:
        info.append(tr("此开关只控制 AI。智能反垃圾、违禁词、防刷屏按各自设置先处理，放行后再由 AI 审核。",
                       "This switch only controls AI. Anti-spam, word and flood filters run first with their own settings."))
    kb = [[button(("✅ " if enabled else "⭕ ") + tr("AI 群管总开关", "Master switch"), route("toggle", "enabled"))]]
    if unified.active(conf):
        kb.append([button(tr("🔀 切换为独立运行", "🔀 Separate AI and filters"), route("separate", "rules"))])
    def link(tab, cn, en):
        return button(tr(cn, en), route("view", tab))
    actions = link("penalty", "⚖️ 处罚设置", "⚖️ Actions")
    if models:
        kb.extend([[link("manage", "🛡 防护模式", "🛡 Protection"), actions],
                   [link("models", "🏠 模型设置", "🏠 Models"), link("sweep", "🕒 自动筛查", "🕒 Auto review")]])
    else:
        kb.append([actions])
    kb.append([link("usage", "📊 防护统计", "📊 Statistics"), link("cases", "📋 违规记录", "📋 Cases")])
    more = link("advanced", "⚙️ 高级设置", "⚙️ Advanced")
    kb.append([link("diagnostic", "🔍 漏删诊断", "🔍 Diagnostics"), more] if models else [more])
    kb.append([button(tr("📖 功能说明", "📖 How to use"), f"fh:{cid}:aiguard"),
               link("home", "🔄 刷新", "🔄 Refresh")])
    return "\n".join(info), kb
