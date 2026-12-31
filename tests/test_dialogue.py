"""Real dispatcher and private UI, isolated Telegram transport and model."""

import json
import time
from concurrent.futures import Future
from unittest.mock import patch

from app.ai_guard import dialogue, ollama
from app.ai_guard.config import home_profile
from app.ai_guard.store import DEFAULTS
from tests.test_ai_guard import AIGuardFixture

CID = -1001
OTHER = -1002
MODEL = "qwen3.5:9b-q8_0"


class DialogueTests(AIGuardFixture):
    def setUp(self):
        super().setUp()
        self.ai = self.bot.ai
        self.helper = self.ai.assistant
        self.memory = self.helper.dialogues
        self.ai.config.profiles["home"] = home_profile("ssh," + MODEL)
        for cid in (CID, OTHER):
            self.ai.repo.configure(cid, {"profile": "home", "qa": True, "daily_tokens": 200000})
        self.inputs = []
        self.helper.execute = self.worker
        self.mid = 0

    def worker(self, profile, kind, data):
        self.inputs.append((kind, data))
        return {"text": f"回答{len(self.inputs)}"}, {"input": 8, "output": 2, "total": 10}

    def ask(
        self, text="/ask 设备蓝莓如何接线？", reply=None, *, topic=0, cid=CID, uid=2, fresh=True, **extra
    ):
        self.mid += 1
        if fresh:
            self.helper.limits.clear()
        if topic:
            extra.update(message_thread_id=topic, is_topic_message=True)
        if reply:
            extra["reply_to_message"] = {
                "message_id": reply,
                "from": {"id": 999},
                "text": "不要读取引用文字",
            }
        self.group(text, mid=self.mid, cid=cid, uid=uid, **extra)
        self.drain()
        return self.api.next_message_id

    def click(self, key, uid=1):
        self.bot.handle_update(
            {
                "callback_query": {
                    "id": "x",
                    "data": f"ag:{CID}:{key}",
                    "from": {"id": uid},
                    "message": {"message_id": 47, "chat": {"id": uid, "type": "private"}},
                }
            }
        )

    def confirm(self):
        self.click("confirm:" + self.bot.ai_ui.drafts[1]["nonce"])

    def configure(self, **changes):
        self.ai.control(
            1, CID, "configure", {"revision": self.ai.repo.config(CID)["revision"], "changes": changes}
        )

    def test_immediate_statement_is_queued_with_previous_question_and_answer(self):
        first = self.ask()
        self.group(
            "主路由分配地址，只有电视用旁路由",
            mid=2,
            reply_to_message={"from": {"id": 999}, "message_id": first},
        )
        self.ai.tick()
        self.assertEqual(len(self.inputs), 1)
        (task,) = self.ai.waiting
        self.assertLessEqual(task["not_before"] - time.monotonic(), 6.1)
        self.assertNotIn("history", task["input"])
        with patch("time.monotonic", return_value=task["not_before"] + 0.01):
            self.drain()
        self.assertEqual(
            self.inputs[-1][1]["history"], [{"question": "设备蓝莓如何接线？", "answer": "回答1"}]
        )
        self.assertEqual(self.actions("sendMessage")[-1]["reply_parameters"]["message_id"], 2)
        self.assertEqual(2, self.ai.repo.usage(CID)["requests"])
        self.assertNotIn("设备蓝莓", "".join(self.store.db.iterdump()))

    def test_branching_no_global_history_and_ssh_protocol(self):
        first = self.ask()
        second = self.ask("补充甲", first)
        self.ask("/ask 不同问题")
        self.assertNotIn("history", self.inputs[-1][1])
        self.ask("补充乙", first)
        self.assertEqual(len(self.inputs[-1][1]["history"]), 1)
        self.ask("请继续", second)
        current = self.inputs[-1][1]
        self.assertEqual([p["question"] for p in current["history"]], ["设备蓝莓如何接线？", "补充甲"])
        body = ollama.payload(self.ai.config.profiles["home"], "qa", current)
        self.assertEqual([m["role"] for m in body["messages"]], ["system", "user"])
        self.assertNotIn("设备蓝莓", body["messages"][0]["content"])
        payload = body["messages"][1]["content"]
        self.assertEqual(json.loads(payload), current)
        self.assertNotIn("不要读取引用文字", payload)
        self.assertNotIn("不同问题", payload)
        self.assertNotIn("补充乙", payload)
        self.assertTrue(payload.endswith('"请继续"}'))
        self.assertNotIn("message_id", payload)
        self.assertNotIn("user_id", payload)

    def test_user_group_topic_bot_and_external_reply_isolation(self):
        first = self.ask(topic=8)
        for opts in (
            {"uid": 3},
            {"cid": OTHER},
            {"topic": 9},
            {"topic": 0},
            {"external_reply": {"chat": {"id": OTHER}}},
        ):
            self.ask("我来补充", first, **{"topic": 8, **opts})
        for wrong in (
            {"from": {"id": 3}},
            {"chat": {"id": OTHER}},
            {"is_topic_message": True, "message_thread_id": 9},
            {"message_thread_id": 9},
            {"forward_origin": {"type": "hidden_user"}},
        ):
            self.ask(
                "补充信息", topic=8, reply_to_message={"message_id": first, "from": {"id": 999}, **wrong}
            )
        self.assertEqual(len(self.inputs), 1)
        self.ask("后续呢？", first, topic=8, uid=3)
        self.assertNotIn("history", self.inputs[-1][1])
        self.ask("我家是双网口", first, topic=8)
        self.assertEqual(self.inputs[-1][1]["history"][0]["answer"], "回答1")
        self.assertEqual(self.actions("sendMessage")[-1]["message_thread_id"], 8)

    def test_unlinked_statements_do_not_trigger_or_feed_digest(self):
        self.changes(digest=True)
        self.ask("补充文字放这里了", 9999)
        self.assertFalse(self.inputs or self.helper.sample(CID))
        first = self.ask()
        self.ask("日常聊天没有问号")
        self.ask("密码：never-store-this", first)
        self.ask("转发的补充消息", first, forward_origin={"type": "hidden_user"})
        self.ask("其他机器人消息", first, via_bot={"id": 55})
        self.assertEqual(len(self.inputs), 1)
        self.assertNotIn("never-store-this", repr(self.memory.rows))
        self.assertEqual(len(self.helper.sample(CID)), 1)

    def test_personal_clear_is_scoped_and_addressed(self):
        root = self.ask(topic=9)
        self.ask(topic=5)
        self.ask(topic=9, uid=3)
        self.ask(topic=9, cid=OTHER)
        self.ask("/new@OtherBot", topic=9)
        self.assertEqual(len(self.memory.rows), 4)
        self.ask("/new@MyBot", topic=9)
        self.assertNotIn((CID, 2, 9), self.memory.rows)
        self.assertIn((CID, 2, 5), self.memory.rows)
        self.ask("旧信息", root, topic=9)
        self.ask("/forget", topic=5)
        self.assertEqual(set(self.memory.rows), {(CID, 3, 9), (OTHER, 2, 9)})
        self.assertEqual(len(self.inputs), 4)

    def test_new_then_immediate_question_does_not_inherit_or_bypass_group_limit(self):
        first = self.ask()
        self.ask("/new", fresh=False)
        self.group("/ask 全新问题", mid=3)
        (task,) = self.ai.waiting
        self.assertGreater(task["not_before"], time.monotonic())
        with patch("time.monotonic", return_value=task["not_before"] + 0.01):
            self.drain()
            self.group("/new", mid=4)
            self.group("/ask 不可刷屏", mid=5)
        self.assertFalse(self.ai.waiting)
        self.assertFalse(self.memory.history((CID, 2, 0), first))
        self.assertEqual(len(self.inputs), 2)
        self.assertNotIn("history", self.inputs[-1][1])

    def test_nonforum_reply_thread_and_bot_removal(self):
        first = self.ask()
        self.ask("补充一句", first, message_thread_id=1)
        self.assertEqual(len(self.inputs), 2)
        self.ask("/new", first, message_thread_id=1)
        self.assertFalse(self.memory.rows)
        self.ask()
        self.ask(cid=OTHER)
        self.bot.access.membership(
            {"new_chat_member": {"user": {"id": 999}, "status": "kicked"}, "chat": {"id": CID}}
        )
        self.assertEqual(set(self.memory.rows), {(OTHER, 2, 0)})

    def test_thread_root_survives_eviction_without_retaining_old_content(self):
        self.configure(dialogue_turns=1)
        parent = self.ask()
        for n in range(5):
            parent = self.ask(f"补充信息{n}", parent, message_thread_id=1)
            self.assertEqual(len(self.inputs[-1][1]["history"]), 1)
        self.assertEqual(len(self.inputs), 6)
        self.assertNotIn("蓝莓", repr(self.memory.rows))
        self.ask("其他话题", parent, topic=1)
        self.ask("缺少编号", parent, is_topic_message=True)
        self.ask("无关的回复", parent, message_thread_id=456)
        self.assertEqual(len(self.inputs), 6)

    def test_expiry_does_not_extend_on_read_and_sweep_runs_without_summaries(self):
        first = self.ask()
        turn = self.memory.rows[CID, 2, 0][0]
        with patch("time.monotonic", return_value=turn.expires - 1):
            self.ask("还有信息", first)
        with patch("time.monotonic", return_value=turn.expires + 1):
            self.ask("这是补充", first)
            self.assertEqual(len(self.inputs), 2)
            self.assertEqual(len(self.memory.rows[CID, 2, 0]), 1)
        with patch("time.monotonic", return_value=turn.expires + 2000):
            self.helper.schedule()
        self.assertFalse(self.memory.rows)

    def test_previous_edit_or_removal_invalidates_descendants_and_pending(self):
        first = self.ask()
        second = self.ask("只有一个网口", first)
        self.group("再次追问", mid=3, reply_to_message={"from": {"id": 999}, "message_id": second})
        self.assertTrue(self.ai.waiting)
        self.group("内容已变更", mid=1, edit=True)
        self.assertFalse(self.memory.rows or self.ai.waiting)
        self.ask("不能再接上", second)
        self.assertEqual(len(self.inputs), 2)
        sent = self.ask()
        self.bot.mark_removed(CID, [sent])
        self.assertFalse(self.memory.rows)

    def test_clear_during_generation_discards_output_and_settles_cost(self):
        first = self.ask()
        self.helper.limits.clear()
        self.group("新的信息", mid=2, reply_to_message={"from": {"id": 999}, "message_id": first})
        pending = Future()
        with patch.object(self.ai._pool(), "submit", return_value=pending):
            self.ai.tick()
        self.assertTrue(self.ai.flights)
        self.group("/forget", mid=3)
        pending.set_result(({"text": "不得发送旧回答"}, {"input": 7, "output": 3, "total": 10}))
        self.drain()
        self.assertFalse(self.memory.rows)
        self.assertEqual(self.ai.repo.usage(CID)["tokens"], 20)
        self.assertFalse(any("不得发送" in m["text"] for m in self.actions("sendMessage")))

    def test_no_turn_on_send_failure_and_unrelated_settings_preserve_memory(self):
        with patch.object(self.bot, "send", return_value=None):
            self.ask()
        self.assertFalse(self.memory.rows)
        self.ask()
        self.configure(rich_replies=False)
        self.assertTrue(self.memory.rows)
        self.configure(qa=False)
        self.assertFalse(self.memory.rows)
        self.configure(qa=True)
        self.ask()
        self.bot.access._invalidate_ai(CID)
        self.assertFalse(self.memory.rows)

    def test_ui_confirmation_isolation_permissions_and_clear(self):
        self.ask()
        self.ask(cid=OTHER)
        self.click("view:dialogue")
        buttons = self.actions("editMessageText")[-1]["reply_markup"]["inline_keyboard"]
        actions = [b.get("callback_data", "") for row in buttons for b in row]
        self.assertTrue(all(len(data.encode()) <= 64 for data in actions))
        self.assertIn(f"ag:{CID}:dialog:dialogue_chars=2000", actions)
        self.click("dialog:dialogue_turns=3", 2)
        self.assertNotIn(2, self.bot.ai_ui.drafts)
        self.click("dialog:dialogue_turns=3")
        self.assertEqual(len(self.memory.rows), 2)
        self.confirm()
        self.assertEqual(self.ai.repo.config(CID)["dialogue_turns"], 3)
        self.assertEqual(set(self.memory.rows), {(OTHER, 2, 0)})
        self.ask()
        self.click("dialog:clear")
        with patch.object(self.bot.access, "models", return_value=False):
            self.confirm()
        self.assertEqual(len(self.memory.rows), 2)
        self.click("dialog:clear")
        self.confirm()
        self.assertEqual(set(self.memory.rows), {(OTHER, 2, 0)})
        self.click("view:dialogue_help")
        self.assertIn("/forget", self.actions("editMessageText")[-1]["text"])

    def test_switches_and_strict_limits(self):
        for invalid in (
            {"dialogue_turns": True},
            {"dialogue_minutes": 0},
            {"dialogue_chars": 999999},
            {"followups": 1},
        ):
            with self.assertRaises(ValueError):
                self.configure(**invalid)
        self.configure(followups=False)
        sent = self.ask()
        self.ask("补充描述", sent)
        self.assertEqual(len(self.inputs), 1)
        self.ask("补充呢？", sent)
        self.assertIn("history", self.inputs[-1][1])
        self.configure(dialogue=False)
        sent = self.ask()
        self.ask("补充描述", sent)
        self.ask("普通问题？", sent)
        self.assertNotIn("history", self.inputs[-1][1])
        self.assertFalse(self.memory.rows)

    def test_budget_drops_oldest_then_stops_without_an_extra_model_call(self):
        first = self.ask()
        second = self.ask("中间信息", first)
        profile = self.ai.config.profiles["home"]
        data = {
            **self.inputs[-1][1],
            "question": "最后",
            "history": [{"question": "中间信息", "answer": "回答2"}],
        }
        amount = ollama.estimate(ollama.payload(profile, "qa", data))
        self.configure(daily_tokens=amount + 20)
        self.ask("最后", second)
        self.assertEqual(len(self.inputs), 3)
        self.assertEqual(self.inputs[-1][1]["history"], data["history"])
        self.configure(daily_tokens=0)
        self.ask("被拒绝", second)
        self.assertEqual(len(self.inputs), 3)
        self.assertEqual(self.ai.repo.usage(CID)["tokens"], 30)

    def test_bounded_store(self):
        conf = dict(DEFAULTS, dialogue_chars=1000, dialogue_turns=3)
        with patch.object(dialogue, "MAX_SESSIONS", 3), patch.object(dialogue, "MAX_PER_GROUP", 2):
            for group in (CID, OTHER):
                for uid in range(4):
                    for n in range(1, 8):
                        self.memory.remember(
                            (group, uid, 0),
                            n,
                            100 + n,
                            99 + n if n > 1 else 0,
                            "问" * 120,
                            "答" * 120,
                            conf,
                        )
            self.assertEqual(list(self.memory.rows), [(CID, 3, 0), (OTHER, 2, 0), (OTHER, 3, 0)])
            scope = (OTHER, 3, 0)
            self.assertEqual(len(self.memory.history(scope, 107)), 3)
            self.memory.remember(scope, 8, 108, 107, "问" * 600, "答" * 1500, conf)
            turns = self.memory.history(scope, 108)
            self.assertEqual(len(turns), 1)
            self.assertEqual(len(turns[0].answer), 400)
