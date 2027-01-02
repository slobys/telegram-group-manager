"""Exercise the private panel and the live moderation path against isolated SQLite."""
import json
import time
from unittest.mock import Mock, patch

from app.api import TelegramAPIError
from app.ai_guard import unified
from app.ai_guard.config import Profile
from app.ai_guard.dashboard import render
from tests import test_ai_guard as base, test_sweeps as sweep, test_independent as decisions
from tests.test_promotion import ASK_PITCH, LATE_PITCH, INCOME_PITCH

CID = -1001
TOOLS = {"pillow": True, "ocr": True, "qr": True}


class Panel(base.AIGuardFixture):
    click = sweep.ScheduledTests.click
    confirm = sweep.ScheduledTests.confirm

    def setUp(self):
        super().setUp()
        self.ai = self.bot.ai
        self.repo = self.ai.repo
        self.ui = self.bot.ai_ui
        self.ai.config.profiles["home"] = Profile(
            "home", "ollama", "http://127.0.0.1:11434", "sample-model", allow_private=True)
        self.ai.assistant.execute = Mock(return_value=({"timing": "OK"}, {"total": 8, "input": 6, "output": 2}))
        self.changes(profile="home")
        tools = patch("app.ai_guard.images.capabilities", return_value=TOOLS.copy())
        self.tools = tools.start()
        self.addCleanup(tools.stop)

    def screen(self):
        return self.actions("editMessageText")[-1]

    def config(self):
        return self.repo.config(CID)

    def recommend(self):
        self.click("quick:recommended")
        self.drain()

    def test_real_entry_is_compact_bilingual_and_does_not_migrate_legacy_groups(self):
        raw = json.dumps({"enabled":True, "profile":"home", "sweep_minutes":60,
                          "threshold":.99, "observe_only":False, "mute_minutes":[120]})
        self.store.db.execute("UPDATE ai_settings SET config=? WHERE chat_id=?", (raw, CID))
        self.bot.handle_update({"callback_query":{"id":"main","data":"v:-1001:aiguard","from":{"id":1},
                                "message":{"message_id":42,"chat":{"id":1,"type":"private"}}}})
        home = self.screen()
        self.assertIn("沿用原设置", home["text"])
        self.assertIn("sample-model", home["text"])
        keys = home["reply_markup"]["inline_keyboard"]
        self.assertLessEqual(len(keys), 8)
        self.assertEqual(sum("功能说明" in b["text"] for row in keys for b in row), 1)
        self.assertEqual([b["callback_data"].split(":")[-1] for row in keys for b in row
                          if ":toggle:" in b.get("callback_data","")], ["enabled"])
        for locale in ("zh-CN","en"):
            self.store.set_ui_language(1,locale)
            for tab in ("home","advanced","penalty","models","config"):
                self.click("view:"+tab)
                screen=self.screen()
                self.assertTrue(all(len(b.get("callback_data","").encode())<=64
                                    for row in screen["reply_markup"]["inline_keyboard"] for b in row))
                if locale=="en":
                    labels=[b["text"] for row in screen["reply_markup"]["inline_keyboard"] for b in row]
                    self.assertNotRegex(screen["text"]+"".join(labels),r"[\u4e00-\u9fff]")
        self.assertEqual(self.store.db.execute("SELECT config FROM ai_settings WHERE chat_id=?",
                                               (CID,)).fetchone()[0], raw)
        self.assertEqual(self.config()["penalty_mode"], "legacy")

    def test_only_one_ai_switch_and_no_automatic_takeover(self):
        self.changes(enabled=False)
        self.bot._private_panel(1,CID,42)
        def routes():
            return [b.get("callback_data") for row in self.screen()["reply_markup"]["inline_keyboard"] for b in row]
        self.assertIn("v:-1001:aiguard",routes())
        self.assertNotIn("v:-1001:unified",routes())
        self.click("view:home")
        self.assertNotIn("ag:-1001:quick:recommended",routes())
        self.assertEqual(routes().count("ag:-1001:toggle:enabled"),1)
        self.click("view:assistant")
        self.assertNotIn("ag:-1001:toggle:enabled",routes())
        self.click("quick:recommended")  # An old button cannot become another master switch.
        self.click("unify:unified_enabled")
        self.drain()
        self.assertNotIn(1,self.ui.drafts)
        self.assertFalse(self.config()["enabled"])
        self.click("toggle:enabled")
        self.assertIn("独立",self.screen()["text"])
        self.confirm()
        self.assertTrue(self.config()["enabled"])
        self.assertFalse(self.config()["unified_enabled"])
        self.click("view:advanced")
        self.assertIn("ag:-1001:quick:recommended",routes())

    def test_presets_keep_exact_words_links_and_flood_independent_no_double_action(self):
        self.store.add_filter(CID,"word","机场","机场")
        for name,value in (("word_filter_enabled",True),("block_links",True),("spam_guard_enabled",False),
                           ("anti_flood",True),("repeat_limit",3),("flood_penalty","mute")):
            self.store.set(CID,name,value)
        before=self.store.settings(CID)
        self.group("同样的普通测试消息",mid=1)
        self.group("同样的普通测试消息",mid=2)
        self.recommend()
        self.confirm()
        self.assertTrue(self.config()["observe_only"])
        self.assertEqual(self.ai.unified.settings(CID),before)
        self.group("同样的普通测试消息",mid=3)
        self.group("机场",mid=4,uid=3)
        self.group("https://example.org",mid=5,uid=4)
        self.drain()
        self.assertCountEqual([p["message_id"] for p in self.actions("deleteMessage")],[3,4,5])
        self.assertEqual([p["user_id"] for p in self.actions("restrictChatMember")],[2])
        self.assertFalse(self.repo.cases(CID))
        self.click("quick:delete")
        self.confirm()
        self.group(base.LOCAL+" 机场",mid=6,uid=5)
        self.group(base.LOCAL,mid=7,uid=6)
        self.drain()
        self.assertCountEqual([p["message_id"] for p in self.actions("deleteMessage")],[3,4,5,6,7])
        self.assertEqual([r["message_id"] for r in self.repo.cases(CID)],[7])
        self.assertEqual(len(self.actions("restrictChatMember")),1)

    def test_old_takeover_requires_confirmation_and_never_returns_on_restart(self):
        self.changes(unified_enabled=True,unified_ladder=False,observe_only=False)
        self.store.set(CID,"anti_flood",False)
        self.store.set(CID,"word_filter_enabled",True)
        self.store.add_filter(CID,"word","机场","机场")
        before=self.config()
        self.click("view:home")
        self.assertIn("切换为独立运行",str(self.screen()))
        self.recommend()  # A stale preset button cannot replace a legacy policy.
        self.assertNotIn(1,self.ui.drafts)
        self.assertFalse(self.ai.assistant.execute.called)
        self.assertEqual(before,self.config())
        self.click("separate:rules")
        self.assertIn("恢复",self.screen()["text"])
        self.click("view:home")
        self.assertEqual(self.config(),before)
        self.click("separate:rules")
        self.confirm()
        self.assertTrue(self.config()["enabled"])
        self.assertFalse(self.config()["unified_enabled"])
        self.assertTrue(unified.delete_only(self.config()))
        self.assertFalse(self.ai.unified.settings(CID)["anti_flood"])
        self.group("机场",mid=1)
        self.group(base.LOCAL,mid=2)
        self.drain()
        self.assertEqual(len(self.actions("deleteMessage")),2)
        self.assertFalse(self.actions("restrictChatMember"))
        self.assertFalse(base.Repository(self.store).config(CID)["unified_enabled"])

    def test_disabled_then_resumed_does_not_reactivate_saved_takeover(self):
        self.changes(unified_enabled=True,unified_ladder=False,observe_only=False)
        self.click("toggle:enabled")
        self.confirm()
        self.assertFalse(self.config()["enabled"] or self.config()["unified_enabled"])
        self.assertTrue(unified.delete_only(self.config()))
        self.click("toggle:enabled")
        self.confirm()
        self.assertFalse(unified.active(self.config()))
        self.assertTrue(self.config()["enabled"] and unified.delete_only(self.config()))

    def test_master_stops_history_across_restart_and_starts_with_fresh_messages(self):
        self.changes(history_enabled=True,sweep_minutes=60,sweep_count=40,history_auto_hours=6)
        self.group("竹叶青新茶上市限量抢购",mid=11)
        self.assertEqual(self.ai.history.counts(CID,24)[0],1)
        self.click("toggle:enabled")
        self.confirm()
        saved=base.Repository(self.store).config(CID)
        self.assertFalse(saved["enabled"])
        self.assertTrue(saved["history_enabled"])
        self.assertIsNone(self.ai.history.timing(CID))
        self.assertIn("暂停缓存",render(self.repo.db,CID,self.store.tz))
        self.group("暂停时的测试消息",mid=12)
        self.assertEqual(self.ai.history.counts(CID,24)[0],0)
        self.click("toggle:enabled")
        self.confirm()
        self.group("竹叶青新茶上市限量抢购",mid=13)
        self.assertEqual(self.ai.history.counts(CID,24)[0],1)
        self.assertIsNotNone(self.ai.history.timing(CID))

    def test_master_preserves_settings_and_does_not_drop_local_retry(self):
        self.changes(history_enabled=True,sweep_minutes=60,sweep_count=40,history_auto_hours=6)
        self.store.set(CID,"block_forward",True)
        before=self.store.settings(CID)
        self.api.failures["deleteMessage"]=[TelegramAPIError("deleteMessage","limited",retry_after=1,error_code=429)]
        self.group("被禁止的转发",mid=1,forward_origin={"type":"user"})
        self.assertIn((CID,1),self.bot.cleanup.singles)
        self.click("toggle:enabled")
        self.confirm()
        self.assertFalse(self.config()["enabled"])
        self.assertFalse(self.ai.history.available(CID,self.config()))
        self.assertIsNone(self.ai.history.timing(CID))
        self.bot.cleanup.retry_single(self.bot,time.monotonic()+5)
        self.group(base.LOCAL,mid=2)
        self.group("转发仍拦截",mid=3,forward_origin={"type":"user"})
        self.drain()
        self.assertEqual([m["message_id"] for m in self.actions("deleteMessage")],[1,3])
        self.assertFalse(self.repo.cases(CID))
        self.click("toggle:enabled")
        self.assertIn("历史",self.screen()["text"])
        self.confirm()
        conf=self.config()
        self.assertTrue(self.ai.history.available(CID,conf))
        self.assertEqual((conf["sweep_minutes"],conf["sweep_count"],conf["history_auto_hours"]),(60,40,6))
        self.assertIsNotNone(self.ai.history.timing(CID))
        self.assertEqual(before,self.store.settings(CID))

    def test_advanced_switches_return_to_the_same_page(self):
        self.click("view:advanced")
        for name in ("images_enabled","local_enabled"):
            before=self.config()
            self.click("toggle:"+name)
            cancel=self.screen()["reply_markup"]["inline_keyboard"][-1][0]["callback_data"]
            self.assertTrue(cancel.endswith(":view:advanced"))
            self.confirm()
            self.assertEqual(self.config()[name],not before[name])
            self.assertIn("高级设置",self.screen()["text"])

    def test_probe_and_confirm_are_scoped_safe_and_idempotent(self):
        self.changes(enabled=True,observe_only=True,threshold=.99,qa=True,daily_tokens=56000,
                     unified_windows=False,unified_history=False,ad_edits=False,flexible_rotation=False,
                     mute_minutes=[120],sweep_capacity=1000)
        before, other = self.config(), self.repo.config(-1002)
        baseline = self.store.settings(CID)
        self.recommend()
        self.assertEqual(self.config(),before)
        self.assertEqual(self.ai.assistant.execute.call_args.args[1], "probe")
        self.assertEqual(set(self.ai.assistant.execute.call_args.args[2]), {"language"})
        self.assertIn("仅检测",self.screen()["text"])
        self.assertIn("24 小时",self.screen()["text"])
        nonce=self.ui.drafts[1]["nonce"]
        self.confirm()
        result=self.config()
        self.assertEqual(result["revision"],before["revision"]+1)
        for key in ("enabled","observe_only","semantic_enabled","local_enabled",
                    "images_enabled","history_enabled","history_incremental",
                    "history_auto_cleanup","sweep_behavior","sweep_cleanup","qa"):
            self.assertTrue(result[key],key)
        for key,value in dict(management_mode="deep",context_limit=10,cross_authors=3,
                              decision_mode="proactive",sweep_count=10,sweep_minutes=1,history_auto_hours=3,history_hours=24,
                              threshold=.99,mute_minutes=[120],daily_tokens=56000,sweep_capacity=1000).items():
            self.assertEqual(result[key],value,key)
        for key in ("unified_windows","unified_history","ad_edits","flexible_rotation"):
            self.assertEqual(result[key],before[key],key)
        self.assertIn("1 分钟", self.screen()["text"])
        self.assertIn("主动审核",self.screen()["text"])
        self.assertEqual(self.repo.config(-1002),other)
        self.assertFalse(result["unified_enabled"])
        self.assertEqual(self.ai.unified.settings(CID),baseline)
        self.assertEqual(self.store.settings(CID),baseline)
        self.click("confirm:"+nonce)
        self.recommend()
        self.assertEqual(self.ai.assistant.execute.call_count,1)
        self.assertEqual(self.config(),result)

    def test_cancel_before_dispatch_or_before_confirm(self):
        before=self.config()
        self.click("quick:recommended")
        self.click("view:home")
        self.drain()
        self.assertFalse(self.ai.assistant.execute.called)
        self.ai.assistant.limits.clear()  # Simulate the per-admin probe cooldown expiring.
        self.recommend()
        nonce=self.ui.drafts[1]["nonce"]
        self.click("view:home")
        self.click("confirm:"+nonce)
        self.assertEqual(self.config(),before)

    def test_unavailable_provider_and_stale_revisions(self):
        self.changes(profile="default")
        self.recommend()
        self.assertNotIn(1,self.ui.drafts)
        self.assertFalse(self.ai.assistant.execute.called)
        self.changes(profile="home")
        self.click("quick:recommended")
        self.changes(threshold=.99)
        self.drain()
        self.assertNotIn(1,self.ui.drafts)
        self.ai.assistant.execute.side_effect=RuntimeError("offline")
        before=self.config()
        self.recommend()
        self.assertNotIn(1,self.ui.drafts)
        self.assertIn("未更改",self.screen()["text"])
        self.assertEqual(self.config(),before)

    def test_preflight_checks_and_changed_permissions(self):
        self.tools.return_value["qr"]=False
        self.recommend()
        self.assertIn("跳过图片",self.screen()["text"])
        before=self.config()
        with patch.object(self.bot,"bot_can",return_value=False):
            self.confirm()
            self.assertEqual(self.config(),before)
            self.ai.assistant.limits.clear()
            self.recommend()
            self.assertIn("缺少删帖权限",self.screen()["text"])
            self.confirm()
        result=self.config()
        self.assertFalse(result["images_enabled"] or result["sweep_cleanup"])
        self.assertTrue(result["enabled"] and result["observe_only"] and result["history_enabled"])

    def test_permissions_budget_and_global_observation_are_not_bypassed(self):
        before=self.config()
        with patch.object(self.bot.access,"models",return_value=False):
            self.click("view:home")
            self.assertNotIn("sample-model",self.screen()["text"])
            self.assertNotIn("quick:recommended",str(self.screen()))
            self.recommend()
            self.click("quick:repeat")
            self.assertNotIn(1,self.ui.drafts)
        self.assertEqual(self.config(),before)
        self.changes(daily_tokens=0)
        self.recommend()
        self.assertNotIn(1,self.ui.drafts)
        self.assertFalse(self.ai.assistant.execute.called)
        self.click("quick:delete")
        self.store.set(CID,"observe_only",True)
        self.confirm()
        self.assertTrue(self.config()["observe_only"])
        self.click("view:home")
        self.assertIn("全局观察",self.screen()["text"])

    def test_delete_only_stays_delete_only_after_recommendation(self):
        self.changes(unified_enabled=False,ai_repeat_mute=True,ai_repeat_count=2)
        with patch.object(self.bot,"bot_can",side_effect=lambda c,k:k=="can_delete_messages"):
            self.click("quick:delete")
            self.confirm()
            self.recommend()
            self.confirm()
            self.assertFalse(unified.active(self.config()))
            self.assertTrue(unified.delete_only(self.config()))
            self.click("quick:repeat")
            self.confirm()
            self.assertEqual(self.config()["penalty_mode"],"delete")
        for mid in range(1,5):
            self.group(base.LOCAL,mid=mid)
            self.drain()
        self.assertEqual(len(self.actions("deleteMessage")),4)
        self.assertFalse(self.actions("restrictChatMember"))

    def test_cumulative_only_after_successful_fresh_deletions_and_one_after_release(self):
        self.changes(unified_enabled=True,unified_windows=False,sweep_minutes=60)
        self.click("quick:repeat")
        self.assertTrue(self.config()["observe_only"])
        self.confirm()
        self.assertEqual(self.config()["sweep_minutes"],60)
        self.assertEqual(self.config()["management_mode"],"deep")
        self.assertIn("删除并累计禁言",render(self.store.db,CID,self.store.tz))
        for mid,post in enumerate((ASK_PITCH,LATE_PITCH,INCOME_PITCH),1):
            for _ in range(2):
                self.group(post,mid=mid)
                self.drain()
            self.assertEqual(len(self.actions("deleteMessage")),mid)
            self.assertEqual(len(self.actions("restrictChatMember")),int(mid==3))
        now=int(time.time())
        self.assertAlmostEqual(self.actions("restrictChatMember")[0]["until_date"],now+86400,delta=5)
        for mid,elapsed,duration in ((4,86410,604800),(5,691230,0)):
            with patch("time.time",return_value=now+elapsed):
                self.api.members[2]={"status":"member"}
                self.group(base.LOCAL,mid=mid,date=now+elapsed)
                self.drain()
                self.assertEqual(len(self.actions("restrictChatMember")),mid-2)
                self.assertEqual(self.actions("restrictChatMember")[-1]["until_date"],
                                 now+elapsed+duration if duration else 0)

    def test_observation_resume_and_repeat_paused_never_fall_back_to_one_strike(self):
        self.click("quick:repeat")
        self.confirm()
        self.changes(ai_repeat_count=5,ai_repeat_steps=[60,120,180])
        self.click("quick:observe")
        self.confirm()
        self.group(base.LOCAL)
        self.drain()
        self.assertFalse(self.actions("deleteMessage"))
        self.click("quick:repeat")
        self.confirm()
        self.assertEqual(self.config()["ai_repeat_count"],5)
        self.assertEqual(self.config()["ai_repeat_steps"],[60,120,180])
        self.changes(ai_repeat_mute=False)
        self.group(base.LOCAL,mid=2)
        self.drain()
        self.assertEqual(len(self.actions("deleteMessage")),1)
        self.assertFalse(self.actions("restrictChatMember"))

    def test_delete_then_resume_keeps_custom_repeat_parameters(self):
        self.click("quick:repeat")
        self.confirm()
        self.changes(ai_repeat_count=5,ai_repeat_hours=12,ai_repeat_steps=[60,120,180],
                     ai_repeat_single=False)
        self.click("quick:delete")
        self.confirm()
        self.assertEqual(self.config()["penalty_mode"], "delete")
        self.click("quick:repeat")
        self.assertIn("12 小时内累计 5 条",self.screen()["text"])
        self.confirm()
        result=self.config()
        self.assertEqual(result["penalty_mode"],"repeat")
        self.assertEqual(result["ai_repeat_steps"],[60,120,180])
        self.assertFalse(result["ai_repeat_single"])

    def test_switch_respects_existing_fixed_duration_and_shows_the_actual_policy(self):
        self.changes(ai_repeat_count=2,ai_repeat_minutes=60,ai_repeat_mute=True)
        self.click("view:penalty")
        self.assertIn("累计 2 条",self.screen()["text"])
        self.click("quick:repeat")
        self.assertIn("累计 2 条",self.screen()["text"])
        self.confirm()
        self.assertFalse(self.config()["ai_repeat_ladder"])
        self.assertEqual(self.config()["ai_repeat_minutes"],60)
        self.assertEqual(self.config()["ai_repeat_count"],2)

    def test_repeated_tap_and_leaving_for_settings_while_probing(self):
        before=self.config()
        self.click("quick:recommended")
        self.click("quick:recommended")
        self.assertEqual(len(self.ai.waiting),1)
        self.drain()
        self.assertIn("nonce",self.ui.drafts[1])
        self.bot.handle_update({"callback_query":{"id":"exit","data":"g:-1001","from":{"id":1},
                                "message":{"message_id":42,"chat":{"id":1,"type":"private"}}}})
        self.assertNotIn(1,self.ui.drafts)
        self.assertEqual(self.config(),before)

    def test_mixed_sweep_and_live_share_one_counter_not_previous_findings(self):
        self.changes(unified_enabled=True,unified_windows=False,sweep_minutes=30,sweep_cleanup=True)
        self.click("quick:repeat")
        self.confirm()
        self.sweep=self.ai.sweeps
        self.batches=[]
        self.hits=[dict(index=0,score=99,kind="sales")]
        self.response=None
        self.group(decisions.NEW,mid=1,uid=155)
        with patch("app.ai_guard.providers.post_json",side_effect=lambda *args:sweep.ScheduledTests.remote(self,*args)):
            self.click("sweep:now")
            decisions.Decisions.flush(self)
        self.assertEqual(len(self.repo.repeat_evidence(CID,155,self.config())),1)
        self.group(base.LOCAL,mid=2,uid=155)
        self.drain()
        self.assertEqual(len(self.repo.repeat_evidence(CID,155,self.config())),2)
        self.assertFalse(self.actions("restrictChatMember"))
        self.group(ASK_PITCH,mid=3,uid=155)
        self.drain()
        self.assertEqual([m["user_id"] for m in self.actions("restrictChatMember")],[155])
        self.assertEqual(len(self.actions("deleteMessage")),3)

    def test_failed_delete_and_observation_do_not_contribute(self):
        self.changes(unified_enabled=True,unified_windows=False)
        self.group(base.LOCAL,mid=1)
        self.drain()
        self.click("quick:repeat")
        self.confirm()
        with patch.object(self.bot,"bot_can",return_value=False):
            self.group(ASK_PITCH,mid=2)
            self.drain()
        self.group(base.LOCAL,mid=3)
        self.drain()
        self.assertEqual(len(self.repo.repeat_evidence(CID,2,self.config())),1)
        self.assertFalse(self.actions("restrictChatMember"))
        self.click("quick:delete")
        self.confirm()
        self.assertFalse(self.repo.repeat_evidence(CID,2,self.config()))

    def test_cancel_late_probe_and_changed_revision(self):
        self.click("quick:recommended")
        self.ai.tick()
        self.click("view:advanced")
        self.drain()
        self.assertIn("高级设置",self.screen()["text"])
        self.assertNotIn(1,self.ui.drafts)
        self.ai.assistant.limits.clear()
        self.recommend()
        self.changes(daily_tokens=10000)
        before=self.config()
        self.confirm()
        self.assertEqual(before,self.config())
