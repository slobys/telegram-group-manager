"""Main-thread SQLite repository, additive schema and group-scoped operations."""
import hashlib
import json
import time
from contextlib import contextmanager
from datetime import datetime, timedelta

from .dialogue import DEFAULT_MODE, MODES, PRESETS
from .rules import NICKNAME_CASE

MODERATION_MODES = {
    'economy': ('节能', 'Economy'),
    'balanced': ('均衡', 'Balanced'),
    'enhanced': ('智能增强', 'Enhanced'),
    'full': ('全量审核', 'Full review'),
}

REPEAT_CHOICES = {
    "ai_repeat_count": (2, 3, 5, 10),
    "ai_repeat_hours": (1, 6, 12, 24, 48),
    "ai_repeat_minutes": (30, 60, 360, 1440, 10080),
}
REPEAT_STEPS = (1440, 10080, 0)
REPEAT_SETTINGS = frozenset({"ai_repeat_mute", "ai_repeat_ladder", "ai_repeat_single", "ai_repeat_steps", *REPEAT_CHOICES})


def validate_repeat_steps(steps):
    # Keep permanent explicit, last only. Avoid Telegram's implicit forever dates.
    if (not isinstance(steps, list) or len(steps) != 3 or any(type(v) is not int for v in steps)
            or not 30 <= steps[0] < steps[1] <= 525600
            or steps[2] != 0 and not steps[1] < steps[2] <= 525600):
        raise ValueError("invalid_repeat_steps")


DEFAULTS = {
    "management_mode": "deep", "context_limit": 10, "cross_authors": 3, "batch_auto": True,
    "unified_enabled": False, "unified_mode": "enhanced", "unified_review": True,
    "unified_history": True, "unified_ladder": True, "unified_windows": True,
    "decision_mode": "enhanced", "penalty_mode": "legacy",
    "ai_repeat_ladder": False, "ai_repeat_single": False, "ai_repeat_steps": list(REPEAT_STEPS),
    "ai_repeat_mute": False, "ai_repeat_count": 3, "ai_repeat_hours": 24, "ai_repeat_minutes": 1440,
    "ad_mode": "enhanced", "review_score": 60, "risk_enabled": True, "second_review": True,
    "ad_edits": True, "flexible_rotation": True,
    "history_enabled": False, "history_hours": 24,
    "history_auto_hours": 3, "history_incremental": True, "history_auto_cleanup": True,
    "sweep_minutes": 0, "sweep_count": 80, "sweep_capacity": 500, "sweep_cleanup": False, "sweep_behavior": True,
    "enabled": False, "observe_only": True, "local_enabled": True,
    "semantic_enabled": True, "images_enabled": False, "profile": "default",
    "daily_tokens": 20000, "threshold": 0.95,
    "mute_minutes": [1440, 10080, 0], "retention_days": 7,
    "content_chars": 800, "local_patterns": [],
    "qa": False, "questions": False, "review": False, "watch": [], "rich_replies": True,
    "dialogue": True, "dialogue_mode": DEFAULT_MODE, "followups": True, "dialogue_turns": 5, "dialogue_minutes": 30, "dialogue_chars": 4000,
    "digest": False, "daily": False, "digest_hour": 21,
}

def stored_settings(raw):
    # A pre-upgrade opt-in to model access never implied consent to expanded coverage.
    return {"management_mode":"legacy", "batch_auto":False, **json.loads(raw)}


HISTORY_SETTINGS = frozenset(k for k in DEFAULTS if k.startswith("history_"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS unified_candidates(
 chat_id INTEGER NOT NULL,mid INTEGER NOT NULL,uid INTEGER NOT NULL,topic INTEGER NOT NULL,
 version TEXT NOT NULL,digest BLOB NOT NULL,revision INTEGER NOT NULL,sent INTEGER NOT NULL,
 PRIMARY KEY(chat_id,mid));
CREATE INDEX IF NOT EXISTS unified_recent ON unified_candidates(chat_id,sent,mid);
CREATE INDEX IF NOT EXISTS unified_exact ON unified_candidates(chat_id,uid,topic,digest,mid);
CREATE TABLE IF NOT EXISTS ai_digest_days(chat_id INTEGER PRIMARY KEY, day TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ai_settings(chat_id INTEGER PRIMARY KEY, revision INTEGER NOT NULL, config TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ai_lists(chat_id INTEGER NOT NULL,kind TEXT NOT NULL,value TEXT NOT NULL,
 actor INTEGER NOT NULL,created_at INTEGER NOT NULL,PRIMARY KEY(chat_id,kind,value));
CREATE TABLE IF NOT EXISTS guard_edits(
 chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL, changed INTEGER NOT NULL, update_id INTEGER NOT NULL,
 PRIMARY KEY(chat_id,message_id));
CREATE INDEX IF NOT EXISTS guard_edits_age ON guard_edits(changed);
CREATE TABLE IF NOT EXISTS ai_repeat_since(
 chat_id INTEGER NOT NULL,user_id INTEGER NOT NULL,since INTEGER NOT NULL,PRIMARY KEY(chat_id,user_id));
CREATE TABLE IF NOT EXISTS ai_seen(chat_id INTEGER NOT NULL,message_id INTEGER NOT NULL,version TEXT NOT NULL,
 user_id INTEGER NOT NULL,updated_at INTEGER NOT NULL,PRIMARY KEY(chat_id,message_id));
CREATE TABLE IF NOT EXISTS ai_history(
 chat_id INTEGER NOT NULL,message_id INTEGER NOT NULL,user_id INTEGER NOT NULL,thread INTEGER NOT NULL,
 sent INTEGER NOT NULL,version TEXT NOT NULL,fingerprint TEXT NOT NULL,text TEXT NOT NULL,
 hint TEXT NOT NULL,nickname_hint TEXT NOT NULL,family BLOB,checked INTEGER NOT NULL DEFAULT 0,live_checked INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(chat_id,message_id));
CREATE TABLE IF NOT EXISTS ai_history_schedule(
 chat_id INTEGER PRIMARY KEY, next_at INTEGER NOT NULL, last_at INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS ai_history_due ON ai_history_schedule(next_at);
CREATE INDEX IF NOT EXISTS ai_history_time ON ai_history(sent);
CREATE INDEX IF NOT EXISTS ai_history_chat ON ai_history(chat_id,sent,message_id);
CREATE TABLE IF NOT EXISTS ai_cases(id INTEGER PRIMARY KEY,chat_id INTEGER NOT NULL,message_id INTEGER NOT NULL,
 user_id INTEGER NOT NULL,version TEXT NOT NULL,fingerprint TEXT NOT NULL,text TEXT NOT NULL DEFAULT '',
 domains TEXT NOT NULL DEFAULT '[]',image_hash TEXT NOT NULL DEFAULT '',perceptual TEXT NOT NULL DEFAULT '',
 label TEXT NOT NULL,confidence REAL NOT NULL,category TEXT NOT NULL,reason TEXT NOT NULL,
 source TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'observed',strike INTEGER NOT NULL DEFAULT 0,
 stage TEXT NOT NULL DEFAULT 'none',until_at INTEGER NOT NULL DEFAULT 0,previous TEXT NOT NULL DEFAULT '{}',
 attempts INTEGER NOT NULL DEFAULT 0,next_at INTEGER NOT NULL DEFAULT 0,created_at INTEGER NOT NULL,updated_at INTEGER NOT NULL,
 UNIQUE(chat_id,message_id));
CREATE INDEX IF NOT EXISTS ai_cases_group ON ai_cases(chat_id,id);
CREATE INDEX IF NOT EXISTS ai_cases_member ON ai_cases(chat_id,user_id,fingerprint,created_at) WHERE strike>0;
CREATE INDEX IF NOT EXISTS ai_cases_day ON ai_cases(chat_id,created_at);
CREATE INDEX IF NOT EXISTS ai_cases_recent ON ai_cases(chat_id,user_id,created_at);
CREATE INDEX IF NOT EXISTS ai_cases_due ON ai_cases(stage,next_at);
CREATE TABLE IF NOT EXISTS ai_memory(id INTEGER PRIMARY KEY,chat_id INTEGER NOT NULL,case_id INTEGER NOT NULL,
 fingerprint TEXT NOT NULL,text TEXT NOT NULL,domains TEXT NOT NULL,image_hash TEXT NOT NULL,perceptual TEXT NOT NULL,
 active INTEGER NOT NULL DEFAULT 1,actor INTEGER NOT NULL,created_at INTEGER NOT NULL,UNIQUE(chat_id,fingerprint));
CREATE INDEX IF NOT EXISTS ai_memory_targets ON ai_memory(chat_id,domains) WHERE active=1;
CREATE INDEX IF NOT EXISTS ai_memory_images ON ai_memory(chat_id,image_hash) WHERE active=1;
CREATE TABLE IF NOT EXISTS ai_feedback(id INTEGER PRIMARY KEY,chat_id INTEGER NOT NULL,case_id INTEGER NOT NULL,
 actor INTEGER NOT NULL,label TEXT NOT NULL,created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS ai_cache(chat_id INTEGER NOT NULL,cache_key TEXT NOT NULL,verdict TEXT NOT NULL,
 expires_at INTEGER NOT NULL,PRIMARY KEY(chat_id,cache_key));
CREATE TABLE IF NOT EXISTS ai_requests(id TEXT PRIMARY KEY,chat_id INTEGER NOT NULL,profile TEXT NOT NULL,
 day TEXT NOT NULL,reserved INTEGER NOT NULL,charged INTEGER NOT NULL,input_tokens INTEGER NOT NULL DEFAULT 0,
 output_tokens INTEGER NOT NULL DEFAULT 0,estimated INTEGER NOT NULL DEFAULT 1,status TEXT NOT NULL,
 created_at INTEGER NOT NULL,finished_at INTEGER);
CREATE INDEX IF NOT EXISTS ai_budget ON ai_requests(day,profile,chat_id);
CREATE TABLE IF NOT EXISTS ai_operations(id TEXT PRIMARY KEY,chat_id INTEGER NOT NULL,actor INTEGER NOT NULL,
 operation TEXT NOT NULL,result TEXT NOT NULL,created_at INTEGER NOT NULL);
"""


class Repository:
    def __init__(self, store):
        self.store, self.db = store, store.db
        self.db.executescript(SCHEMA)
        if "live_checked" not in {row[1] for row in self.db.execute("PRAGMA table_info(ai_history)")}:
            self.db.execute("ALTER TABLE ai_history ADD COLUMN live_checked INTEGER NOT NULL DEFAULT 0")
        # Previously opted-in groups start one interval after upgrade. Never
        # reset an existing deadline on restart or enable collection implicitly.
        self.db.execute(
            "INSERT OR IGNORE INTO ai_history_schedule(chat_id,next_at) "
            "SELECT chat_id, ? + 3600*COALESCE(json_extract(config,'$.history_auto_hours'),?) "
            "FROM ai_settings WHERE json_extract(config,'$.history_enabled')=1 "
            "AND json_extract(config,'$.enabled')=1 "
            "AND COALESCE(json_extract(config,'$.history_auto_hours'),?)>0",
            (int(time.time()), DEFAULTS["history_auto_hours"], DEFAULTS["history_auto_hours"]))
        for table in ('ai_cases','ai_memory'):
            existing={row[1] for row in self.db.execute('PRAGMA table_info('+table+')')}
            for column,definition in (('urls',"TEXT NOT NULL DEFAULT '[]'"),('image_id_hash',"TEXT NOT NULL DEFAULT ''")):
                if column not in existing:
                    self.db.execute('ALTER TABLE '+table+' ADD COLUMN '+column+' '+definition)
        if 'memory_id' not in {row[1] for row in self.db.execute('PRAGMA table_info(ai_cases)')}:
            self.db.execute('ALTER TABLE ai_cases ADD COLUMN memory_id INTEGER NOT NULL DEFAULT 0')
        columns = {r[1] for r in self.db.execute("PRAGMA table_info(ai_cases)")}
        if "history_sent" not in columns:
            self.db.execute("ALTER TABLE ai_cases ADD COLUMN history_sent INTEGER NOT NULL DEFAULT 0")
        if "ai_counted_at" not in columns:
            self.db.execute("ALTER TABLE ai_cases ADD COLUMN ai_counted_at INTEGER NOT NULL DEFAULT 0")
        self.db.execute("CREATE INDEX IF NOT EXISTS ai_repeat_active ON ai_cases(chat_id,user_id,ai_counted_at) "
                        "WHERE ai_counted_at>0")
        if "ai_repeat_level" not in columns:
            self.db.execute("ALTER TABLE ai_cases ADD COLUMN ai_repeat_level INTEGER NOT NULL DEFAULT 0")
        self.db.execute("CREATE INDEX IF NOT EXISTS ai_repeat_levels ON ai_cases(chat_id,user_id) "
                        "WHERE ai_repeat_level>0")
        if "ai_check" not in columns:
            self.db.execute("ALTER TABLE ai_cases ADD COLUMN ai_check TEXT NOT NULL DEFAULT ''")
        if "check_score" not in columns:
            self.db.execute("ALTER TABLE ai_cases ADD COLUMN check_score REAL")
        self.db.execute("CREATE INDEX IF NOT EXISTS ai_memory_photo ON ai_memory(chat_id,image_id_hash) WHERE active=1")
        # Restarting must never replay an uncertain external operation silently.
        self.db.execute("UPDATE ai_cases SET status='needs_review',stage='none' WHERE stage IN ('deleting','muting','unmuting')")
        self.db.execute("UPDATE ai_cases SET ai_check='unavailable',status=CASE WHEN reason=? THEN 'observed' "
                        "ELSE status END WHERE ai_check='checking' AND status='needs_review'",(NICKNAME_CASE,))
        self.db.execute("UPDATE ai_requests SET status='interrupted' WHERE status='pending'")

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        else:
            self.db.execute("COMMIT")

    def config(self, cid):
        row = self.db.execute("SELECT * FROM ai_settings WHERE chat_id=?", (cid,)).fetchone()
        return {**DEFAULTS, **(stored_settings(row['config']) if row else {}), "revision": row['revision'] if row else 0}

    def configure(self, cid, changes, expected=None):
        if not self.store.chat(cid) or not isinstance(changes, dict) or set(changes)-set(DEFAULTS):
            raise ValueError("invalid_settings")
        config = self.config(cid)
        if expected is not None and config['revision'] != expected:
            raise ValueError("stale_settings")
        for key, value in changes.items():
            if isinstance(DEFAULTS[key], bool) and type(value) is not bool:
                raise ValueError("invalid_boolean")
        from . import sweeps, unified, independent, history, deep
        if changes.get("penalty_mode",config["penalty_mode"]) not in ("legacy","delete","repeat"):
            raise ValueError("invalid_policy")
        mode = changes.get("decision_mode", config["decision_mode"])
        if not isinstance(mode, str) or mode not in independent.MODES:
            raise ValueError("invalid_policy")
        if "management_mode" in changes and (not isinstance(changes["management_mode"],str)
                                              or changes["management_mode"] not in deep.MODES):
            raise ValueError("invalid_policy")
        if "ad_mode" in changes and "management_mode" not in changes:
            changes = dict(changes,management_mode="legacy",batch_auto=False)
        if ("sweep_minutes" in changes or "sweep_count" in changes) and "batch_auto" not in changes:
            changes = dict(changes,batch_auto=False)
        for key, choices in {**deep.LIMITS, **sweeps.LIMITS, **REPEAT_CHOICES, "history_hours": history.HOURS,
                             "history_auto_hours": history.INTERVALS}.items():
            if key in changes and (type(changes[key]) is not int or changes[key] not in choices):
                raise ValueError("invalid_policy")
        reset = any(config[k] != v for k,v in changes.items() if k in unified.KEYS | {"enabled","observe_only","penalty_mode"}) and (
            unified.active(config) or unified.active({**config, **changes}))
        restart_count = any(config[k]!=v for k,v in changes.items() if k in REPEAT_SETTINGS | {
            "enabled","observe_only","decision_mode","semantic_enabled","profile","unified_enabled","unified_ladder","penalty_mode"})
        route_changed = changes.get("profile", config["profile"]) != config["profile"]
        old_interval = config["history_auto_hours"] if config["enabled"] and config["history_enabled"] else 0
        config.update(changes)
        if route_changed or not all(config[k] for k in ("semantic_enabled","sweep_minutes","daily_tokens")):
            config["history_enabled"] = False
        validate_repeat_steps(config["ai_repeat_steps"])
        if not config["sweep_minutes"]:
            config["sweep_cleanup"] = False
        if not isinstance(config["unified_mode"],str) or config["unified_mode"] not in unified.PRESETS:
            raise ValueError("invalid_policy")
        if (not isinstance(config["ad_mode"], str) or config["ad_mode"] not in MODERATION_MODES
                or type(config["review_score"]) is not int or config["review_score"] not in (40,60,80)):
            raise ValueError("invalid_policy")
        if not isinstance(config["dialogue_mode"], str) or config["dialogue_mode"] not in MODES:
            raise ValueError("invalid_policy")
        if any(type(config[k]) is not int or config[k] not in options for k, options in PRESETS.items()):
            raise ValueError("invalid_policy")
        if (type(config['digest_hour']) is not int or not 0 <= config['digest_hour'] <= 23
                or not isinstance(config['watch'],list) or len(config['watch']) > 30
                or any(not isinstance(s,str) or not s.strip() or len(s)>40 for s in config['watch'])):
            raise ValueError("invalid_policy")
        if not config['digest']:
            config['daily']=False
        if not config['qa']:
            config['questions']=False
        if (type(config['daily_tokens']) is not int or not 0 <= config['daily_tokens'] <= 10000000
                or type(config['threshold']) not in (int, float) or not 0.8 <= config['threshold'] <= 1
                or type(config['retention_days']) is not int or not 1 <= config['retention_days'] <= 30
                or type(config['content_chars']) is not int or not 100 <= config['content_chars'] <= 1600
                or not isinstance(config['profile'], str) or not 1 <= len(config['profile']) <= 40
                or not isinstance(config['mute_minutes'], list) or not 1 <= len(config['mute_minutes']) <= 10
                or any(type(v) is not int or not 0 <= v <= 525600 for v in config['mute_minutes'])):
            raise ValueError("invalid_policy")
        from .rules import compile_patterns
        compile_patterns(config['local_patterns'])
        with self.transaction():
            if restart_count:
                self.reset_repeat(cid)
            if reset:
                # Don't reuse observations, queued media or a partially counted wave under a new action policy.
                self.store.reset_unified_windows(cid)
            if not config["enabled"] or not config["history_enabled"]:
                self.db.execute("DELETE FROM ai_history WHERE chat_id=?", (cid,))
            interval = config["history_auto_hours"] if config["enabled"] and config["history_enabled"] else 0
            if not interval:
                self.db.execute("DELETE FROM ai_history_schedule WHERE chat_id=?", (cid,))
            elif interval != old_interval:
                self.db.execute(
                    "INSERT INTO ai_history_schedule(chat_id,next_at) VALUES(?,?) "
                    "ON CONFLICT(chat_id) DO UPDATE SET next_at=excluded.next_at",
                    (cid, int(time.time()) + interval*3600))
            version = config.pop('revision')+1
            self.db.execute("INSERT INTO ai_settings VALUES(?,?,?) ON CONFLICT(chat_id) DO UPDATE SET revision=excluded.revision,config=excluded.config",
                            (cid, version, json.dumps(config, ensure_ascii=False)))
            self.db.execute("DELETE FROM ai_cache WHERE chat_id=?", (cid,))
        return self.config(cid)

    def reset_repeat(self, cid, uid=None, *, after_mute=False):
        # The group activation boundary is inclusive. For an individual mute or
        # release omit the whole second containing the previous set of posts.
        self.db.execute("INSERT OR REPLACE INTO ai_repeat_since VALUES(?,?,?)",
                        (cid,uid or 0,int(time.time())+int(after_mute)))
        sql = "UPDATE ai_cases SET ai_counted_at=0 WHERE chat_id=? AND ai_counted_at>0"
        if uid is None:
            self.db.execute(sql,(cid,))
        else:
            self.db.execute(sql+" AND user_id=?",(cid,uid))

    def repeat_since(self, cid, uid):
        return self.db.execute("SELECT COALESCE(MAX(since),0) FROM ai_repeat_since "
                               "WHERE chat_id=? AND user_id IN (0,?)",(cid,uid)).fetchone()[0]

    def repeat_penalty(self, cid, uid, config):
        """Only confirmed, uncorrected ladder mutes advance a member. Manual lifts stay counted."""
        if not config["ai_repeat_ladder"]:
            return 0, config["ai_repeat_minutes"]
        steps = config["ai_repeat_steps"]
        validate_repeat_steps(steps)
        rows = self.db.execute(
            "SELECT 1 FROM ai_cases WHERE chat_id=? AND user_id=? AND ai_repeat_level>0 LIMIT 2",
            (cid, uid)).fetchall()
        return len(rows)+1, steps[len(rows)]

    def repeat_rule(self, cid, uid, config):
        level, minutes = self.repeat_penalty(cid, uid, config)
        required = 1 if level > 1 and config["ai_repeat_single"] else config["ai_repeat_count"]
        return level, minutes, required

    def repeat_evidence(self, cid, uid, config, *, single_id=None):
        # For a single-post escalation only the triggering post can be evidence.
        # Never substitute an older post after an unsuccessful restriction.
        now = int(time.time())
        return [r[0] for r in self.db.execute(
            "SELECT c.id FROM ai_cases c WHERE c.chat_id=? AND c.user_id=? AND c.ai_counted_at>0 "
            "AND (? IS NULL OR c.id=?) "
            "AND c.ai_counted_at BETWEEN ? AND ? AND c.status NOT IN ('corrected','cancelled') "
            "AND NOT EXISTS (SELECT 1 FROM ai_lists l WHERE l.chat_id=c.chat_id "
            "AND l.kind='normal_fingerprint' AND l.value IN (c.fingerprint,c.version)) "
            "ORDER BY c.ai_counted_at DESC,c.id DESC LIMIT ?",
            (cid,uid,single_id,single_id,now-config["ai_repeat_hours"]*3600,now,config["ai_repeat_count"]))]

    def listed(self, cid, kind):
        return [r[0] for r in self.db.execute("SELECT value FROM ai_lists WHERE chat_id=? AND kind=? ORDER BY value LIMIT 1000", (cid,kind))]

    def has(self,cid,kind,value):
        return self.db.execute("SELECT 1 FROM ai_lists WHERE chat_id=? AND kind=? AND value=?",(cid,kind,str(value))).fetchone() is not None

    def list_change(self, cid, kind, value, actor, remove=False):
        from ..moderation import normalize_domain
        if kind not in ('user_white','domain_white','domain_black'):
            raise ValueError("invalid_list")
        if kind == 'user_white':
            if not str(value).isdigit() or not 0 < int(value) < 2**63:
                raise ValueError("invalid_user")
            value = str(int(value))
        else:
            value = normalize_domain(value)
            if not value:
                raise ValueError("invalid_domain")
        if remove:
            self.db.execute("DELETE FROM ai_lists WHERE chat_id=? AND kind=? AND value=?", (cid,kind,value))
        else:
            if len(self.listed(cid,kind)) >= 1000:
                raise ValueError("list_full")
            self.db.execute("INSERT OR IGNORE INTO ai_lists VALUES(?,?,?,?,?)", (cid,kind,value,actor,int(time.time())))
            if kind == 'user_white':
                self.reset_repeat(cid,int(value))
            if kind == 'domain_white':
                self.store.reset_group_ads(cid)
        self.db.execute("DELETE FROM ai_cache WHERE chat_id=?", (cid,))
        return value

    def accept_version(self, message, update):
        """Original deliveries and delayed edits must not restore outdated evidence."""
        cid,mid=message['chat']['id'],message.get('message_id')
        if not mid or not (message.get('date') or message.get('edit_date') or update.get('update_id')):
            return True
        if 'edited_message' not in update:
            return not self.db.execute('SELECT 1 FROM guard_edits WHERE chat_id=? AND message_id=?',
                                       (cid,mid)).fetchone()
        now=int(time.time())
        changed=message.get('edit_date',now)
        sequence=update.get('update_id',0)
        if type(changed) is not int or changed>now+30 or type(sequence) is not int:
            return False
        return bool(self.db.execute(
            "INSERT INTO guard_edits VALUES (?,?,?,?) ON CONFLICT(chat_id,message_id) DO UPDATE SET "
            "changed=excluded.changed,update_id=excluded.update_id WHERE excluded.changed>changed OR "
            "(excluded.changed=changed AND (excluded.update_id>update_id OR excluded.update_id=0 AND update_id=0))",
            (cid,mid,changed,sequence)).rowcount)

    def seen(self, cid, mid, uid, version):
        self.db.execute("INSERT INTO ai_seen VALUES(?,?,?,?,?) ON CONFLICT(chat_id,message_id) DO UPDATE SET version=excluded.version,user_id=excluded.user_id,updated_at=excluded.updated_at",
                        (cid,mid,version,uid,int(time.time())))

    def current(self, cid, mid, version):
        row = self.db.execute("SELECT version FROM ai_seen WHERE chat_id=? AND message_id=?", (cid,mid)).fetchone()
        return row is not None and row[0] == version

    def cache(self, cid, key):
        row=self.db.execute("SELECT verdict FROM ai_cache WHERE chat_id=? AND cache_key=? AND expires_at>?", (cid,key,int(time.time()))).fetchone()
        return json.loads(row[0]) if row else None

    def cache_put(self, cid, key, verdict, ttl=3600):
        self.db.execute("INSERT INTO ai_cache VALUES(?,?,?,?) ON CONFLICT(chat_id,cache_key) DO UPDATE SET verdict=excluded.verdict,expires_at=excluded.expires_at",
                        (cid,key,json.dumps(verdict,ensure_ascii=False),int(time.time())+ttl))

    def reserve(self, request_id, cid, profile, amount, group_cap, now=None, *, percent=100):
        now=int(time.time()) if now is None else int(now)
        day=datetime.fromtimestamp(now,self.store.tz).date().isoformat()
        with self.transaction():
            if self.db.execute("SELECT 1 FROM ai_requests WHERE id=?", (request_id,)).fetchone():
                return False
            group_used=self.db.execute("SELECT COALESCE(SUM(charged),0) FROM ai_requests WHERE chat_id=? AND day=?", (cid,day)).fetchone()[0]
            global_used=self.db.execute("SELECT COALESCE(SUM(charged),0) FROM ai_requests WHERE profile=? AND day=?", (profile.pool,day)).fetchone()[0]
            if group_used+amount>group_cap*percent//100 or global_used+amount>profile.daily_tokens*percent//100:
                return False
            self.db.execute("INSERT INTO ai_requests(id,chat_id,profile,day,reserved,charged,status,created_at) VALUES(?,?,?,?,?,?,'pending',?)",
                            (request_id,cid,profile.pool,day,amount,amount,now))
        return True

    def settle(self, request_id, usage=None, error=False, cancelled=False):
        usage=usage or {}
        actual=usage.get('total')
        valid=type(actual) is int and 0<=actual<=10000000
        self.db.execute("UPDATE ai_requests SET charged=CASE WHEN ? THEN ? ELSE reserved END,input_tokens=?,output_tokens=?,estimated=?,status=?,finished_at=? WHERE id=? AND status='pending'",
                        (valid,actual or 0,usage.get('input',0),usage.get('output',0),not valid,'cancelled' if cancelled else 'failed' if error else 'done',int(time.time()),request_id))

    def usage(self, cid, day=None):
        day=day or datetime.now(self.store.tz).date().isoformat()
        row=self.db.execute("SELECT COUNT(CASE WHEN status<>'cancelled' THEN 1 END) requests,COALESCE(SUM(charged),0) tokens,COALESCE(SUM(input_tokens),0) input_tokens,COALESCE(SUM(output_tokens),0) output_tokens,COALESCE(SUM(estimated),0) estimated_requests,COALESCE(SUM(status='failed'),0) failures FROM ai_requests WHERE chat_id=? AND day=?", (cid,day)).fetchone()
        result=dict(row); result['day']=day
        start=datetime.fromisoformat(day).replace(tzinfo=self.store.tz)
        result['ads']=self.db.execute("SELECT COUNT(*) FROM ai_cases WHERE chat_id=? AND label='ad' AND created_at>=? AND created_at<?", (cid,int(start.timestamp()),int((start+timedelta(days=1)).timestamp()))).fetchone()[0]
        for key,name in (('deleted','ai_ads'),('mutes','ai_mutes')):
            row=self.db.execute('SELECT count FROM stats WHERE chat_id=? AND day=? AND name=?',(cid,day,name)).fetchone()
            result[key]=row[0] if row else 0
        stats=self.store.stats(cid,day)
        for name in ('checked','passed','local','memory','model','cached','reviewed_normal','risk','deferred',
                     'inference_ms','completed','protected','merged','retry_ok','retry_failed','model_ads',
                     'unified','disputed','backfill_queued','backfill_ok','window_ads','delete_only_fallback','independent_deleted','repeat_mutes','verify_requests','verify_reused','verify_failed'):
            result[name]=stats.get('guard_'+name,0)
        result['bulk_requested']=stats.get('flood_cleanup_requested',0)+stats.get('cross_cleanup_requested',0)
        result['accounts']=self.db.execute(
            "SELECT COUNT(DISTINCT user_id) FROM ai_cases WHERE chat_id=? AND (strike>0 OR "
            "json_extract(previous,'$.repeat_muted')=1) AND "
            "status IN ('muted','unmuted','confirmed','unmute_needs_review') AND created_at>=? AND created_at<?",
            (cid,int(start.timestamp()),int((start+timedelta(days=1)).timestamp()))).fetchone()[0]
        result['avg_ms']=result['inference_ms']//max(1,result['completed'])
        result['pending_review']=self.db.execute(
            "SELECT COUNT(*) FROM ai_cases WHERE chat_id=? AND created_at>=? AND created_at<? "
            "AND status IN ('needs_review','missing_permissions','observed') AND source<>'rule'",
            (cid,int(start.timestamp()),int((start+timedelta(days=1)).timestamp()))).fetchone()[0]
        return result

    def recent_risk(self,cid,uid):
        # Only confirmed or successfully sanctioned cases. Never increase a penalty from a score.
        return self.db.execute(
            "SELECT 1 FROM ai_cases WHERE chat_id=? AND user_id=? AND created_at>=? AND label='ad' "
            "AND status IN ('confirmed','muted') LIMIT 1",(cid,uid,int(time.time())-86400)).fetchone() is not None

    def exact_memory(self,cid,fp):
        row=self.db.execute("SELECT id FROM ai_memory WHERE chat_id=? AND fingerprint=? AND active=1",
                            (cid,fp)).fetchone()
        return row[0] if row else None

    def case(self, cid, case_id):
        row=self.db.execute("SELECT * FROM ai_cases WHERE chat_id=? AND id=?",(cid,case_id)).fetchone()
        return dict(row) if row else None

    def cases(self, cid, limit=20, *, sweeps_only=False):
        if sweeps_only:
            return [dict(r) for r in self.db.execute(
                "SELECT * FROM ai_cases WHERE chat_id=? AND source='sweep' ORDER BY id DESC LIMIT ?",
                (cid, min(100,max(1,int(limit)))))]
        return [dict(r) for r in self.db.execute("SELECT * FROM ai_cases WHERE chat_id=? ORDER BY id DESC LIMIT ?",(cid,min(100,max(1,int(limit)))))]

    def record(self, item, verdict, source, status='observed'):
        now=int(time.time())
        # An existing action/feedback owns this logical message, even after edits.
        previous=self.db.execute("SELECT * FROM ai_cases WHERE chat_id=? AND message_id=?",(item['cid'],item['mid'])).fetchone()
        if previous and (previous["strike"] or previous["ai_counted_at"] or previous["stage"]!="none"
                         or previous["status"] in ("corrected","confirmed","deleted")
                         or json.loads(previous["previous"]).get("repeat_ids")):
            return dict(previous)
        self.db.execute("""INSERT INTO ai_cases(chat_id,message_id,user_id,version,fingerprint,text,domains,image_hash,perceptual,label,confidence,category,reason,source,status,created_at,updated_at)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(chat_id,message_id) DO UPDATE SET version=excluded.version,
          fingerprint=excluded.fingerprint,text=excluded.text,domains=excluded.domains,image_hash=excluded.image_hash,perceptual=excluded.perceptual,label=excluded.label,
          confidence=excluded.confidence,category=excluded.category,reason=excluded.reason,source=excluded.source,status=excluded.status,updated_at=excluded.updated_at,
          created_at=excluded.created_at,ai_check='',check_score=NULL,attempts=0,next_at=0,until_at=0,previous='{}'""",
          (item['cid'],item['mid'],item['uid'],item['version'],item['fingerprint'],item['text'],json.dumps(item['targets']),item.get('image_hash',''),item.get('perceptual',''),
           verdict['label'],verdict['confidence'],verdict['category'],verdict['reason'][:160],source,status,now,now))
        self.db.execute('UPDATE ai_cases SET urls=?,image_id_hash=?,memory_id=?,history_sent=? WHERE chat_id=? AND message_id=?',
                        (json.dumps(item.get('urls',[])),item.get('image_id_hash',''),item.get('memory_id',0),item.get('history_sent',0),item['cid'],item['mid']))
        return dict(self.db.execute("SELECT * FROM ai_cases WHERE chat_id=? AND message_id=?",(item['cid'],item['mid'])).fetchone())

    def update_case(self, case_id, **changes):
        allowed={'ai_repeat_level','ai_counted_at','ai_check','check_score','status','stage','strike','until_at','previous','attempts','next_at'}
        if not changes or set(changes)-allowed:
            raise ValueError("invalid_case_update")
        changes['updated_at']=int(time.time())
        self.db.execute('UPDATE ai_cases SET '+','.join(k+'=?' for k in changes)+' WHERE id=?', (*changes.values(),case_id))

    def candidates(self,item):
        """Avoid loading unrelated templates on the poll thread, particularly for every photo."""
        cid=item['cid']
        for column,value in (('fingerprint', item['fingerprint']),('image_id_hash',item.get('image_id_hash')),
                             ('image_hash',item.get('image_hash'))):
            if value:
                row=self.db.execute(f"SELECT * FROM ai_memory WHERE chat_id=? AND {column}=? AND active=1 "
                                    "ORDER BY id DESC LIMIT 1",(cid,value)).fetchone()
                if row:
                    yield dict(row)
                    return
        if item['targets']:
            for row in self.db.execute(
                "SELECT * FROM ai_memory WHERE chat_id=? AND domains=? AND active=1 ORDER BY id DESC LIMIT 32",
                (cid,json.dumps(item['targets']))):
                yield dict(row)

    def memory(self, cid):
        return [dict(r) for r in self.db.execute("SELECT * FROM ai_memory WHERE chat_id=? AND active=1 ORDER BY id DESC LIMIT 1000",(cid,))]

    def feedback(self, cid, case_id, actor, label):
        case=self.case(cid,case_id)
        if not case or case['source']=='rule' or label not in ('ad','normal'):
            raise ValueError("invalid_feedback")
        if case["reason"]==NICKNAME_CASE:
            if label=="ad":
                raise ValueError("invalid_feedback")
        elif case["source"]=="sweep":
            from .sweeps import Sweeps
            if (case["stage"]!="none" and not (case["stage"] in ("mute_wait","verify_wait") and label=="normal")
                    or case["reason"]!="sweep_review" and not (case["reason"] in ("sweep_flood","sweep_copy","context_review","external_flood","channel_campaign") and label=="normal")
                    or label=="ad" and not Sweeps.can_memorize(case)):
                raise ValueError("invalid_feedback")
        with self.transaction():
            self.db.execute("INSERT INTO ai_feedback(chat_id,case_id,actor,label,created_at) VALUES(?,?,?,?,?)",(cid,case_id,actor,label,int(time.time())))
            if case["stage"]=="verify_wait":
                self.update_case(case_id,stage="none",next_at=0,previous="{}")
            if case["ai_check"]=="checking":
                self.update_case(case_id,ai_check="")
            if label=='ad':
                self.db.execute("INSERT INTO ai_memory(chat_id,case_id,fingerprint,text,domains,image_hash,perceptual,actor,created_at) VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(chat_id,fingerprint) DO UPDATE SET active=1,actor=excluded.actor,case_id=excluded.case_id",
                    (cid,case_id,case['fingerprint'],case['text'],case['domains'],case['image_hash'],case['perceptual'],actor,int(time.time())))
                self.db.execute('UPDATE ai_memory SET urls=?,image_id_hash=? WHERE chat_id=? AND fingerprint=?',
                                (case['urls'],case['image_id_hash'],cid,case['fingerprint']))
                self.update_case(case_id,status='confirmed')
            else:
                self.db.execute("UPDATE ai_memory SET active=0 WHERE chat_id=? AND (fingerprint=? OR case_id=?)",(cid,case['fingerprint'],case_id))
                if case['memory_id']:
                    self.db.execute('UPDATE ai_memory SET active=0 WHERE chat_id=? AND id=?',(cid,case['memory_id']))
                self.db.execute("INSERT OR REPLACE INTO ai_lists VALUES(?,?,?,?,?)",(cid,'normal_fingerprint',case['fingerprint'],actor,int(time.time())))
                self.update_case(case_id,status='corrected',ai_counted_at=0)
                # Correcting ANY supporting post revokes that round once, even after expiry.
                self.db.execute(
                    "UPDATE ai_cases SET ai_repeat_level=0 WHERE chat_id=? AND user_id=? AND ai_repeat_level>0 "
                    "AND EXISTS (SELECT 1 FROM json_each(ai_cases.previous,'$.repeat_ids') WHERE value=?)",
                    (cid,case['user_id'],case_id))
            self.db.execute("DELETE FROM ai_cache WHERE chat_id=?",(cid,))
        return self.case(cid,case_id)

    def prune(self):
        now=int(time.time())
        self.db.execute("DELETE FROM unified_candidates WHERE sent<?",(now-43200,))
        self.db.execute("DELETE FROM guard_edits WHERE changed<?",(now-2*86400,))
        self.db.execute("DELETE FROM ai_repeat_since WHERE user_id<>0 AND since<?",
                        (now-max(REPEAT_CHOICES["ai_repeat_hours"])*3600,))
        self.db.execute("UPDATE ai_cases SET ai_counted_at=0 WHERE ai_counted_at>0 AND ai_counted_at<?",
                        (now-max(REPEAT_CHOICES["ai_repeat_hours"])*3600,))
        self.db.execute("DELETE FROM ai_cache WHERE expires_at<?",(now,))
        self.db.execute("DELETE FROM ai_seen WHERE updated_at<?",(now-2*86400,))
        for row in self.db.execute('SELECT chat_id FROM chats').fetchall():
            cid=row['chat_id']; cutoff=now-self.config(cid)['retention_days']*86400
            self.db.execute("UPDATE ai_cases SET text='' WHERE chat_id=? AND created_at<? AND text<>''",(cid,cutoff))
            self.db.execute("UPDATE ai_cases SET urls='[]' WHERE chat_id=? AND created_at<? AND urls<>'[]'",(cid,cutoff))
        self.db.execute("DELETE FROM ai_requests WHERE created_at<? AND status<>'pending'",(now-90*86400,))
        self.db.execute("DELETE FROM ai_operations WHERE created_at<?",(now-7*86400,))
