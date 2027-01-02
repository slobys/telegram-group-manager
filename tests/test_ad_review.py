"""End-to-end ad screening with isolated SQLite and simulated Telegram actions."""
import time
import unittest

from app.api import TelegramAPIError
from app.ai_guard import rules
from tests import test_ai_guard as ai, test_group_ads as groups, test_rotation as rotation
from tests import test_promotion as promotion

CID = -1001
PITCH = "高薪日结兼职，详情看我简介"
INVEST = "投资理财保本高收益，联系我领取方案"
REPORT = "有人发“出售机场节点，每月20元，私聊我”，这是诈骗吗？"


class ReviewTests(ai.AIGuardFixture):
    def setUp(self):
        super().setUp()
        self.changes(observe_only=False)
        self.repo = self.bot.ai.repo

    def test_default_enhanced_routes_obfuscated_promotions_without_sending_everything(self):
        self.assertEqual(self.repo.config(-1002)["ad_mode"], "enhanced")
        for i, text in enumerate((PITCH, INVEST, "个人机场稳定高速，月付9.9，主页有入口",
                                  "谨防假冒，低价机场节点出售，20元/月，私聊我 @test_example",
                                  "OpenWrt 的代理节点怎么设置？", "我在 GitHub 发现一个项目",
                                  "https://example.org", "今天兼职日结了"), 1):
            self.group(text, mid=i, uid=i+10)
        self.drain()
        self.assertEqual(len(self.calls), 4)
        self.assertCountEqual([r["message_id"] for r in self.actions("deleteMessage")], [1,2,3,4])
        usage = self.repo.usage(CID)
        self.assertEqual((usage["checked"], usage["model"], usage["passed"]), (8,4,4))

    def test_protected_context_wins_even_against_overconfident_classifier(self):
        self.store.set(CID,"spam_guard_enabled",True)
        self.store.set(CID,"promotion_mode","enforce")
        self.group(REPORT)
        self.group("我被私聊了，原文是“出售机场节点，月付20元”，已举报。",mid=2)
        self.group("出售机场节点，月付20元，私聊我",mid=3,quote={"text":"上面这条"})
        self.group("请问购买20元的机场套餐后，怎么联系客服排查代理报错？",mid=4)
        self.group(ai.LOCAL,mid=5,quote={"text":"举报"})
        self.group("我买过他的套餐，私聊我说出售节点每月20元",mid=6)
        self.drain()
        self.assertGreaterEqual(len(self.calls),3)
        self.assertFalse(self.actions("deleteMessage") or self.actions("restrictChatMember"))
        self.assertGreaterEqual(self.repo.usage(CID)["protected"],3)
        self.assertTrue(all(not r["strike"] for r in self.repo.cases(CID)))

    def test_no_model_or_lower_threshold_does_not_remove_safeguards(self):
        self.changes(semantic_enabled=False, threshold=.8)
        self.group(REPORT)
        self.drain()
        self.assertEqual(self.repo.cases(CID)[0]["status"],"needs_review")
        self.changes(semantic_enabled=True, second_review=False)
        self.group(REPORT,mid=2)
        self.drain()
        self.assertFalse(self.calls or self.actions("deleteMessage"))

    def test_four_modes_and_full_review_does_not_authorize_single_link(self):
        for i, mode in enumerate(("economy","balanced","enhanced","full"),1):
            self.changes(ad_mode=mode)
            self.group(INVEST,mid=10*i)
            self.group(PITCH,mid=10*i+1)
            self.group("https://github.com/example/demo",mid=10*i+2)
            self.drain()
            self.assertEqual(len(self.calls),(0,1,3,6)[i-1])
        self.assertNotIn(42,[r["message_id"] for r in self.actions("deleteMessage")])
        for policy in ({"ad_mode":"unknown"},{"ad_mode":[]},{"review_score":0},{"ad_edits":1}):
            with self.assertRaises(ValueError):
                self.changes(**policy)

    def test_budget_full_review_does_not_persist_ordinary_text(self):
        self.changes(ad_mode="full",daily_tokens=0)
        self.group("这是群成员的一条日常消息")
        self.drain()
        self.assertFalse(self.calls or self.repo.cases(CID))
        self.assertNotIn("群成员的一条日常消息","".join(self.store.db.iterdump()))

    def test_recent_risk_can_route_but_cannot_be_a_strike(self):
        self.group(ai.LOCAL)
        self.drain()
        self.group("今天做兼职",mid=2)
        self.group("今天做兼职",mid=3,uid=3)
        self.group("OpenWrt",mid=4)
        self.drain()
        self.assertEqual(len(self.calls),1)
        self.assertEqual(len(self.actions("deleteMessage")),1)
        self.assertEqual(self.repo.usage(CID)["risk"],1)
        self.changes(risk_enabled=False)
        self.group("今天做兼职",mid=5)
        self.drain()
        self.assertEqual(len(self.calls),1)

    def test_campaign_memory_precedes_normal_exit_but_correction_wins(self):
        self.changes(ad_mode="economy")
        text="副业机会，详情看我简介"
        msg=self.group(text)
        self.drain()
        self.assertFalse(self.calls)
        item=rules.prepare(msg)
        case=self.repo.record(item,ai.AD,"ai")
        self.repo.feedback(CID,case["id"],1,"ad")
        self.group(text,mid=2)
        self.drain()
        self.assertEqual(self.repo.cases(CID)[0]["source"],"memory")
        self.assertEqual(len(self.actions("deleteMessage")),1)
        self.repo.feedback(CID,case["id"],1,"normal")
        self.group(text,mid=3)
        self.drain()
        self.assertEqual(len(self.actions("deleteMessage")),1)
        self.assertFalse(self.calls)

    def test_same_wave_changes_suffix_and_contact_but_only_one_sanction(self):
        for i in range(1,4):
            self.group("低价机场节点出售，20元/月，私聊我 @demouser"+str(i),mid=i)
            self.group(ai.LOCAL+" #"+str(i),uid=5,mid=i+3)
        self.drain()
        self.assertEqual(len(self.actions("deleteMessage")),6)
        self.assertEqual(len(self.actions("restrictChatMember")),2)
        self.assertEqual(sum(r["strike"] for r in self.repo.cases(CID)),2)
        self.assertEqual(self.repo.usage(CID)["merged"],4)
        self.assertFalse(self.calls)

    def test_failed_deletion_never_advances_ladder(self):
        self.api.failures["deleteMessage"]=[TelegramAPIError("deleteMessage","denied",error_code=400)]
        self.group(ai.LOCAL)
        self.drain()
        self.assertEqual(self.repo.cases(CID)[0]["strike"],0)
        self.group(ai.LOCAL,mid=2)
        self.drain()
        self.assertEqual(self.repo.cases(CID)[0]["strike"],1)
        self.assertAlmostEqual(self.actions("restrictChatMember")[0]["until_date"]-time.time(),86400,delta=3)

    def test_retry_not_found_has_no_proof_for_mute(self):
        self.api.failures["deleteMessage"]=[
            TelegramAPIError("deleteMessage","busy",error_code=429,retry_after=1),
            TelegramAPIError("deleteMessage","message to delete not found",error_code=400)]
        self.group(ai.LOCAL)
        self.drain()
        self.repo.update_case(self.repo.cases(CID)[0]["id"],next_at=0)
        self.drain()
        self.assertFalse(self.actions("restrictChatMember"))
        self.assertEqual(self.repo.usage(CID)["deleted"],0)
        self.assertEqual(self.repo.cases(CID)[0]["strike"],0)

    def test_edited_pending_ad_is_replaced_and_stale_edits_are_ignored(self):
        now=int(time.time())
        self.api.failures["deleteMessage"]=[TelegramAPIError("deleteMessage","busy",error_code=429)]
        self.group(ai.LOCAL)
        self.drain()
        self.group("正常讨论",edit=True,edit_date=now)
        self.group(ai.LOCAL,edit=True,edit_date=now-1)
        self.group(ai.LOCAL)
        self.drain()
        self.assertFalse(self.actions("deleteMessage"))
        self.group(PITCH,edit=True,edit_date=now+1)
        self.drain()
        self.assertEqual(len(self.actions("deleteMessage")),1)
        self.assertEqual(self.repo.cases(CID)[0]["strike"],1)

    def test_format_only_edit_invalidates_pending_local_and_ai_results(self):
        for i,text in enumerate((ai.LOCAL,ai.SUSPECT),1):
            self.group(text,mid=i)
            self.group(text,mid=i,edit=True,edit_date=int(time.time()),
                       entities=[{"type":"blockquote","offset":0,"length":len(text)}])
        self.drain()
        self.assertFalse(self.actions("deleteMessage") or self.actions("restrictChatMember"))
        self.assertTrue(all(r["strike"]==0 for r in self.repo.cases(CID)))
        self.group(ai.LOCAL,mid=1,edit=True,edit_date=int(time.time())+1)
        self.drain()
        self.assertEqual([p["message_id"] for p in self.actions("deleteMessage")],[1])

    def test_classic_retry_rechecks_edits_identity_and_policy(self):
        self.store.set(CID,"block_links",True)
        for i,action in enumerate(("edit","admin","policy","allowed"),1):
            self.api.failures["deleteMessage"]=[TelegramAPIError("deleteMessage","busy",error_code=429,retry_after=2)]
            self.group("https://ad.example",mid=i,uid=i+10)
            if action=="edit":
                self.group("已改为正常内容",mid=i,uid=i+10,edit=True)
            elif action=="admin":
                self.api.members[i+10]={"status":"administrator"}
            elif action=="policy":
                self.store.add_filter(CID,"domain","unrelated.org","")
            self.bot.cleanup.retry_single(self.bot,time.monotonic()+10)
        self.assertEqual([r["message_id"] for r in self.actions("deleteMessage")],[4])
        self.assertFalse(self.actions("restrictChatMember") or self.bot.cleanup.singles)
        self.assertEqual(self.repo.usage(CID)["retry_ok"],1)

    def test_ocr_and_qr_use_combination_rules_with_confidence_guard(self):
        self.changes(images_enabled=True)
        self.api.fetch_photo=lambda *args,**kw:b"image"
        for i,text in enumerate((ai.LOCAL,promotion.VIDEO,promotion.ENERGY,ai.LOCAL,ai.LOCAL),1):
            self.bot.ai.image_reader=lambda data:dict(image_hash=str(i)*64,perceptual="1"*16,
                jpeg=b"image",qr=[text] if i==5 else [],ocr="" if i==5 else text,
                ocr_confidence=65 if i==4 else 95,sensitive_qr=False)
            self.group("",mid=i,uid=i+3,photo=[{"file_id":str(i),"file_unique_id":str(i)}])
            self.drain()
        self.assertEqual([r["message_id"] for r in self.actions("deleteMessage")],[1,2,3,5])
        self.assertEqual(len(self.calls),1)

    def test_visual_modes_preview_confirmation_and_stats(self):
        def click(route):
            self.bot.handle_update({"callback_query":{"id":"q","data":"ag:-1001:"+route,"from":{"id":1},
                "message":{"message_id":42,"chat":{"type":"private","id":1}}}})
        self.bot.feature_help.admin(1,CID,"aiguard",42)
        help_text=self.actions("editMessageText")[-1]["text"]
        self.assertIn("全量审核也会提交普通文字",help_text)
        self.assertIn("主动审核推荐参数",help_text)
        self.assertIn("24 小时",help_text)
        self.changes(daily_tokens=0)
        click("view:home")
        self.assertIn("每日额度为 0",self.actions("editMessageText")[-1]["text"])
        self.changes(daily_tokens=20000)
        click("view:adpolicy")
        buttons=self.actions("editMessageText")[-1]["reply_markup"]["inline_keyboard"]
        self.assertTrue(any("✅ 智能增强" in b["text"] for row in buttons for b in row))
        for key,value in (("full","full"),("economy","economy"),("balanced","balanced"),("enhanced","enhanced")):
            click("review:"+key)
            if key=="full":
                self.assertIn("普通群聊",self.actions("editMessageText")[-1]["text"])
            click("confirm:"+self.bot.ai_ui.drafts[1]["nonce"])
            self.assertEqual(self.repo.config(CID)["ad_mode"],value)
        self.assertEqual(self.repo.config(-1002)["ad_mode"],"enhanced")
        click("review:80")
        click("confirm:"+self.bot.ai_ui.drafts[1]["nonce"])
        self.assertEqual(self.repo.config(CID)["review_score"],80)
        click("view:usage")
        self.assertIn("合并处罚",self.actions("editMessageText")[-1]["text"])


class WindowTests(unittest.TestCase):
    def fixture(self, cls):
        t=cls()
        t.setUp()
        self.addCleanup(t.doCleanups)
        return t

    def test_edited_cross_category_wave_across_accounts(self):
        t=self.fixture(groups.GroupAdTests)
        for mid,(minute,text) in enumerate(zip(groups.TIMES,groups.ADS),1):
            t.post(mid,minute,"网络正常",uid=mid+1)
            for offset in (0,1):
                t.post(mid,minute,text,uid=mid+1,edit=True,edit_date=t.epoch+minute*60+offset)
        self.assertCountEqual(t.deleted(), [1,2,3,4])
        self.assertFalse(t.mutes())

    def test_ai_owned_mute_is_not_reissued_for_another_post_in_same_wave(self):
        t=self.fixture(rotation.RotationTests)
        t.set(rotation_limit=4,rotation_mode="mute",rotation_scope="all",
              groupad_mode="mute",groupad_scope="all")
        for mid,uid in enumerate([2,3,2,4],1):
            t.send(mid,(mid-1)*40,uid=uid)
            if mid==1:
                t.bot.mark_removed(CID,[mid],by_ai=True)
        self.assertCountEqual(t.deleted(),[2,3,4])
        self.assertCountEqual(t.mutes(),[3,4])
        self.assertTrue(t.entries()[0]["punished"])

    def test_irregular_rotation_respects_mode_and_per_author_evidence(self):
        for enabled in (False,True):
            t=self.fixture(rotation.RotationTests)
            t.bot.ai.repo.configure(CID,dict(enabled=True,observe_only=False,semantic_enabled=False,
                                            flexible_rotation=enabled))
            for i,minute in enumerate((0,20,70),1):
                t.send(i,minute,edit=True,edit_date=t.epoch+minute*60)
            self.assertEqual(t.deleted(),[3,2,1] if enabled else [])

    def test_same_edited_message_never_becomes_three_and_toggle_can_disable(self):
        t=self.fixture(rotation.RotationTests)
        for i in range(3):
            t.send(1,40*i,edit=True,edit_date=t.epoch+2400*i)
        self.assertEqual(len(t.entries()),1)
        t.bot.ai.repo.configure(CID,{"ad_edits":False})
        t.send(2,140,edit=True,edit_date=t.epoch+8400)
        self.assertEqual(len(t.entries()),1)
