"""Short-lived deletion candidates, independent of rate counters and strikes."""
from collections import OrderedDict, deque
from dataclasses import dataclass
import time

from .api import TelegramAPIError
from .cross_flood import fingerprint
from .moderation import media_kind


@dataclass(frozen=True, slots=True)
class Candidate:
    mid: int
    tick: float
    sent: int
    digest: bytes
    media: str | None


class FloodCleanup:
    # Candidates expire on policy changes, even if a setting is later reverted.
    def __init__(self):
        self.rows = OrderedDict()
        self.by_sender = {}
        self.pending = deque(maxlen=128)
        self.retry_after = 0

    def discard(self, cid, mid):
        key = self.rows.pop((cid, mid), None)
        if key:
            bucket = self.by_sender[key]
            del bucket[mid]
            if not bucket:
                del self.by_sender[key]

    def clear(self, cid):
        for chat, mid in list(self.rows):
            if cid == chat:
                self.discard(cid, mid)

    @staticmethod
    def key(message, settings):
        return (message["chat"]["id"], message["from"]["id"],
                message.get("message_thread_id", 0), settings.get("cleanup_epoch", 0))

    @staticmethod
    def candidate(message, received):
        if not message.get("message_id"):
            return None
        kind = media_kind(message)
        if kind:
            media = message[kind]
            if isinstance(media, list):
                media = media[-1]
            if not isinstance(media, dict) or not media.get("file_unique_id"):
                return None
        elif not message.get("text"):
            return None  # Never include service messages.
        digest = fingerprint(message, 1)
        if not digest:
            return None
        return Candidate(message["message_id"], received[0], message.get("date") or received[1], digest, kind)

    def remember(self, message, settings, received):
        if (settings["flood_cleanup"] == "trigger" or settings["observe_only"]
                or not (settings["anti_flood"] or settings["repeat_photo_enabled"])):
            return
        key = self.key(message, settings)
        row = self.candidate(message, received)
        if not row or (key[0], row.mid) in self.rows:
            return
        bucket = self.by_sender.setdefault(key, {})
        bucket[row.mid] = row
        self.rows[key[0], row.mid] = key
        if len(bucket) > 100:
            self.discard(key[0], next(iter(bucket)))
        self.prune(row.tick)

    def prune(self, now):
        while self.rows:
            (cid, mid), oldest = next(iter(self.rows.items()))
            if len(self.rows) <= 20000 and now - self.by_sender[oldest][mid].tick <= 600:
                break
            self.discard(cid, mid)

    def submit(self, bot, message, settings, reason, received):
        mode = settings["flood_cleanup"]
        if mode == "trigger" or settings["observe_only"]:
            return
        key = self.key(message, settings)
        bucket = self.by_sender.get(key)
        if not bucket:
            return
        trigger = self.candidate(message, received)
        if not trigger:
            return
        window = settings[{"短时刷屏": "flood_window", "媒体刷屏": "media_flood_window",
                           "重复刷屏": "repeat_window", "重复图片刷屏": "repeat_photo_window"}[reason]]
        whole = mode == "wave" and reason in ("短时刷屏", "媒体刷屏")
        now = received[1]
        rows = [r for r in bucket.values()
                if r.mid < trigger.mid and trigger.tick - r.tick <= window
                and 0 <= trigger.sent - r.sent <= window and now - r.sent <= window
                and (whole or r.digest == trigger.digest)
                and (reason != "媒体刷屏" or r.media)]
        if rows:
            self._send(bot, key, rows, reason, time.monotonic()+60, 0)

    def _send(self, bot, key, rows, reason, expires, attempt):
        cid, uid, _, epoch = key
        if not bot.access.allowed(cid):
            return
        settings = bot.store.settings(cid)
        if (settings["observe_only"] or settings["flood_cleanup"] == "trigger"
                or settings.get("cleanup_epoch", 0) != epoch):
            return
        bucket = self.by_sender.get(key, {})
        rows = [r for r in rows if bucket.get(r.mid) is r]
        if not rows:
            return
        ids = [r.mid for r in rows]
        success = False
        try:
            if time.monotonic() < self.retry_after:
                if self.retry_after < expires:
                    self.pending.append((self.retry_after, key, rows, reason, expires, attempt))
                return
            if not bot.can_target(cid, uid) or not bot.bot_can(cid, "can_delete_messages"):
                return
            success = bot.api.call("deleteMessages", chat_id=cid, message_ids=ids) is True
        except TelegramAPIError as exc:
            delay = max(2 ** (attempt+1), exc.retry_after if type(exc.retry_after) is int else 0)
            due = time.monotonic()+delay
            if exc.error_code == 429:
                self.retry_after = due
            if (attempt < 2 and due < expires
                    and (exc.error_code in (None, 429) or exc.error_code >= 500)):
                self.pending.append((due, key, rows, reason, expires, attempt+1))
        for mid in ids:
            bot.store.audit(cid, mid, uid, reason, "cleared" if success else "failed")
        if success:
            bot.mark_removed(cid, ids)
            bot.store.stat(cid, "flood_cleanup_requested", len(ids))

    def retry(self, bot):
        now = time.monotonic()
        self.prune(now)
        if now < self.retry_after:
            return
        for _ in range(len(self.pending)):
            job = self.pending.popleft()
            if job[4] <= now:
                continue
            if job[0] <= now:
                self._send(bot, *job[1:])
                break
            self.pending.append(job)
