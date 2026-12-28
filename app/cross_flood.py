"""Bounded, metadata-only cross-account duplicate detection, per chat/topic."""
import json
import time
from collections import OrderedDict
from hashlib import sha256
from itertools import islice

from . import similar_ads
from .flood_penalty import CROSS_KEYS, punish_all_participants
from .moderation import normalize
from .points import MEMBER_COMMANDS as POINT_COMMANDS
from .economy_commands import MEMBER_COMMANDS as ECONOMY_COMMANDS

from .i18n import msg as _ui

REASON = _ui("跨账号重复刷屏")
SIMILAR = _ui("相似广告")
MEMBER_COMMANDS = POINT_COMMANDS | ECONOMY_COMMANDS | {"help", "rules", "menu", "start"}


def _metadata(message):
    media = []
    for kind in ("photo", "video", "animation", "document", "sticker", "voice", "audio", "video_note"):
        value = message.get(kind)
        if isinstance(value, list):
            value = value[-1] if value else None
        if isinstance(value, dict) and value.get("file_unique_id"):
            media.append((kind, value["file_unique_id"]))
    buttons = [[(normalize(b.get("text") or ""), b.get("url") or "", b.get("callback_data") or "")
                for b in row if isinstance(b, dict)]
               for row in (message.get("reply_markup") or {}).get("inline_keyboard", [])]
    targets = [(e.get("type"), e.get("offset"), e.get("length"), e.get("url"), (e.get("user") or {}).get("id"))
               for e in message.get("entities", message.get("caption_entities", []))
               if e.get("type") in ("text_link", "text_mention")]
    return media, buttons, targets


def _digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()).digest()


def fingerprint(message, minimum):
    return _exact(normalize(message.get("text") or message.get("caption") or ""), minimum, _metadata(message))


def _exact(text, minimum, metadata):
    media, buttons, targets = metadata
    if not media and len("".join(text.split())) < minimum:
        return None
    # Simultaneous check-ins/raffle joins are legitimate identical messages.
    # Arguments, media, buttons and hidden targets still receive normal checks.
    if (not media and not buttons and not targets and text.startswith("/") and len(text.split()) == 1
            and text.split("@", 1)[0][1:] in MEMBER_COMMANDS):
        return None
    return _digest([text, media, buttons, targets])


class CrossAccountGuard:
    def __init__(self, max_records=20000, max_buckets=5000):
        self.records, self.buckets, self.seen = OrderedDict(), {}, OrderedDict()
        self.signatures, self.active = OrderedDict(), {}
        self.anchors = {}
        self.max_records, self.max_buckets = max_records, max_buckets

    def invalidate(self, cid, mid):
        row = self.records.pop((cid, mid), None)
        if row:
            for name in ("key", "similar"):
                if name in row:
                    self._detach(row, name)

    def _detach(self, row, name):
        key = row.pop(name)
        bucket = self.buckets[key]
        del bucket[row["mid"]]
        if not bucket:
            del self.buckets[key]
            self.active.pop(key, None)
            if name == "similar":
                group = self.anchors[key[:-1]]
                del group[key[-1]]
                if not group:
                    del self.anchors[key[:-1]]
        if "key" not in row and "similar" not in row:
            self.records.pop((row["cid"], row["mid"]), None)

    def _similar_key(self, scope, candidate, threshold, now, window):
        hard, digest, sketch = candidate
        prefix = (*scope, _digest(hard))
        group = self.anchors.setdefault(prefix, OrderedDict())
        # Use fixed representatives and stable creation order. Recency of the
        # last match must not split a recurring variant between two anchors.
        if digest not in group and sketch is not None:
            for other in reversed(list(islice(reversed(group), 8))):
                newest = next(reversed(self.buckets[(*prefix, other)].values()))
                if now - newest["time"] <= window and similar_ads.close_enough(group[other], sketch, threshold):
                    digest = other
                    break
        group.setdefault(digest, sketch)
        return (*prefix, digest)

    def _add(self, row, name, key, window):
        row[name] = key
        bucket = self.buckets.setdefault(key, OrderedDict())
        bucket[row["mid"]] = row
        now = row["time"]
        while len(bucket) > 100 or now - next(iter(bucket.values()))["time"] > window:
            self._detach(next(iter(bucket.values())), name)

    def _event(self, row, name, window, settings):
        key = row.get(name)
        if key is None:
            return None
        bucket = self.buckets[key]
        active = key in self.active and self.active[key][0] > row["time"]
        if active or (len(bucket) >= settings["cross_flood_limit"]
                      and len({r["uid"] for r in bucket.values()}) >= settings["cross_flood_users"]):
            rows = list(bucket.values())
            if active:
                # A failed trigger can leave earlier, individually deleted
                # evidence waiting for the first successful cleanup.
                handled = self.active[key][1]
                punish_all = punish_all_participants(settings)
                rows = [r for r in rows if not r["processed"] or (
                    punish_all and r["uid"] not in handled
                    and (r.get("confirmed") or r.get("handled")))]
            return {"key": key, "rows": rows, "active": active,
                    "window": window, "match_kind": SIMILAR if name == "similar" else ""}

    def clear(self, cid):
        for chat, mid in list(self.records):
            if chat == cid:
                self.invalidate(chat, mid)
        # Seen IDs remain to reject replayed messages after changing settings.

    def mark_processed(self, cid, mid, *, handled=False):
        row = self.records.get((cid, mid))
        if row:
            row["processed"] = True
            if handled:
                row["handled"] = True

    def note_deletion(self, cid, mid, *, handled):
        """Only individually confirmed text deletions can support a penalty."""
        row = self.records.get((cid, mid))
        if row:
            row["confirmed"] = True
            row["handled"] = handled

    def activate(self, event, window, now=None):
        until = (time.monotonic() if now is None else now) + window
        key = event["key"]
        handled = self.active[key][1] if event["active"] else set()
        event["handled"] = handled
        self.active[key] = (until, handled)

    def merge_penalties(self, primary, secondary):
        """Overlapping exact and similar detections share one action per author."""
        handled = primary["handled"]
        if handled is secondary["handled"]:
            return
        for uid in secondary["handled"]:
            self.claim_author(primary, uid)
        key = secondary["key"]
        self.active[key] = (self.active[key][0], handled)

    @staticmethod
    def claim_author(event, uid):
        # An indefinitely active campaign must not grow an unbounded user list.
        # Keep deleting after saturation, without risking duplicate penalties.
        handled = event["handled"]
        if uid in handled or len(handled) >= 1000:
            return False
        handled.add(uid)
        return True

    def check(self, message, settings, *, is_edit=False, now=None):
        now = time.monotonic() if now is None else now
        cid, mid = message["chat"]["id"], message.get("message_id")
        signature = tuple(settings[k] for k in CROSS_KEYS) + (settings.get("cleanup_epoch", 0),)
        if self.signatures.get(cid) != signature:
            self.clear(cid)
            self.signatures[cid] = signature
        self.signatures.move_to_end(cid)
        while len(self.signatures) > self.max_buckets:
            old_cid, _ = self.signatures.popitem(last=False)
            self.clear(old_cid)
        if is_edit:
            self.invalidate(cid, mid)
            return None
        while self.records and now-next(iter(self.records.values()))["time"] > 300:
            old_cid, old_mid = next(iter(self.records))
            self.invalidate(old_cid, old_mid)
        while self.seen and (len(self.seen) > self.max_records or now-next(iter(self.seen.values())) > 300):
            self.seen.popitem(last=False)
        if not settings["anti_flood"] or settings["cross_flood_mode"] == "off" or not mid or (cid, mid) in self.seen:
            return None
        self.seen[cid, mid] = now
        text = normalize(message.get("text") or message.get("caption") or "")
        metadata = _metadata(message)
        digest = _exact(text, settings["cross_flood_min_chars"], metadata)
        candidate = (similar_ads.candidate(message, text, settings["cross_sim_min_chars"], metadata)
                     if settings["cross_match"] == "similar" else None)
        if digest is None and candidate is None:
            return None
        scope = (cid, message.get("message_thread_id", 0))
        row = {"cid": cid, "mid": mid, "uid": message["from"]["id"], "time": now, "processed": False}
        self.records[cid, mid] = row
        if digest is not None:
            self._add(row, "key", (*scope, digest), settings["cross_flood_window"])
        if candidate:
            window = settings["cross_sim_window"]
            key = self._similar_key(scope, candidate, settings["cross_similarity"], now, window)
            self._add(row, "similar", key, window)
        while len(self.records) > self.max_records or len(self.buckets) > self.max_buckets:
            old_cid, old_mid = next(iter(self.records))
            self.invalidate(old_cid, old_mid)
        exact = self._event(row, "key", settings["cross_flood_window"], settings)
        similar = self._event(row, "similar", settings["cross_sim_window"], settings)
        if similar and exact:
            # Custom windows can overlap without either set containing the other.
            similar["exact"] = exact
        return similar or exact
