"""Exercise opt-in offline catch-up through the real update, UI and worker paths."""
import json
import threading
import time
from unittest.mock import patch

from app.ai_guard import providers, sweeps
from app.ai_guard.config import Profile
from app.api import TelegramAPIError
from tests.test_ai_guard import AIGuardFixture
from tests.test_promotion import ASK_PITCH, INVOICES, EARLIER_INVOICE

CID = -1001
MISS = "招募拍摄达人，待遇优厚，看我简届"
STYLE = "清纯甜美风"
FREE = "当前有空"
PROJECT = "主页展示着最新项目的情况。"


def hit(index=0, score=99):
    return {"index": index, "score": score, "kind": "job"}


class ScheduledTests(AIGuardFixture):
    def setUp(self):
        super().setUp()
        self.ai = self.bot.ai
        self.repo = self.ai.repo
        self.sweep = self.ai.sweeps
        self.ai.config.profiles["home"] = Profile("home","ollama","http://127.0.0.1:11434",
                                                  "local",concurrency=1,allow_private=True)
        self.changes(profile="home", unified_enabled=True, daily_tokens=200000, observe_only=False)
        self.batches = []
        self.hits = []
        self.response = None
        mocked = patch.object(providers, "post_json", side_effect=self.remote)
        self.post = mocked.start()
        self.addCleanup(mocked.stop)

    def remote(self, profile, url, headers, body):
        if url.endswith("/api/show"):
            return {"capabilities":["completion"]}
        self.assertTrue(url.endswith("/api/chat"))
        self.assertEqual([m["role"] for m in body["messages"]],["system","user"])
        self.assertFalse(body["stream"])
        self.assertNotIn("tools", body)
        self.batches.append(json.loads(body["messages"][1]["content"]))
        if self.response:
            return self.response()
        return {"done":True, "message":{"content":json.dumps({"hits":self.hits})},
                "prompt_eval_count":50, "eval_count":30}

    def enable(self, minutes=30, **kwargs):
        self.changes(sweep_minutes=minutes, **kwargs)

    def configure(self, **changes):
        return self.ai.control(1,CID,"configure",{"changes":changes,"revision":self.repo.config(CID)["revision"]})

    def now(self):
        self.sweep.request(CID, self.repo.config(CID))
        self.drain()

    def click(self, action):
        self.bot.handle_update({"callback_query":{"id":"q","data":"ag:-1001:"+action,"from":{"id":1},
                                 "message":{"message_id":42,"chat":{"type":"private","id":1}}}})

    def confirm(self):
        self.click("confirm:"+self.bot.ai_ui.drafts[1]["nonce"])

    def test_ui_default_off_intervals_preview_and_manual_run(self):
        self.group(MISS)
        self.drain()
        self.assertFalse(self.sweep.groups)
        self.assertEqual(0, self.repo.config(CID)["sweep_minutes"])
        self.click("view:sweep")
        screen = self.actions("editMessageText")[-1]
        self.assertIn("定时广告筛查", screen["text"])
        self.assertIn("定时广告筛查",self.bot.ai_ui.page(1,CID,"sweep")[0])
        for minute in (60,120,180,360,30):
            self.click("sweep:"+str(minute))
            preview = self.actions("editMessageText")[-1]["text"]
            self.assertIn("500 条", preview)
            self.assertIn("80 条", preview)
            self.confirm()
            self.assertEqual(self.repo.config(CID)["sweep_minutes"], minute)
        self.group(PROJECT,mid=2)
        self.click("sweep:now")
        self.drain()
        self.assertEqual(len(self.batches),1)
        case, = self.repo.cases(CID)
        self.click("view:findings")
        self.assertIn("疑似主页引流",self.actions("editMessageText")[-1]["text"])
        self.click(f"ignore:{case['id']}")
        self.confirm()
        self.assertEqual(self.repo.case(CID,case["id"])["status"], "corrected")
        self.click("sweep:cleanup")
        self.confirm()
        self.assertTrue(self.repo.config(CID)["sweep_cleanup"])
        self.group(MISS,mid=3)
        self.click("sweep:0")
        self.confirm()
        self.assertFalse(self.sweep.groups or self.repo.config(CID)["sweep_cleanup"])

    def test_timer_runs_once_for_passed_messages_respects_group_topic_and_budget(self):
        self.enable(60)
        self.group("这是我找到的一个开源项目",mid=1,uid=9384756,message_thread_id=19)
        self.group("今天有空拍照",mid=2,uid=9384756,message_thread_id=19)
        self.group("换一个话题",mid=3,uid=9384756,message_thread_id=20)
        self.group("另一个群的话",mid=4,cid=-1002)
        self.group("",mid=5,caption="这是媒体说明",photo=[{"file_id":"not-shared","file_unique_id":"photo11"}])
        self.drain()
        g=self.sweep.groups[CID]
        self.assertAlmostEqual(g["next"]-time.monotonic(),3600,delta=5)
        self.assertFalse(self.batches)
        g["next"]=self.sweep.next_tick=0
        self.drain()
        posts, = self.batches
        self.assertEqual([p["author"] for p in posts[:3]], [0,0,1])
        self.assertEqual(len(posts),4)
        self.assertNotIn("9384756",str(posts))
        self.assertNotIn("另一个群",str(posts))
        self.assertIn("这是媒体说明",str(posts))
        self.assertNotIn("not-shared",str(posts))
        self.assertEqual(self.sweep.status(CID)[:3],(0,4,0))
        self.assertFalse(self.repo.cases(CID) or self.calls)
        self.assertEqual(self.repo.usage(CID)["tokens"],80)
        self.assertEqual(self.repo.usage(CID)["requests"],1)
        self.sweep.next_tick=0
        self.drain()
        self.assertEqual(len(self.batches),1)

    def test_privacy_filtering_edits_and_realtime_ownership(self):
        self.enable()
        self.repo.list_change(CID,"user_white","7",1)
        self.group("管理员的原文",mid=1,uid=1)
        self.group("白名单内容",mid=2,uid=7)
        self.group("api_key=hiddensecret",mid=3,uid=4)
        self.group("/ask 如何配置",mid=4,uid=5)
        self.group("旧正文不外发",mid=5,uid=6)
        self.group("更新为新正文",mid=5,uid=6,edit=True)
        self.group("已被删除的消息",mid=6,uid=67)
        self.bot.mark_removed(CID,[6])
        self.group("已被引用",mid=7,quote={"text":"原始问题"})
        self.group("联系方式 13812345678 person@example.com @privateuser",mid=8,uid=9)
        self.group(ASK_PITCH,mid=9,uid=10)
        self.group("代码",mid=10,entities=[{"type":"code","offset":0,"length":2}])
        self.drain()
        self.now()
        posts, = self.batches
        self.assertEqual(len(posts),2)
        self.assertIn("更新为新正文",str(posts))
        for bit in ("管理员","白名单","hiddensecret","如何配置","旧正文","已被删除","已被引用",
                    "13812345678","person@","privateuser","挪车","代码"):
            self.assertNotIn(bit,str(posts))
        self.assertEqual([p["message_id"] for p in self.actions("deleteMessage")],[9])

    def test_short_hints_need_context_stay_local_only_and_cannot_poison_memory(self):
        self.enable(sweep_cleanup=True)
        for i,(txt,name) in enumerate(((STYLE,"小乖（极品甜妹💕）"),(FREE,"酥酥（反差萌妹）"),
                                        (PROJECT,"朋友"),(STYLE,"我"),(FREE,"路人"),("早上好","看我简介")),1):
            self.group(txt,mid=i,uid=i+2,**{"from":{"id":i+2,"first_name":name}})
        self.now()
        self.assertNotIn("萌妹",str(self.batches))
        self.assertNotIn("甜妹",str(self.batches))
        self.assertEqual({c["message_id"] for c in self.repo.cases(CID)}, {1,2,3})
        self.assertEqual({c["source"] for c in self.repo.cases(CID)}, {"sweep"})
        self.assertFalse(self.actions("deleteMessage") or self.actions("restrictChatMember"))
        for case in self.repo.cases(CID):
            with self.assertRaises(ValueError):
                self.repo.feedback(CID,case["id"],1,"ad")
        self.assertFalse(self.repo.memory(CID))

    def test_short_availability_nickname_pair_reaches_sweep_after_live_outage(self):
        self.enable(sweep_cleanup=True)
        def offline(*args):
            raise providers.ProviderError("model_unavailable")
        self.ai.classifier=offline
        pairs = (("当前有空","甲（软萌甜心）"),("现在有空","乙（清纯甜妹🍒）"),
                 ("当前有空","普通群友"),("现在有空","普通群友"),("有空帮我看下路由器吗","丙（清纯甜妹）"))
        for mid,(body,name) in enumerate(pairs,1):
            self.group(body,mid=mid,uid=mid+5,**{"from":{"id":mid+5,"first_name":name}})
        self.drain()
        self.ai.cooldown.clear()
        self.assertEqual(self.sweep.status(CID)[0],5)
        def paired_results():
            hits=[dict(hit(p["index"],99),kind="adult") for p in self.batches[-1] if p.get("nickname_hint")]
            return {"done":True,"message":{"content":json.dumps({"hits":hits})},"prompt_eval_count":20,"eval_count":15}
        self.response=paired_results
        self.now()
        self.assertFalse(any(w in str(self.batches) for w in ("甲","乙","丙","群友","🍒")))
        self.assertCountEqual([(p["text"],p["nickname_hint"]) for p in self.batches[0] if "nickname_hint" in p],
                              [("当前有空","软萌甜心"),("现在有空","清纯甜妹")])
        self.assertEqual({(r["message_id"],r["status"]) for r in self.repo.cases(CID)}, {(1,"deleted"),(2,"deleted")})
        self.assertCountEqual([p["message_id"] for p in self.actions("deleteMessage")],[1,2])
        self.assertFalse(self.actions("restrictChatMember") or self.repo.memory(CID))

    def test_manual_delete_with_confirmation_only_acts_on_that_message(self):
        self.enable()
        self.group(PROJECT)
        self.group(PROJECT,mid=2)
        self.now()
        case=self.repo.cases(CID)[0]
        self.repo.db.execute("UPDATE ai_cases SET created_at=created_at-1800 WHERE id=?",(case["id"],))
        self.click(f"removehit:{case['id']}")
        self.assertFalse(self.actions("deleteMessage"))
        self.confirm()
        self.drain()
        self.assertEqual([p["message_id"] for p in self.actions("deleteMessage")],[case["message_id"]])
        self.assertFalse(self.actions("restrictChatMember") or self.repo.memory(CID))

    def test_optional_cleanup_requires_independent_evidence_and_high_score(self):
        self.enable(sweep_cleanup=True)
        for mid, text in enumerate((MISS, "这个月待遇很低，私聊我聊聊", "技术交流会今天开始",
                                     "拍摄挪车号码待遇丰厚，私信我", "招募拍摄，待遇优厚，戳我简届"),1):
            self.group(text,mid=mid,uid=mid+1)
        self.hits=[hit(),hit(1),hit(2),hit(3,97),hit(4)]
        self.api.members[6]={"status":"administrator"}
        self.now()
        self.assertEqual([p["message_id"] for p in self.actions("deleteMessage")],[1])
        self.assertFalse(self.actions("restrictChatMember") or self.repo.memory(CID))
        self.assertTrue(all(not c["strike"] for c in self.repo.cases(CID)))
        self.group(MISS,mid=1)
        self.drain()
        self.assertEqual(len(self.actions("deleteMessage")),1)

    def test_pending_retry_is_invalidated_by_whitelist_and_ignored_text_can_change(self):
        self.enable(sweep_cleanup=True)
        self.group(MISS)
        self.hits=[hit()]
        self.api.failures["deleteMessage"]=[TelegramAPIError("deleteMessage","retry",error_code=429,retry_after=3)]
        self.now()
        case, = self.repo.cases(CID)
        self.assertEqual(case["status"],"retrying")
        self.repo.list_change(CID,"user_white","2",1)
        self.repo.update_case(case["id"],next_at=0)
        self.drain()
        self.assertFalse(self.actions("deleteMessage") or self.actions("restrictChatMember"))
        self.assertEqual(self.repo.case(CID,case["id"])["status"],"cancelled")
        self.hits=[]
        self.group(PROJECT,mid=2,uid=5)
        self.now()
        item=self.repo.cases(CID)[0]
        self.click(f"ignore:{item['id']}")
        self.confirm()
        self.group(ASK_PITCH,mid=2,uid=5,edit=True)
        self.drain()
        self.assertEqual([p["message_id"] for p in self.actions("deleteMessage")],[2])

    def test_sweep_honors_offline_and_model_opt_out(self):
        self.enable(sweep_cleanup=True)
        self.group(MISS)
        self.response=lambda: (_ for _ in ()).throw(providers.ProviderError("offline"))
        self.now()
        self.assertEqual(self.sweep.status(CID)[4],"offline")
        self.assertFalse(self.actions("deleteMessage") or self.repo.cases(CID))
        self.assertEqual(self.repo.usage(CID)["failures"],1)
        self.configure(semantic_enabled=False)
        self.group(MISS,mid=2,uid=3)
        self.drain()
        self.assertFalse(self.sweep.groups)
        self.assertEqual(len(self.batches),1)

    def test_no_removal_when_default_or_observing(self):
        for mid, (auto, observe, global_only) in enumerate(((False,False,False),(True,True,False),(True,False,True)),1):
            self.enable(sweep_cleanup=auto,observe_only=observe)
            self.store.set(CID,"observe_only",global_only)
            self.group(MISS,mid=mid)
            self.hits=[hit()]
            self.now()
            self.assertFalse(self.actions("deleteMessage") or self.actions("restrictChatMember"))
            self.assertEqual(self.repo.cases(CID)[0]["status"],"needs_review")

    def test_no_production_action_after_edit_revoke_disable_or_expiry(self):
        self.enable(sweep_cleanup=True,unified_windows=False)
        def change_inflight(op, mid):
            started, release = threading.Event(), threading.Event()
            def wait():
                started.set()
                release.wait(3)
                return {"done":True,"message":{"content":json.dumps({"hits":[hit()]})}}
            self.response=wait
            self.group(MISS+"。第"+str(mid)+"组",mid=mid)
            self.sweep.request(CID,self.repo.config(CID))
            self.ai.tick()
            self.assertTrue(started.wait(1))
            try: op()
            finally: release.set()
            self.drain()
            self.assertFalse(self.actions("deleteMessage") or self.repo.cases(CID))
        change_inflight(lambda:self.group("改成正常聊天",mid=1,edit=True),1)
        self.bot.mark_removed(CID,[1])
        change_inflight(lambda:self.repo.list_change(CID,"user_white","2",1),2)
        self.repo.list_change(CID,"user_white","2",1,remove=True)
        change_inflight(lambda:self.sweep.groups[CID]["rows"][3].update(stamp=time.monotonic()-sweeps.MAX_AGE-10),3)
        change_inflight(lambda:self.configure(sweep_minutes=0),4)
        self.enable(sweep_cleanup=True)
        change_inflight(lambda:self.bot.access._invalidate_ai(CID),5)

    def test_handled_invalid_or_unavailable_model_and_budget(self):
        self.enable(sweep_cleanup=True)
        self.group(MISS)
        self.response=lambda:{"done":True,"message":{"content":json.dumps({"hits":[hit(99)]})}}
        self.now()
        self.assertEqual(self.sweep.status(CID)[4],"offline")
        self.assertFalse(self.actions("deleteMessage") or self.repo.cases(CID))
        self.configure(sweep_minutes=30,daily_tokens=1)
        self.group("这次没有预算",mid=2)
        self.now()
        self.assertEqual(len(self.batches),1)
        self.assertEqual(self.sweep.status(CID)[4],"budget")
        self.assertFalse(self.actions("deleteMessage") or self.repo.cases(CID))

    def test_invalid_inputs_and_no_cloud_fallback(self):
        for n in (True, "60", -1, 10, 1440):
            with self.assertRaises(ValueError):
                self.changes(sweep_minutes=n)
        for row in ([hit(0),hit(0)],[hit(True)],[hit(-1)],[hit(0,110)],[{**hit(),"action":"ban"}]):
            with self.assertRaises(ValueError):
                sweeps.parse(json.dumps({"hits":row}),2)
        self.enable()
        self.group("不会外发的正文")
        self.configure(profile="default")
        self.assertFalse(self.sweep.groups or self.repo.config(CID)["sweep_minutes"])
        with self.assertRaisesRegex(ValueError,"local_model_required"):
            self.configure(sweep_minutes=60)
        self.assertFalse(self.batches)

    def previous_finding(self, text, mid, score=95, reason="sweep_review", **extra):
        # Recreate the old sweep's persisted data, without keeping a raw Telegram message.
        from app.ai_guard import rules, ollama
        row=rules.prepare({"chat":{"id":CID},"message_id":mid,"from":{"id":mid+100},"text":text,**extra})
        self.repo.seen(CID,mid,row["uid"],row["version"])
        row.update(text=ollama.project(text,240),targets=[])
        return self.repo.record(row,{"label":"uncertain","confidence":score/100,"category":"sales",
                                     "reason":reason},"sweep","needs_review")

    def flush_deletions(self):
        for _ in range(30):
            self.ai.tick()
            if not self.ai.active:
                return
        self.fail("deletions still queued")

    def test_immediate_review_recovers_95_percent_persisted_cases_without_ollama(self):
        self.enable(sweep_cleanup=True)
        for mid,text in enumerate((EARLIER_INVOICE,*INVOICES[:8]),17):
            self.previous_finding(text,mid)
        self.assertFalse(self.sweep.groups)
        self.click("sweep:now")
        self.assertIn("排队或重试 9",self.actions("editMessageText")[-1]["text"])
        self.assertFalse(self.actions("deleteMessage"))
        self.click("sweep:now")
        self.flush_deletions()
        self.assertCountEqual([p["message_id"] for p in self.actions("deleteMessage")],range(17,26))
        self.assertEqual(self.sweep.summary(CID),{"deleted":9})
        self.assertIn("今日已补删 9",self.bot.ai_ui.page(1,CID,"sweep")[0])
        self.assertFalse(self.post.called or self.actions("restrictChatMember") or self.repo.memory(CID))
        self.assertTrue(all(not c["strike"] for c in self.repo.cases(CID)))

    def test_saved_review_protects_weak_old_edited_private_and_corrected(self):
        self.enable(sweep_cleanup=True)
        text=INVOICES[1]
        self.previous_finding(text,1,94)
        self.previous_finding("请问开增值税专用发票需要多久？",2,100)
        self.previous_finding(text,3,99,reason="bait")
        self.previous_finding(text,4,99,quote={"text":"原文"})
        self.previous_finding(text,5,99,photo=[{"file_id":"image"}])
        self.previous_finding(text,6,99,entities=[{"type":"text_link","url":"https://example.org","length":3,"offset":0}])
        self.previous_finding(text,7,99)
        self.repo.seen(CID,7,107,"changed")
        old=self.previous_finding(text,8,99)
        self.repo.db.execute("UPDATE ai_cases SET created_at=created_at-86401 WHERE id=?",(old["id"],))
        self.previous_finding(text,9)
        self.repo.list_change(CID,"user_white","109",1)
        self.repo.update_case(self.previous_finding(text,10)["id"],status="corrected")
        self.previous_finding(text,11)
        self.bot.mark_removed(CID,[11])
        self.previous_finding("招募拍摄达人，待遇优厚，看我简届",12,95)
        self.assertFalse(self.sweep.matches(CID,self.repo.config(CID)))
        self.click("sweep:now")
        self.flush_deletions()
        self.assertFalse(self.actions("deleteMessage") or self.post.called)

    def test_interrupted_delete_is_not_automatically_replayed(self):
        self.enable(sweep_cleanup=True)
        case=self.previous_finding(INVOICES[0],1)
        self.repo.update_case(case["id"],previous='{"delete_only":true}')
        self.previous_finding(INVOICES[0],2)
        self.repo.seen(CID,2,555,case["version"])
        self.assertFalse(self.sweep.matches(CID,self.repo.config(CID)))
        self.click("sweep:now")
        self.flush_deletions()
        self.assertFalse(self.actions("deleteMessage") or self.post.called)

    def test_recheck_pending_edits_timeouts_and_telegram_errors(self):
        self.enable(sweep_cleanup=True)
        for mid in range(1,5):
            self.previous_finding(INVOICES[mid],mid)
        self.click("sweep:now")
        self.repo.seen(CID,1,101,"updated")
        self.repo.db.execute("UPDATE ai_cases SET created_at=created_at-86401 WHERE message_id=2")
        self.api.failures["deleteMessage"]=[TelegramAPIError("deleteMessage","forbidden",error_code=403)]
        self.flush_deletions()
        self.assertEqual(self.sweep.summary(CID),{"cancelled":1,"needs_review":1,"deleted":1})
        self.assertIn("删除失败",self.bot.ai_ui.page(1,CID,"findings")[0])
        self.assertEqual(self.store.stats(CID)["sweep_deleted"],1)
        self.assertFalse(self.sweep.matches(CID,self.repo.config(CID)))
        self.assertFalse(self.actions("restrictChatMember"))

    def test_saved_review_respects_modes_threshold_and_permissions(self):
        self.enable(sweep_cleanup=False)
        self.previous_finding(INVOICES[2],1)
        self.click("sweep:now")
        self.assertFalse(self.ai.active)
        self.configure(sweep_cleanup=True,observe_only=True)
        self.click("sweep:now")
        self.assertFalse(self.ai.active)
        self.configure(observe_only=False,unified_mode="relaxed")
        self.click("sweep:now")
        self.assertFalse(self.ai.active)
        self.configure(unified_mode="enhanced",threshold=.98)
        self.click("sweep:now")
        self.assertFalse(self.ai.active)
        self.configure(threshold=.95)
        self.store.set(CID,"observe_only",True)
        self.click("sweep:now")
        self.assertFalse(self.ai.active)
        self.store.set(CID,"observe_only",False)
        self.click("sweep:now")
        self.api.members[101]={"status":"administrator"}
        self.flush_deletions()
        self.assertEqual(self.sweep.summary(CID),{"missing_permissions":1})
        self.assertFalse(self.actions("deleteMessage") or self.actions("restrictChatMember"))

    def test_batch_preview_pins_selection_and_does_not_delete_later_posts(self):
        self.enable()
        for mid in range(1,24):
            self.previous_finding(INVOICES[0],mid)
        self.click("view:findings")
        self.assertIn("预览 20 条",str(self.actions("editMessageText")[-1]))
        self.click("sweep:batch")
        self.assertIn("确认补删以下 20 条",self.actions("editMessageText")[-1]["text"])
        self.assertFalse(self.ai.active)
        self.previous_finding(INVOICES[1],24)
        self.repo.seen(CID,23,123,"newversion")
        self.repo.list_change(CID,"user_white","122",1)
        self.confirm()
        self.flush_deletions()
        self.assertCountEqual([p["message_id"] for p in self.actions("deleteMessage")],range(4,22))
        self.assertFalse(self.actions("restrictChatMember") or self.post.called)
        self.click("sweep:batch")
        self.configure(sweep_minutes=0)
        self.confirm()
        self.assertFalse(self.ai.active)

    def test_current_sweep_template_cleanup_and_new_queue_are_independent(self):
        self.enable(sweep_cleanup=True)
        self.previous_finding(INVOICES[1],17)
        self.group("天气凉了注意保暖",mid=18)
        self.click("sweep:now")
        self.drain()
        self.assertEqual(len(self.batches),1)
        self.assertEqual(self.batches[0][0]["text"],"天气凉了注意保暖")
        self.assertEqual([p["message_id"] for p in self.actions("deleteMessage")],[17])

    def test_eviction_and_batched_queue(self):
        self.enable()
        with patch.object(sweeps,"CAPACITY",10):
            for i in range(1,14):
                self.group("天冷注意保暖第"+str(i)+"条",mid=i,uid=i+10)
            self.assertEqual(self.sweep.status(CID)[:4],(10,0,0,3))
            self.now()
        self.assertEqual([len(batch) for batch in self.batches],[8,2])
        self.assertEqual(self.sweep.status(CID)[:3],(0,10,0))

    def feed(self, start, end, cid=CID):
        for mid in range(start, end+1):
            self.group(f"天冷注意保暖第{mid}条", mid=mid, uid=mid+10, cid=cid)

    def test_threshold_interrupts_idle_poll_and_old_96_limit_no_longer_drops(self):
        self.enable(unified_windows=False)
        self.feed(1,79)
        self.ai.tick()
        self.assertFalse(self.batches or self.sweep.ready())
        self.feed(80,80)
        self.assertTrue(self.sweep.ready())
        self.feed(81,120)
        self.drain()
        self.assertEqual(self.sweep.status(CID)[:4],(0,120,0,0))
        self.assertEqual([len(batch) for batch in self.batches],[8]*15)
        self.assertEqual([r["text"] for batch in self.batches for r in batch],
                         [f"天冷注意保暖第{i}条" for i in range(1,121)])
        self.assertEqual(self.store.stats(CID)["sweep_checked"],120)
        self.assertEqual(self.repo.usage(CID)["requests"],15)
        self.assertFalse(self.sweep.ready())

    def test_ui_trigger_presets_keep_backlog_and_timer_only(self):
        from app.ai_guard.dashboard import render
        self.click("sweep:preset")
        self.assertEqual(0,self.repo.config(CID)["sweep_minutes"])
        self.confirm()
        self.assertIn("30 分钟 或 80 条",self.actions("editMessageText")[-1]["text"])
        self.assertIn("30 分钟 或 80 条 · 缓存 500",render(self.store.db,CID,self.store.tz))
        self.feed(1,20)
        g=self.sweep.groups[CID]
        first=g["rows"][1]["stamp"]
        for action in ("count0","cap200","60"):
            self.click("sweep:"+action)
            self.confirm()
        self.assertEqual(20,self.sweep.status(CID)[0])
        self.assertEqual(g["next"],first+3600)
        self.assertEqual(self.repo.config(CID)["sweep_capacity"],200)
        self.assertEqual(self.repo.config(CID)["sweep_count"],0)
        self.drain()
        self.assertFalse(self.batches)
        self.click("sweep:count20")
        self.confirm()
        self.drain()
        self.assertEqual((0,20,0,0),self.sweep.status(CID)[:4])
        self.click("sweep:preset")
        self.confirm()
        conf=self.repo.config(CID)
        self.assertEqual((30,80,500),tuple(conf[k] for k in sweeps.LIMITS))
        self.assertEqual(0,self.repo.config(-1002)["sweep_minutes"])
        self.assertFalse(conf["sweep_cleanup"])
        for key,value in (("sweep_count",True),("sweep_count","80"),("sweep_count",10000),
                          ("sweep_capacity",False),("sweep_capacity",0),("sweep_capacity",1001)):
            with self.assertRaisesRegex(ValueError,"invalid_policy"):
                self.configure(**{key:value})

    def test_fractional_start_does_not_display_an_extra_minute(self):
        self.enable()
        start=8191.0001
        with patch.object(sweeps.time,"monotonic",return_value=start):
            self.feed(1,1)
            self.assertEqual(self.sweep.status(CID)[-1],30)
        self.assertFalse(self.sweep.triggered(self.sweep.groups[CID],start+1799.9999))
        self.assertTrue(self.sweep.triggered(self.sweep.groups[CID],start+1800))

    def test_low_volume_timer_early_late_and_no_empty_calls(self):
        self.enable()
        start=time.monotonic()
        with patch.object(sweeps.time,"monotonic",return_value=start):
            self.feed(1,1)
        with patch.object(sweeps.time,"monotonic",return_value=start+1790):
            self.feed(2,2)
            self.ai.tick()
            self.assertFalse(self.batches)
        with patch.object(sweeps.time,"monotonic",return_value=start+1800):
            self.drain()
            self.assertEqual((0,2,0),self.sweep.status(CID)[:3])
        with patch.object(sweeps.time,"monotonic",return_value=start+5400):
            self.drain()
            self.feed(3,3)
            self.assertEqual(self.sweep.status(CID)[-1],30)
        self.assertEqual(len(self.batches),1)

    def test_busy_round_keeps_new_arrivals_and_rearms_immediately(self):
        self.enable(sweep_count=20,unified_windows=False)
        self.feed(1,20)
        g=self.sweep.groups[CID]
        self.ai.tick()
        self.assertTrue(g["busy"])
        self.feed(21,40)
        self.configure(sweep_capacity=1000,sweep_minutes=60)
        self.drain()
        self.assertEqual([len(batch) for batch in self.batches],[8,8,4,8,8,4])
        self.assertEqual(self.store.stats(CID)["sweep_checked"],40)
        self.feed(41,60)
        self.ai.tick()
        self.feed(61,62)
        first=g["rows"][61]["stamp"]
        self.drain()
        self.assertEqual(list(g["rows"]),[61,62])
        self.assertEqual(g["next"],first+3600)
        self.assertFalse(self.sweep.ready())

    def test_dedup_reuses_only_this_topic_and_round_still_checks_each_message(self):
        self.enable(unified_windows=False)
        self.hits=[hit()]
        for mid in range(1,18):
            self.group(MISS,mid=mid,uid=mid+10,message_thread_id=4)
        self.group(MISS,mid=18,uid=30,message_thread_id=5)
        self.sweep.request(CID,self.repo.config(CID))
        self.ai.tick()
        self.repo.list_change(CID,"user_white","13",1)
        self.drain()
        self.assertTrue(self.sweep.ready())
        self.drain()
        self.assertEqual([len(batch) for batch in self.batches],[1,1])
        self.assertEqual(self.sweep.status(CID)[:4],(0,17,17,0))
        self.assertEqual(self.store.stats(CID)["sweep_reused"],15)
        self.assertEqual({r["message_id"] for r in self.repo.cases(CID)}, set(range(1,19))-{3})
        self.assertFalse(self.actions("deleteMessage"))
        self.group(MISS,mid=19,uid=99,message_thread_id=4)
        self.now()
        self.assertEqual(len(self.batches),3)

    def test_offline_threshold_does_not_bypass_backoff_then_catches_up(self):
        self.enable(sweep_count=20)
        self.feed(1,20)
        self.response=lambda: (_ for _ in ()).throw(providers.ProviderError("offline"))
        self.drain()
        g=self.sweep.groups[CID]
        self.assertEqual(g["state"],"offline")
        self.assertEqual(self.sweep.status(CID)[0],20)
        self.feed(21,40)
        self.sweep.next_tick=0
        self.drain()
        self.assertEqual(len(self.batches),1)
        self.assertFalse(self.actions("deleteMessage"))
        self.response=None
        g["retry"]=self.sweep.next_tick=0
        self.drain()
        self.assertEqual(self.store.stats(CID)["sweep_checked"],40)
        self.assertEqual(self.sweep.status(CID)[0],0)
        self.assertEqual(self.batches[0],self.batches[1])

    def test_overflow_protects_outstanding_batch_and_records_expiry(self):
        self.enable(sweep_count=20,unified_windows=False)
        self.feed(1,20)
        self.ai.tick()
        with patch.object(sweeps,"CAPACITY",20):
            self.feed(21,22)
        g=self.sweep.groups[CID]
        self.assertEqual(list(g["rows"]),list(range(1,9))+list(range(11,23)))
        self.drain()
        self.assertEqual(self.sweep.status(CID)[:4],(2,18,0,2))
        self.assertEqual(self.store.stats(CID)["sweep_overflow"],2)
        g["rows"][21]["stamp"]-=sweeps.MAX_AGE+60
        self.sweep.next_tick=0
        self.ai.tick()
        self.assertEqual(self.store.stats(CID)["sweep_expired"],1)
        self.assertIn("超限或过期遗漏 3",self.bot.ai_ui.page(1,CID,"sweep")[0])

    def test_refuse_shrink_without_losing_messages_and_keep_other_chats_safe(self):
        self.enable(unified_windows=False)
        self.feed(1,201)
        with self.assertRaisesRegex(ValueError,"sweep_capacity_busy"):
            self.configure(sweep_capacity=200)
        self.assertEqual(self.repo.config(CID)["sweep_capacity"],500)
        self.assertEqual(self.sweep.status(CID)[0],201)
        self.repo.configure(-1002,{"profile":"home","sweep_minutes":30})
        with patch.object(sweeps,"MAX_CHATS",1):
            self.feed(1,1,cid=-1002)
        self.assertNotIn(-1002,self.sweep.groups)
        self.assertEqual(self.store.stats(-1002)["sweep_overflow"],1)
        self.assertEqual(self.sweep.status(CID)[0],201)

    def test_offline_model_probe_uses_no_inference_budget(self):
        self.enable()
        self.group(MISS)
        with patch.object(sweeps.ollama, "inspect_model", side_effect=providers.ProviderError("offline")):
            self.now()
        self.assertEqual(self.repo.usage(CID)["tokens"],0)
        self.assertEqual(self.repo.usage(CID)["failures"],1)
        self.assertEqual(self.sweep.status(CID)[0],1)
        self.assertFalse(self.batches)
        self.sweep.groups[CID]["retry"]=self.sweep.next_tick=0
        self.drain()
        self.assertEqual(self.sweep.status(CID)[:2],(0,1))
        self.assertEqual(self.repo.usage(CID)["tokens"],80)

    def test_backlogged_groups_rotate_even_while_first_keeps_receiving(self):
        self.enable(sweep_count=20)
        self.repo.configure(-1002,{"profile":"home","sweep_minutes":30,"sweep_count":20})
        self.feed(1,20)
        self.feed(21,40,cid=-1002)
        self.ai.waiting.append({"kind":"realtime"})
        self.sweep.schedule()
        self.assertFalse(self.batches or self.ai.flights)
        self.ai.waiting.pop()
        self.sweep.next_tick=0
        self.ai.tick()
        self.feed(41,41)
        self.drain()
        self.assertEqual([b[0]["text"] for b in self.batches],
                         [f"天冷注意保暖第{n}条" for n in (1,21,9,29,17,37)])
        self.assertEqual(self.sweep.status(CID)[:2],(1,20))
        self.assertEqual(self.sweep.status(-1002)[:2],(0,20))

    def test_admin_lookup_outage_retains_batch_then_rechecks(self):
        self.enable()
        self.group(MISS)
        self.hits=[hit()]
        self.sweep.request(CID,self.repo.config(CID))
        self.ai.tick()
        with patch.object(self.bot,"_get_admins",return_value=None):
            self.drain()
        self.assertEqual(self.sweep.status(CID)[:5],(1,0,0,0,"offline"))
        self.assertFalse(self.repo.cases(CID))
        self.sweep.groups[CID]["retry"]=self.sweep.next_tick=0
        self.drain()
        self.assertEqual(self.sweep.status(CID)[:3],(0,1,1))

    def test_partial_reservation_retries_only_not_yet_processed_prefix(self):
        self.enable()
        self.feed(1,8)
        original=self.repo.reserve
        with patch.object(self.repo,"reserve",side_effect=[False,True]) as reserve:
            self.sweep.request(CID,self.repo.config(CID))
            self.ai.tick()
            self.assertEqual(reserve.call_count,2)
            self.assertTrue(original(*reserve.call_args.args))
        self.drain()
        self.assertEqual([len(batch) for batch in self.batches],[4,4])
        self.assertEqual([p["text"] for batch in self.batches for p in batch],
                         [f"天冷注意保暖第{i}条" for i in range(1,9)])
