"""Per-group moderation overlay. Only the existing polling thread may take action."""
import json
import time

from ..cross_flood import fingerprint
from ..promotion import quoted_or_code
from . import rules, ollama

# Additional review score, minimum automatic confidence, lookback in minutes, max copies.
PRESETS = {
    "relaxed": ("宽松", "Relaxed", 80, .99, 30, 3),
    "balanced": ("均衡", "Balanced", 75, .97, 120, 6),
    "strict": ("严格", "Strict", 40, .95, 720, 16),
    "enhanced": ("智能增强", "Enhanced", 60, .95, 360, 10),
}
OPTIONS = {
    "unified_enabled": ("统一智能防护", "Unified protection"),
    "unified_review": ("词库与链接争议复核", "Review disputed words and links"),
    "unified_history": ("回删同一广告", "Remove earlier copies"),
    "unified_ladder": ("确认广告阶梯禁言", "Escalate confirmed ads"),
    "unified_windows": ("联动文字防刷屏", "Include text flood checks"),
}
KEYS = {"unified_mode", *OPTIONS}


def active(conf):
    return conf["enabled"] and conf["unified_enabled"]


def independent_changes(conf):
    """Leave the legacy overlay without implicitly escalating a delete-only policy."""
    changes = {"unified_enabled": False}
    if conf["penalty_mode"] == "legacy" and not conf["unified_ladder"]:
        changes["penalty_mode"] = "delete"
    return changes


def delete_only(conf):
    """Explicit action presets apply to AI even if the independent filters are in use."""
    return conf["penalty_mode"] == "delete" or (
        conf["penalty_mode"] == "legacy" and active(conf) and not conf["unified_ladder"])


def policy(s, conf):
    """Never write a preset over the group's independent settings."""
    if not active(conf):
        return s
    s = dict(s, unified=True, unified_mode=conf["unified_mode"], unified_history=conf["unified_history"], observe_only=s["observe_only"] or conf["observe_only"],
             word_penalty="delete", flood_penalty="none", auto_mute_enabled=False,
             cross_policy="none", flood_cleanup="same" if conf["unified_history"] else "trigger")
    if conf["unified_windows"]:
        s.update(anti_flood=True, spam_guard_enabled=True, word_filter_enabled=True)
        if conf["unified_mode"] in ("enhanced", "strict"):
            # Only enable new text paths. Preserve individual observation and media opt-ins.
            if s["cross_flood_mode"] == "off":
                s.update(cross_flood_mode="enforce", cross_regular_enabled=False, cross_ad_enabled=True,
                         cross_tpl_enabled=True, cross_img_enabled=False, cross_copy_enabled=False,
                         cross_mixed_enabled=False, cross_first_mode="always" if s["cross_first_mode"]=="always" else "smart")
            for key in ("slow_mode", "rotation_mode", "groupad_mode"):
                if s[key] == "off":
                    s[key] = "enforce"
                    if key == "groupad_mode":
                        s.update(groupad_images=False, groupad_video=False, groupad_text=True)
    for prefix in ("groupad_", "rotation_"):
        if not conf["unified_history"]:
            s[prefix+"history"] = False
    return s


def screening(conf):
    override = {"live":"full","economy":"economy","deep":"enhanced","enhanced":"enhanced"}.get(conf.get("management_mode"))
    if not active(conf):
        return dict(conf,ad_mode=override) if override else conf
    score, floor = PRESETS[conf["unified_mode"]][2:4]
    return dict(conf, review_score=score, threshold=max(conf["threshold"], floor),
                ad_mode=override or ("balanced" if conf["unified_mode"] in ("relaxed", "balanced") else "enhanced"))


def evidence(bot, message, s, conf, policy, is_edit, *, preview=False):
    """Content rules supply evidence, not an independent delete or a model instruction."""
    cid, uid = message["chat"]["id"], message["from"]["id"]
    item = rules.prepare(message, conf["content_chars"])
    repo = bot.ai.repo
    if not preview and (repo.has(cid, "user_white", uid) or repo.has(cid, "normal_fingerprint", item["version"])
            or is_edit and not conf["ad_edits"]):
        return None
    item["thread"] = message.get("message_thread_id") or 0
    item["received"] = int(time.time())
    gate = bot.ai._signals(item, screening(conf))
    word = policy.hit(message, loose=s["word_loose_match"], settings=s) if s["word_filter_enabled"] else None
    labels = []
    if word:
        labels.append("word_observe" if word["observe"] else "word")
    if s["block_links"] and item["has_contact"]:
        from ..moderation import allowed, normalize_domain
        white = [normalize_domain(r["key"]) for r in bot.store.filters(cid, "domain")]
        if any(not d.startswith("@") and not allowed(d, white) for d in item["targets"]):
            labels.append("link")
    if "combination" in gate["signals"]:
        labels.append("promotion")
    item["promotion_enforced"] = bool("promotion" in labels and s["spam_guard_enabled"]
                                      and s["promotion_mode"] == "enforce")
    if gate["local_ad"] and not conf["local_enabled"] and not item["promotion_enforced"]:
        gate = dict(gate,local_ad=False)
    item["origins"] = labels
    item["guard_gate"] = gate
    item["unified"] = True
    return item


def review_gate(item, gate, config):
    """A single word/link isn't enough, even when the model claims certainty."""
    if not item.get("unified"):
        return gate
    origins = item["origins"]
    signals = set(gate["signals"])
    pitch = signals & {"commercial", "solicitation", "profile", "benefit"}
    disputed = ("word" in origins or "link" in origins) and (
        pitch or "price" in signals or "blacklisted_domain" in signals or
        "word" in origins and "link" in origins and config["unified_mode"] == "strict")
    if not gate["strong"] and not signals.intersection({"profile","solicitation","contact","blacklisted_domain","price"}):
        return gate
    if (disputed and config["unified_review"] and config["second_review"]
            and not gate["local_ad"] and (gate["score"] >= config["review_score"] - 35 or gate["protected"])):
        return dict(gate, suspect=True, normal=False, review=True,
                    strong=bool(gate["strong"] or pitch and "word" in origins and "contact" in signals))
    return gate


class Unified:
    def __init__(self, controller):
        self.ai = controller
        self.bot = controller.bot
        self.repo = controller.repo
        self.db = self.repo.db

    def settings(self, cid, conf=None):
        return policy(self.bot.store.settings(cid), conf or self.repo.config(cid))

    def remember(self, item, message, config, gate):
        """Only persist digests of independently suspicious posts, never ordinary chat."""
        if not item.get("unified") or not config["unified_history"] or item["observing"]:
            return
        if (not gate["strong"] or gate["protected"] or quoted_or_code(message)
                or ollama.SECRET.search(item["local_text"]) or message.get("media_group_id")):
            return
        digest = fingerprint(message, 6)
        if not digest:
            return
        cid, mid = item["cid"], item["mid"]
        self.db.execute(
            "INSERT OR IGNORE INTO unified_candidates VALUES(?,?,?,?,?,?,?,?)",
            (cid, mid, item["uid"], item["thread"], item["version"], digest,
             config["revision"], item["received"]))
        self.db.execute(
            "DELETE FROM unified_candidates WHERE chat_id=? AND mid IN "
            "(SELECT mid FROM unified_candidates WHERE chat_id=? ORDER BY sent DESC,mid DESC LIMIT 32 OFFSET 1024)",
            (cid, cid))

    def discard(self, cid, mid):
        self.db.execute("DELETE FROM unified_candidates WHERE chat_id=? AND mid=?", (cid,mid))

    def backfill(self, case, config):
        """Schedule bounded, exact, same-author copies after a confirmed single deletion."""
        cid, mid, uid = case["chat_id"], case["message_id"], case["user_id"]
        if not active(config) or not config["unified_history"] or case["source"] == "backfill":
            return
        origin = self.db.execute("SELECT * FROM unified_candidates WHERE chat_id=? AND mid=?", (cid,mid)).fetchone()
        if not origin or origin["version"] != case["version"] or origin["revision"] != config["revision"]:
            return
        minutes, limit = PRESETS[config["unified_mode"]][4:]
        now = int(time.time())
        rows = self.db.execute(
            "SELECT c.* FROM unified_candidates c JOIN ai_seen s ON s.chat_id=c.chat_id AND "
            "s.message_id=c.mid AND s.version=c.version AND s.user_id=c.uid "
            "LEFT JOIN ai_cases a ON a.chat_id=c.chat_id AND a.message_id=c.mid "
            "WHERE c.chat_id=? AND c.uid=? AND c.topic=? AND c.digest=? AND c.version=? AND c.revision=? "
            "AND c.mid<? AND c.sent BETWEEN ? AND ? AND (a.id IS NULL OR "
            "(a.stage='none' AND a.strike=0 AND a.status IN ('needs_review','missing_permissions') "
            "AND a.source='system' AND a.version=c.version)) ORDER BY c.mid DESC LIMIT ?",
            (cid,uid,origin["topic"],origin["digest"],origin["version"],config["revision"],mid,
             now-minutes*60,origin["sent"],limit)).fetchall()
        for row in rows:
            if self.bot.store.already_removed(cid,row["mid"],uid):
                continue
            # Reuse the persistent queue, but never escalate, infer or recurse from backfill.
            item = dict(cid=cid,mid=row["mid"],uid=uid,version=row["version"],
                        fingerprint=case["fingerprint"],text="",targets=[],memory_id=case["memory_id"])
            verdict = dict(label="ad",category=case["category"],confidence=case["confidence"],
                           reason="exact_copy_of_confirmed_ad")
            older = self.repo.record(item,verdict,"backfill")
            previous = dict(revision=config["revision"],delete_only=True,origin=case["id"],
                            thread=row["topic"],received=row["sent"],bot_owned=False)
            self.repo.update_case(older["id"],stage="delete_wait",status="pending",strike=0,
                                  previous=json.dumps(previous),next_at=now)
            self.bot.store.stat(cid,"guard_backfill_queued")

    def valid_origin(self, case, previous):
        if "origin" not in previous:
            return True
        origin = self.repo.case(case["chat_id"],previous["origin"])
        candidate = self.db.execute(
            "SELECT 1 FROM unified_candidates WHERE chat_id=? AND mid=? AND uid=? AND version=? AND revision=?",
            (case["chat_id"],case["message_id"],case["user_id"],case["version"],previous["revision"])).fetchone()
        return bool(candidate and origin and origin["status"] not in ("corrected","cancelled")
                    and origin["version"] == case["version"]
                    and self.bot.store.already_removed(case["chat_id"],origin["message_id"],case["user_id"]))

    def after_delete(self, cid, mid, uid, version, topic, source, *, punish=True, wave="", sent=None):
        """Bridge individually confirmed window deletions into the same cases and mute queue."""
        config = self.repo.config(cid)
        if not active(config) or not version or self.settings(cid,config)["observe_only"]:
            return False
        if not self.db.execute(
                "SELECT 1 FROM moderation_audit WHERE chat_id=? AND message_id=? AND target_id=? AND outcome='deleted'",
                (cid,mid,uid)).fetchone():
            return False
        if self.repo.has(cid,"user_white",uid) or self.repo.has(cid,"normal_fingerprint",version):
            return False
        prior = self.db.execute("SELECT * FROM ai_cases WHERE chat_id=? AND message_id=?", (cid,mid)).fetchone()
        if prior and (prior["strike"] or prior["stage"]!="none" or prior["status"] in
                      ("corrected","confirmed","deleted","muted","unmuted") or prior["source"]=="rule"):
            return True
        item = dict(cid=cid,mid=mid,uid=uid,thread=topic,received=int(time.time()),
                    version=version,fingerprint=version,text="",targets=[],local_text="",wave=wave)
        self.repo.seen(cid,mid,uid,version)
        verdict = dict(label="ad",category="commercial",confidence=1.,reason=source)
        case = self.repo.record(item,verdict,"unified","deleted")
        self.bot.store.stat(cid,"guard_window_ads")
        self.bot.store.stat(cid,"ai_ads")
        self.bot.cross_guard.note_deletion(cid,mid,handled=True)
        if punish:
            self.bot.rotation.claim_penalty(cid,mid)
        self.backfill(case,config)
        self.discard(cid,mid)
        if punish and not delete_only(config):
            if type(sent) is int and 0 < sent <= item["received"]:
                item["repeat_sent"] = sent
            self.ai._sanction(item,config,case,deleted=True)
        return True
