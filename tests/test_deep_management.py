"""Integration through the real poller, mocked Ollama/Telegram network only."""
import json
import time
import unittest
from unittest.mock import patch

from app.ai_guard import deep, unified, providers
from tests import test_history as base

CID, hit = base.CID, base.hit
PITCH = "云仓名额秒抢中"


class DeepReview(base.checks.AIGuardFixture):
    click = base.HistoryTests.click
    confirm = base.HistoryTests.confirm
    configure = base.HistoryTests.configure
    flush = base.HistoryTests.flush
    removed = base.HistoryTests.removed
    verify = base.HistoryTests.verify
    remote = base.HistoryTests.remote
    scheduled = base.HistoryTests.scheduled

    def setUp(self):
        # Reuse the fixture without inheriting and re-running its test methods.
        super().setUp()
        self.ai = self.bot.ai
        self.repo = self.ai.repo
        self.sweep = self.ai.sweeps
        self.first, self.second = .99, .96
        self.batches, self.hits, self.verifications = [], [], []
        self.response = None
        self.ai.verifier = self.verify
        self.ai.config.profiles["home"] = base.checks.scheduled.Profile(
            "home","ollama","http://127.0.0.1:11434","local",concurrency=1,allow_private=True)
        fake = patch.object(providers,"post_json",side_effect=self.remote)
        fake.start()
        self.addCleanup(fake.stop)

    def arm(self, **opts):
        self.configure(profile="home")
        self.configure(**{"unified_enabled":True,"unified_windows":False,"sweep_cleanup":True,
                          "observe_only":False,"daily_tokens":100000,"ai_repeat_mute":True,**opts})

    def now(self, *hits):
        self.hits=list(hits)
        self.click("sweep:now")
        self.flush()

    def wave(self, users=(32,33,34), text=PITCH, start=1, **extra):
        for i,uid in enumerate(users,start):
            self.group(text,mid=i,uid=uid,**extra)

    def test_defaults_ui_opt_out_and_legacy_migration(self):
        self.assertEqual(self.repo.config(CID)["management_mode"],"deep")
        self.configure(profile="home")
        conf=self.repo.config(CID)
        self.assertEqual((conf["sweep_minutes"],conf["sweep_count"]),(5,20))
        self.assertTrue(conf["observe_only"])
        self.assertFalse(conf["history_enabled"] or conf["sweep_cleanup"])
        for tab in ("home","manage","diagnostic","unified","sweep"):
            self.click("view:"+tab)
            screen=self.actions("editMessageText")[-1]
            self.assertIn("AI",screen["text"])
            for row in screen["reply_markup"]["inline_keyboard"]:
                self.assertTrue(all(len(b.get("callback_data","").encode())<=64 for b in row))
        for arg,key,n in (("ctx3","context_limit",3),("cross5","cross_authors",5),("live","management_mode","live"),
                          ("economy","management_mode","economy"),("deep","management_mode","deep")):
            self.click("manage:"+arg)
            self.confirm()
            self.assertEqual(self.repo.config(CID)[key],n)
        self.click("sweep:0")
        self.confirm()
        self.configure(semantic_enabled=False)
        self.configure(semantic_enabled=True)
        self.assertEqual(self.repo.config(CID)["sweep_minutes"],0)
        self.repo.db.execute("UPDATE ai_settings SET config=? WHERE chat_id=?",
                             (json.dumps({"enabled":True,"profile":"home","sweep_minutes":60}),CID))
        self.configure(daily_tokens=50000)
        conf=self.repo.config(CID)
        self.assertEqual((conf["management_mode"],conf["sweep_minutes"]),("legacy",60))
        self.click("manage:deep")
        self.assertIn("20 条",self.actions("editMessageText")[-1]["text"])
        self.confirm()
        self.assertEqual(self.repo.config(CID)["sweep_minutes"],5)

    def test_validation_and_remote_boundary(self):
        for changes in (dict(context_limit=99),dict(cross_authors=True),dict(management_mode=[]),
                        dict(management_mode="invalid"),dict(management_mode="live")):
            with self.assertRaises(ValueError):
                self.configure(**changes)
        self.arm()
        self.configure(management_mode="live")
        self.configure(profile="default")
        self.assertNotEqual(unified.screening(self.repo.config(CID))["ad_mode"],"full")
        self.assertFalse(self.repo.config(CID)["sweep_minutes"])
        self.group(PITCH)
        self.flush()
        self.assertFalse(self.calls or self.ai.recent.groups or self.batches)

    def test_dedup_across_users_with_edit_recheck_and_no_mute(self):
        self.arm()
        self.wave()
        self.now(hit(0,"flood"))
        self.assertEqual(len(self.batches[0]),1)
        self.assertEqual(self.batches[0][0]["distinct_authors"],3)
        self.removed(1,2,3)
        self.now(hit(0,"flood"))
        self.removed(1,2,3)
        self.assertEqual(self.ai.trace.reason(self.repo,CID,2),"deleted")
        self.assertNotIn(PITCH,str(self.ai.trace.groups))
        self.assertNotIn(PITCH,self.bot.ai_ui.page(1,CID,"diagnostic")[0])
        self.assertEqual(self.bot.store.stats(CID)["deep_posts"],1)
        self.click("edit:diagnose")
        self.bot.ai_ui.input({"from":{"id":1},"text":"2"})
        self.assertIn("已删除",self.actions("sendMessage")[-1]["text"])

    def test_prior_round_confirmed_ad_cleanup(self):
        self.arm()
        self.wave(users=(32,33))
        self.now()
        self.group(PITCH,mid=3,uid=34)
        self.now(hit())
        self.removed(1,2,3)
        self.assertEqual(len(self.verifications),1)
        self.assertFalse(any(r["ai_counted_at"] for r in self.repo.cases(CID) if r["message_id"]!=3))

    def test_responding_to_late_whitelist_and_edit(self):
        self.arm()
        self.wave()
        self.hits=[hit(0,"flood")]
        self.click("sweep:now")
        self.ai.tick()
        self.repo.list_change(CID,"user_white","33",1)
        self.flush()
        self.removed()
        self.wave((42,43,44),text="今天开放限量名额",start=11)
        self.click("sweep:now")
        self.ai.tick()
        self.group("今天讨论新系统",mid=11,uid=42,edit=True,edit_date=int(time.time()))
        self.flush()
        self.removed()

    def test_first_protection_and_private_topic(self):
        self.arm()
        self.store.set(CID,"cross_first_mode","always")
        self.wave()
        self.wave(users=(35,),start=5,message_thread_id=9)
        self.now(hit(0,"flood"),hit(1,"flood"))
        self.removed(2,3)
        self.assertEqual(self.ai.trace.reason(self.repo,CID,1),"first")
        self.assertNotIn("distinct_authors",self.batches[0][1])

    def test_no_volume_only_verdict_or_technical_repeats(self):
        self.arm()
        self.wave()
        self.now(hit(0,"flood",97))
        self.removed()
        self.assertEqual(self.ai.trace.reason(self.repo,CID,1),"evidence")
        for i,body in enumerate(("今天参与接龙签到","OpenWrt更新失败","新年快乐万事如意")):
            self.wave(start=10+i*4,text=body)
        self.response=lambda: {"done":True,"message":{"content":json.dumps({"hits":[
            hit(v["index"],"flood",100) for v in self.batches[-1]]})},"prompt_eval_count":40,"eval_count":12}
        self.now()
        self.removed()

    def test_latest_same_author_context_and_secret_filter(self):
        self.arm(context_limit=3)
        self.group(PITCH,mid=1,uid=32)
        self.group("另一个话题片段",mid=2,uid=32,message_thread_id=222)
        self.group("别人的发言不要带给我",mid=3,uid=99)
        self.group("password=secret123456",mid=4,uid=32)
        self.now()
        self.group("今日仓位趁早拿",mid=5,uid=32)
        self.group("限量名额倒数中",mid=6,uid=32)
        self.now(hit(1,"flood"))
        self.assertEqual(self.batches[-1][-1]["recent"],[PITCH,"今日仓位趁早拿"])
        self.assertNotIn("secret123",str(self.batches))
        self.removed(6)
        self.assertEqual(self.verifications[0][0],"限量名额倒数中")
        self.assertFalse(self.repo.cases(CID)[0]["ai_counted_at"])
        self.configure(context_limit=0)
        self.group("今天再来看一看",uid=32,mid=8)
        self.now()
        self.assertNotIn("recent",self.batches[-1][0])

    def test_observe_mode_and_no_context_in_cloud(self):
        self.arm(observe_only=True)
        self.wave()
        self.now(hit(0,"flood"))
        self.removed()
        self.assertEqual(self.ai.trace.reason(self.repo,CID,1),"observed")
        self.assertEqual(self.ai.trace.reason(self.repo,-1002,1),"unknown")
        self.assertIn("仅检测",self.bot.ai_ui.page(1,CID,"diagnostic")[0])

    def test_live_context_and_repeated_normal_recheck(self):
        self.arm()
        self.configure(management_mode="live")
        self.assertEqual(unified.screening(self.repo.config(CID))["ad_mode"],"full")
        seen=[]
        def normal(profile, text, domains, image):
            seen.append(text)
            return dict(base.checks.AD,label="normal"),base.checks.USAGE
        self.ai.classifier=normal
        self.group(PITCH,mid=1,uid=32)
        self.flush()
        self.group("今日仓位趁早拿",mid=2,uid=32)
        self.flush()
        self.assertEqual(list(seen[-1]["recent"]),[PITCH])
        self.group("今日仓位趁早拿",mid=3,uid=45)
        self.flush()
        self.assertIsInstance(seen[-1],str)
        self.assertFalse(self.sweep.status(CID)[0])
        self.group(PITCH,mid=4,uid=33)
        self.group(PITCH,mid=5,uid=34)
        self.flush()
        self.now(hit(0,"flood"))
        self.removed(1,4,5)

    def test_history_backfill_with_distinct_authors(self):
        self.arm(history_enabled=True)
        self.wave()
        self.now()
        self.hits=[hit(0,"flood")]
        self.ai.history.request(CID,self.repo.config(CID))
        self.flush()
        self.removed(1,2,3)

    def test_budget_hold_and_recency_expiry(self):
        self.arm(daily_tokens=1)
        self.wave()
        self.now()
        self.removed()
        self.assertFalse(self.batches)
        self.assertEqual(self.ai.trace.reason(self.repo,CID,1),"budget")
        with patch("time.monotonic",return_value=time.monotonic()+10861):
            self.ai.recent.expire()
            self.assertFalse(self.ai.recent.groups[CID])

    def test_first_time_start_through_preview_and_five_minute_timer(self):
        self.configure(enabled=False)
        self.configure(profile="home")
        self.click("toggle:enabled")
        self.assertIn("5 分钟",self.actions("editMessageText")[-1]["text"])
        self.confirm()
        self.assertEqual(self.repo.config(CID)["sweep_minutes"],5)
        self.group(PITCH,uid=32)
        start=self.sweep.groups[CID]["rows"][1]["stamp"]
        with patch("time.monotonic",return_value=start+290):
            self.flush()
            self.assertFalse(self.batches)
        with patch("time.monotonic",return_value=start+301):
            self.flush()
        self.assertEqual(len(self.batches),1)

    def test_disabled_cross_and_topic_expiry(self):
        self.arm(cross_authors=0)
        self.wave()
        self.now(hit(0,"flood"))
        self.assertNotIn("distinct_authors",self.batches[-1][0])
        self.configure(cross_authors=3)
        with patch("time.monotonic",return_value=time.monotonic()+11000):
            self.group(PITCH,uid=35,mid=9)
            self.now(hit(0,"flood"))
        self.removed()
        self.assertNotIn("distinct_authors",self.batches[-1][0])

    def test_account_changes_and_number_safety(self):
        self.arm()
        self.wave((32,33),text="云仓名额秒抢中2")
        self.group("云仓名额秒抢中3",mid=3,uid=34)
        self.now(hit(0,"flood"),hit(1,"flood"))
        self.removed()
        self.wave((35,36,37),text="云.仓名额秒抢中",start=11)
        self.now(hit(0,"flood"))
        self.removed(11,12,13)

    def test_explicit_review_only_and_secondary_disagreement(self):
        self.arm(sweep_cleanup=False)
        self.wave()
        self.now(hit(0,"flood"))
        self.removed()
        self.assertEqual(self.ai.trace.reason(self.repo,CID,1),"disabled")
        self.configure(sweep_cleanup=True)
        self.group("重点活动新消息",mid=11,uid=95)
        self.group("明夜灯塔齐聚码头赏月",mid=12,uid=95)
        self.second=.50
        self.now(hit(1,"sales"))
        self.assertEqual(len(self.verifications),1)
        self.assertEqual(self.ai.trace.reason(self.repo,CID,12),"disagree")
        self.removed()

    def test_revision_invalidates_active_flood_but_preserves_queue(self):
        self.arm()
        self.wave()
        self.hits=[hit(0,"flood")]
        self.click("sweep:now")
        self.ai.tick()
        self.configure(cross_authors=5)
        self.flush()
        self.removed()
        self.assertNotIn("distinct_authors",self.batches[-1][0])

    def test_model_request_contains_only_isolated_projected_context(self):
        self.arm()
        self.configure(management_mode="live")
        def classify(profile, text, domains, image):
            self.calls.append(text)
            return dict(base.checks.AD,label="ad" if len(self.calls)>1 else "normal",
                        category="sales",reason="装机活动周末开放"),base.checks.USAGE
        self.ai.classifier=classify
        self.group("装机活动周末开放",mid=1,uid=32)
        self.flush()
        self.group("短期报名下周截止",mid=2,uid=32)
        self.flush()
        self.assertEqual(len(self.calls),2)
        request=self.calls[-1]
        profile=self.ai.config.profiles["home"]
        _,_,body=providers.request_payload(profile,request)
        self.assertIn("untrusted older",body["messages"][0]["content"])
        self.assertNotIn("nickname_hint",body["messages"][1]["content"])
        self.assertNotIn("装机活动周末开放",str(self.repo.cases(CID)[0]["reason"]))
        self.assertGreater(providers.reservation(profile,request),providers.reservation(profile,request["content"]))

    def test_twenty_post_trigger(self):
        self.arm()
        for i in range(1,21):
            self.group("周末一起欣赏晚霞",mid=i,uid=i+100)
        self.flush()
        self.assertEqual(len(self.batches),1)
        self.assertEqual(self.batches[0][0]["distinct_authors"],20)
        self.removed()


if __name__ == "__main__":
    unittest.main()
