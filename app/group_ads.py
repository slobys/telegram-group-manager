"""Opt-in group-wide evidence window for unrelated, irregular promotion types."""

import re
import time

from .moderation import allowed, extract_domains, obfuscated_domains, normalize_domain
from .rotation import MAX_ROWS, RotationGuard, classify_prose, vetted

REASON = "全群广告行为检测"
# A different topic, timing or writing style contributes no evidence by itself.
# Each message must have its own pitch. Err on the side of missing commentary.
_DISCUSSION = re.compile(
    r"注意|上当|有事私|上班|今天兼职|交流|经验|避坑|警告|不要理|别理|举报|辟谣|"
    r"虚假|别信|别买|不可信|不相信|不要信|不建议|不可能|不售|不卖|无法|不能|"
    r"骗局|诈骗|骗钱|被.{0,4}骗|远离|小心|风险提示|广告|慎重|谨防|拒绝|"
    r"我觉得|我认为|据说|听说|他说|她说|说是|这种|那种|不是|如何|怎么|"
    r"是不是|例子|例如|样本|文案|测试|拦截|求证|辨别|[真假]的|可靠吗"
)
_BET = re.compile(
    r"(?:足球|篮球|球赛){1,2}(?:包赢|稳赚|稳赢)(?:日赚|日入|每天赚)[0-9一二三四五六七八九十百千万]{1,7}元?"
)
_SELL = re.compile(r"出售|售卖|下单|订购|抢购|购买|买一送一|代充|代开|限时抢购")
_GUARANTEE = re.compile(r"保本|翻倍|稳赚|零风险|日收益\d")


def classify(message):
    evidence = vetted(message)
    if not evidence:
        return None
    _, body, _ = evidence
    if _DISCUSSION.search(body):
        return None
    if _BET.fullmatch(body):
        return "gambling", 2
    hit = classify_prose(*evidence)
    if not hit or hit[1] != 2:
        return None
    # A price, thank-you, discussion of a provider, or a generic DM alone
    # is especially ambiguous in a technology group.
    category = hit[0]
    if category in ("proxy", "sim", "membership") and not _SELL.search(body):
        return None
    if category == "investment" and not _GUARANTEE.search(body):
        return None
    return hit


def select(rows, s):
    """Bound the number of contributors to recheck and individual deletions."""
    rows = rows[-12:]
    if (
        len(rows) < s["groupad_limit"]
        or len({r["uid"] for r in rows}) < s["groupad_users"]
        or len({r["category"] for r in rows}) < s["groupad_types"]
    ):
        return []
    return rows


class GroupAdGuard(RotationGuard):
    table = "group_ads"
    prefix = "groupad_"
    reason = REASON
    select = staticmethod(select)

    def classify(self, message):
        hit = classify(message)
        if not hit:
            return None
        domains = extract_domains(message) + obfuscated_domains(
            message.get("text") or message.get("caption") or ""
        )
        for row in (message.get("reply_markup") or {}).get("inline_keyboard", ()):
            domains.extend(normalize_domain(b["url"]) for b in row if b.get("url"))
        if domains:
            cid = message["chat"]["id"]
            trusted = [r["key"] for r in self.bot.store.filters(cid, "domain")]
            trusted.extend(self.bot.ai.repo.listed(cid, "domain_white"))
            if any(domain and allowed(domain, trusted) for domain in domains):
                return None
        return hit

    def topic(self, message, s):
        return 0 if s["groupad_topics"] else super().topic(message, s)

    def trim(self, scope):
        cid, topic, _ = scope
        self.db.execute(
            "DELETE FROM group_ads WHERE chat_id=? AND mid IN "
            "(SELECT mid FROM group_ads WHERE chat_id=? AND topic=? "
            "ORDER BY sent DESC,mid DESC LIMIT -1 OFFSET ?)",
            (cid, cid, topic, MAX_ROWS),
        )

    def _matches(self, key, s):
        cid, mid = key[:2]
        rows = self.db.execute(
            "SELECT r.* FROM group_ads r JOIN group_ads anchor "
            "ON anchor.chat_id=r.chat_id AND anchor.topic=r.topic "
            "WHERE r.chat_id=? AND anchor.mid=? AND r.mid<=anchor.mid AND r.sent<=anchor.sent "
            "AND r.expires>=? AND r.fingerprint<>'' AND NOT EXISTS "
            "(SELECT 1 FROM ai_lists a WHERE a.chat_id=r.chat_id AND "
            "((a.kind='user_white' AND a.value=CAST(r.uid AS TEXT)) OR "
            "(a.kind='normal_fingerprint' AND a.value=r.fingerprint))) ORDER BY r.sent,r.mid",
            (cid, mid, int(time.time())),
        ).fetchall()
        if len(key) > 2:
            rows = [r for r in rows if r["mid"] in key[2]]
        if not rows or rows[-1]["mid"] != mid:
            return []
        return select(rows, s)
