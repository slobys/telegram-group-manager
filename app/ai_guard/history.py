"""Opt-in local history. Only passed, projected posts may enter a deep review."""
import re
import time
from collections import OrderedDict, deque

from . import deep, proactive, independent, ollama, rules, sweeps, unified

HOURS = (1, 3, 6, 12, 24)
INTERVALS = (0, 1, 2, 3, 6, 12, 24)
TTL = 24 * 3600
CAPACITY = 2000
TOTAL = 20000
MAX_RUNS = 4
COOLDOWN = 1800
_LINK_MASK = re.compile(r"\[link:([^\]]*)\]")


class History(sweeps.Sweeps):
    """Share the sweep worker and validation gates, never its live queue or strikes."""

    # Give the model a second perspective instead of asking a deterministic
    # classifier to repeat its original decision with an identical prompt.
    instructions = sweeps._PROMPT + (
        " Second pass: reconstruct the offer behind each post. Look for indirect sales, "
        "coded prices, disguised recruiting and invitations to visit a profile. "
        "Consider an innocent reading first. Require a clear pitch in this post or "
        "locally counted disruptive copies. Do not infer guilt from a neighboring post."
    )
    budget_percent = 80  # Leave headroom for live work and independent verification.

    def __init__(self, ai):
        super().__init__(ai)
        self.next_prune = self.next_poll = 0
        self.prune()

    def available(self, cid, conf):
        return conf["history_enabled"] and super().available(cid, conf)

    def can_remove(self, cid, conf):
        return (super().can_remove(cid, conf) and conf["decision_mode"] != "conservative"
                and (not unified.active(conf) or conf["unified_history"]))

    def prune(self):
        if time.monotonic() >= self.next_prune:
            self.repo.db.execute("DELETE FROM ai_history WHERE sent<=?", (int(time.time())-TTL,))
            self.next_prune = time.monotonic() + 60

    def invalidate(self, cid, ids=None):
        self.forget(cid, ids)
        if ids is None:
            self.repo.db.execute("DELETE FROM ai_history WHERE chat_id=?", (cid,))
        else:
            self.repo.db.executemany("DELETE FROM ai_history WHERE chat_id=? AND message_id=?",
                                     ((cid, mid) for mid in ids))

    def save(self, row, item, message):
        # No media, reply chains, raw names, credentials or truncated context.
        if (not row or row["protected"] or rules.quoted_or_code(message) or item.get("exact_memory")
                or item.get("media_text") or item.get("unsafe_media") or item.get("low_ocr")):
            return
        sent = message.get("date", item.get("history_date", item["received"]))
        if type(sent) is not int or not 0 <= int(time.time()) - sent < TTL:
            return
        text = row["text"]
        # Only retain masked contacts. Bare paths, hidden destinations and
        # unrecognised targets cannot be safely reconstructed after a restart.
        if item["has_contact"]:
            domains = {d for d in item["targets"] if not d.startswith("@")}
            if (not item["targets"] or domains != set(_LINK_MASK.findall(text))
                    or rules._LINK.search(_LINK_MASK.sub("",text))
                    or any(e.get("type") in ("text_link","text_mention") for _,e in rules._entities(message))
                    or self.trusted(cid=row["cid"],text=text)):
                return
        if (" … " in text or "[private]" in text or "[identifier]" in text
                or ollama.SECRET.search(text) or len(text) > 240):
            return
        if not (row["nickname_hint"] or independent.safe(text) or independent.borderline(text)):
            return
        cid = row["cid"]
        family = None if message.get("reply_to_message") else row.get("family")
        db = self.repo.db
        with self.repo.transaction():
            inserted = db.execute(
                "INSERT OR IGNORE INTO ai_history(chat_id,message_id,user_id,thread,sent,version,"
                "fingerprint,text,hint,nickname_hint,family) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (cid,row["mid"],row["uid"],row["thread"],sent,row["version"],row["fingerprint"],
                 text,row["hint"],row["nickname_hint"],family[-1] if family else None))
            if not inserted.rowcount:
                return
            # Indexed chat window. Global COUNT(*) is an SQLite table count.
            if db.execute("SELECT COUNT(*) FROM ai_history WHERE chat_id=?", (cid,)).fetchone()[0] > CAPACITY:
                db.execute("DELETE FROM ai_history WHERE rowid=(SELECT rowid FROM ai_history "
                           "WHERE chat_id=? ORDER BY sent,message_id LIMIT 1)", (cid,))
            if db.execute("SELECT COUNT(*) FROM ai_history").fetchone()[0] > TOTAL:
                db.execute("DELETE FROM ai_history WHERE rowid=(SELECT rowid FROM ai_history ORDER BY sent LIMIT 1)")

    def trusted(self, cid, text):
        if "[link:" not in text:
            return False
        allowed = self.repo.listed(cid,"domain_white")
        return any(domain == name or domain.endswith("."+name)
                   for domain in _LINK_MASK.findall(text) for name in allowed)

    def current(self, case):
        return (self.retained(case["chat_id"],case["message_id"],case["user_id"],case["version"],case["history_sent"])
                and not self.trusted(case["chat_id"],case["text"]))

    def retained(self, cid, mid, uid, version, sent):
        return (0 <= int(time.time()) - sent < TTL
                and self.repo.db.execute(
                    "SELECT 1 FROM ai_history WHERE chat_id=? AND message_id=? AND user_id=? AND version=? AND sent=?",
                    (cid,mid,uid,version,sent)).fetchone() is not None)

    def valid(self, row):
        return (self.retained(row["cid"],row["mid"],row["uid"],row["version"],row["history_sent"])
                and not self.trusted(row["cid"],row.get("text",""))
                and not self.bot.store.pending(row["cid"],row["uid"])
                and not self.repo.has(row["cid"],"normal_fingerprint",row["version"]) and super().valid(row))

    def counts(self, cid, hours):
        now = int(time.time())
        return self.repo.db.execute(
            "SELECT COUNT(*),COUNT(CASE WHEN sent>? AND checked<=? AND NOT EXISTS (SELECT 1 FROM ai_cases c "
            "WHERE c.chat_id=h.chat_id AND c.message_id=h.message_id AND NOT "
            "(c.source='sweep' AND c.status='cancelled' AND c.version<>h.version)) THEN 1 END) "
            "FROM ai_history h WHERE chat_id=? AND sent>? AND sent<=?",
            (now-hours*3600, now-COOLDOWN, cid, now-TTL, now)).fetchone()

    def timing(self, cid):
        return self.repo.db.execute(
            "SELECT last_at,next_at FROM ai_history_schedule WHERE chat_id=?", (cid,)).fetchone()

    def advance(self, cid, interval, *, stopped=False):
        now = int(time.time())
        self.repo.db.execute(
            "UPDATE ai_history_schedule SET next_at=?,last_at=CASE WHEN ? THEN last_at ELSE ? END WHERE chat_id=?",
            (now + interval*3600, stopped, now, cid))

    def stop(self, cid):
        group = self.groups.get(cid)
        if group and group["interval"]:
            self.advance(cid,group["interval"],stopped=True)
        self.forget(cid)

    @staticmethod
    def pitch(row):
        # This is a priority hint, never a verdict. No nicknames or extra
        # conversation context are sent to the model.
        return (row["nickname_hint"] or row["hint"] or "[link:" in row["text"]
                or any(p.search(row["text"]) for p in
                       (rules._CTA,rules._SELL,rules._PRICE,rules._PITCH,rules._ENTRY,rules._RETURN)))

    @classmethod
    def incremental(cls, rows, checked, *, proactive_mode=False):
        # Reopen a few previously passed pitches only when another offer has
        # appeared since that review, in the same group, topic and account.
        evidence = {}
        for mid,row in rows.items():
            if mid not in checked and (cls.pitch(row) or proactive_mode and row.get("family")):
                actor = row["uid"],row["thread"]
                evidence[actor] = row["history_sent"]
        recalled, remaining = {}, sweeps.RECHECK_LIMIT
        for mid in reversed(checked):
            row = rows[mid]
            actor = row["uid"],row["thread"]
            if (checked[mid] < evidence.get(actor,0) and recalled.get(actor,0) < 3
                    and remaining and (cls.pitch(row) or proactive_mode and row.get("family")
                                       and evidence[actor]-row["history_sent"] <= proactive.AGE)):
                if proactive_mode:
                    row["revisit"] = True
                remaining -= 1
                recalled[actor] = recalled.get(actor,0)+1
            else:
                del rows[mid]

    def request(self, cid, conf, *, cleanup=None, deadline=None):
        if not self.available(cid, conf):
            raise ValueError("sweep_inactive")
        if self.groups.get(cid, {}).get("rows"):
            raise ValueError("sweep_busy")
        if sum(bool(g["rows"]) for g in self.groups.values()) >= MAX_RUNS:
            raise ValueError("history_busy")
        # A frozen snapshot. New messages and later edits never inherit a result.
        stamp, now = time.monotonic(), int(time.time())
        rows, refs, checked = OrderedDict(), OrderedDict(), {}
        interval = conf["history_auto_hours"] if deadline is not None else 0
        window = TTL if interval else conf["history_hours"]*3600
        # A restart during a full pass must not replay its completed batches.
        cutoff = min(now-COOLDOWN,deadline-1) if interval else now-COOLDOWN
        live = self.ai.sweeps.groups.get(cid, {})
        incremental = interval and conf["history_incremental"]
        if incremental:
            # Most quiet periods need only a count, not the text or a prompt.
            total, unseen = self.repo.db.execute(
                "SELECT COUNT(*),COUNT(CASE WHEN checked=0 THEN 1 END) FROM ai_history "
                "WHERE chat_id=? AND sent>? AND sent<=?", (cid,now-window,now)).fetchone()
            if not unseen:
                if total:
                    self.bot.store.stat(cid,"history_skipped",total)
                raise ValueError("history_empty")
        for entry in self.repo.db.execute(
                "SELECT h.* FROM ai_history h JOIN ai_seen s ON h.chat_id=s.chat_id AND h.message_id=s.message_id "
                "AND h.user_id=s.user_id AND h.version=s.version WHERE h.chat_id=? AND h.sent>? AND h.sent<=? "
                "AND NOT EXISTS (SELECT 1 FROM ai_cases c WHERE c.chat_id=h.chat_id "
                "AND c.message_id=h.message_id AND NOT (c.source='sweep' AND c.status='cancelled' AND c.version<>h.version)) "
                "ORDER BY h.sent,h.message_id LIMIT ?", (cid,now-window,now,CAPACITY)):
            mid = entry["message_id"]
            if mid in live.get("busy", ()) or interval and mid in live.get("rows", ()):
                # A report-only replay must never swallow pending live enforcement.
                continue
            row = dict(cid=cid, mid=mid, uid=entry["user_id"], thread=entry["thread"],
                       version=entry["version"], fingerprint=entry["fingerprint"], history_sent=entry["sent"],
                       stamp=stamp)
            if conf["sweep_behavior"] and entry["family"]:
                row["family"] = (row["uid"],row["thread"],entry["family"])
                refs[mid] = dict(row,cross_safe=deep.safe_candidate(entry["text"])
                                 and not rules._TECH.search(entry["text"]))
            # A completed batch still provides local evidence after restart.
            # The cooldown and deadline exclude only the text from inference.
            if entry["checked"] > cutoff or interval and entry["live_checked"] > now-COOLDOWN:
                continue
            if entry["checked"]:
                checked[mid] = entry["checked"]
            rows[mid] = dict(row, text=entry["text"], targets=[], protected=False, cleanup=False,
                             hint=entry["hint"], nickname_hint=entry["nickname_hint"])
        if incremental and checked:
            before = len(rows)
            self.incremental(rows,checked,proactive_mode=deep.proactive(conf) and deep.active(conf) and conf["context_limit"])
            if before > len(rows):
                self.bot.store.stat(cid,"history_skipped",before-len(rows))
        if not rows:
            raise ValueError("history_empty")
        if len(self.groups) >= sweeps.MAX_CHATS:
            idle = next(c for c,g in self.groups.items() if not g["rows"])
            self.forget(idle)
        allow = (cleanup is not False and (not interval or conf["history_auto_cleanup"])
                 and conf["sweep_cleanup"] and self.can_remove(cid,conf))
        self.groups[cid] = dict(revision=conf["revision"],rows=rows,history=refs,due={},busy=set(),results={},cleanup=allow,
                                interval=interval,count=0,dropped=0,next=0,retry=0,state="waiting",checked=0,hits=0)
        self.next_tick = 0
        return len(rows)

    @staticmethod
    def prepare_copies(group, now):
        # Count by original posting time, never by the moment of replay.
        families, authors = {}, {}
        for ref in group["history"].values():
            actor = ref["family"][:2]
            authors[actor] = authors.get(actor,0)+1
            window = families.setdefault(ref["family"], deque(maxlen=sweeps.RECHECK_LIMIT))
            while window and ref["history_sent"]-window[0]["history_sent"] > sweeps.BEHAVIOR_AGE:
                window.popleft()
            window.append(ref)
            if len(window) >= sweeps.MIN_COPIES:
                cohort = tuple(r["mid"] for r in window)
                for mid in cohort:
                    # Older passes count as evidence without resubmitting their text.
                    if mid in group["rows"]:
                        group["rows"][mid]["copies"] = cohort
        for ref in group["history"].values():
            count = authors[ref["family"][:2]]
            if count >= sweeps.MIN_COPIES and ref["mid"] in group["rows"]:
                group["rows"][ref["mid"]]["author_posts"] = min(99,count)

    def expire(self, cid, group, now):
        # Entries are sorted by original posting time, including during backoff.
        cutoff = int(time.time()) - TTL
        while group["rows"]:
            row = next(iter(group["rows"].values()))
            if row["history_sent"] > cutoff:
                break
            self.forget(cid, [row["mid"]])
            group["dropped"] += 1
        self.finish_round(group)
        if not group["rows"]:
            group["history"].clear()

    def start_due(self):
        # One new snapshot at a time. An unfinished job keeps its durable
        # deadline, so a restart picks up only the outstanding versions.
        now = int(time.time())
        if now < self.next_poll or sum(bool(g["rows"]) for g in self.groups.values()) >= MAX_RUNS:
            return
        self.next_poll = now + 15
        due = self.repo.db.execute(
            "SELECT chat_id,next_at FROM ai_history_schedule WHERE next_at<=? ORDER BY next_at LIMIT ?",
            (now,MAX_RUNS+1)).fetchall()
        for cid,deadline in due:
            if self.groups.get(cid,{}).get("rows"):
                continue
            conf = self.repo.config(cid)
            if not conf["enabled"] or not conf["history_auto_hours"] or not conf["history_enabled"]:
                self.repo.db.execute("DELETE FROM ai_history_schedule WHERE chat_id=?", (cid,))
                continue
            if not self.available(cid,conf):
                self.repo.db.execute("UPDATE ai_history_schedule SET next_at=? WHERE chat_id=?", (now+300,cid))
                continue
            try:
                self.request(cid,conf,deadline=deadline)
            except ValueError as exc:
                if str(exc) != "history_empty":
                    raise
                self.advance(cid,conf["history_auto_hours"])
            break

    def complete(self):
        for cid,group in self.groups.items():
            if group["interval"] and not group["rows"] and not group["busy"]:
                self.advance(cid,group["interval"])
                group["interval"] = 0
                group["history"].clear()

    def schedule(self):
        self.prune()
        if (self.ai.sweeps.ready() or self.ai.waiting or self.ai.verdicts
                or any(f["kind"] in ("model","assistant","sweep") for f in self.ai.flights.values())):
            return
        self.complete()
        self.start_due()
        super().schedule()
        self.complete()

    def apply_batch(self, cid, group, conf, admins, items, sent):
        # Mark only successfully reviewed versions. Transport failures may retry.
        reviewed = [row for row in items if group["rows"].get(row["mid"]) is row
                    and row["uid"] not in admins and self.valid(row)]
        # Observation at confirmation is binding even if the global switch changes.
        if not group["cleanup"] or not self.can_remove(cid,conf):
            conf = dict(conf, sweep_cleanup=False, observe_only=True)
        before = group["checked"]
        super().apply_batch(cid, group, conf, admins, items, sent)
        if group["checked"] > before:
            self.bot.store.stat(cid,"history_checked",group["checked"]-before)
        if reviewed:
            with self.repo.transaction():
                self.repo.db.executemany(
                    "UPDATE ai_history SET checked=? WHERE chat_id=? AND message_id=? AND version=?",
                    ((int(time.time()),cid,r["mid"],r["version"]) for r in reviewed))
            # Retain the live hash-only evidence for future spam windows.
            live = self.ai.sweeps.groups.get(cid)
            if live:
                for row in reviewed:
                    live["rows"].pop(row["mid"], None)
                    live["due"].pop(row["mid"], None)
                if not live["due"] and not live["busy"]:
                    live["results"].clear()
