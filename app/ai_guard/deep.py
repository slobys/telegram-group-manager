"""Local-only context and coordination evidence. No Telegram or model side effects."""
from collections import OrderedDict, deque
import re
import time

MODES = {
    "economy": ("节能", "Economy"), "enhanced": ("智能增强", "Enhanced"),
    "deep": ("AI 深度管理", "AI deep management"), "live": ("AI 实时管理", "AI live review"),
    "legacy": ("沿用原设置", "Previous settings"),
}
LIMITS = {"context_limit": (0, 3, 5, 10), "cross_authors": (0, 3, 4, 5)}
SETTINGS = {*LIMITS, "management_mode", "batch_auto"}
ACTIVE = ("deep", "live")
FAST = {"sweep_minutes": 1, "sweep_count": 10}


def proactive(conf):
    return conf.get("decision_mode") == "proactive" and conf.get("management_mode") in ACTIVE


EXCLUDE = re.compile(
    r"签到|打卡|接龙|抽奖|口令|投票|报名|报到|复读|提醒|通知|恭喜|节日|快乐|感谢|晚安|早上好|参加|集合|会议|放假|收到|"
    r"不要|别信|诈骗|举报|防骗|避雷|广告|报错|失败|故障|更新|版本|教程|配置|断网|无法|怎么|了吗|"
    r"openwrt|github|vpn|error|timeout|not found|[?？]|https?://|[@\[\]]", re.I)
PITCH = re.compile(
    r"抢|名额|限量|优惠|限时|特价|折扣|促销|下单|订购|热卖|包邮|返现|包过|佣金|返利|兼职|日结|"
    r"秒到|免费领|联系我|私信|私聊|加我|看我|主页|进群|sale\b|order now|dm me", re.I)


def active(conf):
    return conf["management_mode"] in ACTIVE and conf["sweep_behavior"]


def defaults(current, changes, local):
    """Same expansion for an admin preview and the actual write. Never arm enforcement."""
    changes = dict(changes)
    mode = changes.get("management_mode")
    if mode in ACTIVE or mode in ("economy","enhanced"):
        changes["ad_mode"] = {"live":"full","economy":"economy"}.get(mode, "enhanced")
    if {"sweep_minutes","sweep_count"} & changes.keys():
        changes["batch_auto"] = False
    elif mode in ("economy","enhanced") and current["batch_auto"] and current["sweep_minutes"] and not current["history_enabled"]:
        changes["sweep_minutes"] = 0
    elif mode in ACTIVE:
        changes["batch_auto"] = True
    target = {**current, **changes}
    switch = target["profile"] != current["profile"]
    first = switch and not current["sweep_minutes"] and current["profile"] == "default"
    if first and target["batch_auto"] and local:
        changes["batch_auto"]=True
    if (local and target["management_mode"] in ACTIVE and target["batch_auto"]
            and all(target[k] for k in ("enabled","semantic_enabled","daily_tokens"))
            and (mode in ACTIVE or (not current["sweep_minutes"] and
                 (first or changes.get("enabled") or changes.get("semantic_enabled")
                  or not current["daily_tokens"] and changes.get("daily_tokens"))))
            and "sweep_minutes" not in changes):
        changes.update(FAST, batch_auto=True)
    return changes


class Recent:
    """Short redacted snippets for eligible text only, separate from classification/strike history."""
    def __init__(self):
        self.groups = OrderedDict()

    def forget(self, cid, ids=None):
        if ids is None:
            self.groups.pop(cid, None)
        elif cid in self.groups:
            for mid in ids:
                self.groups[cid].pop(mid, None)

    def forget_user(self,cid,uid):
        self.forget(cid,[mid for mid,entry in self.groups.get(cid,{}).items() if entry[0]==uid])

    def remember(self, row, conf, text):
        cid, mid = row["cid"], row["mid"]
        if not text or not conf["context_limit"] or not active(conf):
            return
        bucket = self.groups.setdefault(cid, OrderedDict())
        self.groups.move_to_end(cid)
        while len(self.groups) > 48:
            self.groups.popitem(last=False)
        bucket[mid] = (row["uid"], row["thread"], time.monotonic(), text[:40])
        bucket.move_to_end(mid)
        while len(bucket) > min(500,conf["sweep_capacity"]):
            bucket.popitem(last=False)

    def expire(self):
        cutoff = time.monotonic()-10800
        for bucket in self.groups.values():
            while bucket and next(iter(bucket.values()))[2] < cutoff:
                bucket.popitem(last=False)

    def prior(self, row, conf):
        if (not active(conf) or not conf["context_limit"] or row.get("history_sent")
                or row["mid"] not in self.groups.get(row["cid"],{})):
            return ()
        cutoff = time.monotonic()-10800
        recent = []
        for mid,(uid,topic,stamp,text) in reversed(self.groups.get(row["cid"],{}).items()):
            if stamp < cutoff:
                break
            if (uid == row["uid"] and topic == row["thread"] and mid < row["mid"]
                    and text != row["text"][:40] and text not in recent):
                recent.append(text)
                if len(recent) >= conf["context_limit"]:
                    break
        return tuple(reversed(recent))


def annotate(group, conf, recent, age, limit):
    """Freeze evidence before merging posts. Time is always the original clock for this pass."""
    if not active(conf):
        return
    rows = group["rows"]
    threshold = conf["cross_authors"]
    cohorts, authors = {}, {}
    for row in rows.values():
        row.pop("recent", None)
        row.pop("cohort", None)
        row.pop("distinct", None)
        if not row.get("protected") and not row.get("nickname_hint"):
            context = recent.prior(row, conf)
            if context:
                row["recent"] = context
    for ref in group["history"].values():
        mid = ref["mid"]
        row = rows.get(mid)
        stamp = ref.get("history_sent") or ref["stamp"]
        if ref.get("history_sent") and row and conf["context_limit"]:
            prior = authors.setdefault((ref["thread"],ref["uid"]), deque(maxlen=conf["context_limit"]))
            context = tuple(dict.fromkeys(t for at,t in prior if stamp-at <= age and t != row["text"][:40]))
            if context:
                row["recent"] = context
            prior.append((stamp,row["text"][:40]))
        if not threshold or not ref.get("cross_safe"):
            continue
        cohort = cohorts.setdefault(ref["family"][1:],deque(maxlen=limit))
        while cohort and stamp-cohort[0][0] > age:
            cohort.popleft()
        cohort.append((stamp,mid,ref["uid"]))
        distinct = len({entry[2] for entry in cohort})
        if distinct >= threshold:
            ids = tuple(entry[1] for entry in cohort)
            for candidate in ids:
                if candidate in rows:
                    rows[candidate].update(cohort=ids,distinct=distinct)
                    group["history"][candidate]["cohort"]=ids


def safe_candidate(text):
    return bool(text and not EXCLUDE.search(text) and len(set(text.strip())) >= 4
                and not re.search(r"\d{6,}", text))


REASONS = {
    "white": ("白名单或已纠正", "Exempt or corrected"),
    "protected": ("隐私或上下文保护", "Protected context"),
    "local": ("本地放行，未送审", "Local pass"),
    "queued": ("等待批量审核", "Queued"),
    "submitted": ("已送模型，等结果", "Submitted"),
    "normal": ("模型未报违规", "No hit"),
    "low": ("置信度不足", "Low confidence"),
    "review": ("待复核", "Pending review"),
    "first": ("首发保护", "First post spared"),
    "evidence": ("刷屏证据或置信度不足", "Insufficient spam evidence"),
    "budget": ("今日额度不足", "Daily cap"),
    "overflow": ("队列已满", "Queue full"),
    "expired": ("超过审核时限", "Expired"),
    "offline": ("模型不可用或返回异常", "Model error"),
    "observed": ("仅观察或未开启补删", "Detection only"),
    "pending": ("等待执行", "Pending action"),
    "checking": ("二次复核中", "Verifying"),
    "disagree": ("两次判断不一致", "Verdicts disagree"),
    "missing_permissions": ("机器人权限不足", "Missing permissions"),
    "admin_or_left": ("管理员或已离群", "Admin or left"),
    "retrying": ("操作失败，等待重试", "Retrying"),
    "cancelled": ("消息或设置变化，已取消", "Cancelled"),
    "corrected": ("管理员已纠正", "Corrected"),
    "deleted": ("已删除", "Deleted"),
    "failed": ("执行失败，需复核", "Action failed"),
    "credentials": ("敏感信息，跳过送审", "Sensitive data omitted"),
    "stale": ("设置或消息已变化", "Settings or post changed"),
    "channel_repeat": ("外部频道引用，等待重复证据", "Channel reply, awaiting repeats"),
    "held": ("低分暂留，等新证据复查", "Low score, awaiting new evidence"),
    "waiting_model": ("等待实时模型", "Waiting for live review"),
    "disabled": ("未开启高置信补删", "Cleanup off"),
    "conservative": ("保守策略，仅复核", "Conservative policy"),
    "unknown": ("无可用记录", "No record"),
}


class Diagnostics:
    """Group and message IDs + fixed codes only. Persistent case outcomes take precedence."""
    def __init__(self):
        self.groups = OrderedDict()

    def mark(self, item, code):
        cid, mid = item["cid"], item["mid"]
        bucket = self.groups.setdefault(cid,OrderedDict())
        self.groups.move_to_end(cid)
        while len(self.groups)>48:
            self.groups.popitem(last=False)
        bucket[mid] = (time.monotonic(),code)
        bucket.move_to_end(mid)
        while len(bucket)>1000:
            bucket.popitem(last=False)

    def expire(self):
        cutoff = time.monotonic()-86400
        for bucket in self.groups.values():
            while bucket and next(iter(bucket.values()))[0] < cutoff:
                bucket.popitem(last=False)

    def reason(self, repo, cid, mid):
        code = self.groups.get(cid,{}).get(mid,(0,"unknown"))[1]
        case = repo.db.execute("SELECT status,ai_check,reason,stage,attempts FROM ai_cases "
                               "WHERE chat_id=? AND message_id=?", (cid,mid)).fetchone()
        if not case:
            return code
        status, check, reason, stage, attempts = case
        if status in ("deleted","muted","unmuted") or stage=="mute_wait" or code=="deleted" and status!="corrected":
            return "deleted"
        if status in REASONS and status!="observed":
            return status
        if status=="observed" and code=="unknown":
            return "observed"
        if check in ("review","risk") and code in ("review","low"):
            return "low"
        if stage=="verify_wait":
            return "retrying"
        if check in ("protected","checking","disagree","unavailable"):
            return "offline" if check=="unavailable" else check
        if (reason or "").startswith("[protected]"):
            return "protected"
        if status=="needs_review" and attempts:
            return "retrying" if stage!="none" else "failed"
        return code if code not in ("unknown","submitted","pending","queued","local") else (
            "observed" if status=="observed" else "review")
