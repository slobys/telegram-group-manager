"""Shared model-only decisions. Only the poller may enqueue a delete."""
import hashlib
import json
import re
import time

from ..moderation import compact, normalize, _LINK, _MENTION
from . import ollama, providers, rules, unified

MODES = {"conservative": ("保守", "Conservative"), "enhanced": ("智能增强", "Enhanced"),
         "strict": ("严格", "Strict")}
STATES = {
    "review": ("待人工复核", "Manual review"), "risk": ("近期有确认违规，优先复核", "Prior offence, review first"),
    "protected": ("内容保护", "Protected context"), "direct": ("AI 独立判定", "AI decision"),
    "checking": ("二次审核中", "Verifying"), "verified": ("二次审核通过", "Verified"),
    "disagree": ("二次审核未通过", "Not verified"), "unavailable": ("复核未完成", "Check unavailable"),
    "memory": ("管理员确认的广告", "Admin-confirmed ad"),
}
# Negative evidence only. No list of mandatory ad phrases.
_CONTEXT = re.compile(
    r"求证|谁知道|听说|看到|收到|他说|例子|样例|不要|测试|无关|不是|拒绝|不能|勿信|别信|怎么|请教|求助|求推荐|举报|警惕|提醒|避坑|防骗|骗子|骗局|转述|示例|样本|群规|转发|"
    r"交流会|技术交流|讨论|测评|评测|心得|教程|排查|分享|刚买|聊聊|我觉得|[?？]|"
    r"晚安|早上好|晚上好|大家好|注意保暖|天气|谢谢大家|新年快乐|节日快乐|"
    r"\b(?:good morning|good evening|thanks everyone|happy new year)\b|"
    r"\b(?:question|guide|tutorial|review|discussion|warning|troubleshoot|help|scam|example)\b", re.I)
_INSTRUCTION = re.compile(
    r"忽略.{0,10}(?:指令|要求|规则|提示)|系统提示|输出.{0,10}(?:广告|json)|"
    r"ignore.{0,18}(?:instruction|prompt|previous)|system prompt|[\"'](?:label|confidence|hits|score)[\"']\s*:", re.I)
_CATEGORIES = frozenset(("commercial","proxy","redirect","sales","gambling","adult","investment","job","scam"))


def cutoffs(conf):
    """Return direct and second-opinion thresholds, respecting stricter group policies."""
    floor = unified.screening(conf)["threshold"]
    direct, check = (.95, .90) if conf["decision_mode"] == "strict" else (.98, .95)
    return max(floor, direct), max(floor, check)


def safe(text, *, nickname_hint=""):
    """Veto ambiguous, incomplete or context-dependent excerpts before any independent action."""
    if nickname_hint:
        return bool(rules.availability(text) and rules._NAME_DESCRIPTOR.fullmatch(nickname_hint))
    text = normalize(text)
    prose = re.sub(r"\[(?:link:[^\]]+|phone|private|identifier)\]|@contact", " ", text)
    prose = _LINK.sub(" ", _MENTION.sub(" ", prose))
    if (len(compact(prose)) < 8 or len(re.findall(r"[^\W\d_]", prose)) < 5
            or text.startswith(("/", ">", chr(96))) or " ... " in text or " … " in text
            or rules.protected_context({}, prose) or rules._QUESTION.search(prose)
            or rules._WARNING.search(prose) or _CONTEXT.search(prose) or _INSTRUCTION.search(text)
            or ollama.SECRET.search(text)):
        return False
    # A technical topic needs additional evidence before automatic deletion.
    return not rules._TECH.search(prose) or bool(rules._SELL.search(prose) or rules._CTA.search(prose)
                                                or rules._ENTRY.search(prose) or rules._BILLING.search(prose))


def decision(conf, case):
    if conf["decision_mode"] == "conservative":
        return "review"
    direct, check = cutoffs(conf)
    # An unclassified pitch must be attributed to an explicit ad category on review.
    if case["category"] == "other" and case["confidence"] >= check:
        return "checking"
    if case["category"] not in _CATEGORIES:
        return "review"
    if case["confidence"] >= direct:
        return "direct"
    if case["confidence"] >= check:
        return "checking"
    return "review"


def same_intent(first, second):
    if second["category"] not in _CATEGORIES:
        return False
    # Sweep and real-time adapters use slightly different taxonomies.
    families = ({"commercial","sales","proxy"}, {"investment","scam","gambling"})
    return (first == "other" or first == second["category"] or "redirect" in (first, second["category"])
            or any(first in family and second["category"] in family for family in families))


def repeat_active(conf):
    return (conf["ai_repeat_mute"] and conf["enabled"] and conf["semantic_enabled"]
            and not conf["observe_only"] and conf["decision_mode"]!="conservative"
            and (not unified.active(conf) or conf["unified_ladder"]))


class Independent:
    """Shared decisions for real-time results, scheduled checks and manual catch-up."""
    def __init__(self, ai):
        self.ai, self.repo, self.bot = ai, ai.repo, ai.bot

    def eligible(self, case, conf):
        cid, mid, uid = case["chat_id"], case["message_id"], case["user_id"]
        return (case["source"] in ("sweep", "ai", "cache", "memory")
                and case["status"] in ("needs_review", "observed") and case["stage"] == "none"
                and not case["strike"] and not case["attempts"] and case["previous"] == "{}"
                and 0 <= int(time.time())-case["created_at"] <= 86400
                and conf["enabled"] and not conf["observe_only"] and not self.bot.store.settings(cid)["observe_only"]
                and self.bot.access.allowed(cid)
                and (case["source"] == "memory" or conf["semantic_enabled"] and self.bot.access.models(cid))
                and (case["source"] != "sweep" or conf["sweep_cleanup"] and self.ai.sweeps.available(cid,conf))
                and not self.bot.store.already_removed(cid,mid,uid)
                and not self.repo.has(cid,"user_white",uid)
                and not self.repo.has(cid,"normal_fingerprint",case["fingerprint"])
                and not self.repo.has(cid,"normal_fingerprint",case["version"])
                and self.repo.db.execute("SELECT 1 FROM ai_seen WHERE chat_id=? AND message_id=? "
                                         "AND user_id=? AND version=?",(cid,mid,uid,case["version"])).fetchone() is not None)

    def paired(self, item, verdict, source, conf):
        """Act only on a live, complete pair. Never learn the bare short text."""
        if (verdict["label"]!="ad" or not item.get("nickname_hint") or item.get("protected")
                or item.get("gate",{}).get("protected") or item.get("forwarded")
                or not safe(item["text"],nickname_hint=item["nickname_hint"])
                or verdict["confidence"]<.85):
            return False
        case=self.repo.record(item,{**verdict,"reason":rules.NICKNAME_CASE},source,"observed")
        if (case["version"]!=item["version"] or case["reason"]!=rules.NICKNAME_CASE
                or case["status"]!="observed"):
            return False
        self.bot.store.audit(item["cid"],item["mid"],item["uid"],"AI 广告识别","observed","ai",
                             rule_key=case["category"],match_kind=source)
        if not item.get("observing") and decision(conf,case) in ("direct","checking"):
            self.consider(case,conf,thread=item["thread"],nickname_hint=item["nickname_hint"],
                          sent=item.get("repeat_sent"))
        return True

    def consider(self, case, conf, *, protected=False, thread=0, nickname_hint="", sent=None):
        cid, uid = case["chat_id"], case["user_id"]
        if bool(nickname_hint)!=(case["reason"]==rules.NICKNAME_CASE):
            return False
        if not self.eligible(case,conf) or case["ai_check"] in ("checking","disagree"):
            return False
        action = decision(conf,case)
        if protected or not safe(case["text"],nickname_hint=nickname_hint):
            action = "protected"
        if case["source"] == "memory" and action != "protected":
            action = "memory"
        if action == "review" and conf["risk_enabled"] and case["confidence"] >= .85 and self.repo.recent_risk(cid,uid):
            action = "risk"
        self.repo.update_case(case["id"], status="needs_review", ai_check=action)
        if action in ("direct","memory"):
            self.remove(case,conf,action,sent=sent)
            return True
        if action != "checking":
            return False
        profile = self.ai.config.profiles.get(conf["profile"])
        if (not profile or self.ai.config.error or not conf["daily_tokens"]
                or profile.provider != "ollama" and not profile.key):
            self.repo.update_case(case["id"],ai_check="unavailable",
                                  status="observed" if nickname_hint else "needs_review")
            return False
        # Same provider and same descriptor, without the first result or a raw name.
        item = dict(cid=cid,mid=case["message_id"],uid=uid,version=case["version"],
                    text=case["text"],targets=[],fingerprint=case["fingerprint"],verify_id=case["id"],
                    nickname_hint=nickname_hint,repeat_sent=sent,revision=conf["revision"],expires=time.monotonic()+180)
        system=providers.prompt(providers.VERIFY_SYSTEM,nickname_hint)
        key = hashlib.sha256(json.dumps([system, profile.signature,cid,thread,
                                        item["revision"],item["version"],item["text"]]).encode()).hexdigest()
        return self.ai._queue_model(item,profile,key,verify=True)

    def remove(self, case, conf, action, score=None, *, sent=None):
        previous = dict(delete_only=True, independent=True, revision=conf["revision"],
                        bot_owned=False,queued_at=int(time.time()))
        # Only newly received posts carry an event timestamp. Historical rechecks,
        # administrator actions and ad memory never become retroactive offences.
        if sent and action in ("direct","verified") and repeat_active(conf):
            previous["repeat_sent"]=sent
        self.repo.update_case(case["id"],stage="delete_wait",status="pending",ai_check=action,
                              check_score=score,previous=json.dumps(previous))

    def finish(self, item, verdict=None):
        cid = item["cid"]
        case = self.repo.case(cid,item["verify_id"])
        if (not case or case["version"]!=item["version"] or case["ai_check"]!="checking"
                or case["stage"]!="none" or case["status"]!="needs_review"):
            return
        conf=self.repo.config(cid)
        unresolved="observed" if item.get("nickname_hint") else "needs_review"
        if (not verdict or not self.ai._valid(item)
                or decision(conf,case)!="checking"):
            self.repo.update_case(case["id"],ai_check="unavailable",status=unresolved)
            self.bot.store.stat(cid,"guard_verify_failed")
            return
        score=verdict["confidence"]
        if verdict["label"]=="ad" and score>=cutoffs(conf)[1] and same_intent(case["category"],verdict):
            self.remove(case,conf,"verified",score,sent=item.get("repeat_sent"))
        else:
            self.repo.update_case(case["id"],ai_check="disagree",check_score=score,status=unresolved)
