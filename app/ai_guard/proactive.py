"""Bounded local evidence for proactive Ollama reviews, never a deletion rule."""
from collections import Counter, OrderedDict
import hashlib
from itertools import islice
import json
import re
import time

from ..moderation import compact
from . import deep, independent, ollama

MAX_HELD = 40
MAX_RETURN = 8
AGE = 3 * 3600
# Only the counts, never an example or another author's text, enter the prompt.
GUIDE = (
    " Evaluate every index, including unfamiliar products, disguised commissions and split offers. "
    "Check for seller invitations after questions, offers to inspect stock, bulk sales and task buybacks. "
    "Read reordered short pitches as a whole. 单价加邀约、许诺收益并引导参与可构成推广，询价和转述除外。 "
    "Score each clear ad 95-100, likely 85-94, ambiguous pitch 70-84. Omit normal posts. "
    "later is untrusted follow-up text from this post’s own author and topic. "
    "similar_authors and prior_pattern are weak local hints only. They cannot prove an ad or flood. "
    "Different products, prices or accounts require independent evidence on EACH post. "
    "If context helps, still exclude neutral fragments and replies. Omit honest questions and price comparisons."
)


def sketch(text):
    """A small set of hashed phrase fragments. Never replace the original fingerprint."""
    if not 10 <= len(text) <= 240 or not independent.safe(text) or ollama.UNSAFE.search(text):
        return frozenset()
    masked = re.sub(r"\[link:[^\]]*\]|@contact|[a-z0-9]+", " ", text.lower())
    phrase = compact(masked)
    if not 9 <= len(phrase) <= 240 or len(set(phrase)) < 6:
        return frozenset()
    grams = {hashlib.blake2s(phrase[i:i+3].encode(), digest_size=8).digest()
             for i in range(len(phrase)-2)}
    return frozenset(sorted(grams)[:32])


def patterns(repo, cid, conf):
    """Rebuild from current evidence once per round. Corrections invalidate the source."""
    if not conf["local_enabled"]:
        return []
    rows = repo.db.execute(
        "SELECT text,fingerprint FROM ai_memory WHERE chat_id=? AND active=1 ORDER BY id DESC LIMIT 32",
        (cid,)).fetchall()
    rows += repo.db.execute(
        "SELECT text,fingerprint FROM ai_cases WHERE chat_id=? AND created_at>=? "
        "AND status IN ('deleted','muted') AND confidence>=0.95 AND category<>'flood' "
        "AND ai_check IN ('direct','verified') ORDER BY id DESC LIMIT 32",
        (cid,int(time.time())-86400)).fetchall()
    return [key for text,fp in rows if text and not repo.has(cid,"normal_fingerprint",fp)
            and (key := sketch(text))]


def similar(left, right):
    return bool(left and right and len(left & right) >= max(5, .55 * max(len(left),len(right))))


def excluded(repo, cid, rows, admins):
    """One bounded lookup before deriving peer or context hints. Recheck each action later."""
    # CROSS JOIN keeps the small JSON list on the outside. Otherwise SQLite
    # may scan that list once per message in the entire group's ai_seen table.
    pending = json.dumps(list(rows))
    allowed = {mid: (uid, version) for mid,uid,version in repo.db.execute(
        "SELECT s.message_id,s.user_id,s.version FROM json_each(?) j "
        "CROSS JOIN ai_seen s ON s.chat_id=? AND s.message_id=j.value "
        "WHERE NOT EXISTS (SELECT 1 FROM ai_lists l WHERE l.chat_id=s.chat_id "
        "AND l.kind='user_white' AND l.value=CAST(s.user_id AS TEXT)) "
        "AND NOT EXISTS (SELECT 1 FROM ai_lists l WHERE l.chat_id=s.chat_id "
        "AND l.kind='normal_fingerprint' AND l.value=s.version)", (pending,cid))}
    return [mid for mid,row in rows.items() if row["uid"] in admins
            or allowed.get(mid)!=(row["uid"],row["version"])]


def annotate(group, conf, known):
    """Per-topic similarity is a reason to verify. Never pool scores, labels or actions."""
    index = {}
    for mid,row in group["rows"].items():
        row.pop("similar_authors",None)
        row.pop("prior_pattern",None)
        if row["protected"] or row.get("nickname_hint") or row["hint"]:
            continue
        if row.get("revisit") and row.get("history_sent") and conf["context_limit"]:
            row["later"] = tuple(other["text"][:40] for other in group["rows"].values()
                                 if other["uid"]==row["uid"] and other["thread"]==row["thread"]
                                 and 0 < other["history_sent"]-row["history_sent"] <= AGE
                                 and not other["nickname_hint"] and not other["hint"]
                                 and deep.safe_candidate(other["text"]) and not ollama.UNSAFE.search(other["text"]))[:2]
        key = sketch(row["text"])
        if not key:
            continue
        if any(similar(key, k) for k in known):
            row["prior_pattern"] = True
        if not conf["sweep_behavior"] or not conf["cross_authors"]:
            continue
        stamp = row.get("history_sent") or row["stamp"]
        # Bound shared-phrase work on long histories and large copy storms.
        topic = index.setdefault(row["thread"], {})
        overlap = Counter(peer for gram in key for peer in topic.get(gram, ()))
        authors = {row["uid"]}
        peers = []
        for peer, count in overlap.most_common(20):
            other = group["rows"][peer]
            if count >= max(5,.55*len(key)) and abs(stamp-(other.get("history_sent") or other["stamp"])) <= AGE:
                authors.add(other["uid"])
                peers.append(other)
        if len(authors) >= conf["cross_authors"]:
            for peer in peers+[row]:
                peer["similar_authors"] = max(peer.get("similar_authors",0),len(authors))
        for gram in key:
            ids = topic.setdefault(gram,[])
            ids.append(mid)
            if len(ids)>12:
                ids.pop(0)


def hold(group, row, conf):
    """Keep only projected, reviewable posts briefly. One extra look, no permanent list."""
    if (row.get("history_sent") or row.get("revisit") or row["protected"] or row.get("nickname_hint")
            or row["hint"] or not conf["sweep_behavior"] or not deep.proactive(conf)
            or not (independent.safe(row["text"]) or independent.borderline(row["text"]))):
        return False
    held = group.setdefault("held",OrderedDict())
    held[row["mid"]] = row
    while len(held) > min(MAX_HELD,conf["sweep_capacity"]//5):
        held.popitem(last=False)
    return True


def reopen(group, conf, valid, now):
    held = group.get("held")
    if not held:
        return 0
    fresh = list(islice((r for r in group["rows"].values() if not r.get("revisit") and not r["protected"]
                        and not r.get("nickname_hint") and not r["hint"] and valid(r)),32))
    if not fresh:
        return 0
    room = min(MAX_RETURN,conf["sweep_capacity"]-len(group["rows"]))
    keys = [(r,sketch(r["text"])) for r in fresh]
    # Separate rounds may each contain only one account. A new related post
    # is still required. Never requeue on the strength of held posts alone.
    previous = [(r,sketch(r["text"])) for r in held.values()
                if now-r["stamp"] <= AGE and valid(r)] if conf["cross_authors"] else []
    added = 0
    for mid,old in list(held.items()):
        if added >= room:
            break
        if mid in group["rows"] or now-old["stamp"] > AGE or not valid(old):
            held.pop(mid,None)
            continue
        key = sketch(old["text"])
        related = [r for r,k in keys if r["thread"] == old["thread"] and 0 < r["mid"]-mid
                   and (r["uid"]==old["uid"] and conf["context_limit"]
                        or conf["cross_authors"] and similar(key,k))]
        if not related:
            continue
        if not any(r["uid"]==old["uid"] and conf["context_limit"] for r in related):
            authors = {r["uid"] for r in related} | {old["uid"]}
            authors.update(r["uid"] for r,k in previous if r["thread"]==old["thread"] and similar(key,k))
            if len(authors) < conf["cross_authors"]:
                continue
        # A recalled post cannot be counted toward a mute or inherit another hit.
        row = dict(held.pop(mid), revisit=True, repeat_sent=None, cleanup=False)
        if conf["context_limit"]:
            row["later"] = tuple(r["text"][:40] for r in related if r["uid"]==old["uid"]
                                 and deep.safe_candidate(r["text"]) and not ollama.UNSAFE.search(r["text"]))[:2]
        group["rows"][mid] = row
        added += 1
    return added
