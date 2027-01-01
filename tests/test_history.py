"""End-to-end callback, poller and SQLite coverage. Telegram and Ollama are isolated."""
import json
import threading
import time
from unittest.mock import patch

from app.ai_guard import history
from app.ai_guard.engine import Controller
from app.ai_guard.dashboard import render
from app.api import TelegramAPIError
from tests import test_independent as checks

CID = checks.CID
TEXT = "竹叶青新茶上市限量抢购"
REPEAT = "明夜灯塔齐聚码头"


def hit(index=0, kind="sales", score=99):
    return dict(index=index, kind=kind, score=score)


class HistoryTests(checks.AIGuardFixture):
    click = checks.Decisions.click
    confirm = checks.Decisions.confirm
    configure = checks.Decisions.configure
    flush = checks.Decisions.flush
    removed = checks.Decisions.removed
    classify = checks.Decisions.classify
    verify = checks.Decisions.verify
    remote = checks.Decisions.remote
    scheduled = checks.Decisions.scheduled

    def setUp(self):
        super().setUp()
        self.ai = self.bot.ai
        self.repo = self.ai.repo
        self.sweep = self.ai.sweeps
        self.first, self.second = .99, .96
        self.batches, self.hits, self.verifications = [], [], []
        self.response = None
        self.ai.verifier = self.verify
        self.ai.config.profiles["home"] = checks.scheduled.Profile(
            "home","ollama","http://127.0.0.1:11434","local",concurrency=1,allow_private=True)
        fake = patch.object(checks.providers,"post_json",side_effect=self.remote)
        fake.start()
        self.addCleanup(fake.stop)
        self.changes(ad_mode="full", observe_only=False, daily_tokens=100000)
        self.scheduled(unified_windows=False, ai_repeat_mute=True)
        self.deep = self.ai.history

    def start(self):
        return self.deep.request(CID,self.repo.config(CID))

    def test_history_preview_start_status_and_disable(self):
        self.group(TEXT)
        self.assertEqual(tuple(self.deep.counts(CID,24)),(0,0))
        self.click("view:sweep")
        self.assertIn("历史消息深度筛查",str(self.actions("editMessageText")[-1]))
        self.click("history:toggle")
        self.assertIn("SQLite",self.actions("editMessageText")[-1]["text"])
        self.assertFalse(self.repo.config(CID)["history_enabled"])
        self.confirm()
        self.assertTrue(self.repo.config(CID)["history_enabled"])
        self.assertIn("✅ 24 小时",str(self.actions("editMessageText")[-1]))
        self.assertIn("历史消息深度筛查",render(self.repo.db,CID,self.store.tz))
        self.click("history:3")
        self.confirm()
        self.assertEqual(self.repo.config(CID)["history_hours"],3)
        self.group(TEXT,mid=2)
        self.group("云仓名额秒抢",mid=3)
        self.hits=[hit()]
        self.click("history:run")
        self.assertIn("不计次",self.actions("editMessageText")[-1]["text"])
        self.assertFalse(self.deep.groups)
        self.confirm()
        self.assertIn("停止后续筛查",str(self.actions("editMessageText")[-1]))
        with self.assertRaisesRegex(ValueError,"sweep_busy"):
            self.start()
        self.flush()
        self.removed(2)
        self.assertEqual(tuple(self.deep.counts(CID,24)),(1,0))
        self.assertIn("今日深查已补删 1 条",self.bot.ai_ui.page(1,CID,"history")[0])
        self.assertIn("历史深查",self.bot.ai_ui.page(1,CID,"findings")[0])
        self.click("history:toggle")
        self.confirm()
        self.assertEqual(tuple(self.deep.counts(CID,24)),(0,0))
        self.assertEqual(list(self.sweep.groups[CID]["rows"]), [1])

    def test_prior_sweep_pass_survives_controller_restart_and_skips_cached_normal(self):
        self.configure(history_enabled=True)
        self.group(TEXT)
        self.click("sweep:now")
        self.flush()
        self.assertEqual(len(self.batches),1)
        self.assertFalse(self.repo.cases(CID))
        self.ai.shutdown()
        self.ai = self.bot.ai = Controller(self.bot,self.ai.config,classifier=self.classify)
        self.ai.verifier = self.verify
        self.repo, self.deep = self.ai.repo, self.ai.history
        self.assertFalse(self.ai.sweeps.groups)
        self.hits = [hit()]
        self.start()
        self.flush()
        self.assertEqual(len(self.batches),2)
        self.removed(1)
        case, = self.repo.cases(CID)
        self.assertTrue(case["history_sent"])
        self.assertFalse(case["ai_counted_at"] or self.repo.memory(CID))
        with self.assertRaisesRegex(ValueError,"history_empty"):
            self.start()

    def test_reopen_live_ai_normal_and_require_short_second_vote(self):
        self.configure(unified_enabled=False,history_enabled=True)
        classified=[]
        def normal(profile, text, domains, image):
            classified.append(text)
            return dict(checks.AD,label="normal",intent="none",category="other"), checks.USAGE
        self.ai.classifier=normal
        self.group("云仓名额秒抢")
        self.flush()
        self.assertEqual(len(classified),1)
        self.assertFalse(self.sweep.groups or self.repo.cases(CID))
        self.hits=[hit()]
        self.start()
        self.flush()
        self.assertEqual(len(self.verifications),1)
        self.removed(1)

    def test_replay_uses_real_times_sender_and_topic(self):
        self.configure(history_enabled=True)
        now=int(time.time())
        for mid, (uid,topic,age) in enumerate([(2,1,20),(2,1,10),(2,1,9),(2,1,8),(2,2,8),(3,1,8)],1):
            with patch("time.time",return_value=now-age*3600):
                self.group(REPEAT,mid=mid,uid=uid,date=now-age*3600,message_thread_id=topic)
        self.sweep.forget(CID)
        def flood():
            hits=[hit(p["index"],"flood") for p in self.batches[-1]]
            return {"done":True,"message":{"content":json.dumps({"hits":hits})}}
        self.response=flood
        self.assertEqual(self.start(),6)
        self.flush()
        self.removed(2,3,4)
        self.assertEqual(self.deep.status(CID)[1:3],(6,3))
        self.assertEqual(sum(p.get("copies",0) for p in self.batches[0]),3)
        self.assertFalse(any(c["ai_counted_at"] for c in self.repo.cases(CID)))

    def test_private_exempt_edited_and_other_group_are_not_sent(self):
        self.configure(history_enabled=True)
        self.group(TEXT,mid=1,uid=1)
        self.group(TEXT+" api_key:veryprivate",mid=2)
        self.group(TEXT,mid=3,reply_to_message={"message_id":781})
        self.group(TEXT,mid=4,forward_origin={"type":"user"})
        self.group(TEXT,mid=5,entities=[{"type":"code","offset":0,"length":10}])
        self.group("请问 OpenWrt 如何设置旁路由？",mid=6)
        self.group(TEXT,mid=7,uid=44)
        self.group(TEXT,mid=8,uid=45)
        self.group(TEXT,mid=9,uid=46)
        self.group(TEXT,mid=10,cid=-1002)
        self.flush()
        self.repo.list_change(CID,"user_white","44",1)
        self.bot.mark_removed(CID,[8])
        self.group("谢谢大家",mid=9,uid=46,edit=True)
        self.assertFalse(self.repo.db.execute("SELECT text FROM ai_history WHERE message_id<>7").fetchall())
        if self.deep.counts(CID,24)[1]:
            self.start()
            self.flush()
        self.assertFalse(self.batches)

    def test_expiry_window_capacity_and_validation(self):
        self.configure(history_enabled=True,history_hours=3)
        for value in (False,0,2,48,"24"):
            with self.assertRaisesRegex(ValueError,"invalid_policy"):
                self.changes(history_hours=value)
        now=int(time.time())
        with patch.object(history,"CAPACITY",3):
            for mid,age in enumerate([25,22,4,1],1):
                with patch("time.time",return_value=now-age*3600):
                    self.group(TEXT,mid=mid)
        self.assertEqual([r[0] for r in self.repo.db.execute("SELECT message_id FROM ai_history ORDER BY sent")],[2,3,4])
        self.assertEqual(tuple(self.deep.counts(CID,3)),(3,1))
        self.assertEqual(self.start(),1)
        self.flush()
        self.configure(history_hours=24)
        self.assertEqual(self.start(),2)
        self.flush()
        self.assertEqual(tuple(self.deep.counts(CID,24)),(3,0))
        with patch("time.time",return_value=now+2*3600):
            self.deep.next_prune=0
            self.deep.prune()
            self.assertEqual(tuple(self.deep.counts(CID,24)),(2,2))
            self.assertEqual(self.repo.db.execute("SELECT COUNT(*) FROM ai_history").fetchone()[0],2)

    def test_offline_budget_pause_retry_and_late_global_observation(self):
        self.configure(history_enabled=True,daily_tokens=1)
        self.group(TEXT)
        self.start()
        self.ai.tick()
        self.assertEqual(self.deep.status(CID)[4],"budget")
        self.assertFalse(self.batches)
        self.configure(daily_tokens=100000)
        self.response=lambda: {"done":False}
        self.start()
        self.flush()
        self.assertEqual(self.deep.status(CID)[4],"offline")
        self.assertEqual(self.deep.counts(CID,24)[1],1)
        self.response=None
        self.hits=[hit()]
        self.store.set(CID,"observe_only",True)
        self.deep.groups[CID]["retry"]=self.deep.next_tick=0
        self.flush()
        self.removed()
        self.assertEqual(self.repo.cases(CID)[0]["status"],"needs_review")
        self.store.set(CID,"observe_only",False)
        self.click("ignore:"+str(self.repo.cases(CID)[0]["id"]))
        self.confirm()
        self.assertEqual(self.repo.cases(CID)[0]["status"],"corrected")
        with self.assertRaisesRegex(ValueError,"history_empty"):
            self.start()

    def test_inflight_invalidation(self):
        self.configure(history_enabled=True)
        for mid, action in enumerate(("edit","stop","white","disable","revoke"),1):
            self.configure(history_enabled=True)
            self.group(TEXT,mid=mid,uid=mid+10)
            started, release = threading.Event(), threading.Event()
            def wait():
                started.set()
                release.wait(4)
                return {"done":True,"message":{"content":json.dumps({"hits":[hit()]})}}
            self.response=wait
            self.start()
            self.ai.tick()
            self.assertTrue(started.wait(1))
            try:
                if action=="edit": self.group("谢谢大家",mid=mid,edit=True,uid=mid+10)
                if action=="stop": self.click("history:stop")
                if action=="white": self.repo.list_change(CID,"user_white",mid+10,1)
                if action=="disable": self.configure(sweep_minutes=0)
                if action=="revoke": self.bot.access._invalidate_ai(CID)
            finally:
                release.set()
            self.flush()
            self.assertFalse(self.repo.cases(CID),action)
            self.bot.mark_removed(CID,[mid])
            if action=="disable": self.configure(sweep_minutes=30,sweep_cleanup=True)
        self.removed()

    def test_rate_limit_and_repeated_deep_review_never_escalate(self):
        self.configure(history_enabled=True)
        self.hits=[hit()]
        self.api.failures["deleteMessage"]=[TelegramAPIError("deleteMessage","limited",retry_after=2,error_code=429)]
        for mid in range(1,5):
            self.group(TEXT,mid=mid)
        self.start()
        self.drain()
        self.assertEqual(len(self.batches[0]),1)
        pending=[c for c in self.repo.cases(CID) if c["stage"]=="delete_wait"]
        self.assertEqual(len(pending),1)
        with self.assertRaisesRegex(ValueError,"history_empty"):
            self.start()
        self.repo.update_case(pending[0]["id"],next_at=0)
        self.flush()
        self.removed(1,2,3,4)
        self.assertFalse(any(c["ai_counted_at"] for c in self.repo.cases(CID)))

    def test_switching_global_observation_mid_run_never_upgrades_action(self):
        self.configure(history_enabled=True)
        self.group(TEXT)
        self.store.set(CID,"observe_only",True)
        self.click("history:run")
        self.assertIn("仅记录，不删除", self.actions("editMessageText")[-1]["text"])
        self.confirm()
        self.store.set(CID,"observe_only",False)
        self.hits=[hit()]
        self.flush()
        self.assertEqual(self.repo.cases(CID)[0]["status"],"needs_review")
        self.assertFalse(self.verifications or self.sweep.matches(CID,self.repo.config(CID),manual=True))
        self.removed()

    def test_collision_with_scheduled_review_uses_one_batch(self):
        self.configure(history_enabled=True)
        self.group(TEXT)
        self.start()
        self.click("sweep:now")
        self.flush()
        self.assertEqual(len(self.batches),1)
        self.assertFalse(self.deep.status(CID)[0] or self.sweep.status(CID)[0])
        self.removed()

    def test_strong_history_hit_with_disagreeing_blind_vote_stays_for_review(self):
        self.configure(history_enabled=True)
        self.group(TEXT)
        self.second=.4
        self.hits=[hit(score=100)]
        self.start()
        self.flush()
        self.assertEqual(len(self.verifications),1)
        case,=self.repo.cases(CID)
        self.assertEqual(case["ai_check"],"disagree")
        self.assertFalse(self.sweep.matches(CID,self.repo.config(CID),manual=True))
        self.repo.feedback(CID,case["id"],1,"normal")
        self.group(TEXT,mid=2)
        self.assertFalse(self.deep.counts(CID,24)[1])
        self.removed()

    def test_permission_and_age_rechecked_before_retry(self):
        self.configure(history_enabled=True)
        self.group(TEXT)
        self.hits=[hit()]
        self.api.failures["deleteMessage"]=[TelegramAPIError("deleteMessage","limited",retry_after=2,error_code=429)]
        self.start()
        self.drain()
        case,=self.repo.cases(CID)
        self.assertEqual(case["stage"],"delete_wait")
        with patch("time.time",return_value=case["history_sent"]+86400):
            self.ai.tick()
        self.assertEqual(self.repo.case(CID,case["id"])["status"],"cancelled")
        self.removed()

    def test_admin_change_and_model_access_required(self):
        self.configure(history_enabled=True)
        self.group(TEXT)
        with self.assertRaisesRegex(ValueError,"not_group_admin"):
            self.ai.control(2,CID,"history_run",{"revision":self.repo.config(CID)["revision"]})
        with patch.object(self.bot.access,"models",return_value=False):
            with self.assertRaisesRegex(ValueError,"sweep_inactive"):
                self.start()
        self.api.members[2]={"status":"administrator"}
        self.hits=[hit()]
        self.start()
        self.flush()
        self.removed()
        self.assertEqual(self.repo.cases(CID)[0]["status"],"missing_permissions")

    def test_deep_dedup_with_batches_and_no_private_names(self):
        self.configure(history_enabled=True)
        for mid in range(1,20):
            self.group(TEXT+str(mid),mid=mid,**{"from":{"id":2222222,"first_name":"private name"}})
        self.assertEqual(self.start(),19)
        self.flush()
        self.assertEqual([len(posts) for posts in self.batches],[8,8,3])
        self.assertNotIn("private name",str(self.batches))
        self.assertNotIn("2222222",str(self.batches))
        self.assertEqual(self.deep.status(CID)[1:3],(19,0))
        self.assertFalse(self.sweep.status(CID)[0])
        self.removed()

    def test_deep_budget_leaves_live_headroom(self):
        self.configure(history_enabled=True)
        self.group(TEXT)
        profile=self.ai.config.profiles["home"]
        self.assertTrue(self.repo.reserve("used",CID,profile,80000,100000))
        self.start()
        self.ai.tick()
        self.assertFalse(self.batches)
        self.assertEqual(self.deep.status(CID)[4],"budget")
        self.assertTrue(self.repo.reserve("live",CID,profile,9000,100000))
        self.removed()

    def test_group_limits_and_local_caption_only(self):
        self.configure(history_enabled=True)
        self.repo.configure(-1002,dict(profile="home",sweep_minutes=30))
        self.repo.configure(-1002,dict(history_enabled=True))
        with patch.object(history,"TOTAL",3):
            self.group(TEXT,mid=1)
            self.group(TEXT,mid=1,cid=-1002)
            self.group("",mid=2,caption=TEXT,photo=[{"file_id":"secret-image"}])
            self.group(TEXT,mid=3)
        self.assertEqual(tuple(self.deep.counts(CID,24)),(2,2))
        self.assertEqual(tuple(self.deep.counts(-1002,24)),(1,1))
        self.hits=[hit()]
        self.start()
        self.flush()
        self.removed(2)
        self.assertNotIn("secret-image",str(self.batches))
        self.assertEqual(tuple(self.deep.counts(-1002,24)),(1,1))
        self.assertTrue(all(p["chat_id"]==CID for p in self.actions("deleteMessage")))

    def test_masked_link_and_whitelist_added_after_capture(self):
        self.configure(history_enabled=True,unified_enabled=False)
        def normal(*args):
            return dict(checks.AD,label="normal",intent="none",category="other"), checks.USAGE
        self.ai.classifier=normal
        self.group(TEXT+" https://goods.example.com/hidden?ref=privatevalue")
        self.flush()
        row,=self.repo.db.execute("SELECT text FROM ai_history")
        self.assertIn("[link:goods.example.com]",row[0])
        self.assertNotIn("privatevalue",row[0])
        self.repo.list_change(CID,"domain_white","example.com",1)
        self.start()
        self.flush()
        self.assertFalse(self.batches)
        self.removed()
