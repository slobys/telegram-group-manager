"""Check private senders before processing commands, drafts or preferences."""

import re
import time
from collections import OrderedDict

from .api import TelegramAPIError
from .membership import is_current_member


def target_group(event):
    """Treat user-supplied IDs strictly as lookup hints, never as proof."""
    data = event.get("data") or ""
    if data:
        parts = data.split(":")
        pos = 2 if parts[0] == "lang" else 1
        if len(parts) > pos and re.fullmatch(r"-[1-9][0-9]{0,15}", parts[pos]):
            return int(parts[pos])
    match = re.fullmatch(
        r"/start(?:@\w+)?\s+(?:member|admin)_([1-9][0-9]{0,15})",
        (event.get("text") or "").strip(),
        re.IGNORECASE,
    )
    return -int(match[1]) if match else None


class PrivateAccess:
    def __init__(self, bot):
        self.bot = bot
        self.recent = OrderedDict()
        self.checked = {}
        self.current = None
        self.cooldowns = OrderedDict()
        self.pending = OrderedDict()

    def _defer(self, key, seconds):
        self.cooldowns[key] = time.monotonic() + seconds
        self.cooldowns.move_to_end(key)
        if len(self.cooldowns) > 8192:
            self.cooldowns.popitem(last=False)

    def remember(self, uid, cid):
        # A bounded hint only. Never use a previous update's membership verdict.
        if uid:
            self.cooldowns.pop((cid, uid), None)
            self.recent[uid] = cid
            self.recent.move_to_end(uid)
            if len(self.recent) > 8192:
                self.recent.popitem(last=False)

    def reset(self):
        self.checked.clear()
        self.current = None

    def member(self, cid, uid):
        """Reuse exactly one fresh membership lookup within this update."""
        key = (cid, uid)
        if key in self.checked:
            return self.checked[key]
        person = self.bot.api.safe("getChatMember", chat_id=cid, user_id=uid)
        if not isinstance(person, dict):
            return None
        user = person.get("user")
        if user is not None and (
            not isinstance(user, dict) or user.get("id") != uid or user.get("is_bot")
        ):
            return None
        return person

    def _candidates(self, event, uid, after):
        bot = self.bot
        wizard = bot._word_wizards.get(uid)
        hints = (
            target_group(event),
            bot.admin_ui.drafts.get(uid, {}).get("cid"),
            bot.ai_ui.drafts.get(uid, {}).get("cid"),
            wizard[0] if wizard else None,
            self.recent.get(uid),
        )
        seen = set()
        for cid in hints if after is None else ():
            if cid and cid not in seen and bot.access.allowed(cid) and bot.store.chat(cid):
                seen.add(cid)
                yield cid
        # Group discovery must not be truncated by the admin menu's display limits.
        for row in bot.store.db.execute(
            "SELECT c.chat_id FROM chats c JOIN bot_access a USING(chat_id) "
            "WHERE a.state='allowed' AND c.chat_id > ? ORDER BY c.chat_id",
            (after if after is not None else -(1 << 63),),
        ):
            if row[0] not in seen:
                yield row[0]

    def resume(self):
        """Continue one slow discovery between polls, on the SQLite writer thread."""
        while self.pending:
            _, (update, after, expires, revision) = self.pending.popitem(last=False)
            if expires > time.monotonic() and self.bot.access.policy()["revision"] == revision:
                self.bot.handle_update(update, discovery=(after, expires))
                return

    def admit(self, update, uid, discovery=None):
        bot = self.bot
        self.pending.pop(uid, None)
        policy = bot.access.policy()
        if uid in bot.owner_ids or (bot.owner_ids and policy["mode"] != "private"):
            return True
        if self.cooldowns.get((None, uid), 0) > time.monotonic():
            return False
        event = update.get("callback_query") or update["message"]
        after, expires = discovery or (None, time.monotonic() + 60)
        budget = 4
        for cid in self._candidates(event, uid, after):
            # Cache only explicit negatives, never permission to reply. Group
            # activity invalidates a previous negative immediately.
            if self.cooldowns.get((cid, uid), 0) > time.monotonic():
                self.checked[cid, uid] = None
                continue
            if not budget:
                # Keep only the most recent private request per sender in RAM.
                # Re-read grants on every slice. No cursor or approval survives a poll.
                if len(self.pending) < 64:
                    self.pending[uid] = (update, cid - 1, expires, policy["revision"])
                return False
            budget -= 1
            try:
                person = self.member(cid, uid)
            except TelegramAPIError as exc:
                person, error = None, exc
            else:
                error = getattr(bot.api, "last_error", None)
            self.checked[cid, uid] = person
            if not person:
                delay = getattr(error, "retry_after", None)
                if delay:
                    self._defer((None, uid), min(300, max(1, int(delay))))
                    return False
                if error and (not error.error_code or error.error_code >= 500):
                    return False
                continue
            if not is_current_member(person):
                if person.get("status") in ("left", "kicked", "restricted"):
                    self._defer((cid, uid), 4)
                continue
            if person["status"] not in ("creator", "administrator") and bot.store.pending(cid, uid):
                continue
            self.remember(uid, cid)
            self.current = cid
            return True
        return False
