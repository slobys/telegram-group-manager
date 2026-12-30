"""Owner-only private console. Callbacks never contain an executable grant."""

import re
import secrets
import time
import unicodedata

PAGE = 8


def clean(text):
    return "".join(ch for ch in text if unicodedata.category(ch)[0] not in "CZ" or ch == " ")[:48]


class AccessUI:
    def __init__(self, bot):
        self.bot = bot
        self.access = bot.access
        self.prompts = {}
        self.previews = {}

    def tr(self, uid, cn, en):
        return cn if self.bot.store.ui_language(uid) == "zh-CN" else en

    def button(self, uid):
        return self.bot._button(self.tr(uid, "🔐 机器人授权管理", "🔐 Bot access"), "az:home")

    def _labels(self, uid):
        tr = lambda cn, en: self.tr(uid, cn, en)
        return {
            "private": tr("🔒 私有", "🔒 Private"),
            "review": tr("📝 审核", "📝 Review"),
            "public": tr("🌐 公开", "🌐 Public"),
            "pending": tr("⏳ 待审核", "⏳ Pending"),
            "allowed": tr("✅ 已授权", "✅ Allowed"),
            "blocked": tr("🚫 已停用", "🚫 Blocked"),
        }

    def _show(self, uid, mid, text, rows):
        return self.bot._edit_or_send(
            uid,
            mid,
            text,
            [[self.bot._button(label, "az:" + target) for label, target in row] for row in rows],
        )

    def notify(self, uid, cid, state):
        entry = self.access.entry(cid)
        text = self._labels(uid)[state] + "\n" + clean(entry["name"]) + "\nID " + str(cid)
        return self._show(uid, None, text, [[(self.tr(uid, "查看群组", "View group"), f"group:{cid}")]])

    def home(self, uid, mid=None, notice=""):
        policy = self.access.policy()
        labels = self._labels(uid)
        tr = lambda cn, en: self.tr(uid, cn, en)
        counts = {s: self.access.count(s) for s in ("pending", "allowed", "blocked")}
        marker = lambda enabled: "✅ " if enabled else "▫️ "
        title = self.button(uid)["text"]
        text = "\n".join(
            filter(
                None,
                [
                    notice,
                    title + " · " + labels[policy["mode"]],
                    tr(
                        "私有模式下，只有所有者和已授权群的成员能使用私聊。陌生人的消息和按钮会被忽略。",
                        "Private mode ignores messages and buttons from anyone outside your allowed groups, except owners.",
                    ) if policy["mode"] == "private" else "",
                    tr(
                        "私有仅限所有者邀请或预授权。审核需批准，公开自动接受新群。",
                        "Private requires an owner invite or grant. Review requires approval. Public admits new groups.",
                    ),
                    tr(
                        "切换模式保留现有授权、待审和停用名单。",
                        "Mode changes keep all existing decisions and requests.",
                    ),
                    tr("授权数 / 上限 ", "Grants / limit ")
                    + str(counts["allowed"])
                    + " / "
                    + str(policy["capacity"] or "∞"),
                ],
            )
        )
        rows = [
            [
                (("✓ " if policy["mode"] == key else "") + labels[key], "mode:" + key)
                for key in ("private", "review", "public")
            ],
            [(labels[key] + " " + str(counts[key]), "list:" + key + ":0") for key in counts],
            [
                (tr("➕ 授权群 ID", "➕ Grant by ID"), "input:allow"),
                (tr("🔢 群数上限", "🔢 Limit"), "input:capacity"),
            ],
            [
                (
                    marker(policy["notify"]) + tr("入群通知", "Notices"),
                    "notify:" + str(1 - policy["notify"]),
                ),
                (
                    marker(policy["auto_leave"]) + tr("拒绝后退群", "Leave denied"),
                    "auto_leave:" + str(1 - policy["auto_leave"]),
                ),
            ],
            [(tr("🔄 刷新", "🔄 Refresh"), "home")],
        ]
        kb = [[self.bot._button(label, "az:" + target) for label, target in row] for row in rows]
        kb.append(
            [
                {
                    "text": tr("📖 功能说明", "📖 Access guide"),
                    "url": "https://slobys.github.io/telegram-group-manager/guide/access.html",
                },
                self.bot._button(tr("⬅️ 群组列表", "⬅️ My groups"), "groups"),
            ]
        )
        return self.bot._edit_or_send(uid, mid, text, kb)

    def _list(self, uid, mid, state, page):
        if state not in ("pending", "allowed", "blocked") or not 0 <= page <= 999999:
            raise ValueError("invalid")
        total = self.access.count(state)
        page = min(page, max(0, (total - 1) // PAGE))
        rows = [
            [(clean(name) + " · " + str(cid), f"group:{cid}")]
            for cid, name in self.access.page(state, page * PAGE, PAGE)
        ]
        nav = []
        if page:
            nav.append(("◀", f"list:{state}:{page - 1}"))
        if (page + 1) * PAGE < total:
            nav.append(("▶", f"list:{state}:{page + 1}"))
        if nav:
            rows.append(nav)
        rows.append([(self.tr(uid, "⬅️ 授权管理", "⬅️ Bot access"), "home")])
        return self._show(uid, mid, self._labels(uid)[state] + f" · {total}", rows)

    def _detail(self, uid, mid, cid):
        row = self.access.entry(cid)
        if not row:
            raise ValueError("invalid")
        tr = lambda cn, en: self.tr(uid, cn, en)
        state = row["state"]
        text = [self._labels(uid)[state], clean(row["name"]), f"ID {cid}"]
        rows = []
        if row["source"] == "existing":
            text.append(tr("升级前已登记", "Existing group"))
        elif row["actor"]:
            text.append(tr("邀请或授权人 ID ", "Inviter or owner ID ") + str(row["actor"]))
        if state == "allowed":
            text.append(
                tr("模型调用权限不影响本地过滤。", "Model access is separate from local filters.")
            )
            rows.append(
                [
                    (
                        ("✅ " if row["models"] else "▫️ ") + tr("AI 模型调用", "AI model access"),
                        f"models:{cid}:{1 - row['models']}",
                    )
                ]
            )
        else:
            rows.append([(tr("✅ 批准授权", "✅ Grant access"), f"allow:{cid}")])
        if state != "blocked":
            rows.append(
                [
                    (
                        tr("🚫 拒绝申请" if state == "pending" else "🚫 撤销授权", "🚫 Deny access"),
                        f"block:{cid}",
                    )
                ]
            )
        rows.append(
            [(self._labels(uid)[state], f"list:{state}:0"), (tr("⬅️ 授权管理", "⬅️ Bot access"), "home")]
        )
        return self._show(uid, mid, "\n".join(text), rows)

    def _preview(self, uid, mid, action, value=None, cid=0):
        tr = lambda cn, en: self.tr(uid, cn, en)
        policy = self.access.policy()
        row = self.access.entry(cid) if cid else None
        state = row["state"] if row else None
        if action == "mode" and value in ("private", "review", "public"):
            detail = (
                self._labels(uid)[value]
                + "\n"
                + tr(
                    "保留现有群授权。仅私有模式对陌生人私聊保持静默。公开模式允许陌生群使用服务器资源。",
                    "Existing grants stay. Only private mode ignores strangers' DMs. Public mode lets other groups use server resources.",
                )
            )
        elif action == "capacity" and 0 <= value <= 10000:
            detail = (
                tr("群数上限（不移除已授权群）", "Group limit (existing grants stay)")
                + " "
                + str(value or "∞")
            )
        elif action in ("notify", "auto_leave") and value in (0, 1):
            detail = (
                tr("入群通知", "Notices")
                if action == "notify"
                else tr("拒绝后自动退群", "Leave denied groups")
            )
            detail += " " + (tr("开", "On") if value else tr("关", "Off"))
        elif not -(1 << 52) < cid < 0:
            raise ValueError("invalid")
        elif action == "allow" and state != "allowed":
            detail = tr(
                "授权此群。默认不允许调用 AI 模型。", "Grant access. Model calls are off by default."
            )
        elif action == "block" and state in ("pending", "allowed"):
            detail = tr(
                "停用此群，暂停定时公告，取消待执行任务。保留积分和配置。",
                "Block this group, pause schedules and cancel pending work. Keep points and settings.",
            )
            pending = self.bot.store.db.execute(
                "SELECT count(*) FROM pending WHERE chat_id=?", (cid,)
            ).fetchone()[0]
            if pending:
                detail += tr(
                    f"\n⚠️ 仍有 {pending} 人待入群验证。请先处理，停用不会解除现有禁言。",
                    f"\n⚠️ {pending} join checks pending. Resolve them first. Existing mutes will remain.",
                )
            if policy["auto_leave"]:
                detail += tr("\n机器人将退出该群。", "\nThe bot will leave the group.")
        elif action == "models" and state == "allowed" and value in (0, 1):
            detail = (
                tr("允许调用模型，可能产生费用。", "Allow model calls. Charges may apply.")
                if value
                else tr("禁止调用模型。", "Disable model calls.")
            )
        else:
            raise ValueError("invalid")
        if cid:
            detail += "\n" + (clean(row["name"]) + "\n" if row else "") + f"ID {cid}"
        token = secrets.token_hex(8)
        revision = (policy["revision"], row["revision"] if row else 0)
        self.previews[uid] = (token, time.monotonic() + 600, (action, value, cid, revision))
        return self._show(
            uid,
            mid,
            tr("🔎 确认操作 · 10 分钟内有效\n", "🔎 Confirm within 10 min\n") + detail,
            [[(tr("✅ 确认执行", "✅ Confirm"), "ok:" + token), (tr("取消", "Cancel"), "home")]],
        )

    def cancel(self, uid):
        self.prompts.pop(uid, None)
        self.previews.pop(uid, None)

    def _clear_other_forms(self, uid):
        self.bot.admin_ui.cancel(uid)
        self.bot.ai_ui.drafts.pop(uid, None)
        self.bot._word_wizards.pop(uid, None)

    def input(self, message, uid, cmd, text):
        if (
            uid not in self.bot.owner_ids
            or message["chat"].get("id") != uid
            or message.get("sender_chat")
        ):
            return False
        if cmd == "/access":
            self.cancel(uid)
            self._clear_other_forms(uid)
            self.home(uid)
            return True
        if cmd.startswith("/") and cmd != "/cancel":
            self.cancel(uid)
            return False
        prompt = self.prompts.pop(uid, None)
        if not prompt:
            if cmd == "/cancel" and uid in self.previews:
                self.cancel(uid)
                self.home(uid)
                return True
            return False
        if cmd == "/cancel":
            self.home(uid)
            return True
        action, expires = prompt
        try:
            if expires <= time.monotonic() or not re.fullmatch(r"-?[0-9]{1,16}", text):
                raise ValueError("invalid")
            if action == "allow":
                self._preview(uid, None, action, cid=int(text))
            else:
                self._preview(uid, None, action, value=int(text))
        except ValueError:
            self.home(
                uid,
                notice=self.tr(
                    uid, "输入无效或已过期，请重新选择。", "Invalid or expired input. Try again."
                ),
            )
        return True

    def callback(self, query):
        uid = query["from"]["id"]
        message = query.get("message") or {}
        chat = message.get("chat") or {}
        qid = query["id"]
        if chat.get("type") != "private" or chat.get("id") != uid or uid not in self.bot.owner_ids:
            return self.bot.answer(
                qid, self.tr(uid, "仅限机器人所有者私聊操作。", "Private owner access only."), alert=True
            )
        mid = message.get("message_id")
        parts = query["data"].split(":")[1:]
        self._clear_other_forms(uid)
        self.prompts.pop(uid, None)
        action = parts[0]
        if action != "ok":
            self.previews.pop(uid, None)
        self.bot.answer(qid)
        try:
            if parts == ["home"]:
                return self.home(uid, mid)
            if len(parts) == 3 and action == "list":
                return self._list(uid, mid, parts[1], int(parts[2]))
            if len(parts) == 2 and action == "group":
                return self._detail(uid, mid, int(parts[1]))
            if len(parts) == 2 and action == "input" and parts[1] in ("allow", "capacity"):
                self.prompts[uid] = (parts[1], time.monotonic() + 600)
                hint = (
                    self.tr(
                        uid,
                        "发送负数群 ID，例如 -1001234567890。",
                        "Send a negative group ID, e.g. -1001234567890.",
                    )
                    if parts[1] == "allow"
                    else self.tr(
                        uid, "发送 1 到 10000，0 表示不限。", "Send 1 to 10000, or 0 for unlimited."
                    )
                )
                return self._show(
                    uid, mid, hint + "\n/cancel", [[(self.tr(uid, "取消", "Cancel"), "home")]]
                )
            if len(parts) == 2 and action in ("mode", "notify", "auto_leave"):
                return self._preview(uid, mid, action, parts[1] if action == "mode" else int(parts[1]))
            if len(parts) == 2 and action in ("allow", "block"):
                return self._preview(uid, mid, action, cid=int(parts[1]))
            if len(parts) == 3 and action == "models":
                return self._preview(uid, mid, action, int(parts[2]), int(parts[1]))
            if len(parts) == 2 and action == "ok":
                preview = self.previews.get(uid)
                if preview and preview[0] == parts[1] and time.monotonic() < preview[1]:
                    del self.previews[uid]
                    self.access.change(uid, *preview[2])
                    return self.home(
                        uid, mid, self.tr(uid, "✅ 授权设置已保存。", "✅ Access settings saved.")
                    )
            raise ValueError("invalid")
        except (ValueError, OverflowError) as exc:
            notice = (
                self.tr(uid, "已达群数上限。", "Group limit reached.")
                if str(exc) == "full"
                else self.tr(
                    uid,
                    "操作无效、过期或设置已变，请重新选择。",
                    "Invalid, expired or changed. Try again.",
                )
            )
            return self.home(uid, mid, notice)
