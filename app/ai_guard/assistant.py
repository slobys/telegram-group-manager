"""Opt-in Ollama services, sharing the moderation pool and token ledger."""

import re
import time
import uuid
from collections import OrderedDict
from dataclasses import replace
from datetime import datetime

from ..membership import is_current_member
from . import dialogue, ollama, replies, sweeps
from .providers import ProviderError

RISK = re.compile(
    r"傻[逼比]|去死|废物|滚出|人肉|开盒|曝光.{0,8}(住址|电话)|垃圾东西|死全家|威胁|蠢货|妈的|fuck you|\bidiot\b",
    re.IGNORECASE,
)
QUESTION = re.compile(
    r"(?:怎么|如何|为什么|请问|求助|有没有|如何解决|能否|what|how|why|where|can anyone).{2,}[?？]$",
    re.IGNORECASE,
)
FEATURES = ("qa", "questions", "review", "digest", "daily")
MAX_ROWS = 60
FAILURES = {
    "provider_cooldown": ("模型暂时离线，稍后重试", "Model unavailable. Retry shortly."),
    "daily_budget_exhausted": (
        "今日剩余额度不足，请查看今日用量",
        "Insufficient daily budget. Check usage.",
    ),
    "queue_unavailable": ("任务队列不可用，请稍后重试", "Queue unavailable. Retry later."),
    "invalid_output": (
        "回答未通过格式或安全检查，已丢弃",
        "Response failed validation and was discarded.",
    ),
    "offline": (
        "模型请求失败，请检查电脑是否在线并运行 gg ollama test",
        "Check the model host and run gg ollama test.",
    ),
}


def addressed(bot, text):
    name = re.escape(bot.username)
    match = re.match(rf"^/ask(?:@{name})?(?:\s+|$)|^@{name}(?:[，,：:\s]+|$)", text, re.IGNORECASE)
    return text[match.end() :].strip() if match else None


def question(bot, message, auto, linked=False):
    text = (message.get("text") or "").strip()
    explicit = addressed(bot, text)
    if explicit is not None:
        return explicit
    if text.startswith("/"):
        return ""
    reply = message.get("reply_to_message") or {}
    if linked or (reply.get("from") or {}).get("id") == bot.bot_id and text.endswith(("?", "？")):
        return text
    if auto and len(text) <= 240 and QUESTION.search(text):
        return text
    return ""


class Assistant:
    def __init__(self, engine):
        self.engine = engine
        self.bot = engine.bot
        self.repo = engine.repo
        self.history = OrderedDict()
        self.dialogues = dialogue.Dialogues()
        self.limits = OrderedDict()
        self.activity = OrderedDict()
        self.probes = OrderedDict()
        self.idle_until = 0
        self.execute = ollama.run

    def report(self, cid, text):
        self.activity[cid] = (int(time.time()), text)
        self.activity.move_to_end(cid)
        if len(self.activity) > 1000:
            self.activity.popitem(last=False)

    def forget(self, cid, ids=None):
        self.engine.sweeps.forget(cid, ids)
        self.engine.history.invalidate(cid, ids)
        self.clear_dialogues(cid, ids=ids)
        if ids is None:
            self.history.pop(cid, None)
        else:
            rows = self.history.get(cid, {})
            for mid in ids:
                rows.pop(mid, None)

    def clear_dialogues(self, cid, uid=None, topic=None, ids=None):
        invalid = self.dialogues.clear(cid, uid, topic, ids)
        # A running model request cannot be recalled. Discard its result and still settle usage.
        for t in [*self.engine.waiting, *self.engine.flights.values()]:
            if not t.get("scope") or not dialogue.matches(t["scope"], cid, topic=topic):
                continue
            own = ids is None and (uid is None or uid == t["scope"][1])
            if not own and t["item"]["mid"] not in invalid and invalid.isdisjoint(t["sources"]):
                continue
            if "future" in t:
                t["discard"] = True
            else:
                self.engine.waiting.remove(t)

    def reset_command(self, item, message, conf):
        text = message["text"].strip()
        command, sep, target = text.casefold().partition("@")
        if command not in ("/new", "/forget") or sep and target != self.bot.username.casefold():
            return False
        if not conf["qa"]:
            return True
        cid, uid = item["cid"], item["uid"]
        scope, _ = self.context(item, message, conf)
        if conf["dialogue"] and conf["dialogue_mode"] == "topic" and scope[2]:
            self.set_limit((*scope, "start"), time.monotonic() + 60 * conf["dialogue_minutes"])
        if command == "/new":
            self.clear_dialogues(cid, uid, scope[2])
            # Permit an immediate new question, at most once per member per 30s.
            if conf["dialogue"] and not self.throttle((cid, "reset_credit", uid), 30):
                self.set_limit((*scope, "fresh"), time.monotonic() + 30)
        else:
            self.clear_dialogues(cid, uid)
        if not self.throttle((cid, "reset", uid), 5):
            cn = self.bot.store.ui_language(cid) == "zh-CN"
            if command == "/new":
                notice = "已开启新对话，请用 /ask 提问。" if cn else "New conversation. Ask with /ask."
            else:
                notice = (
                    "已清除你在本群所有话题的问答记忆。"
                    if cn
                    else "Your Q&A memory in this group was cleared."
                )
            if conf["dialogue"] and conf["dialogue_mode"] != "personal":
                notice += (
                    " 依赖已清除内容的追问也已失效。"
                    if cn
                    else " Replies relying on cleared context have expired too."
                )
            options = {"message_thread_id": item["thread"]} if item["thread"] else {}
            self.bot.send(
                cid,
                notice,
                reply_parameters={"message_id": item["mid"], "allow_sending_without_reply": False},
                **options,
            )
        return True

    def context(self, item, message, conf):
        scope = (item["cid"], item["uid"], item["thread"])
        reply = message.get("reply_to_message") or {}
        parent = reply.get("message_id")
        if (
            not conf["qa"]
            or not conf["dialogue"]
            or type(parent) is not int
            or parent <= 0
            or message.get("external_reply")
            or (message.get("is_topic_message") and not scope[2])
            or (reply.get("from") or {}).get("id") != self.bot.bot_id
            or reply.get("forward_origin")
            or reply.get("sender_chat")
            or (
                (reply.get("is_topic_message") or "message_thread_id" in reply)
                and reply.get("message_thread_id") != scope[2]
            )
            or (reply.get("chat") or {}).get("id", scope[0]) != scope[0]
        ):
            return scope, []
        turns = self.dialogues.history(scope, parent, conf)
        # Non-forum supergroups can assign a thread on the first reply to a root post.
        if (
            not turns
            and scope[2]
            and not (message.get("is_topic_message") or message["chat"].get("is_forum"))
        ):
            general = (scope[0], scope[1], 0)
            candidate = self.dialogues.history(general, parent, conf)
            if candidate and scope[2] in candidate[-1].origin:
                return general, candidate
        return scope, turns

    def topic_question(self, scope, message, conf):
        """Only explicit, standalone forum questions may start or pick up shared topic context."""
        reply = message.get("reply_to_message")
        return not (
            not conf["dialogue"]
            or conf["dialogue_mode"] != "topic"
            or not scope[2]
            or not message.get("is_topic_message")
            or message.get("external_reply")
            or message.get("quote")
            or message.get("reply_to_story")
            or (reply and not (reply.get("forum_topic_created") and reply.get("message_id") == scope[2]))
            or not addressed(self.bot, message["text"].strip())
        )

    def throttle(self, key, seconds):
        now = time.monotonic()
        if self.limits.get(key, 0) > now:
            return True
        self.set_limit(key, now + seconds)
        return False

    def set_limit(self, key, until):
        self.limits[key] = until
        self.limits.move_to_end(key)
        if len(self.limits) > 8192:
            self.limits.popitem(last=False)

    def sample(self, cid):
        rows = self.history.get(cid, {})
        now = time.time()
        for mid, (stamp, _, _) in list(rows.items()):
            if now - stamp >= 86400:
                rows.pop(mid, None)
        return rows

    def capture(self, item, message, conf, edited):
        """Only locally cleared text. An optional review takes precedence over a public answer."""
        cid, uid, mid = item["cid"], item["uid"], item["mid"]
        if (
            not (conf["qa"] or conf["digest"] or conf["review"])
            or not message.get("text")
            or not self.bot.access.models(cid)
            or not ollama.local(self.engine.config.profiles.get(conf["profile"]))
            or self.bot.store.pending(cid, uid)
            or item["forwarded"]
            or message.get("via_bot")
            or item.get("rotation_only")
            or self.bot.store.already_removed(cid, mid, uid)
        ):
            return
        text = message["text"].strip()
        if not edited and text.startswith("/") and self.reset_command(item, message, conf):
            return
        if not text or text.startswith("/") and not question(self.bot, message, False):
            return
        clean = ollama.project(text, 600)
        if not clean:
            return
        if conf["review"] and (
            RISK.search(text) or any(s.casefold() in text.casefold() for s in conf["watch"])
        ):
            if self.engine._member(cid, uid) and not self.throttle(
                (cid, "review", uid, mid, item["version"]), 60
            ):
                self.enqueue(cid, "review", item=item, data={"message": clean})
            return
        if edited:
            return
        scope, turns = self.context(item, message, conf)
        query = (
            question(self.bot, message, conf["questions"], bool(turns) and conf["followups"])
            if conf["qa"]
            else ""
        )
        if query:
            if len(query) > 600 or any(
                t.get("scope") == scope and not t.get("discard")
                for t in [*self.engine.waiting, *self.engine.flights.values()]
            ):
                return
            if not text.startswith("/") and any(
                any(k and k.casefold() in text.casefold() for k in r["key"].split(","))
                for r in self.bot.store.replies(cid)
            ):
                return
            # Pin the parent on arrival so a queued question never switches branches.
            linked = bool(turns)
            now = time.monotonic()
            topic_question = not linked and self.topic_question(scope, message, conf)
            if topic_question and self.limits.get((*scope, "start"), 0) <= now:
                parent = self.dialogues.latest(scope)
                turns = self.dialogues.history(scope, parent, conf)
            slot = max(now, self.limits.get((cid, "reply"), 0))
            fresh = (*scope, "fresh")
            reset = conf["dialogue"] and self.limits.get(fresh, 0) > now
            if not linked and not reset and self.limits.get((cid, "question", uid), 0) > now:
                return
            # A small burst of replies may wait for the existing per-group cadence.
            if slot > now + (18 if turns or reset else 0):
                return
            self.enqueue(
                cid,
                "qa",
                item=item,
                data={"question": ollama.project(query, 600)},
                scope=scope,
                turns=turns,
                topic_candidate=topic_question,
                not_before=slot,
            )
            if not linked:
                if topic_question:
                    self.limits.pop((*scope, "start"), None)
                self.limits.pop(fresh, None)
                self.set_limit((cid, "question", uid), now + 30)
            self.set_limit((cid, "reply"), slot + 6)
            return
        if ((message.get("reply_to_message") or {}).get("from") or {}).get("id") == self.bot.bot_id:
            return  # Unlinked follow-ups are not summary material.
        if (
            conf["digest"]
            and not text.startswith("/")
            and not message.get("is_topic_message")
            and not item["has_contact"]
            and len(clean) >= 4
        ):
            rows = self.history.setdefault(cid, OrderedDict())
            self.history.move_to_end(cid)
            if len(self.history) > 256:
                self.history.popitem(last=False)
            rows[mid] = (int(time.time()), item["version"], ollama.project(text, 180))
            while len(rows) > MAX_ROWS:
                rows.popitem(last=False)

    def summary(self, cid, actor=None):
        rows = self.sample(cid)
        entries = []
        size = 0
        for mid, (_, version, text) in reversed(rows.items()):
            if size + len(text) > 2400:
                break
            entries.append((mid, version, text))
            size += len(text)
        if len(entries) < 3:
            raise ValueError("no_samples")
        entries.reverse()
        return self.enqueue(
            cid,
            "summary",
            actor=actor,
            data={"excerpts": [x[2] for x in entries]},
            refs=[(x[0], x[1]) for x in entries],
        )

    def enqueue(
        self,
        cid,
        kind,
        *,
        item=None,
        actor=None,
        data=None,
        refs=(),
        scope=None,
        turns=(),
        not_before=0,
        topic_candidate=False,
        preview_token=None,
    ):
        engine = self.engine
        conf = self.repo.config(cid)
        profile = engine.config.profiles.get(conf["profile"])
        if not self.bot.access.allowed(cid) or not self.bot.access.models(cid):
            raise ValueError("model_access_denied")
        if not ollama.local(profile):
            raise ValueError("local_model_required")
        if kind=="audit_test" and (not actor or not conf["enabled"] or not conf["semantic_enabled"]):
            raise ValueError("feature_disabled")
        if kind not in ("probe","audit_test") and (
            not conf["enabled"] or not conf[{"summary": "digest", "qa": "qa", "review": "review"}[kind]]
        ):
            raise ValueError("feature_disabled")
        if actor and not self.bot.is_admin(cid, actor):
            raise ValueError("not_group_admin")
        key = ("assistant", cid, kind, item["mid"] if item else actor, item["version"] if item else "")
        if (
            key in engine.flights
            or any(p["key"] == key for p in engine.waiting)
            or len(engine.waiting) + len(engine.flights) >= engine.config.queue_size
        ):
            raise ValueError("queue_full")
        if kind=="audit_test" and self.throttle((cid,kind),60):
            raise ValueError("please_wait")
        if actor and kind!="audit_test" and self.throttle((cid, kind, actor), 15):
            raise ValueError("please_wait")
        data = dict(data or {})
        data["language"] = self.bot.store.ui_language(cid)
        if kind in ("qa", "review"):
            rules = str(self.bot.store.content_text(cid, "rules_text"))
            data["rules"] = [ollama.project(r, 400) for r in rules.splitlines() if r.strip()][:30]
        task = {
            "kind": "assistant",
            "key": key,
            "profile": profile,
            "op": kind,
            "cid": cid,
            "actor": actor,
            "item": item,
            "input": data,
            "refs": refs,
            "revision": conf["revision"],
            "rich_replies": conf["rich_replies"],
            "expires": time.monotonic() + (200 if kind == "probe" else 150),
        }
        if kind in ("qa", "review"):
            task["rules_version"] = self.bot.store.settings(cid)["rules_text"]
        if kind == "qa":
            task.update(
                scope=scope,
                parent=turns[-1].answer_id if turns else 0,
                sources=tuple(mid for turn in turns for mid in (turn.question_id, turn.answer_id)),
                not_before=not_before,
                remember=conf["dialogue"],
                topic_candidate=topic_candidate,
            )
        if kind == "probe" and preview_token:
            task["preview_token"] = preview_token  # Poller only, never part of model input.
        engine.waiting.append(task)

    def valid(self, t):
        cid = t["cid"]
        if (
            t.get("discard")
            or time.monotonic() >= t["expires"]
            or not self.bot.access.allowed(cid)
            or not self.bot.access.models(cid)
        ):
            return False
        conf = self.repo.config(cid)
        if conf["revision"] != t["revision"] or t["profile"] != self.engine.config.profiles.get(
            conf["profile"]
        ):
            return False
        if t["actor"] and not self.bot.is_admin(cid, t["actor"]):
            return False
        if t["item"]:
            i = t["item"]
            if (
                not self.engine._valid(i)
                or self.bot.store.pending(cid, i["uid"])
                or self.bot.store.settings(cid)["rules_text"] != t["rules_version"]
            ):
                return False
        if t["refs"]:
            rows = self.sample(cid)
            if not all(mid in rows and rows[mid][1] == v for mid, v in t["refs"]):
                return False
        if t.get("parent"):
            turns = self.dialogues.history(t["scope"], t["parent"], conf)
            if t["sources"] != tuple(
                mid for turn in turns for mid in (turn.question_id, turn.answer_id)
            ):
                return False
        return True

    def fail(self, t, reason):
        if t.get("preview_token"):
            return self.bot.ai_ui.probe_result(t, reason)
        if not self.valid(t):
            return
        cn, en = FAILURES[reason]
        self.report(t["cid"], reason)
        if t["actor"]:
            self.bot.send(
                t["actor"],
                "⚠️ Ollama · " + (cn if self.bot.store.ui_language(t["actor"]) == "zh-CN" else en),
            )

    def dispatch(self, t):
        engine = self.engine
        if time.monotonic() < t.get("not_before", 0):
            return
        engine.waiting.remove(t)
        if not self.valid(t):
            if t.get("preview_token"):
                self.bot.ai_ui.probe_result(t, "stale_settings")
            return
        if t.get("preview_token") and self.bot.ai_ui.drafts.get(t["actor"], {}).get("checking") != t["preview_token"]:
            return
        p, cid = t["profile"], t["cid"]
        if t["op"] != "probe" and engine.cooldown.get(p.name, 0) > time.monotonic():
            return self.fail(t, "provider_cooldown")
        request_id = uuid.uuid4().hex
        conf = self.repo.config(cid)
        if t.get("parent"):
            turns = self.dialogues.history(t["scope"], t["parent"], conf)
            t["input"]["history"] = dialogue.project(turns, t["scope"][1])
        cap = conf["daily_tokens"]
        test=t["op"]=="audit_test"
        if test:
            body,t["sample_size"]=sweeps.diagnostic_batch(p,conf)
        while True:
            amount = ollama.estimate(body if test else ollama.payload(p, t["op"], t["input"]))
            if self.repo.reserve(request_id, cid, p, amount, cap):
                break
            if len(t["input"].get("history", [])) <= 1:
                return self.fail(t, "daily_budget_exhausted")
            t["input"]["history"].pop(0)
        try:
            worker_profile = replace(p, timeout=150) if t["op"] == "probe" else p
            if test:
                future = engine._pool().submit(sweeps.run, p, body, t["sample_size"])
            else:
                future = engine._pool().submit(self.execute, worker_profile, t["op"], t["input"])
        except RuntimeError:
            self.repo.settle(request_id, error=True)
            return self.fail(t, "queue_unavailable")
        engine.flights[t["key"]] = {
            **t,
            "future": future,
            "request_id": request_id,
            "started": time.monotonic(),
        }

    def send_reply(self, task, destination, prefix, source, **kwargs):
        text, entities = replies.render(prefix, source, task["rich_replies"])
        if not ollama.safe_text(text):
            return self.fail(task, "invalid_output")
        if entities:
            kwargs["entities"] = entities
        sent = self.bot.send(destination, text, link_preview_options={"is_disabled": True}, **kwargs)
        if task.get("remember") and isinstance(sent, dict):
            self.dialogues.remember(
                task["scope"],
                task["item"]["mid"],
                sent.get("message_id"),
                task["parent"],
                task["input"]["question"],
                ollama.project(source, 1500),
                self.repo.config(destination),
                topic_candidate=task["topic_candidate"],
            )

    def finish(self, t):
        if not t["future"].done():
            return
        del self.engine.flights[t["key"]]
        try:
            value, usage = t["future"].result()
        except Exception as exc:  # noqa: BLE001 - isolate worker failures without logging prompts or URLs
            self.repo.settle(
                t["request_id"], exc.usage if isinstance(exc, ProviderError) else None, error=True
            )
            if t.get("discard"):
                return
            if isinstance(exc, ProviderError) and str(exc) == "invalid_output":
                return self.fail(t, "invalid_output")
            if t["op"]!="audit_test":
                self.engine.cooldown[t["profile"].name] = time.monotonic() + 30
            return self.fail(t, "offline")
        self.repo.settle(t["request_id"], usage)
        if not self.valid(t):
            if t.get("preview_token"):
                self.bot.ai_ui.probe_result(t, "stale_settings")
            return
        cid, op, actor = t["cid"], t["op"], t["actor"]
        label = f"{op} OK · {time.monotonic() - t['started']:.1f}s"
        self.report(cid, label)
        if op == "audit_test":
            report=sweeps.diagnostic_report(value,t["sample_size"],self.bot.store.ui_language(actor)=="zh-CN")
            return self.bot.send(actor,report)
        if op == "probe":
            self.engine.cooldown.pop(t["profile"].name, None)
            timing = value.get("timing", label)
            self.probes[cid] = (int(time.time()), timing)
            self.probes.move_to_end(cid)
            if len(self.probes) > 1000:
                self.probes.popitem(last=False)
            self.report(cid, timing)
            if t.get("preview_token"):
                return self.bot.ai_ui.probe_result(t)
            self.bot.send(actor, f"✅ Ollama · {t['profile'].model}\n{timing}")
        elif op == "summary":
            count = len(t["refs"])
            title = (
                f"📋 AI 总结 · 近期 {count} 条片段，仅供参考"
                if t["input"]["language"] == "zh-CN"
                else f"📋 AI summary · {count} recent excerpts · verify details"
            )
            self.send_reply(t, actor or cid, title + "\n\n", value["text"])
        else:
            item = t["item"]
            user = self.bot.api.safe("getChatMember", chat_id=cid, user_id=item["uid"])
            if not is_current_member(user):
                return
            if op == "qa":
                args = {
                    "reply_parameters": {
                        "message_id": item["mid"],
                        "allow_sending_without_reply": False,
                    },
                }
                if item.get("thread"):
                    args["message_thread_id"] = item["thread"]
                self.send_reply(t, cid, "🤖 AI · ", value["text"], **args)
            elif (
                value["label"] == "violation"
                and value["confidence"] >= self.repo.config(cid)["threshold"]
                and user.get("status") in ("member", "restricted")
            ):
                # This separate verdict never calls the ad punishment or memory pipeline.
                verdict = {
                    **value,
                    "category": "rule",
                    "reason": f"§{value['rule']} · {value['reason']}",
                }
                self.repo.record(
                    {**item, "text": t["input"]["message"], "targets": [], "urls": []},
                    verdict,
                    "rule",
                    "needs_review",
                )

    def schedule(self):
        self.dialogues.sweep()
        if not self.history or self.idle_until > time.monotonic():
            return
        self.idle_until = time.monotonic() + 30
        now = datetime.now(self.bot.store.tz)
        day = now.date().isoformat()
        for cid in list(self.history):
            conf = self.repo.config(cid)
            if (
                not conf["enabled"]
                or not conf["digest"]
                or not self.bot.access.models(cid)
                or not self.sample(cid)
            ):
                self.history.pop(cid, None)
                continue
            if not conf["daily"] or now.hour != conf["digest_hour"]:
                continue
            if self.repo.db.execute(
                "SELECT 1 FROM ai_digest_days WHERE chat_id=? AND day=?", (cid, day)
            ).fetchone():
                continue
            try:
                self.summary(cid)
            except ValueError:
                continue
            self.repo.db.execute("INSERT OR REPLACE INTO ai_digest_days VALUES(?,?)", (cid, day))
