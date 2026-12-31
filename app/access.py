"""Bot-wide admission policy. Only the polling thread writes to SQLite.

A grant permits service, not group administration. Telegram still decides
whether the requesting user can administer an individual group.
"""

import json
import time
from collections import OrderedDict

from .membership import is_current_member


class Access:
    def __init__(self, bot):
        self.bot = bot
        self.db = bot.store.db
        self.cooldowns = OrderedDict()
        self.epochs = {}

    def policy(self):
        return dict(self.db.execute("SELECT * FROM bot_policy WHERE id=1").fetchone())

    def entry(self, cid):
        row = self.db.execute(
            "SELECT a.*,coalesce(c.title,a.title) AS name FROM bot_access a LEFT JOIN chats c USING(chat_id) "
            "WHERE a.chat_id=?",
            (cid,),
        ).fetchone()
        return dict(row) if row else None

    def allowed(self, cid):
        return bool(
            self.db.execute(
                "SELECT 1 FROM bot_access WHERE chat_id=? AND state='allowed'", (cid,)
            ).fetchone()
        )

    def models(self, cid):
        return bool(
            self.db.execute(
                "SELECT 1 FROM bot_access WHERE chat_id=? AND state='allowed' AND models=1", (cid,)
            ).fetchone()
        )

    def denied(self, cid):
        # Log channels, unlike groups, do not have a service registration.
        return bool(
            self.db.execute(
                "SELECT 1 FROM bot_access WHERE chat_id=? AND state!='allowed'", (cid,)
            ).fetchone()
        )

    def count(self, state):
        return self.db.execute("SELECT count(*) FROM bot_access WHERE state=?", (state,)).fetchone()[0]

    def page(self, state, offset, size):
        return self.db.execute(
            "SELECT a.chat_id,coalesce(c.title,a.title) FROM bot_access a LEFT JOIN chats c USING(chat_id) "
            "WHERE a.state=? ORDER BY a.chat_id LIMIT ? OFFSET ?",
            (state, size, offset),
        ).fetchall()

    def full(self, policy):
        return policy["capacity"] > 0 and self.count("allowed") >= policy["capacity"]

    def _register(self, cid, state, title, actor, source, models=False):
        self.db.execute(
            "INSERT INTO bot_access(chat_id,state,title,actor,source,models) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(chat_id) DO UPDATE SET state=excluded.state,title=excluded.title,"
            "actor=excluded.actor,source=excluded.source,models=excluded.models,revision=revision+1",
            (cid, state, title[:150], actor, source, int(models)),
        )

    def _notice(self, cid, event):
        if self.policy()["notify"]:
            for uid in self.bot.owner_ids:
                self.bot.access_ui.notify(uid, cid, event)

    def _reject(self, cid, reason, leave):
        # A service message and my_chat_member may both describe one join.
        now = time.monotonic()
        if self.cooldowns.get(cid, 0) > now:
            return
        self.cooldowns[cid] = now + 60
        self.cooldowns.move_to_end(cid)
        if len(self.cooldowns) > 512:
            self.cooldowns.popitem(last=False)
        self.bot.send(cid, f"🔒 {reason}\n群 ID {cid}")
        if leave:
            self.bot.api.safe("leaveChat", chat_id=cid)

    def admit(self, chat, inviter=None):
        """Run before any chat creation, command, moderation or media work.

        Only genuine join updates have an inviter. A message from an owner
        in a third-party group is never proof that they invited the bot.
        """
        cid = chat["id"]
        if cid >= 0:
            return False
        if self.allowed(cid):
            return True
        row = self.entry(cid)
        policy = self.policy()
        title = str(chat.get("title") or cid)
        if row:
            if row["state"] == "blocked" and inviter is not None:
                self._reject(cid, "该群已被停用。", policy["auto_leave"])
            elif row["state"] == "pending" and inviter is not None and row["actor"] != inviter:
                self._register(cid, "pending", title, inviter, "review")
                self._notice(cid, "pending")
            return False
        mode = policy["mode"] if self.bot.owner_ids else "private"
        by_owner = inviter in self.bot.owner_ids
        if mode == "private" and not by_owner:
            if inviter is not None:
                self._reject(cid, "私人机器人，请联系所有者授权。", policy["auto_leave"])
            return False
        if self.full(policy):
            if inviter is not None:
                self._reject(cid, "授权群组数已达上限。", policy["auto_leave"])
            return False
        if mode == "review":
            if inviter is None:
                return False
            if self.count("pending") >= 100:
                self._reject(cid, "待审核队列已满。", policy["auto_leave"])
                return False
            self._register(cid, "pending", title, inviter, "review")
            self.bot.send(cid, f"⏳ 已提交授权申请，审核通过前暂停服务。\n群 ID {cid}")
            self._notice(cid, "pending")
            return False
        self._register(cid, "allowed", title, inviter or 0, "owner" if by_owner else "public", by_owner)
        self._notice(cid, "allowed")
        return True

    def membership(self, event):
        member = event.get("new_chat_member") or {}
        if (member.get("user") or {}).get("id") != self.bot.bot_id:
            return
        chat = event["chat"]
        if not is_current_member(member):
            self.bot.ai.assistant.forget(chat["id"])
            return
        old = event.get("old_chat_member") or {}
        joining = old.get("status") in ("left", "kicked") or (
            old.get("status") == "restricted" and not old.get("is_member")
        )
        actor = (event.get("from") or {}).get("id", 0) if joining else None
        if self.admit(chat, actor):
            self.bot.store.ensure_chat(chat["id"], chat.get("title"))

    def change(self, uid, action, value, cid, revision):
        """Apply one owner preview. Re-read policy and target under the writer lock."""
        if uid not in self.bot.owner_ids:
            raise ValueError("owner")
        with self.bot.ai.repo.transaction():
            policy = self.policy()
            row = self.entry(cid) if cid else None
            if revision != (policy["revision"], row["revision"] if row else 0):
                raise ValueError("stale")
            if not cid:
                valid = {
                    "mode": ("private", "review", "public"),
                    "capacity": range(10001),
                    "auto_leave": (0, 1),
                    "notify": (0, 1),
                }
                if action not in valid or value not in valid[action]:
                    raise ValueError("invalid")
                self.db.execute(
                    f"UPDATE bot_policy SET {action}=?,revision=revision+1 WHERE id=1", (value,)
                )
                return
            if not -(1 << 52) < cid < 0:
                raise ValueError("invalid")
            title = row["name"] if row else str(cid)
            if action == "allow" and (not row or row["state"] != "allowed"):
                if self.full(policy):
                    raise ValueError("full")
                self._register(cid, "allowed", title, uid, "manual")
            elif action == "block" and row and row["state"] != "blocked":
                self._register(cid, "blocked", title, uid, "manual")
                self._suspend(cid)
            elif action == "models" and row and row["state"] == "allowed" and value in (0, 1):
                self.db.execute(
                    "UPDATE bot_access SET models=?,revision=revision+1 WHERE chat_id=?", (value, cid)
                )
                self._invalidate_ai(cid)
            else:
                raise ValueError("stale")
        self.cooldowns.pop(cid, None)
        if action == "allow" and row and row["state"] == "pending":
            self.bot.store.ensure_chat(cid, title)
            self.bot.send(cid, "✅ 授权已通过。请授予机器人管理权限，发送 /panel 开始设置。")
        elif action == "block":
            if row["state"] == "pending" or self.bot.store.chat(cid):
                self._reject(cid, "该群已被停用。", policy["auto_leave"])

    def _invalidate_ai(self, cid):
        self.bot.ai.assistant.forget(cid)
        self.bot.ai.repo.reset_repeat(cid)
        self.db.execute("DELETE FROM ai_seen WHERE chat_id=?", (cid,))
        self.db.execute("UPDATE ai_settings SET revision=revision+1 WHERE chat_id=?", (cid,))
        self.db.execute(
            "UPDATE ai_cases SET status='cancelled',stage='none' WHERE chat_id=? "
            "AND stage IN ('delete_wait','mute_wait')",
            (cid,),
        )

    def _suspend(self, cid):
        # Preserve settings, balances, orders and history. Cancel transient
        # work so that a later re-grant cannot revive old penalties.
        bot = self.bot
        self._invalidate_ai(cid)
        self.db.execute("UPDATE scheduled_messages SET enabled=0 WHERE chat_id=?", (cid,))
        self.db.execute(
            "UPDATE transfer_intents SET status='cancelled' WHERE chat_id=? AND status='pending'", (cid,)
        )
        for table in ("pending", "pending_notice_deletions", "slow_promotions", "rotation_ads"):
            self.db.execute(f"DELETE FROM {table} WHERE chat_id=?", (cid,))
        bot.store.reset_group_ads(cid)
        chat = bot.store.chat(cid)
        if chat:
            settings = json.loads(chat["settings"])
            for key in ("cross_epoch", "cleanup_epoch"):
                settings[key] = settings.get(key, 0) + 1
            self.db.execute(
                "UPDATE chats SET settings=? WHERE chat_id=?",
                (json.dumps(settings, ensure_ascii=False), cid),
            )
        self.epochs[cid] = self.epochs.get(cid, 0) + 1
        bot.cleanup.clear(cid)
        bot.cross_guard.clear(cid)
        bot.join_guard.clear(cid)
        bot._admins.pop(cid, None)
        for forms in (bot.admin_ui.drafts, bot.ai_ui.drafts):
            for uid, draft in list(forms.items()):
                if draft["cid"] == cid:
                    del forms[uid]
        for uid, draft in list(bot._word_wizards.items()):
            if draft[0] == cid:
                del bot._word_wizards[uid]
        for key in list(bot.member_ui.quotes):
            if key[0] == cid:
                del bot.member_ui.quotes[key]
