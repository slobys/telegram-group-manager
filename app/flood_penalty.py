"""Automatic flood penalties run only after a confirmed trigger deletion."""
from .i18n import msg as _ui
import time
import re

PENALTIES = {"none": _ui('仅撤回消息，不处罚'), "warn": _ui('警告'), "mute": _ui('禁言'),
             "kick": _ui('踢出（允许重新加入）'), "ban": _ui('踢出并封禁'), "delete": _ui('仅删除触发消息（沿用累计规则）')}
CLEANUP = {"trigger": _ui("仅触发消息"), "same": _ui("相同内容"), "wave": _ui("整轮刷屏")}
MEMBER_PENALTIES = ("warn", "mute", "kick", "ban")
COPY_RULES = ("copy", "mixed")
COPY_SWITCHES = {"enabled": False, "observe": True, "contacts": True, "links": True,
                 "tails": True, "prices": False, "protect": True}
# Default, minimum and maximum for each rule's independent controls.
COPY_NUMBERS = {"users": (3, 3, 30), "limit": (3, 3, 30), "window": (120, 5, 300),
                "min_chars": (15, 12, 200), "similarity": (90, 90, 100), "confidence": (80, 70, 100)}
COPY_KEYS = tuple(f"cross_{rule}_{name}" for rule in COPY_RULES for name in (*COPY_SWITCHES, *COPY_NUMBERS))
CROSS_KEYS = ("anti_flood", "cross_flood_mode", "cross_penalty_scope", "cross_flood_limit", "cross_flood_users",
              "cross_flood_window", "cross_flood_min_chars", "observe_only", "cross_match",
              "cross_sim_window", "cross_sim_min_chars", "cross_similarity", "cross_policy",
              "cross_regular_enabled", "cross_ad_enabled", "cross_ad_users", "cross_ad_limit",
              "cross_ad_window", "cross_ad_min_chars", "cross_ad_similarity",
              "cross_tpl_enabled", "cross_tpl_handles", "cross_tpl_links", "cross_tpl_contacts",
              "cross_tpl_tails", "cross_tpl_prices", "cross_tpl_window", "cross_tpl_users",
              "cross_tpl_limit", "cross_tpl_min_chars", "cross_tpl_similarity",
              "cross_img_enabled", "cross_img_observe", "cross_img_hash", "cross_img_regions",
              "cross_img_ocr", "cross_img_contacts", "cross_img_qr", "cross_img_resize",
              "cross_img_prices", "cross_img_protect", "cross_img_ai", "cross_img_window",
              "cross_img_users", "cross_img_limit", "cross_img_similarity",
              "cross_first_mode", "cross_tech", "cross_code", "cross_stickers", "cross_edits", *COPY_KEYS)
SLOW_KEYS = ("slow_mode", "slow_hours", "slow_limit")
ROTATION_KEYS = ("rotation_mode", "rotation_hours", "rotation_users", "rotation_limit",
                 "rotation_semantic", "rotation_cadence", "rotation_history", "rotation_scope", "rotation_first", "rotation_minutes")
VIDEO_OPTIONS = ("video", "vcover", "vframes", "vocr", "vqr", "vprotect", "vspeech")
GROUPAD_SWITCHES = tuple("groupad_"+name for name in ("text", "images", "ocr", "qr", "mixed", "protect", "ai", *VIDEO_OPTIONS))
GROUPAD_KEYS = (*GROUPAD_SWITCHES, "groupad_vmb", "groupad_vseconds", "groupad_vcount", "groupad_confidence", "groupad_mode", "groupad_hours", "groupad_users", "groupad_limit", "groupad_types",
                "groupad_history", "groupad_topics", "groupad_scope", "groupad_first", "groupad_minutes")
FLOOD_SETTINGS = (*SLOW_KEYS, *ROTATION_KEYS, *GROUPAD_KEYS, "flood_penalty", "flood_cleanup", "flood_mute_minutes", "flood_ban_minutes",
                  "warn_limit", "auto_mute_enabled", *CROSS_KEYS)


def cross_settings(settings):
    policy = settings["cross_policy"]
    if policy == "inherit":
        return settings
    if policy == "none":
        return {**settings, "flood_penalty": "none"}
    return {**settings, "flood_penalty": "mute", "flood_mute_minutes": 1440 if policy == "day" else 10080}


def punish_all_participants(settings):
    return settings["cross_penalty_scope"] == "all" and settings["flood_penalty"] in MEMBER_PENALTIES


def result_text(value):
    """Restore trusted system outcomes after SQLite has stripped Text metadata."""
    from .i18n import catalog
    if value in catalog("en"):
        return _ui(value)
    warning = re.fullmatch(r"已警告 (\d+)/(\d+)", value)
    if warning:
        return _ui('已警告 {p0}/{p1}', p0=warning[1], p1=warning[2])
    mute = re.fullmatch(r"禁言 (\d+) 分钟", value)
    if mute:
        return _ui('禁言 {p0} 分钟', p0=mute[1])
    ban = re.fullmatch(r"踢出并封禁 (\d+) 分钟", value)
    if ban:
        return _ui('踢出并封禁 ')+_ui('{p0} 分钟', p0=ban[1])
    for prefix in (_ui('已'), _ui('处罚失败：'), _ui('踢出并封禁 ')):
        if value.startswith(prefix):
            return prefix + result_text(value[len(prefix):])
    return str(value)


def penalty_label(settings):
    mode = settings["flood_penalty"]
    if mode == "delete":
        return _ui('单次仅删除触发消息') if settings["flood_cleanup"] == "trigger" else _ui('沿用全局累计规则')
    if mode == "mute":
        return _ui('删除并禁言 {p0} 分钟', p0=settings['flood_mute_minutes'])
    if mode == "warn":
        return _ui('删除并警告，达到{p0}次禁言{p1}分钟', p0=settings['warn_limit'], p1=settings['flood_mute_minutes'])
    if mode == "ban":
        duration = settings["flood_ban_minutes"]
        return _ui('踢出并封禁 ')+(_ui('{p0} 分钟', p0=duration) if duration else _ui('永久'))
    return PENALTIES[mode]


def mute_covers(person, minutes):
    """Never replace a longer or permanent restriction with a shorter one."""
    if person.get("status") != "restricted" or person.get("can_send_messages") is not False:
        return False
    until = person.get("until_date")
    return not until or until >= int(time.time()) + minutes * 60


def apply_penalty(bot, cid, uid, mid, settings, *, is_edit=False, wave=None):
    mode = settings["flood_penalty"]
    if mode in ("none", "delete"):
        return _ui('不追加处罚') if mode == "none" else _ui('沿用全局累计规则')
    if is_edit:
        return _ui('编辑消息不追加成员处罚')
    retrying = wave is not None and wave.get("retrying")
    if not retrying and not bot.store.claim_flood_penalty(cid, uid, mid, mode):
        return None  # Preserve the first audit outcome on replay.
    allowed = (wave["allowed"] if wave is not None else
               bot.is_supergroup(cid) and bot.bot_can(cid, "can_restrict_members") and bot.can_target(cid, uid))
    if not allowed or uid == bot.bot_id:
        return _ui('处罚失败：群类型、权限或目标身份不满足条件')
    # Refresh identity after claiming, including left/restricted membership state.
    from .api import TelegramAPIError
    try:
        person = bot.api.call("getChatMember", chat_id=cid, user_id=uid)
    except TelegramAPIError:
        return _ui('处罚失败：无法核验目标身份')
    if wave is not None and isinstance(person, dict) and person.get("status") in ("creator", "administrator"):
        return _ui('处罚失败：群类型、权限或目标身份不满足条件')
    if (not isinstance(person, dict) or person.get("status") not in ("member", "restricted")
            or person.get("is_member") is False or (person.get("user") or {}).get("is_bot")):
        return _ui('跳过处罚：目标不是可管理的在群普通成员')
    if mode == "warn" and not retrying:
        count = bot.store.warning(cid, uid)
        bot.store.stat(cid, "actions")
        bot.log(cid, _ui('防刷屏警告 {p0}/{p1}', p0=count, p1=settings['warn_limit']), target=uid)
        if count < settings["warn_limit"]:
            if wave is not None:
                wave["action"] = "warn"
            return _ui('已警告 {p0}/{p1}', p0=count, p1=settings['warn_limit'])
    if mode in ("warn", "mute"):
        if mute_covers(person, settings["flood_mute_minutes"]):
            if wave is not None:
                wave["action"] = "existing"
            return _ui('不追加处罚')
        from .service import RESTRICTED
        until = int(time.time())+settings["flood_mute_minutes"]*60
        ok = bot.api.safe("restrictChatMember", chat_id=cid, user_id=uid, permissions=RESTRICTED,
                          until_date=until)
        if wave is not None and ok is True and person["status"] == "member":
            wave["owned_until"] = until
        label = _ui('禁言 {p0} 分钟', p0=settings['flood_mute_minutes'])
        if ok is True and mode == "warn":
            bot.store.clear_warning(cid, uid)
    elif mode == "kick":
        # Telegram's default unban call removes a current member and permits
        # rejoining, without first applying a permanent ban.
        ok = bot.api.safe("unbanChatMember", chat_id=cid, user_id=uid, only_if_banned=False)
        label = _ui('踢出，允许重新加入')
    else:
        duration = settings["flood_ban_minutes"]
        options = {"until_date": int(time.time())+duration*60} if duration else {}
        ok = bot.api.safe("banChatMember", chat_id=cid, user_id=uid, **options)
        label = _ui('踢出并封禁 ')+(_ui('{p0} 分钟', p0=duration) if duration else _ui('永久'))
    if wave is not None:
        if ok is True:
            wave["action"] = "mute" if mode=="warn" else mode
        if ok is not True:
            wave["error"] = getattr(bot.api, "last_error", None)
    if ok is True:
        bot.store.stat(cid, "actions")
        bot.log(cid, _ui('防刷屏：')+label, target=uid)
        return _ui('已')+label
    return (_ui('已警告；达到上限但禁言失败，警告保留') if mode == "warn" else _ui('处罚失败：')+label)
