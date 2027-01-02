"""Long-window, per-sender promotion detection. No prose or destinations are retained."""

from collections import deque
import re
import time

from . import ad_copy, ad_templates, promotion, similar_ads
from .ai_guard.rules import prepare
from .api import TelegramAPIError
from .cross_flood import _metadata
from .moderation import _LINK, compact

REASON = "低频刷屏"
GAP = 300
MAX_ROWS = 100
_SPLIT = {f"cross_tpl_{k}": True for k in ("handles", "links", "contacts", "tails")}
_REWARD = re.compile(
    r"(?:赚|挣|铮|賺)(?:钱|米|零花|外快|佣金|收益|现金|[0-9])|日结|返佣|返现|领佣金|"
    r"兼职|招聘|接单|新人红包|领红包|限时优惠|免费领|福利放送|稳赚|日赚|日入|代刷|特价|低价|出售"
)
_INVITE = re.compile(
    r"(?:点开?|看|戳|进|点击|入口在?|详情[在见]?|查看)(?:我的?|个人)?(?:头[像象]|主[页頁]|简介|签名|资料|置顶)"
    r"|私[聊信我]|联系(?:我|客服)|加我|进群|加群|找我|扫码(?:领取|加入|进群)"
)
# Unlinked bait needs a complete task + earnings pitch. Never match a substring
# of a longer story, denial or question about the same task.
_TASK = r"(?:(?:刷|唰|看)(?:短?视频|抖音|斗音|快手)|(?:短?视频|抖音|快手)点赞|做任务)"
_CLAIM = (
    r"(?:也|就|即可|轻松|就能|也能|能|可以)?"
    r"(?:(?:赚|挣|铮)(?:钱|米|零花钱?|外快|现金|佣金)|(?:日赚|日入|每天赚)[0-9一二三四五六七八九十百千万]{1,7}元?)"
)
_TASK_PITCH = re.compile(
    rf"(?:动动手指?|看看|每天[0-9]{{1,2}}分钟)?(?:{_TASK}{_CLAIM}|{_CLAIM}(?:动动手指?)?{_TASK})"
)
_REPORT = re.compile(
    r"举报|不信|不要|别去|骗人|发广告|收到|我发现|有人|引流|真的假的|[?？“”‘’「」『』]|"
    r"求(?:个|一|低价|特价|推荐|助|购)|我(?:在做|试过|昨天|今天|之前|最近|刚|用过|买过)|"
    r"我有一|下班|去年|昨天|上周|曾经|发了|转发|以前|分享一下|遇到|警惕|避雷|"
    r"哪里|哪儿|在哪|讨论|推荐这个|求个|能不能|买不到|什么价|靠谱吗"
)
_SALE = re.compile(r"出售|售卖|接单|出租|代购|另售|现货|限时抢购|\b(?:selling|for sale)\b", re.I)


def promotion_evidence(message, *, protect=True):
    """Return only vetted visible prose and contact evidence, never URL contents."""
    text = message.get("text") or message.get("caption") or ""
    if (
        not text
        or len(text) > 1500
        or message.get("sender_chat")
        or promotion.quoted_or_code(message)
        or any(
            message.get(k)
            for k in (
                "forward_origin",
                "forward_from",
                "forward_from_chat",
                "forward_date",
                "via_bot",
                "is_automatic_forward",
            )
        )
    ):
        return False
    # A domain like example.org must not turn the surrounding pitch into an "example".
    surrounding = _LINK.sub(" ", text)
    folded = similar_ads._fold(surrounding)
    if promotion.invoice_pitch(message) or promotion.recruitment(message) in ("piecework", "income_recruitment"):
        # Use the same whole-message decision before generic question vetoes.
        return text, compact(folded), False
    if (
        ad_copy._protected(surrounding, protect, folded)
        or _REPORT.search(folded)
        or _REPORT.search(compact(folded))
    ):
        return False
    try:
        parts = ad_templates._extract(message, _SPLIT, _metadata(message))
    except (ValueError, UnicodeError):
        return False
    prose = parts[0] if parts else surrounding
    if not prose.strip():
        return False
    # Use visible prose only. A sale keyword inside a link or handle is not an offer.
    body = compact(similar_ads._fold(prose)) if parts else compact(folded)
    return prose, body, bool(parts)


def promotional(message):
    """Require an independent commercial signal in every message, never just a timer."""
    evidence = promotion_evidence(message)
    if not evidence:
        return False
    prose, body, contact = evidence
    visible = {"text": prose}
    if promotion.detect(visible, has_contact=contact):
        return True
    if _TASK_PITCH.fullmatch(body) and not promotion._QUOTED.search(message.get("text") or message.get("caption")):
        return True
    invite = contact or _INVITE.search(body) or similar_ads._INVITE.search(prose)
    # “免费领取” by itself is one benefit, never both a benefit and an invitation.
    if not invite:
        invite = any(m[0] != "领取" for m in similar_ads._CTA.finditer(prose))
    if not invite and not _SALE.search(prose):
        return False
    return bool(
        similar_ads.first_signals(visible, has_contact=contact) or invite and _REWARD.search(body)
    )


class SlowFlood:
    def __init__(self, bot):
        self.bot = bot
        self.db = bot.store.db
        self.pending = deque(maxlen=128)
        self.next_expiry = self.pause_until = 0

    def discard(self, cid, mid):
        # Keep a tombstone until expiry so a replay of the original cannot undo an edit.
        self.db.execute(
            "UPDATE slow_promotions SET fingerprint='' WHERE chat_id=? AND mid=?", (cid, mid)
        )

    def reject(self, item):
        self.db.execute(
            "UPDATE slow_promotions SET fingerprint='' WHERE chat_id=? AND mid=? AND fingerprint=?",
            (item["cid"], item["mid"], item["version"]),
        )

    def removed(self, cid, ids):
        # Completed ads still count in the rolling window, even after audit log rotation.
        self.db.executemany(
            "UPDATE slow_promotions SET removed=1 WHERE chat_id=? AND mid=?", ((cid, mid) for mid in ids)
        )

    def record(self, message, settings, now):
        if not settings["anti_flood"] or settings["slow_mode"] == "off":
            return None
        cid, uid, mid = message["chat"]["id"], message["from"]["id"], message["message_id"]
        topic = message.get("message_thread_id") or 0
        sent = message.get("date", now)
        if (
            type(sent) is not int
            or not now - 300 <= sent <= now + 30
            or not mid
            or not promotional(message)
            or self.bot.ai.repo.has(cid, "user_white", uid)
        ):
            return None
        fp = prepare(message, fingerprint_only=True)
        if self.bot.ai.repo.has(cid, "normal_fingerprint", fp):
            return None
        scope = cid, uid, topic
        added = self.db.execute(
            "INSERT OR IGNORE INTO slow_promotions(chat_id,uid,topic,mid,sent,expires,fingerprint) "
            "VALUES (?,?,?,?,?,?,?)",
            (*scope, mid, sent, sent + settings["slow_hours"] * 3600, fp),
        )
        if not added.rowcount:
            return None
        self.db.execute(
            "DELETE FROM slow_promotions WHERE chat_id=? AND uid=? AND topic=? AND mid IN "
            "(SELECT mid FROM slow_promotions WHERE chat_id=? AND uid=? AND topic=? "
            "ORDER BY sent DESC,mid DESC LIMIT -1 OFFSET ?)",
            (*scope, *scope, MAX_ROWS),
        )
        key = (*scope, mid)
        rows = self._matches(key, settings, now)
        if rows:
            if settings["observe_only"] or settings["slow_mode"] == "observe":
                self.bot.store.audit(cid, mid, uid, REASON, "observed")
            else:
                return (*key, tuple((r["mid"], r["fingerprint"]) for r in rows))
        return None

    def _matches(self, key, settings, now):
        cid, uid, topic, mid = key[:4]
        rows = self.db.execute(
            "SELECT mid,sent,removed,fingerprint FROM slow_promotions AS s WHERE chat_id=? AND uid=? AND topic=? "
            "AND expires>=? AND fingerprint<>'' AND NOT EXISTS (SELECT 1 FROM ai_lists AS a "
            "WHERE a.chat_id=s.chat_id AND a.kind='normal_fingerprint' AND a.value=s.fingerprint) "
            "ORDER BY sent,mid",
            (cid, uid, topic, now),
        ).fetchall()
        if len(key)>4:
            rows = [r for r in rows if (r["mid"],r["fingerprint"]) in key[4]]
        if not rows or rows[-1]["mid"] != mid:
            return []
        # Count separate episodes, including the trigger. A burst of album items is one episode.
        count, latest = 0, None
        for row in reversed(rows):
            if latest is None or latest - row["sent"] >= GAP:
                latest = row["sent"]
                count += 1
        return rows if count >= settings["slow_limit"] else []

    def process(self, key, attempt=0, deadline=None):
        cid, uid, _, mid = key[:4]
        if not self.bot.access.allowed(cid):
            return
        now = time.monotonic()
        deadline = now + 120 if deadline is None else deadline
        if now >= deadline:
            return
        if now < self.pause_until:
            self.pending.append((self.pause_until, key, attempt, deadline))
            return
        store = self.bot.store
        settings = self.bot.ai.unified.settings(cid)
        if (
            not settings["anti_flood"]
            or settings["slow_mode"] != "enforce"
            or settings["observe_only"]
            or self.bot.ai.repo.has(cid, "user_white", uid)
        ):
            return
        rows = self._matches(key, settings, int(time.time()))
        if not rows or not self.bot.can_target(cid, uid):
            return
        if not self.bot.bot_can(cid, "can_delete_messages"):
            store.audit(cid, mid, uid, REASON, "failed")
            return
        ids = [mid]
        try:
            if not rows[-1]["removed"] and not store.already_removed(cid, mid, uid):
                success = self.bot.api.call("deleteMessage", chat_id=cid, message_id=mid) is True
                store.audit(cid, mid, uid, REASON, "deleted" if success else "failed")
                if not success:
                    return
                self.bot.mark_removed(cid, [mid])
                store.stat(cid, "deleted")
                if settings.get("unified"):
                    self.bot.ai.unified.after_delete(cid,mid,uid,rows[-1]["fingerprint"],key[2],"slow",sent=rows[-1]["sent"])
            if settings.get("unified") and not settings["unified_history"]:
                return
            ids = [
                r["mid"]
                for r in rows[:-1]
                if not r["removed"] and not store.already_removed(cid, r["mid"], uid)
            ]
            if (
                not ids
                or not self.bot.can_target(cid, uid)
                or not self.bot.bot_can(cid, "can_delete_messages")
            ):
                return
            success = self.bot.api.call("deleteMessages", chat_id=cid, message_ids=ids) is True
            if success:
                self.bot.mark_removed(cid, ids)
                store.stat(cid, "flood_cleanup_requested", len(ids))
            for old in ids:
                store.audit(cid, old, uid, REASON, "cleared" if success else "failed")
        except TelegramAPIError as exc:
            for failed in ids:
                store.audit(cid, failed, uid, REASON, "failed")
            due = time.monotonic() + max(
                2 ** (attempt + 1), exc.retry_after if type(exc.retry_after) is int else 0
            )
            if exc.error_code == 429:
                self.pause_until = due
            if (
                attempt < 2
                and due < deadline
                and (exc.error_code in (None, 429) or exc.error_code >= 500)
            ):
                self.pending.append((due, key, attempt + 1, deadline))

    def retry(self):
        now = time.monotonic()
        if now >= self.next_expiry:
            self.db.execute("DELETE FROM slow_promotions WHERE expires<?", (int(time.time()),))
            self.next_expiry = now + 300
        for _ in range(len(self.pending)):
            due, key, attempt, deadline = self.pending.popleft()
            if now < due:
                self.pending.append((due, key, attempt, deadline))
            else:
                self.process(key, attempt, deadline)
