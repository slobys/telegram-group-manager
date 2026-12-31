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
        self.configure(dialogue_mode="personal")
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

    def test_reply_is_default_and_siblings_do_not_mix(self):
        self.assertEqual(self.ai.repo.config(CID)["dialogue_mode"], "reply")
        root = self.ask("/ask 我家的电视连客厅交换机")
        b = self.ask("我家只有平板", root, uid=3)
        c = self.ask("我家只有手机", root, uid=4)
        self.assertEqual(
            self.inputs[-1][1]["history"],
            [{"question": "我家的电视连客厅交换机", "answer": "回答1", "speaker": "other1"}],
        )
        self.ask("继续说我的设备", b, uid=3)
        history = self.inputs[-1][1]["history"]
        self.assertEqual([entry["speaker"] for entry in history], ["other1", "current"])
        self.assertNotIn("手机", str(history))
        self.ask("继续说他的设备", c, uid=5)
        self.assertEqual(
            [entry["speaker"] for entry in self.inputs[-1][1]["history"]], ["other1", "other2"]
        )
        self.assertNotIn("平板", str(self.inputs[-1][1]))
        body = ollama.payload(self.ai.config.profiles["home"], "qa", self.inputs[-1][1])
        self.assertIn("Multiple people", body["messages"][0]["content"])
        self.assertEqual(len(body["messages"]), 2)
        self.assertNotIn("uid", body["messages"][1]["content"])
        self.ask("/ask 独立内容", uid=3)
        self.assertNotIn("history", self.inputs[-1][1])
        self.assertEqual(len(self.inputs), 6)

    def test_shared_reply_never_crosses_groups_topics_or_external_quotes(self):
        root = self.ask(topic=8)
        for opts in (
            {"cid": OTHER},
            {"topic": 9},
            {"topic": 0},
            {"external_reply": {"chat": {"id": OTHER}}},
        ):
            self.ask("另一个群或话题", root, **{"uid": 3, "topic": 8, **opts})
        self.ask("转发", root, uid=3, topic=8, forward_origin={"type": "channel"})
        self.ask(
            "外部引用",
            uid=3,
            topic=8,
            reply_to_message={"from": {"id": 999}, "message_id": root, "chat": {"id": OTHER}},
        )
        self.assertEqual(len(self.inputs), 1)
        self.ask("本话题", root, topic=8, uid=3)
        self.assertEqual(len(self.inputs), 2)
        self.assertEqual(self.actions("sendMessage")[-1]["message_thread_id"], 8)
        self.ask("/ask 另起问题", topic=8, uid=4)
        self.assertNotIn("history", self.inputs[-1][1])

    def test_topic_requires_real_topic_and_explicit_question_never_falls_back_on_bad_reply(self):
        self.configure(dialogue_mode="topic", questions=True)
        root = self.ask(topic=8)
        self.ask("/ask 另一话题", topic=9)
        self.assertNotIn("history", self.inputs[-1][1])
        self.ask("随便补一句", topic=8, uid=3)
        self.assertEqual(len(self.inputs), 2)
        self.ask("/ask 如何接线", topic=8, uid=3)
        self.assertEqual(self.inputs[-1][1]["history"][0]["answer"], "回答1")
        self.ask("@MyBot 接什么口", topic=8, uid=4)
        self.assertEqual(self.inputs[-1][1]["history"][-1]["answer"], "回答3")
        self.ask("我回复最早的", root, topic=8, uid=3)
        self.assertEqual(len(self.inputs[-1][1]["history"]), 1)
        for opts in (
            {"reply": 8888},
            {"external_reply": {"chat": {"id": OTHER}}},
            {"reply_to_message": {"message_id": root, "from": {"id": 3}}},
            {"quote": {"text": "私聊"}},
            {"message_thread_id": 8},
        ):
            if "message_thread_id" not in opts:
                opts["topic"] = 8
            self.ask("/ask 这个呢", uid=5, **opts)
            self.assertNotIn("history", self.inputs[-1][1])
        self.ask("请问如何配置地址？", uid=3, topic=8)
        self.assertEqual(self.inputs[-1][1]["question"], "请问如何配置地址？")
        self.assertNotIn("history", self.inputs[-1][1])
        self.ask()
        self.ask("/ask 普通群", uid=3)
        self.assertNotIn("history", self.inputs[-1][1])

    def test_topic_new_resets_own_scope_and_leaves_unrelated_topics(self):
        self.configure(dialogue_mode="topic")
        self.ask(topic=8)
        self.ask(topic=9)
        self.ask("/new", topic=8, uid=3)
        self.ask("/ask 不继承前文", uid=3, topic=8, fresh=False)
        self.assertNotIn("history", self.inputs[-1][1])
        self.assertEqual(len(self.inputs), 3)
        self.ask("/ask 话题九", uid=3, topic=9)
        self.assertEqual(self.inputs[-1][1]["history"][0]["answer"], "回答2")
        self.ask("/forget", uid=3, topic=9)
        self.assertEqual(set(self.memory.rows), {(CID, 2, 8), (CID, 2, 9)})
        self.ask("其他人续聊", topic=8, uid=4)
        self.assertEqual(len(self.inputs), 4)
        self.ask("/ask 话题八", topic=8, uid=4)
        self.assertEqual(self.inputs[-1][1]["history"][0]["answer"], "回答1")

    def test_forgetting_cross_member_branch_invalidates_descendants_not_siblings(self):
        root = self.ask()
        b = self.ask("分支甲", root, uid=3)
        c = self.ask("分支乙", root, uid=4)
        d = self.ask("继续甲", b, uid=5)
        self.ask("/forget", uid=3)
        self.assertEqual({k[2] for k in self.memory.answers}, {root, c})
        self.ask("已撤回", d, uid=2)
        self.assertEqual(len(self.inputs), 4)
        self.ask("继续乙", c, uid=3)
        self.assertEqual(len(self.inputs[-1][1]["history"]), 2)
        self.group("更改根问题", mid=1, edit=True)
        self.assertFalse(self.memory.rows or self.memory.answers)

    def test_retract_parent_cancels_cross_user_queue_and_inflight(self):
        first = self.ask()
        self.helper.limits.clear()
        self.group("成员甲", uid=3, mid=2, reply_to_message={"from": {"id": 999}, "message_id": first})
        pending = Future()
        with patch.object(self.ai._pool(), "submit", return_value=pending):
            self.ai.tick()
        self.group("成员乙", uid=4, mid=3, reply_to_message={"from": {"id": 999}, "message_id": first})
        self.assertTrue(self.ai.waiting and self.ai.flights)
        self.group("/forget", uid=2, mid=4)
        self.assertFalse(self.ai.waiting)
        pending.set_result(({"text": "已撤回题目的答案"}, {"input": 7, "output": 3, "total": 10}))
        self.drain()
        self.assertFalse(self.memory.rows or self.memory.answers)
        self.assertEqual(self.ai.repo.usage(CID)["tokens"], 20)
        self.assertFalse(any("已撤回" in m["text"] for m in self.actions("sendMessage")))

    def test_mode_selection_confirmation_legacy_defaults_and_access(self):
        self.store.db.execute(
            "UPDATE ai_settings SET config=json_remove(config,'$.dialogue_mode') WHERE chat_id=?", (CID,)
        )
        self.assertEqual(self.ai.repo.config(CID)["dialogue_mode"], "reply")
        for invalid in ("", None, [], True, "everything"):
            with self.assertRaises(ValueError):
                self.configure(dialogue_mode=invalid)
        self.ask()
        self.ask(cid=OTHER)
        self.click("view:dialogue")
        buttons = self.actions("editMessageText")[-1]["reply_markup"]["inline_keyboard"]
        modes = {
            b["callback_data"]: b["text"]
            for row in buttons
            for b in row
            if "dialogue_mode" in b.get("callback_data", "")
        }
        self.assertEqual(len(modes), 3)
        self.assertIn("✅", modes[f"ag:{CID}:dialog:dialogue_mode=reply"])
        self.click("dialog:dialogue_mode=personal", uid=2)
        self.assertNotIn(2, self.bot.ai_ui.drafts)
        self.click("dialog:dialogue_mode=topic")
        self.assertIn("话题共享", self.actions("editMessageText")[-1]["text"])
        self.assertEqual(len(self.memory.rows), 2)
        self.confirm()
        self.assertEqual(self.ai.repo.config(CID)["dialogue_mode"], "topic")
        self.assertEqual(self.ai.repo.config(OTHER)["dialogue_mode"], "reply")
        self.assertEqual(set(self.memory.rows), {(OTHER, 2, 0)})
        self.assertTrue(all(k[0] == OTHER for k in self.memory.answers))
        self.click("dialog:dialogue_mode=personal")
        self.configure(rich_replies=False)
        self.confirm()
        self.assertEqual(self.ai.repo.config(CID)["dialogue_mode"], "topic")
        with patch.object(self.bot.access, "models", return_value=False), self.assertRaises(ValueError):
            self.configure(dialogue_mode="personal")

    def test_shared_history_and_indexes_bounded_under_rotation(self):
        self.configure(dialogue_turns=3, dialogue_chars=1000)
        parent = self.ask()
        for n in range(13):
            parent = self.ask("补充" + str(n) + "字" * 234, parent, uid=3 + n)
            self.assertLessEqual(len(self.inputs[-1][1]["history"]), 3)
            self.assertLessEqual(
                sum(len(p["question"]) + len(p["answer"]) for p in self.inputs[-1][1]["history"]), 1000
            )
        self.ask("长" * 600, parent, uid=4)
        self.ask("再次补充", self.api.next_message_id, uid=3)
        self.assertEqual(len(self.inputs[-1][1]["history"]), 2)
        self.assertEqual(len(self.memory.answers), sum(map(len, self.memory.rows.values())))
        with patch("time.monotonic", return_value=time.monotonic() + 2000):
            self.helper.schedule()
        self.assertFalse(self.memory.answers or self.memory.rows)

    def test_auto_answer_and_its_replies_do_not_redirect_topic_questions(self):
        self.configure(dialogue_mode="topic", questions=True)
        self.ask("/ask 平板怎么设置旁路由", topic=88)
        auto = self.ask("请问如何配置蓝牙键盘？", uid=3, topic=88)
        self.ask("键盘是黑色的", auto, uid=2, topic=88)
        self.assertIn("键盘", self.inputs[-1][1]["history"][0]["question"])
        self.ask("/ask 继续前面的步骤", uid=4, topic=88)
        history = self.inputs[-1][1]["history"]
        self.assertEqual(len(history), 1)
        self.assertIn("旁路由", history[0]["question"])
        self.assertNotIn("键盘", str(history))

    def test_topic_pin_parent_and_bound_simultaneous_replies(self):
        self.configure(dialogue_mode="topic")
        root = self.ask(topic=8)
        for n in range(7):
            self.group("/ask 继续讨论", uid=n + 3, mid=n + 2, message_thread_id=8, is_topic_message=True)
        self.assertEqual(len(self.ai.waiting), 3)
        self.assertEqual({t["parent"] for t in self.ai.waiting}, {root})
        end = self.ai.waiting[-1]["not_before"]
        with patch("time.monotonic", return_value=end + 0.1):
            self.drain()
        self.assertEqual(len(self.inputs), 4)
        for _, data in self.inputs[1:]:
            self.assertEqual(len(data["history"]), 1)
            self.assertEqual(data["history"][0]["answer"], "回答1")

    def test_ui_language_modes_disabled_memory_and_dashboard(self):
        from app.ai_guard.dashboard import render

        self.store.set_ui_language(1, "en")
        first = self.ask()
        for mode in ("personal", "topic", "reply"):
            self.click("dialog:dialogue_mode=" + mode)
            self.confirm()
            self.assertEqual(self.ai.repo.config(CID)["dialogue_mode"], mode)
            view = self.actions("editMessageText")[-1]
            self.assertIn(dialogue.MODES[mode][1], view["text"])
            self.assertNotIn("蓝莓", view["text"])
            html = render(self.store.db, CID, self.store.tz)
            self.assertIn(dialogue.MODES[mode][0], html)
            self.assertNotIn("蓝莓", html)
        self.click("dialog:dialogue")
        self.confirm()
        self.assertFalse(self.ai.repo.config(CID)["dialogue"])
        self.assertNotIn("dialogue_mode=", str(self.actions("editMessageText")[-1]["reply_markup"]))
        self.ask("旧答案不能接上", first, uid=4)
        self.assertEqual(len(self.inputs), 1)
        self.assertFalse(self.memory.rows or self.memory.answers)

    def test_topic_root_forum_metadata_and_forgotten_newest(self):
        self.configure(dialogue_mode="topic")
        self.ask(topic=8)
        self.ask(
            "/ask 同一话题补充",
            uid=3,
            topic=8,
            reply_to_message={"message_id": 8, "forum_topic_created": {"name": "测试"}},
        )
        self.assertEqual(self.inputs[-1][1]["history"][0]["answer"], "回答1")
        self.ask("/new", uid=4, topic=8)
        self.ask("/ask 新话题", uid=4, topic=8, fresh=False)
        self.ask("/forget", uid=4, topic=8)
        self.ask("/ask 继续原来的", uid=5, topic=8)
        self.assertEqual([p["answer"] for p in self.inputs[-1][1]["history"]], ["回答1", "回答2"])

    def test_shared_no_question_mark_switch_and_expired_reference(self):
        self.configure(followups=False)
        root = self.ask()
        self.ask("不应触发", root, uid=3)
        self.assertEqual(len(self.inputs), 1)
        self.ask("成员乙的问题？", root, uid=3)
        self.assertEqual(self.inputs[-1][1]["history"][0]["answer"], "回答1")
        self.assertIn((CID, 0, root), self.memory.answers)
        with patch("time.monotonic", return_value=time.monotonic() + 2000):
            self.ask("过期了？", root, uid=4)
        self.assertNotIn("history", self.inputs[-1][1])
        self.assertNotIn((CID, 0, root), self.memory.answers)

    def test_many_authors_eviction_edit_and_reused_answer_id_in_another_group(self):
        cfg = dict(DEFAULTS, dialogue_turns=2)
        with patch.object(dialogue, "MAX_PER_GROUP", 3):
            for cid in (CID, OTHER):
                for i in range(4):
                    self.memory.remember(
                        (cid, i + 2, 8), 10 + i, 100 + i, 99 + i if i else 0, "题" + str(i), "答", cfg
                    )
        self.assertEqual(len(self.memory.answers), 6)
        self.assertNotIn((CID, 8, 100), self.memory.answers)
        self.assertEqual(len(self.memory.history((OTHER, 8, 8), 103, cfg)), 2)
        self.helper.forget(CID, [10])
        self.assertEqual(set(self.memory.answers), {(OTHER, 8, i) for i in (101, 102, 103)})

    def test_mode_switch_while_mixed_replies_are_queued(self):
        root = self.ask()
        self.group(
            "其他成员追问", uid=3, mid=2, reply_to_message={"from": {"id": 999}, "message_id": root}
        )
        self.assertEqual(len(self.ai.waiting), 1)
        self.configure(dialogue_mode="personal")
        self.assertFalse(self.ai.waiting or self.memory.answers or self.memory.rows)
        self.ask("不能再续聊", root, uid=3)
        self.assertEqual(len(self.inputs), 1)
