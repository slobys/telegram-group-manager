"""Topic-scoped, low-frequency campaigns. Only independently supported ads can be linked."""

from collections import deque
import re
import time

from . import promotion
from .ai_guard.rules import prepare
from .api import TelegramAPIError
from .flood_penalty import apply_penalty
from .slow_flood import GAP, _INVITE, _TASK, _TASK_PITCH, promotion_evidence

REASON = "跨账号低频广告"
MAX_ROWS = 100
# A whole short solicitation can be persuasive even without a link. Keep the
# grammar anchored: never strip an arbitrary preface, warning or conclusion.
_EARN = r"(?:赚|挣|铮)(?:钱|米|零花钱?|外快|现金|佣金|[0-9]{2,6}元?)"
_TASK_AD = re.compile(
    rf"(?:在家|宅家|空闲时间|闲暇时间|手机|每天[0-9]{{1,2}}分钟)?{_TASK}"
    rf"(?:动动手指?|每天|每日|就能|即可)?(?:轻松|就能)?(?:{_EARN}|日[赚入][0-9]{{2,6}}元?)"
)
_RECRUIT = re.compile(
    r"兼职|副业|做任务|点赞任务|刷单|新手任务|任务入口|招募|在家办公|动动手指|视频点赞|招聘|接单"
)
_PITCH = re.compile(rf"{_EARN}|日[赚入][0-9百千万]|月入[0-9百千万]|领佣金|每天赚|动动手")
_BENEFIT = re.compile(rf"{_EARN}|日结|领红包|高薪|佣金|日赚|日入|提成|薪资|按单结算|月入")
_DIRECT = re.compile(r"私聊|私信|私我|加我|联系(?:我|客服)|进群|加群|找我|扫码加入|点击加入|详情见主页")
_REVIEW = re.compile(
    r"求职|找工作|找兼职|找副业|求兼职|我想|我在|我做|我有|我朋友|我家|我找|我用|我买|刚买|我之前|"
    r"亲测|体验|评测|看见|见过|提防|不靠谱|假的|被骗|骗术|套路|别碰|不招|禁止|曝光|分享|反馈|转述|"
    r"招聘会|面试|推荐|帮忙|兼职群里|刚收到|咨询一下|提醒|转给|[吗嘛呢么]|确实|有点累|有问题|看看这个|"
    r"我现在|我们这边|有空找我|这份工作|我的工资|我的薪资|私聊你|这个工作|不敢信|一眼假"
)
_SALES = re.compile(
    r"出售|售卖|低价|特价|限时优惠|促销|下单|订购|全网最低|买一送一|限时折扣|月付\d+元|年付\d+元"
)
_FAMILIES = (
    ("gambling", r"博彩|投注|棋牌|赌[场博]|足球包赢|篮球包赢", r"包赢|稳赚|下注|彩金|赔率|充值送"),
    ("investment", r"投资|理财|带单|跟单|资金盘|套利", r"保本|高收益|稳赚|翻倍|日收益|零风险"),
    ("adult", r"裸聊|成人视频|成人福利|同城约炮", r"预约|福利|上门|付费|一对一"),
    ("proxy", r"机场|代理节点|翻墙节点|vpn套餐|科学上网套餐", _SALES.pattern),
    ("energy", r"波场能量|trx能量|租能量|能量租赁", r"租|特价|低价|免费领"),
    ("sim", r"esim|流量卡|电话卡", _SALES.pattern),
    ("membership", r"会员代充|会员充值|代开会员|会员激活码", _SALES.pattern),
)
_FAMILIES = tuple((name, re.compile(subject), re.compile(offer)) for name, subject, offer in _FAMILIES)


def vetted(message, *, protect=True):
    evidence = promotion_evidence(message, protect=protect)
    if not evidence:
        return None
    prose, body, contact = evidence
    raw = message.get("text") or message.get("caption") or ""
    if (
        not 5 <= len(body) <= 360
        or ((_REVIEW.search(body) or promotion._QUOTED.search(raw))
            and not promotion.invoice_pitch(message)
            and promotion.recruitment(message) not in ("piecework", "income_recruitment"))
        or "⚠" in raw
        or message.get("media_group_id")
    ):
        return None
    return prose, body, contact


def classify(message):
    """Return a narrow ad family and evidence grade. Grade zero requires model review."""
    evidence = vetted(message)
    return classify_prose(*evidence) if evidence else None


def classify_prose(prose, body, contact):
    known = promotion.detect({"text": prose}, has_contact=contact)
    family = {"video_earnings": "job", "piecework": "job", "income_recruitment": "job",
              "gambling_profit": "gambling", "energy_rental": "energy", "invoice_service": "invoice",
              "phone_sale": "phone", "daily_bait": "job"}.get(
        known
    )
    if family:
        return family, 2
    if _TASK_PITCH.fullmatch(body) or _TASK_AD.fullmatch(body):
        return "job", 2
    invitation = _INVITE.search(body) or _DIRECT.search(body)
    if not contact and not invitation:
        return None
    matches = [
        (name, bool(offer.search(body))) for name, subject, offer in _FAMILIES if subject.search(body)
    ]
    if len(matches) > 1:
        return None
    if matches:
        name, offer = matches[0]
        if offer and (
            invitation or re.search(r"出售|售卖|下单|订购|包赢|稳赚|保本|充值送|预约|租赁", body)
        ):
            return name, 2
        return None
    if _BENEFIT.search(body) and (_RECRUIT.search(body) or _PITCH.search(body)):
        return "job", 2
    if _RECRUIT.search(body) and invitation:
        return "job", 0
    return None


def linked(rows, settings):
    """Build a sequence ending at the trigger. Do not sweep skipped posts."""
    needed = max(settings["rotation_limit"], settings["rotation_users"])
    if len(rows) < needed:
        return []
    # A stray message just ahead of the trigger must not define the cadence.
    # Try each possible previous account within the bounded topic index.
    last = rows[-1]
    for i in range(len(rows) - 2, needed - 3, -1):
        previous = rows[i]
        gap = last["sent"] - previous["sent"]
        if gap < GAP or previous["uid"] == last["uid"]:
            continue
        selected = [last, previous]
        for row in reversed(rows[:i]):
            delta = selected[-1]["sent"] - row["sent"]
            if delta < GAP or row["uid"] == selected[-1]["uid"]:
                continue
            if settings["rotation_cadence"]:
                if delta < gap - gap // 4:
                    continue
                if delta > gap + gap // 4:
                    break
            selected.append(row)
            if len(selected) == 12:
                break
        if (
            len(selected) >= needed
            and len({r["uid"] for r in selected}) >= settings["rotation_users"]
            and len({r["uid"] for r in selected if r["grade"] == 2}) >= 2
        ):
            return selected[::-1]
    if settings["rotation_cadence"] and settings.get("flexible") and last["grade"] == 2:
        # A strictly periodic match wins. Irregular waves need strong independent
        # evidence from every selected author, never a model-only first post.
        strong = [r for r in rows if r["grade"] == 2]
        return linked(strong, {**settings, "rotation_cadence": False})
    return []


class RotationGuard:
    # Internal constants only. Neither SQL identifiers nor settings prefixes
    # come from Telegram or the settings database.
    table = "rotation_ads"
    prefix = "rotation_"
    reason = REASON
    select = staticmethod(linked)

    def __init__(self, bot):
        self.bot = bot
        self.db = bot.store.db
        self.pending = deque(maxlen=128)
        self.next_expiry = self.pause_until = 0

    def discard(self, cid, mid):
        self.db.execute(f"UPDATE {self.table} SET fingerprint='' WHERE chat_id=? AND mid=?", (cid, mid))

    def removed(self, cid, ids):
        self.db.executemany(
            f"UPDATE {self.table} SET removed=1 WHERE chat_id=? AND mid=?", ((cid, mid) for mid in ids)
        )

    def claim_penalty(self, cid, mid):
        # A pending AI mute and either long-window rule must share ownership.
        # Keep the evidence for counting and deleting the author's other ads.
        for table in ("rotation_ads", "group_ads"):
            self.db.execute(
                f"UPDATE {table} SET punished=1 WHERE chat_id=? AND mid=?", (cid, mid)
            )

    def classify(self, message):
        return classify(message)

    def topic(self, message, s):
        return message.get("message_thread_id") or 0

    def record(self, message, s, now):
        if not s["anti_flood"] or s[self.prefix + "mode"] == "off":
            return None
        cid, mid, uid = message["chat"]["id"], message["message_id"], message["from"]["id"]
        sent = message.get("date", now)
        if type(sent) is not int or not now - 300 <= sent <= now + 30 or not mid:
            return None
        hit = self.classify(message)
        if not hit or self.bot.ai.repo.has(cid, "user_white", uid):
            return None
        category, grade = hit
        fp = prepare(message, fingerprint_only=True)
        if self.bot.ai.repo.has(cid, "normal_fingerprint", fp):
            return None
        scope = cid, self.topic(message, s), category
        return self.insert(scope, uid, mid, sent, fp, grade, s)

    def insert(self, scope, uid, mid, sent, fp, grade, s):
        cid, _, category = scope
        added = self.db.execute(
            f"INSERT OR IGNORE INTO {self.table}(chat_id,topic,category,uid,mid,sent,expires,fingerprint,grade) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (*scope, uid, mid, sent, sent + s[self.prefix + "hours"] * 3600, fp, grade),
        )
        if not added.rowcount:
            return None
        self.trim(scope)
        if not grade:
            self.bot.store.audit(cid, mid, uid, self.reason, "observed", match_kind=category)
            return None
        return self._trigger(cid, mid, s)

    def trim(self, scope):
        self.db.execute(
            "DELETE FROM rotation_ads WHERE chat_id=? AND mid IN "
            "(SELECT mid FROM rotation_ads WHERE chat_id=? AND topic=? AND category=? "
            "ORDER BY sent DESC,mid DESC LIMIT -1 OFFSET ?)",
            (scope[0], *scope, MAX_ROWS),
        )

    def has_strong(self, item):
        return bool(self.db.execute(
            "SELECT 1 FROM rotation_ads WHERE chat_id=? AND mid=? AND uid=? AND fingerprint=? "
            "AND grade=2 AND removed=0",
            (item["cid"], item["mid"], item["uid"], item["version"]),
        ).fetchone())

    def wants_review(self, item):
        return bool(
            self.db.execute(
                "SELECT 1 FROM rotation_ads WHERE chat_id=? AND mid=? AND uid=? AND fingerprint=? "
                "AND grade=0 AND removed=0",
                (item["cid"], item["mid"], item["uid"], item["version"]),
            ).fetchone()
        )

    def reject(self, item):
        self.db.execute(
            f"UPDATE {self.table} SET fingerprint='' WHERE chat_id=? AND mid=? AND fingerprint=?",
            (item["cid"], item["mid"], item["version"]),
        )

    def review(self, item, config, verdict):
        """Only existing opt-in AI results may upgrade ambiguous candidates."""
        cid, mid = item["cid"], item["mid"]
        if verdict["label"] == "normal":
            self.reject(item)
            return
        if not self.wants_review(item):
            return
        if (
            verdict["label"] != "ad"
            or verdict["confidence"] < max(0.95, config["threshold"])
            or verdict["category"] != "job"
            or verdict["intent"] not in ("redirect", "scam", "sell")
            or config["observe_only"]
            or item.get("observing")
        ):
            return
        self.db.execute(
            "UPDATE rotation_ads SET grade=1,ai_revision=? WHERE chat_id=? AND mid=?",
            (config["revision"], cid, mid),
        )
        key = self._trigger(cid, mid, self.bot.ai.unified.settings(cid))
        if key:
            self.process(key)

    def _match_kind(self, row):
        return row["category"]

    def _trigger(self, cid, mid, s):
        key = cid, mid
        rows = self._matches(key, s)
        if not rows:
            return None
        # A queued photo can finish after a newer message was already counted.
        mid = rows[-1]["mid"]
        if s[self.prefix + "mode"] == "observe" or s["observe_only"]:
            self.bot.store.audit(
                cid, mid, rows[-1]["uid"], self.reason, "observed", match_kind=self._match_kind(rows[-1])
            )
            return None
        # Freeze the original selection. Retries may lose evidence but may
        # never substitute a different user's unrelated earlier message.
        return cid, mid, tuple((r["mid"],r["fingerprint"]) for r in rows)

    def _matches(self, key, s):
        cid, mid = key[:2]
        anchor = self.db.execute(
            "SELECT * FROM rotation_ads WHERE chat_id=? AND mid=?", key[:2]
        ).fetchone()
        if not anchor or not anchor["fingerprint"]:
            return []
        config = self.bot.ai.repo.config(cid)
        revision = config["revision"] if config["enabled"] and not config["observe_only"] else -1
        rows = self.db.execute(
            "SELECT * FROM rotation_ads r WHERE chat_id=? AND topic=? AND category=? "
            "AND (sent<? OR (sent=? AND mid<=?)) AND expires>=? AND fingerprint<>'' "
            "AND (grade=2 OR (grade=1 AND ai_revision=?)) AND (? OR fingerprint=?) "
            "AND NOT EXISTS (SELECT 1 FROM ai_lists a WHERE a.chat_id=r.chat_id AND "
            "((a.kind='user_white' AND a.value=CAST(r.uid AS TEXT)) OR "
            "(a.kind='normal_fingerprint' AND a.value=r.fingerprint))) ORDER BY sent,mid",
            (
                cid,
                anchor["topic"],
                anchor["category"],
                anchor["sent"],
                anchor["sent"],
                mid,
                int(time.time()),
                revision,
                s[self.prefix + "semantic"],
                anchor["fingerprint"],
            ),
        ).fetchall()
        if len(key) > 2:
            rows = [r for r in rows if (r["mid"],r["fingerprint"]) in key[2]]
        if not rows or rows[-1]["mid"] != mid:
            return []
        return self.select(rows, self._timing(s, config))

    @staticmethod
    def _timing(s, config):
        enhanced = (s["unified_mode"] in ("enhanced", "strict") if s.get("unified")
                    else config["ad_mode"] in ("enhanced", "full"))
        if (config["enabled"] and enhanced
                and config["flexible_rotation"] and not config["observe_only"]):
            return {**s, "flexible": True}
        return s

    def _delete(self, cid, row):
        if row["removed"]:
            return True
        mid, uid = row["mid"], row["uid"]
        try:
            ok = self.bot.api.call("deleteMessage", chat_id=cid, message_id=mid) is True
        except TelegramAPIError:
            self.bot.store.audit(cid, mid, uid, self.reason, "failed", match_kind=self._match_kind(row))
            raise
        self.bot.store.audit(
            cid, mid, uid, self.reason, "deleted" if ok else "failed", match_kind=self._match_kind(row)
        )
        if ok:
            self.bot.mark_removed(cid, [mid])
            self.bot.store.stat(cid, "deleted")
        return ok

    def process(self, key, attempt=0, deadline=None, followup=None):
        cid, mid = key[:2]
        if not self.bot.access.allowed(cid):
            return
        now = time.monotonic()
        deadline = deadline or now + 120
        if now >= deadline:
            return
        if now < self.pause_until:
            self.pending.append((self.pause_until, key, attempt, deadline, followup))
            return
        s = self.bot.ai.unified.settings(cid)
        if not s["anti_flood"] or s[self.prefix + "mode"] not in ("enforce", "mute") or s["observe_only"]:
            return
        rows = self._matches(key, s)
        if not rows:
            return
        # Refresh every contributor, including users whose earlier posts were removed.
        people = {uid: self.bot.campaigns.member(cid, uid) for uid in {r["uid"] for r in rows}}
        if not people[rows[-1]["uid"]]:
            return
        rows = self.select([r for r in rows if people[r["uid"]]], self._timing(s, self.bot.ai.repo.config(cid)))
        if not rows:
            return
        if not self.bot.bot_can(cid, "can_delete_messages"):
            self.bot.store.audit(cid, mid, rows[-1]["uid"], self.reason, "failed")
            return
        first = s[self.prefix + "first"]
        protect = first == "always" or first == "smart" and rows[0]["grade"] < 2
        punish = s[self.prefix + "mode"] == "mute"
        done = {r["uid"] for r in rows if r["punished"]}
        targets = rows[1:] if protect else rows
        if not s[self.prefix + "history"]:
            targets = rows[-1:]
        try:
            # Only punish after individual deletion has succeeded. Bulk requests
            # may silently skip missing messages and are never proof for a mute.
            for row in reversed(targets):
                uid = row["uid"]
                if row["removed"]:
                    continue
                if row["mid"] != mid and not self.bot.campaigns.member(cid, uid):
                    return
                try:
                    deleted = self._delete(cid, row)
                except TelegramAPIError as exc:
                    if row["mid"] != mid and exc.error_code == 400:
                        continue
                    raise
                if not deleted:
                    if row["mid"] == mid:
                        return
                    continue
                if s.get("unified"):
                    eligible = (uid not in done and row["grade"] == 2 and
                                (s[self.prefix + "scope"] == "all" or row["mid"] == mid))
                    if eligible:
                        done.add(uid)
                    self.bot.ai.unified.after_delete(cid,row["mid"],uid,row["fingerprint"],row["topic"],
                        self.prefix.rstrip("_"),punish=eligible,wave=f"{self.table}:{mid}",sent=row["sent"] if row["mid"]==mid else None)
                    continue
                if punish and uid not in done and (s[self.prefix + "scope"] == "all" or row["mid"] == mid):
                    done.add(uid)
                    self.claim_penalty(cid, row["mid"])
                    settings = {
                        **s,
                        "flood_penalty": "mute",
                        "flood_mute_minutes": s[self.prefix + "minutes"],
                    }
                    result = apply_penalty(self.bot, cid, uid, row["mid"], settings)
                    if result is not None:
                        self.bot.store.audit_penalty(cid, row["mid"], uid, "mute", result)
        except TelegramAPIError as exc:
            delay = max(2 ** (attempt + 1), exc.retry_after if type(exc.retry_after) is int else 0)
            due = time.monotonic() + delay
            if exc.error_code == 429:
                self.pause_until = due
            if (
                attempt < 2
                and due < deadline
                and (exc.error_code in (None, 429) or exc.error_code >= 500)
            ):
                self.pending.append((due, key, attempt + 1, deadline, followup))
            return
        if followup and self.bot.store.already_removed(cid, mid, rows[-1]["uid"]):
            self.bot._process_long_windows(*followup)

    def retry(self):
        now = time.monotonic()
        if now >= self.next_expiry:
            self.db.execute(f"DELETE FROM {self.table} WHERE expires<?", (int(time.time()),))
            self.next_expiry = now + 300
        for _ in range(len(self.pending)):
            due, key, attempt, deadline, followup = self.pending.popleft()
            if now < due:
                self.pending.append((due, key, attempt, deadline, followup))
            else:
                self.process(key, attempt, deadline, followup)
