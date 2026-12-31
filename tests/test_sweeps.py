"""Exercise opt-in offline catch-up through the real update, UI and worker paths."""
import json
import threading
import time
from unittest.mock import patch

from app.ai_guard import providers, sweeps
from app.ai_guard.config import Profile
from app.api import TelegramAPIError
from tests.test_ai_guard import AIGuardFixture
from tests.test_promotion import ASK_PITCH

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
            self.assertIn("96", self.actions("editMessageText")[-1]["text"])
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

    def test_eviction_and_batched_queue(self):
        self.enable()
        with patch.object(sweeps,"CAPACITY",10):
            for i in range(1,14):
                self.group("天冷注意保暖第"+str(i)+"条",mid=i,uid=i+10)
            self.assertEqual(self.sweep.status(CID)[:4],(10,0,0,3))
            self.now()
        self.assertEqual([len(batch) for batch in self.batches],[8,2])
        self.assertEqual(self.sweep.status(CID)[:3],(0,10,0))
