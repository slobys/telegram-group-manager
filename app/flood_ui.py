"""Preview-confirmed flood policies using the existing private admin controls."""
import json
import time
from datetime import datetime
from collections import Counter

from .i18n import msg as _ui, join_text
from .cross_flood import COORDINATED, KIND_LABELS, MEDIA_KINDS, MEDIA_RULES, POSTER, SIMILAR, TEMPLATE
from .flood_penalty import COPY_RULES, SLOW_KEYS, ROTATION_KEYS, GROUPAD_KEYS
from .ai_guard.images import capabilities
from . import video_ads
from .flood_penalty import CLEANUP, FLOOD_SETTINGS, MEMBER_PENALTIES, PENALTIES, penalty_label, cross_settings

MODES = {"off": _ui('关闭'), "observe": _ui('仅观察'), "enforce": _ui('自动清理')}
SLOW_TITLE = _ui("低频刷屏")
SLOW_HOURS = _ui("检测窗口（小时）")
SLOW_LIMIT = _ui("触发次数")
ROTATION_TITLE = _ui("跨账号低频广告")
ROTATION_MODES = {**MODES, "mute": _ui("🔇 删除并禁言")}
ROTATION_OPTIONS = {"semantic": _ui("关联同类文案"), "cadence": _ui("要求间隔相近"),
                    "history": _ui("回删此前广告")}
GROUPAD_TITLE = _ui("全群广告行为检测")
GROUPAD_TYPES = _ui("最少广告类别数")
GROUPAD_HINT = _ui("不要求间隔相近。最近 12 条明确广告中，账号数、次数和类别数都达标才处理。更改设置后重新计数。")
GROUPAD_HELP = _ui("默认按话题分开。仅观察不删帖。仅回删匹配广告，关闭回删只处理当前消息。只对本项成功删帖的账号禁言。")
ROTATION_HINT = _ui("同一话题内多个账号轮流发同类广告，人数和次数都达标才处理。每次至少相隔 5 分钟。只回删匹配广告，更改设置后重新计数。")
ROTATION_HELP = _ui("关联关闭时要求内容指纹一致。间隔检查允许约 25% 偏差。智能保护保留存疑首条。仅观察不删帖，禁言只针对本规则确认删帖的账号。")
SLOW_HINT = _ui("同一账号在同一话题发广告，换文案也计数。两次至少间隔 5 分钟。自动清理只删窗口内的广告，不追加处罚。更改设置后重新计数。")


def slow_summary(s):
    return ("🕰 " + SLOW_TITLE + " → " + MODES[s["slow_mode"]] + "\n"
            + SLOW_HOURS + " · " + str(s["slow_hours"]) + "  /  " + SLOW_LIMIT + " · " + str(s["slow_limit"]))


MATCHES = {"exact": _ui("仅精确匹配"), "similar": "＋ " + SIMILAR}
TRIGGERS = {
    "crossnormal": ("cross_regular_enabled", _ui("普通刷屏"), "cross_flood"),
    "crossad": ("cross_ad_enabled", COORDINATED, "cross_ad"),
}
DUAL_HINT = _ui("任一开启的规则达标即触发。协同广告只统计每条都有明确推广信号的相似消息。两项共用执行模式和处罚。")
TPL_OPTIONS = {
    "cross_tpl_enabled": TEMPLATE,
    "cross_tpl_handles": _ui("忽略不同的 @用户名"),
    "cross_tpl_links": _ui("忽略不同链接"),
    "cross_tpl_contacts": _ui("忽略电话、邮箱和社交账号"),
    "cross_tpl_tails": _ui("忽略随机尾号和符号"),
    "cross_tpl_prices": _ui("忽略不同价格"),
}
TPL_HINT = _ui("需开启协同广告。至少两组不同的联系方式或链接，且每条正文都有明确招揽意图。建议先观察并保留价格差异。")
IMG_OPTIONS = {
    "cross_img_enabled": POSTER,
    "cross_img_observe": _ui("仅观察"),
    "cross_img_hash": _ui("图片感知哈希"),
    "cross_img_regions": _ui("图片分区域比对"),
    "cross_img_ocr": _ui("🔎 图片 OCR"),
    "cross_img_contacts": _ui("忽略不同联系方式"),
    "cross_img_qr": _ui("忽略不同二维码"),
    "cross_img_resize": _ui("容忍压缩和缩放"),
    "cross_img_prices": _ui("忽略不同价格"),
    "cross_img_protect": _ui("保护技术截图"),
    "cross_img_ai": _ui("AI 辅助判断"),
}
GROUPAD_OPTIONS = {
    "text": _ui("文字和图片说明"), "images": _ui("图片广告检测"),
    "ocr": IMG_OPTIONS["cross_img_ocr"], "qr": _ui("二维码推广"),
    "mixed": _ui("跨媒体联合统计"), "protect": IMG_OPTIONS["cross_img_protect"],
    "ai": IMG_OPTIONS["cross_img_ai"], "topics": _ui("跨话题统计"),
    "history": ROTATION_OPTIONS["history"],
}
VIDEO_TITLE = _ui("视频广告检测")
VIDEO_OPTIONS = {
    "video": VIDEO_TITLE, "vcover": _ui("视频封面"),
    "vframes": _ui("视频抽帧"), "vocr": _ui("视频文字识别"),
    "vqr": _ui("视频二维码"), "vprotect": _ui("保护正常视频"),
    "vspeech": _ui("本地语音辅助"),
}
VIDEO_MB = _ui("大小上限")
VIDEO_SECONDS = _ui("时长上限")
VIDEO_COUNT = _ui("抽帧数量")
VIDEO_HINT = _ui("默认需两处画面印证。教程、举报和单独的链接不计。语音仅辅助，不单独处罚。")
VIDEO_SETUP = _ui("缺少视频工具，请运行 gg video on。")
VIDEO_VOICE = _ui("未配置本地语音模型")
GROUPAD_MEDIA = _ui("文字和说明、图片、视频可联合或分开计数。每条只算一次。单独的网址或二维码不算广告。")
GROUPAD_AI = _ui("AI 辅助只复用已启用的图片模型结果，不额外请求。")
IMG_HINT = _ui("需开启协同广告。每张图片都须有推广证据。先观察，再关闭本页的仅观察并选择跨账号自动清理。AI 辅助只复用已开启的图片模型。")
IMG_SETUP = _ui("缺少图片工具。在服务器运行 gg images on。")
IMG_REQUIRED = _ui("请至少保留一种图片比对方式。")
COPY_HINTS = {
    "crosscopy": _ui("只比较图片中的广告文案，忽略背景和排版。图片说明不计入正文。"),
    "crossmixed": _ui("合并纯文字与图片中的广告文案。至少要有一条纯文字和一张图片。"),
}
COPY_HINT = _ui("需开启协同广告。每条都要有推广证据。去掉联系方式和标点后再算长度。先观察，核对记录后再开启自动清理。")
COPY_OPTIONS = {
    "cross"+name: {
        f"cross_{name}_enabled": MEDIA_RULES[name],
        f"cross_{name}_observe": _ui("仅观察"),
        f"cross_{name}_contacts": IMG_OPTIONS["cross_img_contacts"],
        f"cross_{name}_links": TPL_OPTIONS["cross_tpl_links"],
        f"cross_{name}_tails": TPL_OPTIONS["cross_tpl_tails"],
        f"cross_{name}_prices": TPL_OPTIONS["cross_tpl_prices"],
        f"cross_{name}_protect": IMG_OPTIONS["cross_img_protect"],
    } for name in COPY_RULES
}
TEMPLATE_PAGES = {"crosstpl": TPL_OPTIONS, "crossimg": IMG_OPTIONS, **COPY_OPTIONS}
SCOPES = {"trigger": _ui("只处罚当前触发者"), "all": _ui("处罚所有参与账号")}
SCOPE_HINT = _ui("两种方式都清理命中的消息。选全部时，每轮每个账号最多处罚一次，原作者也可能被误罚。")
FAILED = _ui("跨账号处理失败，请查看刷屏事件")
EVENTS = _ui("刷屏事件")
FIRST_MODES = {
    "smart": _ui("智能保护"),
    "always": _ui("始终保护首发"),
    "off": _ui("不保护首发"),
}


def video_summary(s):
    ffmpeg, voice = video_ads.capabilities()
    lines = ["🎬 " + VIDEO_TITLE + " · " + ROTATION_MODES[s["groupad_mode"]],
             GROUPAD_TITLE + " · " + GROUPAD_OPTIONS["mixed"] + (" ✅" if s["groupad_mixed"] else " ⭕"),
             f"≤ {s['groupad_vmb']} MB   /   ≤ {s['groupad_vseconds']} s   /   "
             + VIDEO_COUNT + f" × {s['groupad_vcount']}   /   OCR ≥ {s['groupad_confidence']}%"]
    for i in range(0, len(VIDEO_OPTIONS), 2):
        lines.append(join_text("  ", [("✅ " if s["groupad_"+k] else "⭕ ") + label
                                     for k,label in list(VIDEO_OPTIONS.items())[i:i+2]]))
    if not s["anti_flood"]:
        lines.append(_ui("🚦 防刷屏") + " → " + _ui("关闭"))
    if s["observe_only"]:
        lines.append("✅ " + _ui("仅观察内容过滤"))
    if not all(capabilities().values()) or (not ffmpeg and s["groupad_vframes"]):
        lines.append("⚠️ " + VIDEO_SETUP)
    if not voice or not ffmpeg:
        lines.append("🎙 " + VIDEO_VOICE)
    return join_text("\n", lines) + "\n\n" + VIDEO_HINT


def rotation_summary(s, *, group=False):
    prefix = "groupad_" if group else "rotation_"
    title = "🛡 " + GROUPAD_TITLE if group else "🔄 " + ROTATION_TITLE
    options = GROUPAD_OPTIONS if group else ROTATION_OPTIONS
    lines = [title + " → " + ROTATION_MODES[s[prefix + "mode"]],
             SLOW_HOURS + " · " + str(s[prefix + "hours"]) + "  /  " + _ui("不同账号数") + " · "
             + str(s[prefix + "users"]) + "  /  " + SLOW_LIMIT + " · " + str(s[prefix + "limit"]),
             join_text("\n" if group else "  ", [
                 join_text("  ", [("✅ " if s[prefix + k] else "⭕ ") + label
                                  for k,label in list(options.items())[i:i+2]])
                 for i in range(0,len(options),2)]),
             _ui("保护首发") + " → " + FIRST_MODES[s[prefix + "first"]]]
    if group:
        lines.insert(2, GROUPAD_TYPES + " · " + str(s["groupad_types"]) + f"  /  OCR ≥ {s['groupad_confidence']}%")
        if s["groupad_images"] and (s["groupad_ocr"] or s["groupad_qr"]) and not all(capabilities().values()):
            lines.append("⚠️ " + IMG_SETUP)
        lines.append(("✅ " if s["groupad_video"] else "⭕ ") + VIDEO_TITLE)
        if s["groupad_video"] and s["groupad_vframes"] and not video_ads.capabilities()[0]:
            lines.append("⚠️ " + VIDEO_SETUP)
        if s["groupad_ai"]:
            lines.append(GROUPAD_AI)
    if s[prefix + "mode"] == "mute":
        scope = s[prefix + "scope"] if s[prefix + "history"] else "trigger"
        lines.append(SCOPES[scope] + " · " + _ui("禁言 {p0} 分钟", p0=s[prefix + "minutes"]))
    if not s["anti_flood"]:
        lines.append(_ui("🚦 防刷屏") + " → " + _ui("关闭"))
    if s["observe_only"]:
        lines.append("✅ " + _ui("仅观察内容过滤"))
    return join_text("\n", lines)


FIRST_HINTS = {
    "smart": _ui("保留存疑首条。明确推广、命中本群广告记忆或原作者再次刷屏时，首条一起清理。"),
    "always": _ui("本轮保留第一条，即使是广告。后续副本照常处理。"),
    "off": _ui("首条也参与清理，正常发言被复制时可能误伤原作者。"),
}
FIRST_REASONS = {
    "uncertain": _ui("证据不足，保留首条"),
    "promotion": _ui("明确推广"),
    "memory": _ui("命中广告记忆"),
    "repeat": _ui("原作者重复发送"),
}
SAFE = {
    "cross_tech": _ui("技术讨论"),
    "cross_code": _ui("命令与代码"),
    "cross_stickers": _ui("保护贴纸"),
    "cross_edits": _ui("检测广告编辑"),
}
PRESETS = {
    "relaxed": (_ui("宽松"), 60, 4, 6, 95, "trigger", "none"),
    "balanced": (_ui("均衡"), 120, 3, 5, 90, "all", "day"),
    "strict": (_ui("严格"), 180, 2, 3, 90, "all", "week"),
}
POLICY = {
    "inherit": _ui("跟随防刷屏惩罚"),
    "none": PENALTIES["none"],
    "day": PENALTIES["mute"] + " 24h",
    "week": PENALTIES["mute"] + " 7d",
}
EVENT_ACTIONS = {"release": _ui("解除本轮禁言"), "normal": _ui("标记误判"), "ad": _ui("加入广告记忆")}
SAMPLE = _ui("脱敏样本")
PARTICIPANTS = _ui("参与账号")
RETRY = _ui("等待重试")
PROTECTED = _ui("已保护")
RELEASED = _ui("已解禁")
REVIEW = _ui("需复核")
CHANGED = _ui("记录已变化，请刷新。")
OUTCOME = {
    "failed": _ui("删除失败"),
    "deleted": _ui("已删"),
    "cleared": _ui("批量清理已提交"),
    "observed": _ui("观察"),
    "protected": PROTECTED,
    "pending": RETRY,
    "external": _ui("已处理"),
    "cancelled": REVIEW,
}


def scope_label(settings):
    return _ui("跨账号处罚对象") + " · " + SCOPES[settings["cross_penalty_scope"]]


def scope_details(settings):
    settings = cross_settings(settings)
    mode = settings["flood_penalty"]
    action = penalty_label(settings) if mode != "delete" else _ui("沿用全局累计规则")
    text = scope_label(settings) + "\n" + _ui("⚖️ 惩罚") + " · " + action + "\n" + SCOPE_HINT
    if mode in ("none", "delete") and settings["cross_policy"] == "inherit":
        text += "\n" + _ui("要处罚参与账号，请在「惩罚」中选择警告、禁言、踢出或封禁。")
    return text


def safety_summary(settings):
    mode = settings["cross_first_mode"]
    return (
        _ui("保护首发") + " · " + FIRST_MODES[mode] + "\n" + FIRST_HINTS[mode]
        + "\n"
        + join_text(" · ", [("✅ " if settings[k] else "⭕ ") + label for k, label in SAFE.items()])
        + "\n"
        + _ui("跨账号重复 → ")
        + POLICY[settings["cross_policy"]]
    )


def trigger_line(s, page):
    if page == "crossimg" or page in COPY_OPTIONS:
        name = page.removeprefix("cross")
        key, label, prefix = f"cross_{name}_enabled", MEDIA_RULES[name], f"cross_{name}"
    elif page == "crosstpl":
        key, label, prefix = "cross_tpl_enabled", TEMPLATE, "cross_tpl"
    else:
        key, label, prefix = TRIGGERS[page]
    text = (
        ("✅ " if s[key] else "⭕ ") + label
        + f" · {s[prefix + '_window']}s · "
        + _ui("至少{p0}个账号", p0=s[prefix + "_users"])
        + " · " + _ui("触发条数") + f" ≥ {s[prefix + '_limit']}"
    )
    if page == "crossimg":
        return text + f" · ≥ {s['cross_img_similarity']}%" + (" · " + MODES["observe"] if s["cross_img_observe"] else "")
    if page in COPY_OPTIONS:
        return (text + "\n" + _ui("相似度（%）") + f" ≥ {s[prefix+'_similarity']}% · OCR ≥ {s[prefix+'_confidence']}%"
                + (" · " + MODES["observe"] if s[prefix+"_observe"] else ""))
    if page in ("crossad", "crosstpl"):
        text += ("\n" + _ui("相似度（%）") + f" ≥ {s[prefix + '_similarity']}% · "
                 + _ui("广告正文最短长度") + f" ≥ {s[prefix + '_min_chars']}")
        if page == "crossad" and s["cross_tpl_enabled"]:
            text += "\n" + trigger_line(s, "crosstpl")
        if page == "crossad" and s["cross_img_enabled"]:
            text += "\n" + trigger_line(s, "crossimg")
        if page == "crossad":
            for rule in COPY_RULES:
                if s[f"cross_{rule}_enabled"]:
                    text += "\n" + trigger_line(s, "cross"+rule)
        return text
    text += "\n" + _ui("文字最小长度") + f" ≥ {s['cross_flood_min_chars']} · " + MATCHES[s["cross_match"]]
    if s["cross_match"] == "similar":
        text += f" ≥ {s['cross_similarity']}% · {s['cross_sim_window']}s"
    return text


def trigger_summary(s):
    return join_text("\n\n", [trigger_line(s, page) for page in TRIGGERS] + [DUAL_HINT])


def template_summary(s, page="crosstpl"):
    hint = TPL_HINT
    if page == "crossimg" or page in COPY_OPTIONS:
        hint = IMG_HINT if page == "crossimg" else COPY_HINTS[page] + "\n" + COPY_HINT
        if page in COPY_OPTIONS:
            prefix = "cross_" + page.removeprefix("cross")
            hint += "\n" + _ui("广告正文最短长度") + f" ≥ {s[prefix+'_min_chars']}"
        if not all(capabilities().values()):
            hint += "\n⚠️ " + IMG_SETUP
    return (trigger_line(s, page) + "\n\n" + hint + "\n\n"
            + _ui("防刷屏") + (" ✅" if s["anti_flood"] else " ⭕")
            + " · " + COORDINATED + (" ✅" if s["cross_ad_enabled"] else " ⭕")
            + "\n" + _ui("跨账号重复 → ") + MODES[s["cross_flood_mode"]]
            + (" · " + _ui("仅观察内容过滤") if s["observe_only"] else ""))


def match_hint(settings):
    hint = _ui(
        "仅合并有推广特征的近似文案，忽略末尾装饰符号和部分数字尾号。保留价格、账号和链接差异。建议先观察。"
    )
    mode = settings["cross_flood_mode"] if settings["cross_regular_enabled"] and settings["cross_match"] == "similar" else "off"
    return (
        SIMILAR
        + " · "
        + MODES[mode]
        + "\n"
        + _ui("不同账号数")
        + f" ≥ {settings['cross_flood_users']} · "
        + _ui("触发条数")
        + f" ≥ {settings['cross_flood_limit']}\n"
        + _ui("广告窗口（秒）")
        + f" {settings['cross_sim_window']} · "
        + _ui("广告正文最短长度")
        + f" {settings['cross_sim_min_chars']}\n"
        + _ui("相似度（%）")
        + f" ≥ {settings['cross_similarity']}%\n"
        + hint
    )


CLEANUP_HINT = _ui(
    "只回删同一成员在同一话题和检测窗口内的消息。建议选「相同内容」。选「整轮刷屏」时，超速可能连正常聊天一起删除，媒体连发只回删媒体。重复规则只清理相同内容。"
)


def cleanup_label(settings):
    return _ui("清理范围") + " · " + CLEANUP[settings["flood_cleanup"]]


class FloodUI:
    def __init__(self, bot):
        self.bot = bot

    def snapshot(self, cid):
        settings = self.bot.store.settings(cid)
        return {key: settings[key] for key in FLOOD_SETTINGS}

    def event_page(self, uid, cid, action, arg, mid):
        bot, events = self.bot, self.bot.campaigns

        def button(label, name, value):
            return bot._button(label, f"ad:{cid}:{name}:{value}")

        def stamp(row):
            return datetime.fromtimestamp(row["started"], bot.store.tz).strftime("%m-%d %H:%M")

        def kind(row):
            label = KIND_LABELS.get(row["kind"], MATCHES["exact"])
            return label + f" ≥ {row['minimum']}%"

        lines, kb = [EVENTS], []
        if action == "events":
            page = min(12, max(0, int(arg)))
            records = events.db.execute(
                "SELECT * FROM flood_events WHERE chat_id=? ORDER BY id DESC LIMIT 9 OFFSET ?",
                (cid, page * 8),
            ).fetchall()
            for row in records[:8]:
                kb.append([button(f"#{row['id']} · " + stamp(row) + " · " + kind(row), "event", row["id"])])
            if not records:
                lines.append(_ui("暂无记录"))
            nav = []
            if page:
                nav.append(button(_ui("⬅️ 上页"), "events", page - 1))
            if len(records) > 8:
                nav.append(button(_ui("下页 ➡️"), "events", page + 1))
            if nav:
                kb.append(nav)
            kb.append([button(_ui("🔄 刷新"), "events", page)])
            kb.append([bot._button(_ui("👥 跨账号重复"), f"v:{cid}:crossflood")])
            return bot._edit_or_send(uid, mid, join_text("\n", lines), kb)
        raw, _, option = arg.partition(".")
        eid = int(raw)
        event = events.get(cid, eid)
        if not event:
            raise ValueError(CHANGED)
        entries = events.entries(eid)
        sample = json.loads(event["sample"] or "{}") if int(time.time()) - event["started"] < 86400 else {}
        lines += [f"#{eid} · " + stamp(event) + " · " + kind(event)]
        if sample.get("poster"):
            info = sample["poster"]
            lines.append(" · ".join(k for k, flag in (("OCR",info["ocr"]),("QR",info["qr"]),("AI",not info["strong"])) if flag))
        if sample.get("media"):
            lines.append(join_text(" · ", [MEDIA_RULES[k] for k in sample["media"] if k in MEDIA_RULES]))
            lines.append(f"🖼 OCR × {sample['images']} · 📝 × {sample['texts']}")
        if sample.get("mode") in FIRST_MODES:
            label = FIRST_MODES[sample["mode"]]
            if sample.get("decision") in FIRST_REASONS:
                label += " · " + FIRST_REASONS[sample["decision"]]
            lines.append(label + f" · #{sample['first']}")
        if event["observing"]:
            lines.append(MODES["observe"])
        if event["decision"]:
            lines.append("✅ " + EVENT_ACTIONS[event["decision"]] + f" · {event['actor']}")
        if action == "ereview":
            if option not in EVENT_ACTIONS or (option == "ad" and not sample.get("text")):
                raise ValueError(CHANGED)
            draft = bot.admin_ui._draft(
                uid,
                cid,
                "campaign",
                "crossflood",
                {"eid": eid, "choice": option, "expected": events.snapshot(cid, eid)},
            )
            lines.append(EVENT_ACTIONS[option])
            if option == "release":
                lines.append(_ui("只解除本轮可核实的禁言，跳过已有或变化的限制。"))
                lines.append(PENALTIES["mute"] + f" · {sum(r['action'] == 'mute' for r in entries)}")
            else:
                lines.append(
                    _ui("标记误判会停止本轮重试，已删消息无法恢复。解禁请单独操作。")
                    if option == "normal"
                    else _ui("仅记住本条广告指纹，不补罚。")
                )
                lines.append(sample.get("text", ""))
            return bot.admin_ui._preview(uid, draft, join_text("\n", lines), mid)
        people = {}
        for row in entries:
            people.setdefault(row["uid"], []).append(row)
        if action == "participants":
            page = min(max(0, int(option or 0)), (len(people) - 1) // 10)
            labels = {
                **PENALTIES,
                "existing": PROTECTED,
                "pending": RETRY,
                "failed": REVIEW,
                "released": RELEASED,
                "cancelled": REVIEW,
            }
            for user, rows in list(people.items())[page * 10 : page * 10 + 10]:
                actions = [labels[r["action"]] for r in rows if r["action"]]
                outcomes = list(dict.fromkeys(r["outcome"] for r in rows))
                lines.append(
                    f"{user} × {len(rows)} · " + join_text(" · ", [OUTCOME[k] for k in outcomes] + actions)
                )
            nav = []
            if page:
                nav.append(button(_ui("⬅️ 上页"), "participants", f"{eid}.{page - 1}"))
            if (page + 1) * 10 < len(people):
                nav.append(button(_ui("下页 ➡️"), "participants", f"{eid}.{page + 1}"))
            if nav:
                kb.append(nav)
        elif action == "sample":
            lines.extend([SAMPLE + " · 24h", sample.get("text") or _ui("暂无记录")])
        else:
            counts = Counter(r["outcome"] for r in entries)
            actions = Counter(r["action"] for r in entries)
            lines.append(PARTICIPANTS + f" · {len(people)}  |  " + _ui("同内容总条数") + f" · {len(entries)}")
            lines.extend(OUTCOME[k] + f" · {n}" for k, n in counts.items())
            labels = {
                **PENALTIES,
                "pending": RETRY,
                "failed": REVIEW,
                "released": RELEASED,
                "cancelled": REVIEW,
                "existing": PROTECTED,
            }
            lines += [_ui("⚖️ 惩罚") + " · " + labels[k] + f" × {n}" for k, n in actions.items() if k]
            kb.append([button(PARTICIPANTS, "participants", eid)])
            if event["kind"] not in MEDIA_KINDS:
                kb[-1].append(button(SAMPLE, "sample", eid))
            for choice, label in EVENT_ACTIONS.items():
                if choice == "release" and (not actions["mute"] or actions["pending"] or counts["pending"]):
                    continue
                if choice == "normal" and event["decision"] == "normal":
                    continue
                if choice == "ad" and (not sample.get("text") or event["decision"]):
                    continue
                kb.append([button(label, "ereview", f"{eid}.{choice}")])
        kb.append(
            [
                button(_ui("🔄 刷新") if action == "event" else f"⬅️ #{eid}", "event", eid),
                button("📋 " + EVENTS, "events", 0),
            ]
        )
        return bot._edit_or_send(uid, mid, join_text("\n", lines), kb)

    def review(self, uid, cid, values):
        events, eid, choice = self.bot.campaigns, values["eid"], values["choice"]
        if events.snapshot(cid, eid) != values["expected"]:
            raise ValueError(CHANGED)
        if choice == "release":
            actor = self.bot.api.safe("getChatMember", chat_id=cid, user_id=uid)
            if not isinstance(actor, dict) or not (
                actor.get("status") == "creator"
                or actor.get("status") == "administrator"
                and actor.get("can_restrict_members") is True
            ):
                raise ValueError(_ui("成员处罚需要超级群和限制成员权限。"))
            done, total = events.release(cid, eid)
            if not total:
                raise ValueError(REVIEW)
            return RELEASED + f" · {done}/{total}"
        if not events.decide(cid, eid, uid, choice):
            raise ValueError(CHANGED)
        return EVENT_ACTIONS[choice] + " ✅"

    def trigger_page(self, cid, page, numbers):
        s, b = self.bot.store.settings(cid), self.bot._button
        key, label, _ = TRIGGERS[page]
        toggle = _ui("关闭") if s[key] else _ui("开启")
        kb = [[b(toggle + " · " + label, f"ad:{cid}:xtrigger:{page}")]]
        text = (trigger_line(s, page) + "\n\n" + DUAL_HINT + "\n\n"
                + _ui("跨账号重复 → ") + MODES[s["cross_flood_mode"]]
                + (" · " + _ui("仅观察内容过滤") if s["observe_only"] else "")
                + "\n" + _ui("防刷屏") + (" ✅" if s["anti_flood"] else " ⭕"))
        if page == "crossnormal":
            kb.append([b(("✅ " if s["cross_match"] == mode else "") + name, f"ad:{cid}:crossmatch:{mode}")
                       for mode, name in MATCHES.items()])
            if s["cross_match"] == "similar":
                text += "\n\n" + match_hint(s)
        else:
            kb.append([b(("✅ " if s["cross_tpl_enabled"] else "⭕ ") + TEMPLATE, f"v:{cid}:crosstpl")])
            for name,label in MEDIA_RULES.items():
                kb.append([b(("✅ " if s[f"cross_{name}_enabled"] else "⭕ ") + label, f"v:{cid}:cross{name}")])
        kb.extend(numbers)
        kb.append([b(_ui("👥 跨账号重复"), f"v:{cid}:crossflood")])
        return text, kb

    def video_page(self, cid, numbers):
        s, b = self.bot.store.settings(cid), self.bot._button
        options = [b(("✅ " if s["groupad_"+k] else "⭕ ") + label, f"ad:{cid}:gopt:{k}")
                   for k, label in VIDEO_OPTIONS.items()]
        kb = [options[i:i+2] for i in range(0,len(options),2)]
        kb.extend(numbers)
        kb.append([b("⬅️ " + GROUPAD_TITLE, f"v:{cid}:groupads")])
        return video_summary(s), kb

    def rotation_page(self, cid, numbers, *, group=False):
        prefix, action = ("groupad_", "g") if group else ("rotation_", "rot")
        switches = GROUPAD_OPTIONS if group else ROTATION_OPTIONS
        s, b = self.bot.store.settings(cid), self.bot._button

        def choices(key, options):
            return [b(("✅ " if s[prefix + key] == value else "") + label,
                      f"ad:{cid}:{action}{key}:{value}") for value,label in options.items()]

        modes = choices("mode", ROTATION_MODES)
        options = [b(("✅ " if s[prefix + k] else "⭕ ") + label, f"ad:{cid}:{action}opt:{k}")
                   for k,label in switches.items()]
        keyboard = [modes[:2], modes[2:]]
        if group:
            keyboard.append([b(("✅ " if s["groupad_video"] else "⭕ ") + "🎬 " + VIDEO_TITLE + " ›",
                               f"v:{cid}:groupvideo")])
        keyboard.extend(options[i:i+2] for i in range(0, len(options), 2))
        keyboard.extend(numbers)
        if s[prefix + "history"]:
            keyboard.append(choices("first", FIRST_MODES))
        if s[prefix + "mode"] == "mute" and s[prefix + "history"]:
            keyboard.append(choices("scope", SCOPES))
        keyboard.append([b(_ui("⬅️ 返回防刷屏"), f"v:{cid}:flood")])
        return rotation_summary(s, group=group) + "\n\n" + (GROUPAD_HINT + "\n" + GROUPAD_MEDIA if group else ROTATION_HINT), keyboard

    def slow_page(self, cid, numbers):
        s, b = self.bot.store.settings(cid), self.bot._button
        text = slow_summary(s) + "\n\n" + SLOW_HINT
        if not s["anti_flood"]:
            text += "\n\n" + _ui("🚦 防刷屏") + " → " + _ui("关闭")
        if s["observe_only"]:
            text += "\n\n✅ " + _ui("仅观察内容过滤")
        modes = [b(("✅ " if s["slow_mode"] == mode else "") + label, f"ad:{cid}:slowmode:{mode}")
                 for mode, label in MODES.items()]
        return text, [modes, *numbers, [b(_ui("⬅️ 返回防刷屏"), f"v:{cid}:flood")]]

    def template_page(self, cid, numbers, page="crosstpl"):
        s, b = self.bot.store.settings(cid), self.bot._button
        options, action = TEMPLATE_PAGES[page], "x" + page.removeprefix("cross")
        buttons = [b(("✅ " if s[key] else "⭕ ") + label, f"ad:{cid}:{action}:{key}")
                   for key, label in options.items()]
        if page == "crossimg" or page in COPY_OPTIONS:
            kb = [[buttons[0]]] + [buttons[i:i+2] for i in range(1,len(buttons),2)]
        else:
            kb = [[button] for button in buttons]
        kb.extend(numbers)
        kb.append([b("⬅️ " + COORDINATED, f"v:{cid}:crossad")])
        return template_summary(s,page), kb

    def cross(self, cid):
        s, b = self.bot.store.settings(cid), self.bot._button
        text = (
            _ui("👥 跨账号重复")
            + " · "
            + MODES[s["cross_flood_mode"]]
            + "\n"
            + _ui("防刷屏")
            + (" ✅" if s["anti_flood"] else " ⭕")
            + (" · " + _ui("仅观察内容过滤") if s["observe_only"] else "")
            + "\n\n" + trigger_summary(s)
        )
        text += "\n\n" + scope_details(s) + "\n" + safety_summary(s)
        kb = [
            [
                b(
                    ("✅ " if s["cross_flood_mode"] == mode else "") + label,
                    _ui("ad:{p0}:crossmode:{p1}", p0=cid, p1=mode),
                )
                for mode, label in MODES.items()
            ]
        ]
        kb.append(
            [
                b(("✅ " if s[key] else "⭕ ") + label + " ⚙️", f"v:{cid}:{page}")
                for page, (key, label, _) in TRIGGERS.items()
            ]
        )
        kb.append(
            [
                b(("✅ " if s["cross_penalty_scope"] == mode else "") + label, f"ad:{cid}:crossscope:{mode}")
                for mode, label in SCOPES.items()
            ]
        )
        kb.append([b(data[0], f"ad:{cid}:preset:{name}") for name, data in PRESETS.items()])
        kb.append(
            [
                b(
                    ("✅ " if s["cross_first_mode"] == "smart" else "") + "🛡 " + FIRST_MODES["smart"],
                    f"ad:{cid}:xfirst:smart",
                )
            ]
        )
        kb.append([b(("✅ " if s["cross_first_mode"]==mode else "") + FIRST_MODES[mode],
                     f"ad:{cid}:xfirst:{mode}") for mode in ("always","off")])
        for keys in (
            ("cross_tech", "cross_code"),
            ("cross_stickers", "cross_edits"),
        ):
            kb.append([b(("✅ " if s[key] else "⭕ ") + SAFE[key], f"ad:{cid}:xsafe:{key}") for key in keys])
        kb.append(
            [
                b(
                    ("✅ " if s["cross_policy"] == "inherit" else "") + POLICY["inherit"],
                    f"ad:{cid}:xpolicy:inherit",
                ),
                b("📋 " + EVENTS, f"ad:{cid}:events:0"),
            ]
        )
        kb += [
            [
                b(_ui("⚖️ 惩罚"), _ui("v:{p0}:floodpenalty", p0=cid)),
                b(_ui("🔍 防护记录"), _ui("v:{p0}:audit", p0=cid)),
            ],
            [b(_ui("⬅️ 返回防刷屏"), _ui("v:{p0}:flood", p0=cid))],
        ]
        return text, kb

    def penalties(self, cid):
        s, b = self.bot.store.settings(cid), self.bot._button
        text = (_ui('⚖️ 反刷屏惩罚\n\n当前：{p0}\n禁言时长：{p1} 分钟\n封禁时长：{p2}\n警告累计上限：{p3}次，与手动警告共用；达限成功禁言后清零。\n警告、禁言、踢出、封禁仅支持超级群，需删除消息和限制成员权限。踢出允许重进；封禁到期才可重进，0分钟为永久。Telegram在超级群封禁时会同时撤销该成员的其他历史消息。\n「仅撤回消息，不处罚」也不计全局累计禁言；其他明确处罚不叠加全局累计禁言。', p0=penalty_label(s), p1=s['flood_mute_minutes'], p2=str(s['flood_ban_minutes']) + _ui(' 分钟') if s['flood_ban_minutes'] else _ui('永久'), p3=s['warn_limit']))
        if s["flood_penalty"] == "delete" and s["auto_mute_enabled"]:
            text += _ui('\n⚠️ 全局累计违规禁言已开启；旧版「单次仅删除」仍沿用该累计规则，可选择「仅撤回消息，不处罚」退出。')
        options = (("warn", _ui('⚠️ 警告')), ("mute", _ui('🔇 禁言')), ("kick", _ui('🚪 踢出')), ("ban", _ui('⛔ 踢出＋封禁')), ("none", _ui('仅撤回消息，不处罚')))
        kb = [[b(("✅ " if s["flood_penalty"] == mode else "")+label, _ui('ad:{p0}:fpenalty:{p1}', p0=cid, p1=mode))
               for mode, label in options[:3]],
              [b(("✅ " if s["flood_penalty"] == mode else "")+label, _ui('ad:{p0}:fpenalty:{p1}', p0=cid, p1=mode))
               for mode, label in options[3:]],
              [b(_ui('⏱️ 设置禁言时长'), _ui('v:{p0}:floodmutetime', p0=cid)), b(_ui('⏱️ 设置封禁时长'), _ui('v:{p0}:floodbantime', p0=cid))],
              [b(_ui('⬅️ 返回防刷屏'), _ui('v:{p0}:flood', p0=cid))]]
        text += "\n\n🧹 " + cleanup_label(s) + "\n" + CLEANUP_HINT
        text += "\n\n" + scope_details(s)+"\n"+POLICY[s["cross_policy"]]
        kb.insert(-1, [b(_ui("👥 跨账号重复"), f"v:{cid}:crossflood")])
        kb.insert(-1, [b(("✅ " if s["flood_cleanup"] == mode else "")+label, f"ad:{cid}:fcleanup:{mode}")
                       for mode, label in CLEANUP.items()])
        return text, kb

    def duration(self, cid, ban=False):
        s, b = self.bot.store.settings(cid), self.bot._button
        key, action, form = ("flood_ban_minutes", "fbantime", "flood_ban_time") if ban else ("flood_mute_minutes", "fmutetime", "flood_mute_time")
        text = _ui('⏱️ {p0}时长\n当前：{p1}分钟', p0=_ui('封禁') if ban else _ui('禁言'), p1=s[key]) + (_ui('（0为永久）') if ban else "")
        text += _ui('\n支持1–525600分钟（365天）。点击预设或输入整数，预览确认后生效；只影响今后的处罚。')
        values = [(10, _ui('10分钟')), (60, _ui('1小时')), (1440, _ui('1天')), (10080, _ui('7天')), (43200, _ui('30天')), (525600, _ui('365天'))]
        if ban:
            values.append((0, _ui('永久')))
        buttons = [b(label, _ui('ad:{p0}:{p1}:{p2}', p0=cid, p1=action, p2=value)) for value, label in values]
        kb = [buttons[i:i+3] for i in range(0, len(buttons), 3)]
        kb += [[b(_ui('✏️ 自定义分钟数'), _ui('ad:{p0}:begin:{p1}', p0=cid, p1=form))]]+self.bot.admin_ui.back(cid, "floodpenalty")
        return text, kb

    def preview(self, uid, cid, changes, mid=None, draft=None):
        admin = self.bot.admin_ui
        page = "crossflood" if any(k.startswith("cross_") for k in changes) else "floodpenalty"
        template_page = next((p for p,opts in TEMPLATE_PAGES.items() if changes.keys() & opts.keys()), None)
        if any("groupad_"+key in changes for key in VIDEO_OPTIONS):
            page = "groupvideo"
        elif changes.keys() & set(GROUPAD_KEYS):
            page = "groupads"
        elif changes.keys() & set(ROTATION_KEYS):
            page = "rotation"
        elif "slow_mode" in changes:
            page = "slowflood"
        elif template_page:
            page = template_page
        elif "cross_ad_enabled" in changes:
            page = "crossad"
        elif "cross_regular_enabled" in changes or set(changes) == {"cross_match"}:
            page = "crossnormal"
        draft = draft or admin._draft(uid, cid, "flood_config", page, {"expected": self.snapshot(cid)})
        draft["op"] = "flood_config"
        draft["values"]["changes"] = changes
        summaries = []
        effective = {**draft["values"]["expected"], **changes}
        if page == "groupvideo":
            return admin._preview(uid, draft, video_summary(effective) + "\n\n" + GROUPAD_HINT, mid)
        if page == "groupads":
            return admin._preview(uid, draft, rotation_summary(effective, group=True) + "\n\n" + GROUPAD_HINT + "\n" + GROUPAD_MEDIA + "\n" + GROUPAD_HELP, mid)
        if page == "rotation":
            return admin._preview(uid, draft, rotation_summary(effective) + "\n\n" + ROTATION_HINT + "\n" + ROTATION_HELP, mid)
        if page == "slowflood":
            return admin._preview(uid, draft, slow_summary(effective) + "\n\n" + SLOW_HINT, mid)
        show_cross_summary = page in TRIGGERS or page in TEMPLATE_PAGES or bool(({"cross_policy","cross_first_mode"} | SAFE.keys()) & changes.keys())
        if page in TEMPLATE_PAGES:
            options = TEMPLATE_PAGES[page]
            summaries += [options[key] + " → " + (_ui("开启") if value else _ui("关闭"))
                          for key, value in changes.items()]
            summaries += [template_summary(effective,page), safety_summary(effective), scope_details(effective)]
        elif show_cross_summary:
            summaries += [_ui("跨账号重复 → ")+MODES[effective["cross_flood_mode"]],
                          trigger_summary(effective), safety_summary(effective), scope_details(effective)]
        for key, value in (() if summaries else changes.items()):
            if key == "flood_penalty":
                summaries.append(_ui('防刷屏惩罚 → ')+PENALTIES[value])
            elif key == "flood_cleanup":
                summaries.extend([cleanup_label(changes), CLEANUP_HINT])
            elif key == "cross_flood_mode":
                summaries.append(_ui('跨账号重复 → ')+MODES[value])
                summaries.append(trigger_summary(effective))
            elif key == "cross_penalty_scope":
                summaries.append(_ui('跨账号重复 → ') + MODES[draft["values"]["expected"]["cross_flood_mode"]])
            else:
                summaries.append((_ui('封禁时长') if key == "flood_ban_minutes" else _ui('禁言时长'))+_ui(' → {p0}分钟', p0=value)+(_ui('（永久）') if value == 0 else ""))
        if not show_cross_summary and ("cross_penalty_scope" in changes or effective["cross_penalty_scope"] == "all"):
            summaries.append(scope_details(effective))
        if effective.get("cross_match") == "similar" and ("cross_match" in changes or "cross_flood_mode" in changes):
            summaries.append(match_hint(effective))
        summaries.append(_ui('确认后持续保存；十分钟只限制本次确认。已存在的禁言/封禁期限不会自动更改。'))
        if (effective["flood_penalty"] == "ban" and ("flood_penalty" in changes
                or effective["cross_policy"] == "inherit" and effective["cross_penalty_scope"] == "all")):
            summaries.append(_ui('⚠️ Telegram封禁会同时撤销该成员的其他历史消息。'))
        return admin._preview(uid, draft, join_text('\n', summaries), mid)

    def callback(self, uid, cid, action, arg, mid, qid):
        if action=="preset" and arg in PRESETS:
            _,window,users,total,ratio,scope,policy = PRESETS[arg]
            changes = dict(cross_flood_window=window,cross_sim_window=window,cross_flood_limit=total,
                           cross_flood_users=users,cross_match="similar",cross_similarity=ratio,
                           cross_penalty_scope=scope,cross_policy=policy,cross_edits=True,cross_tech=True,
                           cross_stickers=True,cross_code=True)
        elif action=="xfirst" and arg in FIRST_MODES:
            changes = {"cross_first_mode":arg}
        elif action=="xsafe" and arg in SAFE:
            changes = {arg:not self.bot.store.settings(cid)[arg]}
        elif action=="xpolicy" and arg=="inherit":
            changes = {"cross_policy":arg}
        elif action == "xtrigger" and arg in TRIGGERS:
            key = TRIGGERS[arg][0]
            changes = {key: not self.bot.store.settings(cid)[key]}
        elif action == "xtpl" and arg in TPL_OPTIONS:
            changes = {arg: not self.bot.store.settings(cid)[arg]}
        elif action=="ximg" and arg in IMG_OPTIONS:
            s = self.bot.store.settings(cid)
            changes = {arg:not s[arg]}
            if not any(changes.get(key,s[key]) for key in ("cross_img_regions","cross_img_hash")):
                raise ValueError(IMG_REQUIRED)
        elif action in ("xcopy","xmixed") and arg in COPY_OPTIONS["cross"+action[1:]]:
            changes = {arg: not self.bot.store.settings(cid)[arg]}
        elif action in ("preset","xsafe","xpolicy","xfirst","xtrigger","xtpl","ximg","xcopy","xmixed"):
            raise ValueError(_ui("未知防刷屏设置。"))
        elif action == "fpenalty":
            if arg not in PENALTIES:
                raise ValueError(_ui('未知处罚方式。'))
            changes = {"flood_penalty": arg}
        elif action == "fcleanup":
            if arg not in CLEANUP:
                raise ValueError(_ui('未知防刷屏设置。'))
            changes = {"flood_cleanup": arg}
        elif action == "gmode" and arg in ROTATION_MODES:
            changes = {"groupad_mode": arg}
        elif action == "gopt" and (arg in GROUPAD_OPTIONS or arg in VIDEO_OPTIONS):
            key = "groupad_" + arg
            changes = {key: not self.bot.store.settings(cid)[key]}
        elif action == "gscope" and arg in SCOPES:
            changes = {"groupad_scope": arg}
        elif action == "gfirst" and arg in FIRST_MODES:
            changes = {"groupad_first": arg}
        elif action == "rotmode" and arg in ROTATION_MODES:
            changes = {"rotation_mode":arg}
        elif action == "rotopt" and arg in ROTATION_OPTIONS:
            key = "rotation_"+arg
            changes = {key:not self.bot.store.settings(cid)[key]}
        elif action == "rotscope" and arg in SCOPES:
            changes = {"rotation_scope":arg}
        elif action == "rotfirst" and arg in FIRST_MODES:
            changes = {"rotation_first":arg}
        elif action == "slowmode" and arg in MODES:
            changes = {"slow_mode": arg}
        elif action == "crossmode":
            if arg not in MODES:
                raise ValueError(_ui('未知跨账号检测模式。'))
            changes = {"cross_flood_mode": arg}
        elif action == "crossmatch":
            if arg not in MATCHES:
                raise ValueError(_ui('未知跨账号检测模式。'))
            changes = {"cross_match": arg}
        elif action == "crossscope":
            if arg not in SCOPES:
                raise ValueError(_ui('未知防刷屏设置。'))
            changes = {"cross_penalty_scope": arg}
        else:
            value = int(arg)
            if not (0 if action == "fbantime" else 1) <= value <= 525600:
                raise ValueError(_ui('时长范围为1–525600分钟；封禁可用0表示永久。'))
            changes = {"flood_ban_minutes" if action == "fbantime" else "flood_mute_minutes": value}
        self.bot.answer(qid)
        return self.preview(uid, cid, changes, mid)

    def commit(self, draft):
        cid, values = draft["cid"], draft["values"]
        changes = values["changes"]
        effective = {**values["expected"], **changes}
        if changes.get("groupad_vspeech") and not all(video_ads.capabilities()):
            raise ValueError(VIDEO_VOICE)
        if not (effective["cross_img_hash"] or effective["cross_img_regions"]):
            raise ValueError(IMG_REQUIRED)
        if (any(changes.get(f"cross_{name}_enabled") or changes.get(f"cross_{name}_observe") is False
                for name in MEDIA_RULES) and not all(capabilities().values())):
            raise ValueError(IMG_SETUP)
        enforce = (effective["cross_flood_mode"] == "enforce"
                   and ("cross_policy" in changes or "cross_flood_mode" in changes
                        or changes.get("cross_ad_enabled") or changes.get("cross_regular_enabled")
                        or effective["cross_ad_enabled"] and any(
                            effective[f"cross_{name}_enabled"] and not effective[f"cross_{name}_observe"]
                            and changes.keys() & TEMPLATE_PAGES["cross"+name].keys() for name in MEDIA_RULES)
                        or effective["cross_ad_enabled"] and effective["cross_tpl_enabled"]
                        and any(changes.get(k) for k in TPL_OPTIONS)
                        or changes.get("cross_first_mode") in ("smart","off")
                        or changes.get("cross_penalty_scope") == "all"))
        rotation = effective["rotation_mode"] if changes.keys() & set(ROTATION_KEYS) else "off"
        if changes.keys() & set(GROUPAD_KEYS):
            rotation = effective["groupad_mode"]
        if (enforce or "flood_penalty" in changes or changes.get("slow_mode") == "enforce"
                or rotation in ("enforce", "mute")
                or changes.get("cross_match") == "similar" and values["expected"]["cross_flood_mode"] == "enforce"
                or changes.get("flood_cleanup") in ("same", "wave")):
            if not self.bot.bot_can(cid, "can_delete_messages"):
                raise ValueError(_ui('机器人缺少删除消息权限。'))
        if (rotation == "mute" or "flood_penalty" in changes and effective["flood_penalty"] in MEMBER_PENALTIES
                or enforce and cross_settings(effective)["flood_penalty"] in MEMBER_PENALTIES):
            if not self.bot.is_supergroup(cid) or not self.bot.bot_can(cid, "can_restrict_members"):
                raise ValueError(_ui('成员处罚需要超级群和限制成员权限。'))
        self.bot.store.set_flood_settings(cid, changes, expected=values["expected"])
        if not changes.keys() <= set(SLOW_KEYS + ROTATION_KEYS + GROUPAD_KEYS):
            self.bot.cross_guard.clear(cid)
            self.bot.cleanup.clear(cid)
        return _ui('防刷屏设置已保存，持续生效。')
