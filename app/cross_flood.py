"""Bounded, metadata-only cross-account duplicate detection, per chat/topic."""
import json
import time
from collections import OrderedDict
from hashlib import sha256
from itertools import islice

from . import ad_copy, ad_templates, posters, similar_ads
from .ai_guard.rules import prepare
from .flood_penalty import COPY_RULES, CROSS_KEYS, punish_all_participants
from .moderation import normalize, delivery_age
from .points import MEMBER_COMMANDS as POINT_COMMANDS
from .economy_commands import MEMBER_COMMANDS as ECONOMY_COMMANDS

from .i18n import msg as _ui

REASON = _ui("跨账号重复刷屏")
SIMILAR = _ui("相似广告")
COORDINATED = _ui("协同广告")
TEMPLATE = _ui("广告模板识别")
POSTER = _ui("图片广告模板识别")
IMAGE_COPY = _ui("图片广告文案识别")
MIXED = _ui("跨媒体广告识别")
MEDIA_RULES = {"img": POSTER, "copy": IMAGE_COPY, "mixed": MIXED}
MEDIA_KINDS = tuple(MEDIA_RULES.values())
AD_KINDS = (COORDINATED, TEMPLATE, *MEDIA_KINDS)
MATCH_KINDS = {"similar": SIMILAR, "ad": COORDINATED, "tpl": TEMPLATE, **MEDIA_RULES, "key": ""}
KIND_LABELS = {value: value for value in MATCH_KINDS.values() if value}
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


def qualifies(rows, limits):
    users, total, condition = limits
    return (len(rows) >= total and len({r["uid"] for r in rows}) >= users
            and (condition != "mixed" or len({r["is_image"] for r in rows}) == 2)
            and (condition != "tpl" or len({r["destination"] for r in rows}) >= 2))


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
        self.poster_jobs = OrderedDict()
        self.anchors = {}
        self.max_records, self.max_buckets = max_records, max_buckets

    def invalidate(self, cid, mid):
        self.poster_jobs.pop((cid, mid), None)
        row = self.records.pop((cid, mid), None)
        if row:
            for name in MATCH_KINDS:
                if name in row:
                    self._detach(row, name)

    def _detach(self, row, name):
        key = row.pop(name)
        bucket = self.buckets[key]
        del bucket[row["mid"]]
        if not bucket:
            del self.buckets[key]
            self.active.pop(key, None)
            if name != "key":
                group = self.anchors[key[:-1]]
                del group[key[-1]]
                if not group:
                    del self.anchors[key[:-1]]
        if not any(k in row for k in MATCH_KINDS):
            self.records.pop((row["cid"], row["mid"]), None)

    def _similar_key(self, scope, candidate, threshold, now, window, compare=similar_ads.close_enough):
        hard, digest, sketch, _ = candidate
        prefix = (*scope, _digest(hard))
        group = self.anchors.setdefault(prefix, OrderedDict())
        # Use fixed representatives and stable creation order. Recency of the
        # last match must not split a recurring variant between two anchors.
        if digest not in group and sketch is not None:
            for other in reversed(list(islice(reversed(group), 8))):
                newest = next(reversed(self.buckets[(*prefix, other)].values()))
                if now - newest["time"] <= window and compare(group[other], sketch, threshold):
                    digest = other
                    break
        group.setdefault(digest, sketch)
        return (*prefix, digest)

    def _add(self, row, name, key, window, now):
        row[name] = key
        bucket = self.buckets.setdefault(key, OrderedDict())
        bucket[row["mid"]] = row
        while len(bucket) > 100 or now - next(iter(bucket.values()))["time"] > window:
            self._detach(next(iter(bucket.values())), name)

    def _event(self, row, name, window, settings, now):
        key = row.get(name)
        if key is None:
            return None
        rows = [r for r in self.buckets[key].values() if now-r["time"] <= window]
        active = key in self.active and self.active[key][0] > now
        established = active and not self.active[key][2].get("requires_threshold")
        prefix = "cross_" + name if name in ("ad", "tpl", *MEDIA_RULES) else "cross_flood"
        limits = settings[prefix + "_users"], settings[prefix + "_limit"], name
        # Keep the original evidence for text/image balance and revalidate on retries.
        if (established and name not in COPY_RULES) or qualifies(rows, limits):
            if established and name not in COPY_RULES:
                # A failed trigger can leave earlier, individually deleted
                # evidence waiting for the first successful cleanup.
                handled = self.active[key][1]
                punish_all = punish_all_participants(settings)
                rows = [r for r in rows if not r["processed"] or (
                    punish_all and r["uid"] not in handled
                    and (r.get("confirmed") or r.get("handled")))]
            return {"key": key, "rows": rows, "active": active, "established": established,
                    "window": window, "match_kind": MATCH_KINDS[name], "limits": limits}

    def clear(self, cid):
        for chat, mid in list(self.poster_jobs):
            if chat == cid:
                self.poster_jobs.pop((chat, mid))
        for chat, mid in list(self.records):
            if chat == cid:
                self.invalidate(chat, mid)
        # Seen IDs remain to reject replayed messages after changing settings.

    def mark_processed(self, cid, mid, *, handled=False):
        self.poster_jobs.pop((cid, mid), None)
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
        until = (event["rows"][-1]["time"] if now is None else now) + window
        key = event["key"]
        handled, state = self.active[key][1:] if event["active"] else (set(), {})
        event.update(handled=handled, state=state)
        self.active[key] = (until, handled, state)

    def merge_penalties(self, primary, secondary):
        """Overlapping detections share one action per author."""
        if not primary["state"] and secondary["state"]:
            primary["handled"], primary["state"] = secondary["handled"], secondary["state"]
            key = primary["key"]
            self.active[key] = (self.active[key][0], primary["handled"], primary["state"])
        handled = primary["handled"]
        if handled is secondary["handled"]:
            return
        for uid in secondary["handled"]:
            self.claim_author(primary, uid)
        key = secondary["key"]
        self.active[key] = (self.active[key][0], handled, primary["state"])

    @staticmethod
    def claim_author(event, uid):
        # An indefinitely active campaign must not grow an unbounded user list.
        # Keep deleting after saturation, without risking duplicate penalties.
        handled = event["handled"]
        if uid in handled or len(handled) >= 1000:
            return False
        handled.add(uid)
        return True

    def poster_live(self, item, s, rule=None):
        job = item.get("poster_job")
        return bool(job and self.poster_jobs.get((item["cid"], item["mid"])) is job
                    and job["epoch"] == s.get("cross_epoch", 0)
                    and any((rule is None or name == rule)
                            and time.monotonic()-job["time"] <= s[f"cross_{name}_window"]
                            for name in job["rules"]))

    def _add_copy(self, row, thread, name, candidate, s, now):
        window = s[f"cross_{name}_window"]
        key = self._similar_key((row["cid"], thread, name.encode()), candidate,
                                s[f"cross_{name}_similarity"], now, window, ad_copy.similar_copy)
        self._add(row, name, key, window, now)
        event = self._event(row, name, window, s, now)
        if event:
            event["rule"] = name
        return event

    def copy_events(self, item, settings):
        cid, mid = item["cid"], item["mid"]
        now = time.monotonic()
        events = []
        for name, candidate in item.get("copy_candidates", {}).items():
            if not self.poster_live(item, settings, name):
                continue
            job = item["poster_job"]
            row = self.records.setdefault((cid, mid), {
                "cid":cid, "mid":mid, "uid":item["uid"], "time":job["time"],
                "edited":job["edited"], "processed":False})
            if name in row or row["processed"]:
                continue
            row.update(poster_fp=item["fingerprint"], poster_original=item["version"], is_image=True)
            event = self._add_copy(row, item["thread"], name, candidate, settings, now)
            if event:
                events.append(event)
        while len(self.records)>self.max_records or len(self.buckets)>self.max_buckets:
            self.invalidate(*next(iter(self.records)))
        return events

    def poster_event(self, item, candidate, s):
        """Enrol once, by original arrival time, never by download or model completion time."""
        if not self.poster_live(item, s, "img"):
            return None
        cid, mid = item["cid"], item["mid"]
        job = self.poster_jobs.pop((cid, mid))
        row = self.records.get((cid, mid))
        if row is not None and (row["processed"] or "img" in row):
            return None
        now = time.monotonic()
        window = s["cross_img_window"]
        prefix = (cid, item["thread"], b"img", candidate["hard"])
        group = self.anchors.setdefault(prefix, OrderedDict())
        # A stable representative avoids chaining many tiny changes into an unrelated image.
        for digest in islice(reversed(group), 16):
            other = group[digest]
            bucket = self.buckets[(*prefix, digest)]
            if not any(now-r["time"] <= window for r in bucket.values()):
                continue
            if (candidate["digest"] == other["digest"] or similar_ads.close_enough(
                    candidate["sketch"], other["sketch"], 90)) and posters.matches(
                        candidate["visual"], other["visual"], s):
                break
        else:
            digest = _digest([candidate["digest"].hex(), item["image_hash"]])
            group[digest] = candidate
        if row is None:
            row = {"cid":cid, "mid":mid, "uid":item["uid"], "time":job["time"],
                   "edited":job["edited"], "processed":False}
            self.records[cid, mid] = row
        row.update(poster_fp=item["fingerprint"], poster_original=item["version"], is_image=True)
        key=(*prefix,digest)
        self._add(row,"img",key,window,now)
        while len(self.records)>self.max_records or len(self.buckets)>self.max_buckets:
            self.invalidate(*next(iter(self.records)))
        event = self._event(row, "img", window, s, now)
        if event:
            event["rule"] = "img"
            event["rows"] = sorted((r for r in event["rows"] if not r.get("poster_seen")),
                                   key=lambda r: (r["time"], r["mid"]))
            # An administrator's correction should also cover fresh QR variants of the same copy.
            event["poster_copy"] = (*prefix, candidate["digest"])
            event["poster_info"] = {k:candidate[k] for k in ("ocr","qr","strong")}
        return event

    def check(self, message, settings, *, is_edit=False, now=None, media_events=None):
        now = time.monotonic() if now is None else now
        cid, mid = message["chat"]["id"], message.get("message_id")
        signature = tuple(settings[k] for k in CROSS_KEYS) + (settings.get("cleanup_epoch", 0), settings.get("cross_epoch", 0))
        if self.signatures.get(cid) != signature:
            self.clear(cid)
            self.signatures[cid] = signature
        self.signatures.move_to_end(cid)
        while len(self.signatures) > self.max_buckets:
            old_cid, _ = self.signatures.popitem(last=False)
            self.clear(old_cid)
        if is_edit:
            self.invalidate(cid, mid)
            self.seen.pop((cid,mid),None)
            self.seen[cid,mid] = now
        while self.records and now-next(iter(self.records.values()))["time"] > 300:
            old_cid, old_mid = next(iter(self.records))
            self.invalidate(old_cid, old_mid)
        while self.seen and (len(self.seen) > self.max_records or now-next(iter(self.seen.values())) > 300):
            self.seen.popitem(last=False)
        if (not settings["anti_flood"] or settings["cross_flood_mode"] == "off"
                or not (settings["cross_regular_enabled"] or settings["cross_ad_enabled"])
                or is_edit and not settings["cross_edits"]
                or not mid or (not is_edit and (cid, mid) in self.seen)):
            return None
        self.seen[cid, mid] = now
        text = normalize(message.get("text") or message.get("caption") or "")
        age = delivery_age(message, is_edit)
        metadata = _metadata(message)
        rules = tuple(name for name in MEDIA_RULES if settings["cross_ad_enabled"]
                      and settings[f"cross_{name}_enabled"] and age <= settings[f"cross_{name}_window"]
                      and (name != "img" or posters.enabled(settings)))
        if (rules
                and (message.get("photo") or (message.get("document") or {}).get("mime_type")
                     in ("image/jpeg", "image/png", "image/webp"))
                and not message.get("quote") and not message.get("sender_chat")
                and (not message.get("reply_to_message") or
                     message["reply_to_message"].get("message_id") == message.get("message_thread_id"))
                and not any(e.get("type") in ("code", "pre", "blockquote", "expandable_blockquote")
                            for e in message.get("caption_entities", []))):
            self.poster_jobs[cid, mid] = {"time": now-age, "epoch": settings.get("cross_epoch", 0),
                                          "edited": is_edit, "rules": rules}
            while len(self.poster_jobs) > min(256, self.max_records):
                self.poster_jobs.popitem(last=False)
        mixed = None
        if ("mixed" in rules and media_events is not None and message.get("text")
                and not metadata[0] and not message.get("document") and not message.get("photo")):
            mixed = ad_copy.candidate(message, settings, "mixed", buttons=metadata[1])
        template = None
        if (settings["cross_ad_enabled"] and settings["cross_tpl_enabled"]
                and age <= settings["cross_tpl_window"] and len(text) >= settings["cross_tpl_min_chars"]):
            template = ad_templates.candidate(message, settings, metadata)
        # The legacy filters also inspect URL text. A word in a URL must not
        # override the template's separate, stricter check of visible prose.
        protected = similar_ads.protected(message, text, settings)
        if protected and not (template or mixed):
            return None
        regular = settings["cross_regular_enabled"] and not protected
        digest = (_exact(text, settings["cross_flood_min_chars"], metadata)
                  if regular and age <= settings["cross_flood_window"] else None)
        similar = (regular and (settings["cross_match"] == "similar" or is_edit)
                   and age <= settings["cross_sim_window"])
        ad = settings["cross_ad_enabled"] and not protected and age <= settings["cross_ad_window"]
        # Normalize once. Each rule checks the cleaned length and its own window.
        minimums = []
        if similar:
            minimums.append(settings["cross_sim_min_chars"])
        if ad:
            minimums.append(settings["cross_ad_min_chars"])
        candidate = similar_ads.candidate(message, text, min(minimums), metadata) if minimums else None
        length = candidate[3] if candidate else 0
        similar = similar and length >= settings["cross_sim_min_chars"]
        if is_edit and not similar:
            digest = None
        similar = similar and settings["cross_match"] == "similar"
        ad = ad and length >= settings["cross_ad_min_chars"]
        if not (digest or similar or ad or template or mixed):
            return None
        evidence = similar_ads.first_signals(message) if ad or settings["cross_first_mode"] == "smart" else None
        # All contributors, including later copies, need their own strong signals.
        if ad and (evidence is not True or (
                not (settings["cross_code"] and settings["cross_tech"])
                and similar_ads.protected(message, text, settings, strict=True))):
            ad = False
            if not (digest or similar or template or mixed):
                return None
        scope = (cid, message.get("message_thread_id", 0))
        row = {"cid": cid, "mid": mid, "uid": message["from"]["id"], "time": now-age, "processed": False}
        # Store evidence, not content. The AI digest omits hidden paths and
        # some media types, so never use it for those ambiguous candidates.
        if settings["cross_first_mode"] == "smart":
            row["promotion"] = evidence is True or bool(template)
        if ((template or (ad or settings["cross_first_mode"] == "smart") and evidence is not None)
                and text and not metadata[1] and not metadata[2]
                and all(kind == "photo" for kind, _ in metadata[0])):
            row["fingerprint"] = prepare(message, fingerprint_only=True)
        if is_edit:
            row["edited"] = True
        self.records[cid, mid] = row
        if mixed:
            row.update(is_image=False, poster_original=prepare(message, fingerprint_only=True))
            event = self._add_copy(row, scope[1], "mixed", mixed, settings, now)
            if event:
                media_events.append(event)
        if digest is not None:
            self._add(row, "key", (*scope, digest), settings["cross_flood_window"], now)
        if similar:
            window = settings["cross_sim_window"]
            key = self._similar_key(scope, candidate, settings["cross_similarity"], now, window)
            self._add(row, "similar", key, window, now)
        if ad:
            window = settings["cross_ad_window"]
            key = self._similar_key((*scope, b"ad"), candidate, settings["cross_ad_similarity"], now, window)
            self._add(row, "ad", key, window, now)
        if template:
            window = settings["cross_tpl_window"]
            sketch, row["destination"] = template
            key = self._similar_key((*scope, b"tpl"), sketch, settings["cross_tpl_similarity"], now, window)
            self._add(row, "tpl", key, window, now)
        while len(self.records) > self.max_records or len(self.buckets) > self.max_buckets:
            old_cid, old_mid = next(iter(self.records))
            self.invalidate(old_cid, old_mid)
        exact = self._event(row, "key", settings["cross_flood_window"], settings, now)
        similar = self._event(row, "similar", settings["cross_sim_window"], settings, now)
        coordinated = self._event(row, "ad", settings["cross_ad_window"], settings, now)
        rotating = self._event(row, "tpl", settings["cross_tpl_window"], settings, now)
        primary = rotating or coordinated or similar or exact
        for name, other in (("coordinated", coordinated), ("similar", similar), ("exact", exact)):
            if other and other is not primary:
                primary[name] = other
        return primary
