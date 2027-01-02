"""Short-lived deletion candidates, independent of rate counters and strikes."""
from collections import OrderedDict, deque
from dataclasses import dataclass
import hashlib
import json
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
        self.singles = OrderedDict()
        self.single_pause = 0

    def discard(self, cid, mid):
        self.singles.pop((cid,mid),None)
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
        self.submit_candidate(bot, key, self.candidate(message, received), settings, reason, received)

    def submit_candidate(self, bot, key, trigger, settings, reason, received):
        mode = settings["flood_cleanup"]
        bucket = self.by_sender.get(key)
        if not bucket or mode == "trigger" or settings["observe_only"]:
            return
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
        settings = bot.ai.unified.settings(cid)
        if (settings["observe_only"] or settings["flood_cleanup"] == "trigger"
                or settings.get("unified") and bot.ai.repo.has(cid,"user_white",uid)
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

    @staticmethod
    def delete_one(bot, cid, mid):
        try:
            ok = bot.api.safe("deleteMessage",chat_id=cid,message_id=mid)
            return ok, getattr(bot.api, "last_error", None) if ok is None else None
        except TelegramAPIError as exc:
            return False, exc

    @staticmethod
    def policy(bot, cid):
        config = bot.ai.repo.config(cid)
        settings = bot.ai.unified.settings(cid, config)
        # Independent AI changes must not invalidate an original filter's pending retry.
        state = (settings, bot.store.word_revision(cid), bot.store.filters(cid, "domain"),
                 config["revision"] if settings.get("unified") else None)
        return hashlib.sha256(json.dumps(state, sort_keys=True, ensure_ascii=False).encode()).digest()

    def defer(self, bot, cid, mid, uid, reason, details, error, *, source="text",
              windows=None, flood=None, ad=None, deadline=None, attempt=0):
        """Only retry deletion. Retain digests/IDs, never the original text or command."""
        now = time.monotonic()
        deadline = deadline or now + 120
        if not error or (error.error_code not in (None,429) and error.error_code < 500):
            return
        delay = max(2 ** (attempt+1), error.retry_after if type(error.retry_after) is int else 0)
        if error.error_code == 429:
            self.single_pause = max(self.single_pause, now+delay)
        if attempt >= 2 or now+delay >= deadline or len(self.singles) >= 128:
            bot.store.stat(cid, "guard_retry_failed")
            return
        self.singles[cid,mid] = (now+delay,deadline,attempt+1,self.policy(bot,cid),uid,
                                 reason,details,source,windows,flood,ad)

    def retry_single(self, bot, now):
        if now < self.single_pause:
            return
        for (cid,mid), task in list(self.singles.items()):
            due,deadline,attempt,policy,uid,reason,details,source,windows,flood,ad = task
            if now < due:
                continue
            del self.singles[cid,mid]
            if (now >= deadline or not bot.access.allowed(cid) or policy != self.policy(bot,cid)
                    or ad and bot.ai.repo.has(cid,"normal_fingerprint",ad[0])
                    or bot.store.already_removed(cid,mid,uid)
                    or bot.ai.unified.settings(cid).get("unified") and bot.ai.repo.has(cid,"user_white",uid)):
                continue
            try:
                person = bot.api.call("getChatMember", chat_id=cid, user_id=uid)
                if (not person or person.get("status") not in ("member","restricted")
                        or not bot.bot_can(cid,"can_delete_messages")):
                    return
                ok = bot.api.call("deleteMessage",chat_id=cid,message_id=mid)
            except TelegramAPIError as error:
                self.defer(bot,cid,mid,uid,reason,details,error,source=source,windows=windows,
                           flood=flood,ad=ad,deadline=deadline,attempt=attempt)
                return
            if ok is True:
                bot.store.audit(cid,mid,uid,reason,"deleted",source,**details)
                bot.mark_removed(cid,[mid])
                bot.store.stat(cid,"deleted")
                bot.store.stat(cid,"guard_retry_ok")
                if ad:
                    bot.ai.unified.after_delete(cid,mid,uid,*ad[:2],"local+"+str(reason),sent=ad[2])
                if source=="ocr":
                    bot.store.stat(cid,"ocr_deleted")
                if flood:
                    key,trigger,received=flood
                    self.submit_candidate(bot,key,trigger,bot.ai.unified.settings(cid),reason,received)
                if windows:
                    bot._process_long_windows(*windows)
            return  # At most one network job per polling iteration.

    def retry(self, bot):
        if self.singles:
            self.retry_single(bot,time.monotonic())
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
