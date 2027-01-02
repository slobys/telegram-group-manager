"""Group-local cross-account events. Only matched, redacted samples survive a restart."""

import json
import re
import time
from collections import OrderedDict

from .ai_guard.rules import prepare, project_text
from .api import TelegramAPIError
from .cross_flood import AD_KINDS, COORDINATED, MATCH_KINDS, MEDIA_KINDS, MEDIA_RULES, REASON, SIMILAR, TEMPLATE, _metadata, qualifies
from .flood_penalty import COPY_RULES
from .flood_penalty import MEMBER_PENALTIES, apply_penalty, cross_settings, punish_all_participants
from . import ad_templates, similar_ads

SCHEMA = """
CREATE TABLE IF NOT EXISTS flood_events(
 id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER NOT NULL, started INTEGER NOT NULL,
 updated INTEGER NOT NULL, kind TEXT NOT NULL, minimum INTEGER NOT NULL, observing INTEGER NOT NULL,
 sample TEXT NOT NULL, decision TEXT NOT NULL DEFAULT '', actor INTEGER, memory_id INTEGER);
CREATE INDEX IF NOT EXISTS flood_by_chat ON flood_events(chat_id,id);
CREATE TABLE IF NOT EXISTS flood_entries(
 event_id INTEGER NOT NULL REFERENCES flood_events(id) ON DELETE CASCADE,
 mid INTEGER NOT NULL, uid INTEGER NOT NULL, outcome TEXT NOT NULL, action TEXT NOT NULL DEFAULT '',
 until_at INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(event_id,mid));
CREATE TABLE IF NOT EXISTS flood_corrections(
 chat_id INTEGER NOT NULL, digest TEXT NOT NULL, expires INTEGER NOT NULL,
 PRIMARY KEY(chat_id,digest));
"""


def _signature(key):
    # Keep the same topic, targets, media and content digest when switching
    # between ordinary similar matching and the stricter coordinated rule.
    parts = key[3:] if key[2] == b"ad" else key[2:]
    if key[2] in (b"mixed", b"copy"):
        # A corrected ad copy cannot re-enter through the other OCR rule.
        parts = (b"copy", *key[3:])
    return ":".join([str(key[1]), *(part.hex() for part in parts)])


class Campaigns:
    def __init__(self, bot):
        self.bot = bot
        self.db = bot.store.db
        self.db.executescript(SCHEMA)
        self.db.execute("UPDATE flood_entries SET outcome='failed' WHERE outcome='pending'")
        self.db.execute("UPDATE flood_entries SET action='failed' WHERE action='pending'")
        self.pending = OrderedDict()
        self.pause = 0
        self.last_prune = 0
        self.prune()

    def prune(self):
        now = int(time.time())
        if now - self.last_prune >= 3600:
            self.last_prune = now
            self.db.execute("DELETE FROM flood_events WHERE updated<?", (now - 30 * 86400,))
            self.db.execute("DELETE FROM flood_corrections WHERE expires<=?", (now,))
            self.db.execute(
                "UPDATE flood_events SET sample='' WHERE started<? AND sample<>''", (now - 86400,)
            )

    def get(self, cid, eid):
        return self.db.execute("SELECT * FROM flood_events WHERE chat_id=? AND id=?", (cid, eid)).fetchone()

    def entries(self, eid):
        return self.db.execute("SELECT * FROM flood_entries WHERE event_id=? ORDER BY mid", (eid,)).fetchall()

    def ad_exempt(self, row):
        repo = self.bot.ai.repo
        cid = row["cid"]
        return repo.has(cid, "user_white", row["uid"]) or any(
            repo.has(cid,"normal_fingerprint",row[k]) for k in ("fingerprint","poster_fp","poster_original","unified_version")
            if row.get(k))

    def first_decision(self, first, rows, mode, *, poster=False):
        if mode != "smart":
            return mode
        if any(r["uid"] == first["uid"] and r["mid"] != first["mid"] and not r.get("edited") for r in rows):
            return "repeat"
        cid, fingerprint = first["cid"], first.get("fingerprint")
        if self.ad_exempt(first):
            return "uncertain"
        if first.get("promotion") or poster and any(k in first for k in MEDIA_RULES):
            return "promotion"
        if (
            fingerprint
            and self.db.execute(
                "SELECT 1 FROM ai_memory WHERE chat_id=? AND fingerprint=? AND active=1 AND actor>0",
                (cid, fingerprint),
            ).fetchone()
        ):
            return "memory"
        return "uncertain"

    def _set_first_decision(self, state, decision):
        state["decision"] = decision
        if decision in ("uncertain", "always"):
            state["protected"] = state["first"]
        else:
            state.pop("protected", None)
        saved = self.get(state["cid"], state["id"])
        if saved and saved["sample"]:
            sample = json.loads(saved["sample"])
            sample["first"] = state["first"]
            sample["decision"] = decision
            self.db.execute(
                "UPDATE flood_events SET sample=? WHERE id=?",
                (json.dumps(sample, ensure_ascii=False), state["id"]),
            )

    def _recheck_first(self, event):
        """A revoked memory, corrected fingerprint or edited copy can only reduce enforcement."""
        state = event["state"]
        if state["decision"] not in ("promotion", "memory", "repeat"):
            return
        if state["decision"] == "repeat" and not state["requires_threshold"]:
            return
        records = self.bot.cross_guard.records
        cid = state["cid"]
        first = records.get((cid, state["first"]))
        if first is None or first.get("edited"):
            return
        live = [r for r in event["rows"] if records.get((cid, r["mid"])) is r]
        if self.first_decision(first, live, "smart",poster=event["match_kind"] in MEDIA_KINDS) == "uncertain":
            self._set_first_decision(state, "uncertain")
            if not first["processed"]:
                self.status(state["id"], [first], "protected")

    def _corrected(self, cid, digests):
        now = int(time.time())
        return any(self.db.execute(
            "SELECT 1 FROM flood_corrections WHERE chat_id=? AND digest=? AND expires>?",
            (cid, digest, now),
        ).fetchone() for digest in digests)

    def media_corrected(self, cid, row):
        return self._corrected(cid, {_signature(row[k]) for k in MEDIA_RULES if k in row})

    def start(self, event, message, settings, observing):
        cid = message["chat"]["id"]
        state = event["state"]
        # A related rule may have been corrected while this window was active.
        # Revalidate even an established campaign before deleting another post.
        if state.get("corrected"):
            return False
        if "media_rules" in event:
            digests = {_signature(key) for key in event.get("media_keys", (event["key"],))}
            if "poster_copy" in event:
                digests.add(_signature(event["poster_copy"]))
            if self._corrected(cid, digests):
                return False
        if not state:
            now = int(time.time())
            # Include media, hidden targets, and the topic. The AI fingerprint alone
            # cannot distinguish textless stickers or different hidden URL paths.
            trigger = next(r for r in event["rows"] if r["mid"] == message["message_id"])
            if "media_rules" not in event:
                digests = {_signature(trigger[k]) for k in MATCH_KINDS if k not in MEDIA_RULES and k in trigger}
                if self._corrected(cid, digests):
                    state["corrected"] = True
                    return False
            # Only a previously received post can be the one copied by others.
            first = min(
                event["rows"],
                key=lambda r: (r["mid"] == message["message_id"], r.get("edited", False), r["mid"]),
            )
            mode = settings["cross_first_mode"]
            decision = self.first_decision(first, event["rows"], mode,poster=event["match_kind"] in MEDIA_KINDS)
            state.update(cid=cid, first=first["mid"], decision=decision)
            if decision in ("always", "uncertain"):
                state["protected"] = first["mid"]
            strong = trigger.get("promotion") if mode == "smart" else similar_ads.first_signals(message)
            # Keep only a digest for ordinary copies. Sample promotional text only.
            if event["match_kind"] in MEDIA_KINDS:
                item = {}  # No raw image, OCR, QR or untrusted URLs in flood history.
            elif "tpl" in trigger:
                item = {"fingerprint": prepare(message, fingerprint_only=True),
                        "text": project_text(ad_templates.sample_body(message, settings, _metadata(message)), 240)}
            else:
                item = prepare(message, 240) if strong or event["match_kind"] == SIMILAR else {}
            text = re.sub(
                r"(?i)(?:\b(?:token|password|secret|key|passwd|api_key)|密码|密钥)\s*[:=]\s*\S+",
                "[redacted]",
                item.get("text", ""),
            )
            text = re.sub(r"(?i)[^\s@]+@[^\s@]+\.[a-z]{2,}|\b\d{6,}\b|\S+\?\S+=\S+", "[redacted]", text)
            sample = json.dumps(
                {
                    "digest": _signature(event["key"]),
                    "digests": sorted(digests),
                    "fingerprint": item.get("fingerprint", ""),
                    "text": text[:240],
                    "first": first["mid"],
                    "mode": mode,
                    "decision": decision,
                    **({"poster":event["poster_info"]} if "poster_info" in event else {}),
                },
                ensure_ascii=False,
            )
            minimum = {SIMILAR: settings["cross_similarity"],
                       **{label: settings[f"cross_{name}_similarity"] for name,label in MEDIA_RULES.items()},
                       TEMPLATE: settings["cross_tpl_similarity"],
                       COORDINATED: settings["cross_ad_similarity"]}.get(event["match_kind"], 100)
            cur = self.db.execute(
                "INSERT INTO flood_events(chat_id,started,updated,kind,minimum,observing,sample) "
                "VALUES(?,?,?,?,?,?,?)",
                (cid, now, now, event["match_kind"], minimum, observing, sample),
            )
            state["id"] = cur.lastrowid
            # Until the first confirmed deletion a later edit or promotion may
            # make the original set too small to qualify, even for a fresh post.
            state["requires_threshold"] = not observing
            self.db.execute(
                "DELETE FROM flood_events WHERE chat_id=? AND id NOT IN "
                "(SELECT id FROM flood_events WHERE chat_id=? ORDER BY id DESC LIMIT 100)",
                (cid, cid),
            )
        eid = state["id"]
        saved = self.get(cid, eid)
        if not saved or saved["decision"] == "normal":
            return False
        if event["match_kind"] in MEDIA_KINDS:
            data = json.loads(saved["sample"])
            previous = data["digests"]
            if self._corrected(cid, set(previous) - digests):
                return False
            # Keep the original aliases bounded even for a continuously active campaign.
            data["digests"] = (previous + sorted(digests.difference(previous)))[:16]
            rules = set(data.get("media", ())).union(event["media_rules"])
            if rules.intersection(COPY_RULES):
                # Only store counts, not OCR content, names, images, or QR data.
                images = sum(bool(r.get("is_image")) for r in event["rows"])
                data.update(media=sorted(rules), images=images, texts=len(event["rows"])-images)
            self.db.execute("UPDATE flood_events SET sample=? WHERE id=?",
                            (json.dumps(data, ensure_ascii=False), eid))
            # Results from a shared download or a vision worker may arrive after
            # a later photo already triggered the cleanup. Never promote these
            # older copies into fresh triggers. Edits have their own ordering.
            mid = message["message_id"]
            trigger = next(r for r in event["rows"] if r["mid"] == mid)
            if not trigger.get("edited"):
                last = state.get("last_trigger", 0)
                event["late_poster"] = event["established"] and mid < last
                state["last_trigger"] = max(mid, last)
        # A wider rule may qualify later and expose the original, innocent
        # message that preceded the promotional copies. Reassess that author
        # before merging the backfill, never transfer the ad's verdict.
        if event["active"] and settings["cross_first_mode"] != "off":
            first = min(event["rows"], key=lambda r: r["mid"])
            if (first["mid"] < state["first"] and (first["mid"] != message["message_id"] or event.get("late_poster"))
                    and not first["processed"] and not first.get("edited")):
                decision = self.first_decision(first, event["rows"], settings["cross_first_mode"],poster=event["match_kind"] in MEDIA_KINDS)
                if decision in ("uncertain", "always") or event.get("late_poster"):
                    state["first"] = first["mid"]
                    self._set_first_decision(state, decision)
        if (
            not observing
            and event["active"]
            and any(r["mid"] == state["first"] and not r["processed"] for r in event["rows"])
        ):
            self._recheck_first(event)
        self.db.execute("UPDATE flood_events SET updated=? WHERE id=?", (int(time.time()), eid))
        entries = []
        for r in event["rows"]:
            outcome = (
                "deleted"
                if r.get("confirmed")
                else "external"
                if r["processed"]
                else "protected"
                if state.get("protected") == r["mid"]
                else "observed"
                if observing
                else "failed"
            )
            entries.append((eid, r["mid"], r["uid"], outcome))
        self.db.executemany(
            "INSERT OR IGNORE INTO flood_entries(event_id,mid,uid,outcome) VALUES(?,?,?,?)", entries
        )
        self.db.execute(
            "DELETE FROM flood_entries WHERE event_id=? AND mid NOT IN "
            "(SELECT mid FROM flood_entries WHERE event_id=? ORDER BY mid DESC LIMIT 1000)",
            (eid, eid),
        )
        return True

    def status(self, eid, rows, outcome):
        self.db.executemany(
            "UPDATE flood_entries SET outcome=? WHERE event_id=? AND mid=?",
            [(outcome, eid, r["mid"]) for r in rows],
        )

    def member(self, cid, uid):
        try:
            user = self.bot.api.call("getChatMember", chat_id=cid, user_id=uid)
        except TelegramAPIError:
            return None
        if (
            uid != self.bot.bot_id
            and isinstance(user, dict)
            and user.get("status") in ("member", "restricted", "left", "kicked")
            and not (user.get("user") or {}).get("is_bot")
        ):
            return user

    def _schedule(self, event, job, rows, settings, error=None, *, attempt=0, defer=False):
        eid = event["state"]["id"]
        code = getattr(error, "error_code", None)
        wait = getattr(error, "retry_after", 0)
        delay = 0 if defer else max(2 ** (attempt + 1), wait if isinstance(wait, (float, int)) else 0)
        now = time.monotonic()
        if code == 429:
            self.pause = max(self.pause, now + delay)
        due = max(now + delay, self.pause)
        key = (eid, job, tuple(r["mid"] for r in rows))
        if key in self.pending:
            return
        if (
            attempt >= 2
            or len(self.pending) >= 256
            or due > rows[-1]["time"] + event["window"] + 60
            or code is not None
            and code != 429
            and code < 500
        ):
            self.failed(event, job, rows)
            return
        self.pending[key] = (
            due,
            event,
            job,
            rows,
            settings.get("cross_epoch", 0),
            attempt if defer else attempt + 1,
        )
        if job in ("penalty", "deferred"):
            self.action(eid, rows[0]["mid"], "pending")
        else:
            self.status(eid, rows, "pending")

    def failed(self, event, job, rows):
        eid, cid = event["state"]["id"], event["key"][0]
        if job in ("penalty", "deferred"):
            self.action(eid, rows[0]["mid"], "failed")
        else:
            self.status(eid, rows, "failed")
        if not event["state"].get("notified"):
            event["state"]["notified"] = True
            from .flood_ui import FAILED

            self.bot.log(cid, FAILED + f" #{eid}")

    def _delete(self, event, job, rows, settings, attempt=0):
        cid, eid = event["key"][0], event["state"]["id"]
        if time.monotonic() < self.pause:
            self._schedule(event, job, rows, settings, attempt=attempt, defer=True)
            return False
        ids = [r["mid"] for r in rows]
        method = "deleteMessages" if job == "batch" else "deleteMessage"
        params = {"message_ids": ids} if job == "batch" else {"message_id": ids[0]}
        try:
            ok = self.bot.api.safe(method, chat_id=cid, **params) is True
            error = None if ok else getattr(self.bot.api, "last_error", None)
        except TelegramAPIError as exc:
            ok, error = False, exc
        outcome = ("cleared" if job == "batch" else "deleted") if ok else "failed"
        for r in rows:
            self.bot.store.audit(cid, r["mid"], r["uid"], REASON, outcome, match_kind=event["match_kind"])
        if not ok:
            self._schedule(event, job, rows, settings, error, attempt=attempt)
            return False
        self.status(eid, rows, outcome)
        if job == "trigger":
            event["state"]["requires_threshold"] = False
            event["confirmed_trigger"] = ids[0]
        self.bot.mark_removed(cid, ids)
        self.bot.store.stat(cid, "cross_cleanup_requested" if job == "batch" else "deleted", len(rows))
        return True

    def action(self, eid, mid, value, until=0):
        self.db.execute(
            "UPDATE flood_entries SET action=?,until_at=? WHERE event_id=? AND mid=?",
            (value, until, eid, mid),
        )

    def penalize(self, event, row, settings, rights, attempt=0):
        cid, eid = event["key"][0], event["state"]["id"]
        uid, mid = row["uid"], row["mid"]
        if settings.get("unified"):
            # Only individual successes can enter the ladder. Ordinary copy
            # waves and bulk requests never establish ad intent by themselves.
            # Image rows can be created asynchronously after their message has left the handler.
            version = row.get("unified_version") or row.get("poster_original")
            topic = row.get("unified_thread", event["key"][1])
            if (not row.get("edited") and not row.get("handled") and version
                    and (row.get("unified_ad") or row.get("promotion") or (
                        row["mid"] not in event["ordinary_ids"] and event["match_kind"] in AD_KINDS))
                    and self.bot.cross_guard.claim_author(event, uid)):
                if self.bot.ai.unified.after_delete(cid, mid, uid, version,
                        topic, "campaign", wave="campaign:"+str(eid),
                        sent=row.get("unified_sent") if event.get("confirmed_trigger")==mid else None):
                    self.action(eid, mid, "unified")
            return
        if row.get("edited") or settings["flood_penalty"] not in MEMBER_PENALTIES:
            return
        if not attempt and uid in event["handled"]:
            if (eid, "penalty", (mid,)) not in self.pending:
                self.cancel(eid, "deferred", [row])
            return
        if time.monotonic() < self.pause:
            self._schedule(
                event, "penalty" if attempt else "deferred", [row], settings, attempt=attempt, defer=True
            )
            return
        if not attempt and not self.bot.cross_guard.claim_author(event, uid):
            self.cancel(eid, "deferred", [row])
            return
        if "allowed" not in rights:
            rights["allowed"] = self.bot.is_supergroup(cid) and self.bot.bot_can(cid, "can_restrict_members")
        wave = {"allowed": rights["allowed"], "retrying": bool(attempt)}
        try:
            result = apply_penalty(self.bot, cid, uid, mid, settings, wave=wave)
        except TelegramAPIError as exc:
            wave["error"] = exc
            from .flood_ui import REVIEW

            result = REVIEW
        if result is None:
            self.cancel(eid, "deferred", [row])
            return
        self.bot.store.audit_penalty(cid, mid, uid, settings["flood_penalty"], result)
        self.bot.cross_guard.note_deletion(cid, mid, handled=True)
        if getattr(wave.get("error"), "error_code", None) == 429:
            self._schedule(event, "penalty", [row], settings, wave["error"], attempt=attempt)
            return
        self.action(eid, mid, wave.get("action", "failed"), wave.get("owned_until", 0))
        if not wave.get("action"):
            self.failed(event, "penalty", [row])

    def process(self, event, current, settings):
        """The trigger must have a confirmed deletion before any backfill."""
        if event.get("late_poster"):
            self.finish(event, None, settings)
            return False
        trigger = next(r for r in event["rows"] if r["mid"] == current["message_id"])
        if event["state"].get("protected") == trigger["mid"]:
            return False
        if not self._delete(event, "trigger", [trigger], settings):
            return False
        self.finish(event, trigger, settings)
        return True

    def finish(self, event, trigger, settings):
        everyone = (punish_all_participants(settings) or settings.get("unified")
                    and settings["cross_penalty_scope"] == "all") and not (trigger and trigger.get("edited"))
        cid = event["key"][0]
        state = event["state"]
        # Only a successfully deleted fresh copy by the same author can revoke
        # a decision already made. A failed/edited trigger never removes protection.
        if (
            trigger
            and not trigger.get("edited")
            and settings["cross_first_mode"] == "smart"
            and "protected" in state
        ):
            original = self.bot.cross_guard.records.get((cid, state["protected"]))
            if (
                original
                and not original.get("edited")
                and original["uid"] == trigger["uid"]
                and any(r is original for r in event["rows"])
                and not original["processed"]
            ):
                self._set_first_decision(state, "repeat")
        confirmed = {}
        # Keep the long-poll loop responsive even at the maximum threshold.
        # Reserve a small slice for the trigger and first authors, then yield.
        deferred = []
        if trigger and not trigger.get("edited"):
            confirmed[trigger["uid"]] = trigger
        for row in event["rows"]:
            if row.get("handled"):
                self.bot.cross_guard.claim_author(event, row["uid"])
            elif (
                everyone
                and settings.get("unified_history",True)
                and row.get("confirmed")
                and not row.get("edited")
                and row["mid"] != event["state"].get("protected")
            ):
                confirmed.setdefault(row["uid"], row)
        batch, people = [], {}
        for row in event["rows"]:
            if settings.get("unified") and not settings["unified_history"]:
                continue
            if (
                row["processed"]
                or row["mid"] == event["state"].get("protected")
                or self.bot.cross_guard.records.get((cid, row["mid"])) is not row
            ):
                continue
            uid = row["uid"]
            if everyone and uid not in people and len(people) >= 5:
                deferred.append(row)
                continue
            if uid not in people:
                people[uid] = self.member(cid, uid)
            person = people[uid]
            if not person:
                self.status(event["state"]["id"], [row], "cancelled")
                continue
            if (
                everyone
                and uid not in confirmed
                and uid not in event["handled"]
                and not row.get("edited")
                and person["status"] in ("member", "restricted")
                and person.get("is_member") is not False
            ):
                if self._delete(event, "single", [row], settings):
                    confirmed[uid] = row
            else:
                batch.append(row)
        for i in range(0, len(batch), 100):
            self._delete(event, "batch", batch[i : i + 100], settings)
        if deferred:
            self._schedule(event, "rest", deferred, settings, defer=True)
        # Both the first attempt and a successful trigger retry pass here.
        # A row shared with the ordinary guard omits 'edited' for new messages.
        if (trigger and not trigger.get("edited") and settings["flood_penalty"] == "delete"
                and settings["auto_mute_enabled"] and self.bot.cross_guard.claim_author(event, trigger["uid"])):
            uid = trigger["uid"]
            trigger["handled"] = True
            self.bot._cumulative_mute(cid, uid, trigger["mid"], REASON, settings, event["people"][uid])
        rights = {}
        for index, row in enumerate(confirmed.values()):
            if index >= 6:
                self._schedule(event, "deferred", [row], settings, defer=True)
            else:
                self.penalize(event, row, settings, rights)

    def ready(self):
        now = time.monotonic()
        return now >= self.pause and any(job[0] <= now for job in self.pending.values())

    def retry(self):
        self.prune()
        now = time.monotonic()
        if now < self.pause:
            return
        for key, (due, event, job, rows, epoch, attempt) in list(self.pending.items()):
            if due > now:
                continue
            del self.pending[key]
            cid, eid = event["key"][0], event["state"]["id"]
            if not self.bot.access.allowed(cid):
                continue
            settings = cross_settings(self.bot.ai.unified.settings(cid))
            saved = self.get(cid, eid)
            if (
                not saved
                or saved["decision"] == "normal"
                or ("media_rules" in event and self._corrected(cid, json.loads(saved["sample"])["digests"]))
                or epoch != settings.get("cross_epoch", 0)
                or settings["observe_only"]
                or not settings["anti_flood"]
                or settings["cross_flood_mode"] != "enforce"
                or now > rows[-1]["time"] + event["window"] + 60
            ):
                self.cancel(eid, job, rows)
                continue
            self._recheck_first(event)
            live = [
                r
                for r in rows
                if self.bot.cross_guard.records.get((cid, r["mid"])) is r
                and r["mid"] != event["state"].get("protected")
                and (r["mid"] in event["ordinary_ids"] and not settings.get("unified") or not self.ad_exempt(r))
                and (job in ("penalty", "deferred") or not r["processed"])
            ]
            self.cancel(eid, job, [r for r in rows if r not in live])
            if not live:
                continue
            if job in ("penalty", "deferred"):
                self.penalize(event, live[0], settings, {}, attempt)
                return
            if job == "rest":
                if self.bot.bot_can(cid, "can_delete_messages"):
                    self.finish({**event, "rows": live}, None, settings)
                else:
                    self.failed(event, job, live)
                return
            people = {uid: self.member(cid, uid) for uid in {r["uid"] for r in live}}
            valid = [r for r in live if people[r["uid"]]]
            self.cancel(eid, job, [r for r in live if not people[r["uid"]]])
            if not valid:
                continue
            if not self.bot.bot_can(cid, "can_delete_messages"):
                self.failed(event, job, valid)
                return
            if job == "trigger":
                # A retry must still meet at least one original threshold.
                # Never borrow accounts or rows from a different time window.
                guard = self.bot.cross_guard
                eligible, ordinary_ids = set(), set()
                for bucket, limits, evidence, established, coordinated in event["evidence"]:
                    current = []
                    for row in evidence:
                        if guard.records.get((cid, row["mid"])) is not row:
                            continue
                        if (coordinated or settings.get("unified")) and self.ad_exempt(row):
                            continue
                        uid = row["uid"]
                        if uid not in people:
                            people[uid] = self.member(cid, uid)
                        if people[uid]:
                            current.append(row)
                    if ((established and limits[2] not in COPY_RULES or qualifies(current, limits))
                            and any(r is valid[0] for r in current)):
                        eligible.update(r["mid"] for r in current)
                        if not coordinated:
                            ordinary_ids.update(r["mid"] for r in current)
                    elif (bucket in guard.active and guard.active[bucket][2] is event["state"]
                          and event["state"].get("requires_threshold")):
                        del guard.active[bucket]
                if valid[0]["mid"] not in eligible:
                    self.cancel(eid, job, valid)
                    continue
                event = {**event, "ordinary_ids": ordinary_ids, "people": people,
                         "rows": [r for r in event["rows"] if r["mid"] in eligible]}
                self._recheck_first(event)
            if self._delete(event, job, valid, settings, attempt):
                if job == "trigger":
                    self.finish(event, valid[0], settings)
                elif job == "single":
                    self.penalize(event, valid[0], settings, {})
            return

    def cancel(self, eid, job, rows):
        column = "action" if job in ("penalty", "deferred") else "outcome"
        self.db.executemany(
            f"UPDATE flood_entries SET {column}='cancelled' WHERE event_id=? AND mid=? AND {column}='pending'",
            [(eid, r["mid"]) for r in rows],
        )

    def snapshot(self, cid, eid):
        event = self.get(cid, eid)
        if not event:
            return None
        return (event["decision"], event["sample"], tuple(tuple(row) for row in self.entries(eid)))

    def decide(self, cid, eid, actor, label):
        event = self.get(cid, eid)
        if (
            not event
            or label not in ("ad", "normal")
            or event["decision"] == "normal"
            or event["decision"] == label
        ):
            return False
        sample = json.loads(event["sample"] or "{}")
        now = int(time.time())
        if label == "ad" and (not sample.get("text") or now - event["started"] >= 86400):
            return False
        with self.bot.ai.repo.transaction():
            memory_id = None
            if label == "ad":
                # Negative case IDs belong to cross-account reviews, never to AI cases.
                self.db.execute(
                    """INSERT INTO ai_memory(chat_id,case_id,fingerprint,text,domains,
                    image_hash,perceptual,actor,created_at) VALUES(?,?,?,?,'[]','','',?,?)
                    ON CONFLICT(chat_id,fingerprint) DO UPDATE SET active=1,actor=excluded.actor,
                    case_id=excluded.case_id, text=excluded.text,domains='[]',image_hash='',perceptual='',image_id_hash='',
                    urls='[]',created_at=excluded.created_at
                    WHERE ai_memory.active=0""",
                    (cid, -eid, sample["fingerprint"], sample["text"], actor, now),
                )
                owned = self.db.execute(
                    "SELECT id FROM ai_memory WHERE chat_id=? AND case_id=?", (cid, -eid)
                ).fetchone()
                if owned:
                    memory_id = owned[0]
            elif sample.get("digest") and now - event["started"] < 86400:
                self.db.executemany(
                    "INSERT OR REPLACE INTO flood_corrections VALUES(?,?,?)",
                    [(cid, d, now + 86400) for d in sample.get("digests", [sample["digest"]])],
                )
            if label == "normal":
                for entry in self.entries(eid):
                    self.bot.group_ads.discard(cid, entry["mid"])
            if label == "normal" and event["memory_id"]:
                self.db.execute(
                    "UPDATE ai_memory SET active=0 WHERE chat_id=? AND id=? AND case_id=?",
                    (cid, event["memory_id"], -eid),
                )
            self.db.execute(
                "UPDATE flood_events SET decision=?,actor=?,memory_id=? WHERE id=? AND chat_id=?",
                (label, actor, memory_id, eid, cid),
            )
            self.db.execute("DELETE FROM ai_cache WHERE chat_id=?", (cid,))
        if label == "normal":
            for key, (_, _, job, rows, _, _) in list(self.pending.items()):
                if key[0] == eid:
                    del self.pending[key]
                    self.cancel(eid, job, rows)
        return True

    def release(self, cid, eid):
        """Undo only verified mutes of previously unrestricted members."""
        from .service import RESTRICTED

        if (
            not self.get(cid, eid)
            or any(key[0] == eid for key in self.pending)
            or not self.bot.bot_can(cid, "can_restrict_members")
        ):
            return 0, 0
        group = self.bot.api.safe("getChat", chat_id=cid)
        defaults = group.get("permissions") if isinstance(group, dict) else None
        if not isinstance(defaults, dict) or not defaults:
            return 0, 0
        permissions = {k: v for k, v in defaults.items() if k.startswith("can_") and type(v) is bool}
        if "can_send_messages" not in permissions:
            return 0, 0
        done, total = 0, 0
        for row in self.entries(eid):
            if row["action"] != "mute":
                continue
            total += 1
            uid, until = row["uid"], row["until_at"]
            if until <= int(time.time()) or self.bot.store.pending(cid, uid):
                continue
            person = self.member(cid, uid)
            if (
                not person
                or person["status"] != "restricted"
                or person.get("is_member") is False
                or person.get("until_date") != until
                or any(person.get(k) is not False for k in RESTRICTED)
                or any(v is True for k, v in person.items() if k.startswith("can_") and k not in RESTRICTED)
            ):
                continue
            if (
                self.bot.api.safe(
                    "restrictChatMember",
                    chat_id=cid,
                    user_id=uid,
                    permissions=permissions,
                    use_independent_chat_permissions=True,
                    until_date=0,
                )
                is True
            ):
                self.action(eid, row["mid"], "released")
                done += 1
        return done, total
