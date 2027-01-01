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

    def at(self, timestamp):
        with patch("time.time",return_value=timestamp):
            self.flush()

    def restart(self):
        self.ai.shutdown()
        self.ai = self.bot.ai = Controller(self.bot,self.ai.config,classifier=self.classify)
        self.ai.verifier = self.verify
        self.repo,self.deep,self.sweep = self.ai.repo,self.ai.history,self.ai.sweeps

    def test_automatic_controls_are_scoped_confirmed_and_persistent(self):
        self.assertIsNone(self.deep.timing(CID))
        self.click("history:toggle")
        self.assertIn("每 3 小时",self.actions("editMessageText")[-1]["text"])
        self.assertIsNone(self.deep.timing(CID))
        self.confirm()
        settings = self.repo.config(CID)
        self.assertTrue(settings["history_incremental"] and settings["history_auto_cleanup"])
        self.assertEqual(settings["history_auto_hours"],3)
        self.assertIsNone(self.deep.timing(-1002))
        self.assertIn("每 3 小时 · 智能增量",render(self.repo.db,CID,self.store.tz))
        for label in ("✅ 每 3 小时","✅ 智能增量","✅ 自动补删","下次"):
            self.assertIn(label,str(self.actions("editMessageText")[-1]))
        self.group(TEXT)
        now=int(time.time())
        for h in (1,2,6,12,24,3):
            with patch("time.time",return_value=now):
                self.click(f"history:every{h}")
                self.confirm()
                self.assertEqual(tuple(self.deep.timing(CID)),(0,now+h*3600))
        for arg,key,value in (("full","history_incremental",False),("report","history_auto_cleanup",False),
                              ("smart","history_incremental",True),("clean","history_auto_cleanup",True)):
            self.click("history:"+arg)
            self.assertNotEqual(self.repo.config(CID)[key],value)
            self.confirm()
            self.assertEqual(self.repo.config(CID)[key],value)
            self.assertEqual(self.deep.timing(CID)[1],now+10800)
        self.assertEqual(self.sweep.status(CID)[0],1)
        for v in (True,-1,4,25,"3"):
            with self.assertRaisesRegex(ValueError,"invalid_policy"):
                self.changes(history_auto_hours=v)
        self.click("history:every0")
        self.confirm()
        self.assertFalse(self.deep.timing(CID))
        self.restart()
        self.at(now+14400)
        self.assertFalse(self.batches)
        self.assertEqual(self.start(),1)
        self.flush()
        self.assertEqual(len(self.batches),1)

    def test_upgrade_and_overdue_restart_recheck_once_without_manual_scope(self):
        self.configure(history_enabled=True,history_hours=1)
        self.group(TEXT)
        self.click("sweep:now")
        self.flush()
        self.repo.db.execute("DROP TABLE ai_history_schedule")
        self.repo.db.execute("ALTER TABLE ai_history DROP COLUMN live_checked")
        self.repo.db.execute("UPDATE ai_settings SET config=json_remove(config,'$.history_auto_hours',"
                             "'$.history_incremental','$.history_auto_cleanup') WHERE chat_id=?",(CID,))
        now=int(time.time())
        with patch("time.time",return_value=now):
            self.restart()
        due=now+10800
        self.assertEqual(tuple(self.deep.timing(CID)),(0,due))
        self.assertIsNone(self.deep.timing(-1002))
        self.at(due-1)
        self.assertEqual(len(self.batches),1)
        late=due+18000
        self.hits=[hit()]
        with patch("time.time",return_value=late):
            self.restart()
            self.assertEqual(self.deep.timing(CID)[1],due)
            self.flush()
            self.removed(1)
            self.assertEqual(len(self.batches),2)
            self.assertEqual(len(self.verifications),1)
            self.assertEqual(tuple(self.deep.timing(CID)),(late,late+10800))
            self.restart()
            self.flush()
        self.at(late+10800)
        self.assertEqual(self.deep.timing(CID)[1],late+21600)
        self.assertEqual(len(self.batches),2)
        self.removed(1)
        self.assertFalse(self.repo.cases(CID)[0]["ai_counted_at"])

    def test_incremental_ignores_stale_normal_and_full_can_reopen(self):
        self.configure(history_enabled=True)
        self.group(TEXT)
        self.sweep.forget(CID)
        due=self.deep.timing(CID)[1]
        self.at(due-30)
        self.assertFalse(self.batches)
        self.at(due)
        self.assertEqual(len(self.batches),1)
        self.at(due+10800)
        self.assertEqual(len(self.batches),1)
        with patch("time.time",return_value=due+10801):
            self.group(REPEAT,mid=2)
            self.sweep.forget(CID)
        self.at(due+21600)
        self.assertEqual([p["text"] for p in self.batches[-1]],[REPEAT])
        self.configure(history_incremental=False)
        self.at(due+32400)
        self.assertEqual([p["text"] for p in self.batches[-1]],[TEXT,REPEAT])
        self.assertEqual(self.repo.db.execute(
            "SELECT SUM(count) FROM stats WHERE name='history_skipped'").fetchone()[0],2)
        self.removed()

    def test_incremental_new_pitch_only_reopens_related_sender_topic(self):
        self.configure(history_enabled=True,unified_enabled=False)
        self.ai.classifier=lambda *args: (dict(checks.AD,label="normal",intent="none",category="other"),checks.USAGE)
        due=self.deep.timing(CID)[1]
        old,new="竹叶青新茶上市限时优惠","高山云雾绿茶限量特价"
        for mid,(uid,topic,text) in enumerate(((2,1,old),(2,1,REPEAT),(3,1,old),(2,2,old)),1):
            self.group(text,uid=uid,mid=mid,message_thread_id=topic)
            self.flush()
        self.sweep.forget(CID)
        self.assertEqual(self.deep.counts(CID,24)[0],4)
        self.at(due)
        with patch("time.time",return_value=due+300):
            self.group(new,mid=5,uid=2,message_thread_id=1)
            self.flush()
            self.sweep.forget(CID)
        self.at(due+10800)
        self.assertEqual(len(self.batches),2)
        self.assertEqual([p["text"] for p in self.batches[-1]],[old,new])
        self.assertEqual([r[0] for r in self.repo.db.execute(
            "SELECT message_id FROM ai_history WHERE checked>? ORDER BY message_id",(due,))],[1,5])
        self.removed()

    def test_incremental_cross_round_flood_deletes_earlier_copies_with_local_evidence(self):
        self.configure(history_enabled=True)
        due=self.deep.timing(CID)[1]
        for mid,(uid,topic,age) in enumerate(((2,1,10790),(2,1,800),(2,1,100),(2,2,90),(3,1,75)),1):
            with patch("time.time",return_value=due-age):
                self.group(REPEAT,mid=mid,uid=uid,message_thread_id=topic,date=due-age)
        self.sweep.forget(CID)
        self.at(due)
        with patch("time.time",return_value=due+300):
            self.group(REPEAT,mid=6,message_thread_id=1,date=due+300)
        self.sweep.forget(CID)
        self.hits=[hit(kind="flood")]
        self.at(due+10800)
        self.assertEqual(len(self.batches[-1]),1)
        self.assertEqual(self.batches[-1][0]["copies"],3)
        self.removed(2,3,6)
        self.assertEqual(self.repo.db.execute(
            "SELECT SUM(count) FROM stats WHERE name='history_flood_deleted'").fetchone()[0],3)
        self.at(due+21600)
        self.removed(2,3,6)

    def test_automatic_report_only_and_replay_opt_out_never_upgrade(self):
        self.configure(history_enabled=True,history_auto_cleanup=False)
        self.group(TEXT)
        self.sweep.forget(CID)
        self.hits=[hit()]
        due=self.deep.timing(CID)[1]
        self.at(due)
        self.assertEqual(self.repo.cases(CID)[0]["status"],"needs_review")
        self.configure(history_auto_cleanup=True,history_incremental=False)
        self.at(due+10800)
        self.assertEqual(len(self.batches),1)
        self.assertFalse(self.verifications)
        self.removed()

    def test_automatic_stop_backoff_and_overlap_with_manual(self):
        self.configure(history_enabled=True,daily_tokens=1)
        self.group(TEXT)
        self.sweep.forget(CID)
        due=self.deep.timing(CID)[1]
        self.at(due)
        self.assertEqual(self.deep.status(CID)[4],"budget")
        self.assertEqual(self.deep.timing(CID)[1],due)
        with patch("time.time",return_value=due+20):
            self.click("history:stop")
        self.assertEqual(tuple(self.deep.timing(CID)),(0,due+10820))
        self.configure(daily_tokens=100000)
        self.at(due+10000)
        self.assertFalse(self.batches)
        self.start()
        self.at(due+10820)
        self.assertEqual(len(self.batches),1)
        self.at(due+10900)
        self.assertEqual(len(self.batches),1)
        self.assertGreater(self.deep.timing(CID)[1],due+10900)
        self.configure(history_enabled=False)
        self.assertIsNone(self.deep.timing(CID))
        self.assertEqual(self.deep.counts(CID,24)[0],0)

    def test_interrupted_full_pass_resumes_only_unchecked_batches(self):
        self.configure(history_enabled=True,history_incremental=False)
        for mid in range(1,12):
            self.group(TEXT+str(mid),mid=mid)
        self.sweep.forget(CID)
        due=self.deep.timing(CID)[1]
        def interrupted():
            return ({"done":True,"message":{"content":json.dumps({"hits":[]})}}
                    if len(self.batches)==1 else {"done":False})
        self.response=interrupted
        self.at(due)
        self.assertEqual(self.deep.status(CID)[:2],(3,8))
        self.assertEqual(self.deep.status(CID)[4],"offline")
        self.assertEqual(tuple(self.deep.timing(CID)),(0,due))
        self.response=None
        with patch("time.time",return_value=due+2400):
            self.restart()
            self.flush()
        self.assertEqual([len(b) for b in self.batches],[8,3,3])
        self.assertEqual(self.batches[1],self.batches[2])
        self.assertEqual(tuple(self.deep.timing(CID)),(due+2400,due+13200))
        self.removed()

    def test_automatic_preserves_observation_permissions_and_moderator_exemptions(self):
        self.configure(history_enabled=True)
        due=self.deep.timing(CID)[1]
        self.group(TEXT)
        self.group(REPEAT,mid=2,uid=3)
        self.sweep.forget(CID)
        self.repo.list_change(CID,"user_white",3,1)
        self.hits=[hit()]
        with patch.object(self.bot.access,"models",return_value=False):
            self.at(due)
        self.assertFalse(self.batches)
        self.store.set(CID,"observe_only",True)
        self.at(due+300)
        self.assertEqual([p["text"] for p in self.batches[0]],[TEXT])
        self.assertFalse(self.verifications)
        self.assertEqual(self.repo.cases(CID)[0]["status"],"needs_review")
        self.removed()

    def test_due_groups_run_independently_and_time_change_reanchors_only_one(self):
        now=int(time.time())
        with patch("time.time",return_value=now):
            self.configure(history_enabled=True)
            self.repo.configure(-1002,dict(profile="home",sweep_minutes=30))
            self.repo.configure(-1002,dict(history_enabled=True,history_auto_hours=1))
            self.group(TEXT)
            self.group(REPEAT,cid=-1002)
        for cid in (CID,-1002):
            self.sweep.forget(cid)
        self.at(now+3600)
        self.assertEqual([p["text"] for p in self.batches[-1]],[REPEAT])
        self.assertEqual(tuple(self.deep.timing(CID)),(0,now+10800))
        with patch("time.time",return_value=now+3700):
            self.repo.configure(-1002,dict(history_auto_hours=12))
        self.at(now+10800)
        self.assertEqual([p["text"] for p in self.batches[-1]],[TEXT])
        self.assertEqual(tuple(self.deep.timing(-1002)),(now+3600,now+3700+43200))
        self.removed()

    def test_automatic_live_queue_wins_and_old_pass_is_rechecked_next_round(self):
        self.configure(history_enabled=True)
        self.group(TEXT)
        due=self.deep.timing(CID)[1]
        self.sweep.groups[CID]["next"]=0
        self.sweep.next_tick=0
        self.at(due)
        self.assertEqual(len(self.batches),1)
        self.assertFalse(self.deep.status(CID)[0])
        self.hits=[hit()]
        self.at(due+10800)
        self.assertEqual(len(self.batches),2)
        self.removed(1)
        self.assertEqual(self.repo.db.execute(
            "SELECT SUM(count) FROM stats WHERE name='history_ad_deleted'").fetchone()[0],1)
