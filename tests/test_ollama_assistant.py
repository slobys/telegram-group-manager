"""Local assistant integration with the live dispatcher and isolated Telegram transport."""

import json
import os
import time
import unittest
from dataclasses import replace
from datetime import datetime
from unittest.mock import patch

from app.ai_guard import ollama, providers
from app.ai_guard.config import AIConfig, home_profile
from tests.test_ai_guard import SUSPECT, AIGuardFixture

CID = -1001
MODEL = "qwen3.5:9b-q8_0"
SPEC = "100.88.0.2," + MODEL


class AssistantTests(AIGuardFixture):
    def setUp(self):
        super().setUp()
        self.ai = self.bot.ai
        self.helper = self.ai.assistant
        self.ai.config.profiles["home"] = home_profile(SPEC)
        self.changes(profile="home", daily_tokens=200000)
        self.responses = []
        self.verdict = {"label": "violation", "confidence": 0.97, "rule": 1, "reason": "人身攻击"}

        def execute(p, kind, data):
            self.responses.append((kind, data))
            return (self.verdict if kind == "review" else {"text": "OK"}), {
                "input": 45,
                "output": 10,
                "total": 55,
            }

        self.helper.execute = execute

    def click(self, action, uid=1, mid=42):
        self.bot.handle_update(
            {
                "callback_query": {
                    "id": "q",
                    "data": f"ag:{CID}:{action}",
                    "from": {"id": uid},
                    "message": {"message_id": mid, "chat": {"id": uid, "type": "private"}},
                }
            }
        )

    def confirm(self):
        draft = self.bot.ai_ui.drafts[1]
        self.click("confirm:" + draft["nonce"], mid=draft["mid"])

    def private(self, text):
        self.bot.handle_update(
            {
                "message": {
                    "message_id": 100,
                    "chat": {"type": "private", "id": 1},
                    "from": {"id": 1},
                    "text": text,
                }
            }
        )

    def controls(self, **changes):
        return self.ai.control(
            1, CID, "configure", {"revision": self.ai.repo.config(CID)["revision"], "changes": changes}
        )

    def messages(self):
        return [
            p
            for p in self.actions("sendMessage")
            if p["text"].startswith(("🤖 AI", "📋 AI", "✅ Ollama"))
        ]

    def samples(self):
        for i, text in enumerate(("固件发布了新版本", "我来测试无线网络", "有线连接速度正常")):
            self.group(text, mid=10 + i)

    def test_off_by_default_then_questions_and_topic_routing(self):
        self.group("/ask OpenWrt 怎么用？")
        self.samples()
        self.drain()
        self.assertFalse(self.responses or self.helper.history)
        self.changes(qa=True)
        self.group("/ask@OtherBot 安装？", mid=2)
        self.group("普通交流", mid=3)
        self.group("如何设置 DNS？", mid=4)
        self.group("/ask@MyBot OpenWrt 怎么用？", mid=5, message_thread_id=12)
        self.group("/ask 刷屏", mid=6)
        self.drain()
        self.assertEqual(["qa"], [kind for kind, _ in self.responses])
        msg = self.messages()[0]
        self.assertEqual(msg["chat_id"], CID)
        self.assertEqual(msg["message_thread_id"], 12)
        self.assertEqual(msg["reply_parameters"]["message_id"], 5)
        self.assertFalse(msg["reply_parameters"]["allow_sending_without_reply"])
        self.assertEqual(55, self.ai.repo.usage(CID)["tokens"])

    def test_mentions_auto_questions_and_reply_to_bot(self):
        self.changes(qa=True, questions=True)
        for mid, (text, extra) in enumerate(
            (
                ("@MyBot 请问 DHCP 怎么用？", {}),
                ("请问 DNS 怎么配置？", {}),
                ("可以说具体一点吗？", {"reply_to_message": {"from": {"id": 999}}}),
            ),
            1,
        ):
            self.helper.limits.clear()
            self.group(text, mid=mid, **extra)
            self.drain()
            self.assertEqual(len(self.messages()), mid)
        self.helper.limits.clear()
        self.group("请问 DNS 怎么配置？", mid=8, edit=True)
        self.group("/ask 密码：ABcd000", mid=9)
        self.group("/ask test", mid=10, forward_origin={"type": "channel"})
        self.drain()
        self.assertEqual(len(self.messages()), 3)

    def test_rule_only_review_and_no_ad_memory_or_sanctions(self):
        self.changes(review=True, watch=["辱骂"], observe_only=False)
        self.bot.store.set(CID, "rules_text", "禁止人身攻击\n禁止刷屏")
        self.group("故意辱骂别人")
        self.drain()
        self.assertEqual(self.responses[0][1]["rules"], ["禁止人身攻击", "禁止刷屏"])
        case = self.ai.repo.cases(CID)[0]
        self.assertEqual((case["source"], case["status"], case["strike"]), ("rule", "needs_review", 0))
        self.assertFalse(self.actions("deleteMessage") or self.actions("restrictChatMember"))
        with self.assertRaises(ValueError):
            self.ai.repo.feedback(CID, case["id"], 1, "ad")
        self.click("dismiss:" + str(case["id"]))
        self.confirm()
        self.assertEqual(self.ai.repo.case(CID, case["id"])["status"], "corrected")
        self.assertFalse(self.ai.repo.memory(CID))

    def test_review_and_privacy_guards(self):
        self.changes(review=True)
        self.group("你是废物", uid=1)
        self.group("你是废物", uid=3, mid=2)
        self.group("你是废物", uid=4, mid=3)
        self.ai.repo.list_change(CID, "user_white", "4", 1)
        self.api.members[3] = {"status": "administrator"}
        self.drain()
        self.assertFalse(self.ai.repo.cases(CID))
        self.verdict["confidence"] = 0.55
        self.group("你是废物", uid=5, mid=4)
        self.drain()
        self.assertFalse(self.ai.repo.cases(CID))

    def test_panel_confirmation_and_rules_optimistic_lock(self):
        self.click("view:assistant")
        kb = self.actions("editMessageText")[-1]["reply_markup"]["inline_keyboard"]
        self.assertTrue(any("立即" in b["text"] or "连接测试" in b["text"] for row in kb for b in row))
        for row in kb:
            for button in row:
                self.assertLessEqual(len(button.get("callback_data", "").encode()), 64)
        self.click("toggle:qa", 2)
        self.assertNotIn(2, self.bot.ai_ui.drafts)
        self.click("toggle:qa")
        self.assertFalse(self.ai.repo.config(CID)["qa"])
        self.confirm()
        self.assertTrue(self.ai.repo.config(CID)["qa"])
        self.click("edit:rules")
        self.private("禁止刷屏\n禁止侮辱群友")
        self.confirm()
        self.assertEqual(self.store.settings(CID)["rules_text"], "禁止刷屏\n禁止侮辱群友")
        self.group("/rules")
        self.assertIn("禁止侮辱群友", self.actions("sendMessage")[-1]["text"])
        self.click("edit:rules")
        self.private("不能覆盖")
        self.store.set(CID, "rules_text", "其他管理员更新")
        self.confirm()
        self.assertEqual(self.store.settings(CID)["rules_text"], "其他管理员更新")
        self.click("edit:watch")
        self.private("关键词甲\n关键词乙")
        self.confirm()
        self.assertEqual(self.ai.repo.config(CID)["watch"], ["关键词甲", "关键词乙"])
        self.click("run:probe")
        self.drain()
        self.assertIn(MODEL, self.messages()[-1]["text"])
        self.assertEqual(self.messages()[-1]["chat_id"], 1)

    def test_config_bounds_budget_and_profile_change(self):
        for changes in (
            {"watch": ["a" * 41]},
            {"digest_hour": 24},
            {"review": "no"},
            {"digest_hour": True},
        ):
            with self.assertRaises(ValueError):
                self.changes(**changes)
        self.controls(qa=True, digest=True, daily_tokens=0)
        self.group("/ask 什么是网桥？")
        self.samples()
        self.drain()
        self.assertFalse(self.responses)
        self.assertTrue(self.helper.sample(CID))
        self.controls(profile="default")
        self.assertFalse(self.helper.sample(CID))
        self.assertFalse(self.ai.repo.config(CID)["qa"])
        with self.assertRaisesRegex(ValueError, "local_model_required"):
            self.controls(qa=True)
        self.assertFalse(self.calls)

    def test_panel_selects_home_and_rechecks_access_before_saving_rules(self):
        self.controls(profile="default")
        body, keyboard = self.bot.ai_ui.page(1, CID, "config")
        self.assertNotIn("model.example", body)
        button = next(b for row in keyboard for b in row if b["text"] == "home")
        self.click("profile:" + button["callback_data"].split(":")[-1])
        self.confirm()
        body, _ = self.bot.ai_ui.page(1, CID, "config")
        self.assertIn(MODEL, body)
        self.assertNotIn("100.88.0.2", body)
        before = self.store.settings(CID)["rules_text"]
        self.click("edit:rules")
        self.private("一条新群规")
        self.store.db.execute("UPDATE bot_access SET models=0 WHERE chat_id=?", (CID,))
        self.confirm()
        self.assertEqual(before, self.store.settings(CID)["rules_text"])

    def test_in_flight_qa_and_rule_review_invalidated(self):
        self.changes(qa=True, review=True)
        self.group("/ask 如何配置 IPv6？")
        self.ai.tick()
        self.assertTrue(self.ai.flights)
        self.api.members[2] = {"status": "left"}
        self.drain()
        self.group("你是废物", uid=3, mid=2)
        self.ai.tick()
        self.assertTrue(self.ai.flights)
        self.store.set(CID, "rules_text", "管理员已修改群规")
        self.drain()
        self.assertFalse(self.messages() or self.ai.repo.cases(CID))
        self.assertEqual(2, self.ai.repo.usage(CID)["requests"])

    def test_bad_output_does_not_suppress_following_ad_detection(self):
        self.changes(qa=True)
        self.helper.execute = ollama.run
        bad = {
            "done": True,
            "message": {"content": '{"text":"@someone"}'},
            "prompt_eval_count": 7,
            "eval_count": 2,
        }
        with patch.object(providers, "post_json", side_effect=[{"capabilities": ["completion"]}, bad]):
            self.group("/ask 问题")
            self.drain()
        self.assertFalse(self.messages())
        self.assertEqual(9, self.ai.repo.usage(CID)["tokens"])
        self.group(SUSPECT, uid=3, mid=2)
        self.drain()
        self.assertEqual(1, len(self.calls))

    def test_summary_order_privacy_isolation_eviction_and_revocation(self):
        self.changes(digest=True)
        self.samples()
        self.group("其他群内容", cid=-1002, mid=31)
        self.group("password=123456789", mid=32)
        self.group("板块不混用", mid=33, is_topic_message=True)
        self.group("这是测试 www.example.org", mid=34)
        self.group("邮箱 demo@example.org", mid=35)
        self.click("run:summary")
        self.drain()
        self.assertEqual(1, self.messages()[-1]["chat_id"])
        data = self.responses[-1][1]
        self.assertEqual(
            data["excerpts"][:3], ["固件发布了新版本", "我来测试无线网络", "有线连接速度正常"]
        )
        self.assertNotRegex(str(data), "123456789|其他群|板块|example.org|email")
        self.assertFalse(self.helper.sample(-1002))
        self.assertNotIn("固件发布了新版本", "".join(self.store.db.iterdump()))
        self.helper.limits.clear()
        self.helper.summary(CID, 1)
        self.group("已编辑", mid=11, edit=True)
        self.drain()
        self.assertEqual(1, len(self.messages()))
        self.bot.mark_removed(CID, [10])
        self.assertNotIn(10, self.helper.sample(CID))
        self.assertNotIn(11, self.helper.sample(CID))
        for mid in range(100, 166):
            self.group(f"普通交流 {mid}", mid=mid)
        self.assertEqual(60, len(self.helper.sample(CID)))
        with patch("app.ai_guard.assistant.time.time", return_value=time.time() + 86405):
            self.assertFalse(self.helper.sample(CID))
        self.samples()
        self.helper.limits.clear()
        self.helper.summary(CID, 1)
        self.bot.access._invalidate_ai(CID)
        self.drain()
        self.assertFalse(self.helper.sample(CID))
        self.assertEqual(1, len(self.messages()))

    def test_daily_once_and_manual_admin_recheck(self):
        self.changes(digest=True, daily=True, digest_hour=datetime.now(self.store.tz).hour)
        self.samples()
        self.drain()
        self.helper.idle_until = 0
        self.drain()
        self.assertEqual([CID], [p["chat_id"] for p in self.messages()])
        self.helper.summary(CID, 1)
        self.api.members[1] = {"status": "member"}
        self.drain()
        self.assertEqual(1, len(self.messages()))
        self.assertEqual(1, len(self.responses))

    def test_disabled_edited_offline_and_revoked_work_does_not_send(self):
        self.changes(qa=True)
        self.group("/ask first")
        self.group("已编辑", edit=True)
        self.drain()
        self.helper.limits.clear()
        self.group("/ask second", mid=2)
        self.controls(enabled=False)
        self.drain()
        self.assertFalse(self.responses)
        self.controls(enabled=True)
        self.helper.execute = lambda *args: (_ for _ in ()).throw(RuntimeError("secret"))
        self.helper.limits.clear()
        self.group("/ask third", mid=3)
        self.drain()
        self.assertFalse(self.messages())
        self.assertEqual(1, self.ai.repo.usage(CID)["failures"])
        self.assertNotIn("secret", str(self.api.calls))
        self.assertFalse(self.actions("deleteMessage") or self.actions("restrictChatMember"))
        self.store.db.execute("UPDATE bot_access SET models=0 WHERE chat_id=?", (CID,))
        with self.assertRaisesRegex(ValueError, "model_access_denied"):
            self.controls(qa=True)
        self.group("/ask revoked", mid=4)
        self.assertFalse(self.ai.waiting)

    def test_ad_priority_shares_pool_and_never_answers_ad(self):
        self.changes(qa=True)
        self.group("/ask 请介绍OpenWrt")
        self.group(SUSPECT, mid=2, uid=3)
        self.ai.tick()
        self.assertEqual(["model"], [v["kind"] for v in self.ai.flights.values()])
        self.drain()
        self.assertEqual(1, len(self.calls))
        self.assertEqual(1, len(self.responses))
        self.assertEqual(2, self.ai.repo.usage(CID)["requests"])


class OllamaProtocolTests(unittest.TestCase):
    def test_shortcut_environment_and_endpoint_restrictions(self):
        for bad in (
            "1.2.3.4,m",
            "100.1.1.1,m",
            "127.0.0.1,m",
            "100.64.0.1,g:cloud",
            "100.65.0.1,model,anything",
            "bad",
        ):
            with self.assertRaises(ValueError):
                home_profile(bad)
        with patch.dict(os.environ, {"GROUPGUARD_OLLAMA": SPEC + ",vision", "GROUPGUARD_AI_CONFIG": ""}):
            p = AIConfig.load().profiles["home"]
            self.assertEqual(p.vision_model, MODEL)
            self.assertNotIn("base_url", p.public())
            self.assertNotIn("key_env", p.public())
            self.assertEqual(p.concurrency, 1)

    def test_forged_outputs_invalid_rules_and_redaction(self):
        for raw in (
            "{}",
            '{"text":"spam","action":"ban"}',
            '{"text":"spam","text":"ok"}',
            '{"text":"@member 私聊"}',
            '{"text":"https://example.com"}',
            '{"text":"密码：abcdef"}',
            '{"text":"run sudo rm -rf /"}',
        ):
            with self.assertRaises(ValueError):
                ollama.validate("qa", raw)
        for number in (-1, 0, 2, True):
            with self.assertRaises(ValueError):
                ollama.validate(
                    "review",
                    json.dumps(
                        {"label": "violation", "rule": number, "confidence": 0.98, "reason": "bad"}
                    ),
                    1,
                )
        self.assertFalse(ollama.project("token:AbcdEf"))
        self.assertNotIn("5551234567", ollama.project("电话5551234567"))
        self.assertNotIn("person@my.test", ollama.project("联系 person@my.test"))

    def test_wire_local_only_and_token_accounting(self):
        profile = home_profile(SPEC)
        result = {
            "done": True,
            "message": {"content": '{"text":"OK"}'},
            "prompt_eval_count": 40,
            "eval_count": 5,
        }
        with (
            patch("app.ai_guard.transport.latency", return_value="TCP 50 ms"),
            patch.object(
                providers, "post_json", side_effect=[{"capabilities": ["completion"]}, result]
            ) as post,
        ):
            value, usage = ollama.run(profile, "probe", {})
            self.assertEqual(45, usage["total"])
            self.assertEqual("OK", value["text"])
            self.assertIn("TCP 50 ms", value["timing"])
            body = post.call_args.args[-1]
            self.assertFalse(body["think"] or body["stream"])
            self.assertNotIn("tools", body)
        with patch.object(providers, "post_json", return_value={"remote_host": "remote"}) as post:
            with self.assertRaises(ValueError):
                ollama.run(profile, "qa", {"question": "test"})
            self.assertEqual(1, post.call_count)
            with self.assertRaises(ValueError):
                providers.classify(profile, "test")
            self.assertTrue(all(c.args[1].endswith("/api/show") for c in post.call_args_list))
        with self.assertRaises(providers.ProviderError):
            providers.parse_response(
                profile, {"done": True, "message": {"content": "{}", "tool_calls": [{}]}}
            )
        with self.assertRaises(providers.ProviderError):
            ollama.run(replace(profile, provider="compatible"), "qa", {})
