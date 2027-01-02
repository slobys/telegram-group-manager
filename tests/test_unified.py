"""Full update path with an isolated SQLite store, mock model and Telegram transport."""
import json
import time
import unittest
from unittest.mock import patch
from tests import test_ad_copy as media, test_group_video as video
from app.ai_guard import unified
from app.api import TelegramAPIError
from tests import test_ai_guard as ai, test_rotation as rotation
from tests.test_promotion import ASK_PITCH, INCOME_PITCH, LATE_PITCH, PIECEWORK, INVOICES, MINUTES, AUTHORS

CID = -1001


class UnifiedTests(ai.AIGuardFixture):
    def setUp(self):
        super().setUp()
        self.repo = self.bot.ai.repo
        self.changes(unified_enabled=True, observe_only=False)

    def deleted(self):
        return [r["message_id"] for r in self.actions("deleteMessage")]

    def muted(self):
        return [r["user_id"] for r in self.actions("restrictChatMember")]

    def offline(self, **kw):
        def fail(*args):
            raise RuntimeError("offline")
        self.bot.ai.classifier = fail
        self.group(**kw)
        self.drain()
        self.assertFalse(self.deleted() or self.muted())
        self.bot.ai.cooldown.clear()
        self.bot.ai.classifier = self.classify

    def test_job_pitch_questions_across_windows_and_single_action(self):
        from app import slow_flood, rotation, group_ads
        for mid, text in enumerate((LATE_PITCH, ASK_PITCH, INCOME_PITCH), 1):
            msg = self.group(text, mid=mid, uid=mid+1)
            self.drain()
            self.assertTrue(slow_flood.promotional(msg), text)
            self.assertEqual(rotation.classify(msg), ("job", 2))
            self.assertEqual(group_ads.classify(msg), ("job", 2))
            for extra in ({"forward_origin":{"type":"user"}}, {"quote":{"text":"举报"}}):
                self.assertFalse(slow_flood.promotional({**msg, **extra}))
                self.assertIsNone(group_ads.classify({**msg, **extra}))
        self.assertEqual(self.deleted(), [1,2,3])
        self.assertEqual(self.muted(), [2,3,4])
        self.assertFalse(self.calls)
        for mid, text in enumerate((ASK_PITCH + "？", "别信：" + INCOME_PITCH, "帮忙看一下" + LATE_PITCH), 10):
            self.group(text, mid=mid, uid=mid)
        self.drain()
        self.assertEqual(self.deleted(), [1,2,3])

    def test_invoice_rotations_replay_real_timings_once_without_model(self):
        from app import group_ads, rotation
        start,clock=int(time.time()),time.monotonic()
        for mid,(text,minute,uid) in enumerate(zip(INVOICES,MINUTES,AUTHORS),1):
            with patch("time.time",return_value=start+minute*60), patch("time.monotonic",return_value=clock+minute*60):
                for _ in range(2):
                    msg=self.group(text,mid=mid,uid=uid,date=start+minute*60,
                                   entities=[{"type":"bold","offset":0,"length":len(text)}])
                    self.drain()
                self.assertEqual(group_ads.classify(msg),("invoice",2))
                self.assertEqual(rotation.classify(msg),("invoice",2))
        self.assertCountEqual(self.deleted(),range(1,10))
        self.assertCountEqual(self.muted(),set(AUTHORS))
        self.assertFalse(self.calls)
        self.assertIn("代开发票推广",self.bot.ai_ui.page(1,CID,"cases")[0])

    def test_live_bot_restriction_only_merges_while_confirmed(self):
        self.changes(unified_windows=False)
        self.group(INVOICES[0],uid=42,mid=1)
        self.drain()
        self.repo.db.execute("UPDATE ai_cases SET created_at=created_at-600 WHERE chat_id=?",(CID,))
        self.group(INVOICES[1],uid=42,mid=2)
        self.drain()
        self.assertEqual(self.deleted(),[1,2])
        self.assertEqual(self.muted(),[42])
        self.api.members[42]={"status":"member"}
        self.group(INVOICES[2],uid=42,mid=3)
        self.drain()
        self.assertEqual(self.muted(),[42,42])
        self.assertEqual(self.repo.cases(CID)[0]["strike"],2)

    def test_invoice_preview_and_exclusions(self):
        text=INVOICES[1]
        self.bot.ai_ui.drafts[1]={"cid":CID,"form":"test","expires":time.monotonic()+120}
        self.bot.ai_ui.input({"from":{"id":1},"text":text})
        self.assertIn("明确的广告组合 · 代开发票推广",self.actions("sendMessage")[-1]["text"])
        self.repo.list_change(CID,"user_white","7",1)
        self.group(text,mid=1,uid=7)
        self.group(text,mid=2,uid=1)
        self.group(text,mid=3,uid=22,reply_to_message={"message_id":20})
        self.group("「"+text+"」",mid=4,uid=23)
        self.group("代开增值税专用发票",mid=5,uid=24)
        self.group("警惕有人发"+INVOICES[5],mid=6,uid=25)
        self.group("代·开增值税-专用发票？",mid=7,uid=26)
        self.group(text,mid=8,uid=27,entities=[{"type":"code","offset":0,"length":8}])
        self.drain()
        self.assertFalse(self.deleted() or self.muted() or self.calls)
        self.changes(observe_only=True)
        self.group(text,mid=9,uid=28)
        self.drain()
        self.assertEqual(self.repo.cases(CID)[0]["status"],"observed")
        self.assertFalse(self.deleted() or self.muted())

    def test_native_contact_redaction_and_repeated_posts(self):
        from app.ai_guard import rules
        self.store.set(CID,"promotion_mode","enforce")
        card={"first_name":"精仿💵","last_name":"包过验钞机（可面交）","phone_number":"+10001234567",
              "user_id":123456789101,"vcard":"BEGIN:VCARD\\nNOTE:private-sentinel"}
        versions=[]
        for mid,title in enumerate(("精仿💵","精仿💵","某某国际客服（注册送38u彩金）","朋友小林"),1):
            contact={**card,"first_name":title,"last_name":card["last_name"] if mid<=2 else ""}
            msg={"message_id":mid,"chat":{"id":CID,"type":"supergroup"},"from":{"id":29},"contact":contact}
            item=rules.prepare(msg)
            versions.append(item["version"])
            self.assertEqual(versions[-1],rules.prepare(msg,fingerprint_only=True))
            for value in contact.values():
                if value:
                    self.assertNotIn(str(value),json.dumps(item,ensure_ascii=False))
            for _ in range(2):
                self.bot.handle_update({"message":msg})
                self.drain()
        self.assertEqual(len(set(versions)),3)
        self.assertEqual(self.deleted(),[1,2,3])
        self.assertEqual(self.muted(),[29])
        self.assertFalse(self.calls)
        self.assertEqual({c["user_id"] for c in self.repo.cases(CID)},{29})
        self.assertIn("名片广告 · 仿钞招揽",self.bot.ai_ui.page(1,CID,"cases")[0])
        self.assertIn("名片广告 · 博彩彩金",self.bot.ai_ui.page(1,CID,"cases")[0])
        dump="\\n".join(self.repo.db.iterdump())
        for value in (*card.values(),"private-sentinel","某某国际客服","朋友小林"):
            self.assertNotIn(str(value),dump)

    def test_standalone_guard_merges_rotating_cards_until_actual_unmute(self):
        self.changes(unified_enabled=False)
        first={"first_name":"精仿💵包过验钞机（可面交）","phone_number":"+10000000000"}
        other={"first_name":"某客服（注册送38U彩金）","phone_number":"+10000000001"}
        self.group("",mid=1,uid=11,contact=first)
        self.drain()
        self.repo.db.execute("UPDATE ai_cases SET created_at=created_at-3600 WHERE chat_id=?",(CID,))
        self.group("",mid=2,uid=11,contact=other)
        self.drain()
        self.group("洗米丨天10000",mid=3,uid=11)
        self.drain()
        self.assertEqual(self.deleted(),[1,2,3])
        self.assertEqual(self.muted(),[11])
        self.assertEqual([c["strike"] for c in self.repo.cases(CID)],[0,0,1])
        self.api.members[11]={"status":"member"}
        self.group("",mid=4,uid=11,contact=other)
        self.drain()
        self.assertEqual(self.deleted(),[1,2,3,4])
        self.assertEqual(self.muted(),[11,11])
        self.assertEqual(self.repo.cases(CID)[0]["strike"],2)
        self.assertFalse(self.calls)

    def test_contact_controls_preview_and_stale_edits(self):
        card={"first_name":"某某国际客服（注册送38u彩金）","phone_number":"+10000000000"}
        for mid,(payload,result) in enumerate((({"contact":card},"名片广告 · 博彩彩金"),
                                               ({"text":"洗米I天1000O"},"暗语高薪招揽")),1):
            self.bot.ai_ui.drafts[1]={"cid":CID,"form":"test","expires":time.monotonic()+120}
            self.bot.handle_update({"message":{"from":{"id":1},"chat":{"type":"private","id":1},
                                                "message_id":mid,**payload}})
            reply=self.actions("sendMessage")[-1]["text"]
            self.assertIn(result,reply)
            self.assertNotIn(card["phone_number"],reply)
        self.repo.list_change(CID,"user_white","7",1)
        self.group("",mid=3,uid=7,contact=card)
        self.group("",mid=4,uid=1,contact=card)
        self.group("",mid=5,uid=8,contact=card,forward_origin={"type":"user"})
        self.group("",mid=6,uid=8,contact=card)
        self.group("",mid=6,uid=8,edit=True,contact={**card,"first_name":"小李"})
        self.drain()
        self.changes(local_enabled=False)
        self.group("",mid=7,uid=8,contact=card)
        self.drain()
        self.changes(local_enabled=True,observe_only=True)
        self.group("",mid=8,uid=8,contact=card)
        self.drain()
        self.assertEqual(self.repo.cases(CID)[0]["status"],"observed")
        self.assertFalse(self.deleted() or self.muted() or self.calls)

    def test_daily_bait_local_only_and_ladder_off(self):
        self.changes(unified_ladder=False)
        for mid,text in enumerate(("洗米I天1000O","洗米丨天10000","洗米|天10000"),1):
            self.group(text,mid=mid)
            self.drain()
        self.assertEqual(self.deleted(),[1,2,3])
        self.assertFalse(self.muted() or self.calls)
        self.assertIn("暗语高薪招揽",self.bot.ai_ui.page(1,CID,"cases")[0])

    def test_piecework_first_post_and_replay_only_one_local_strike(self):
        self.store.set(CID, "promotion_mode", "enforce")
        for _ in range(2):
            self.group(PIECEWORK, entities=[{"type":"bold", "offset":0, "length":len(PIECEWORK)}])
            self.drain()
        self.assertEqual(self.deleted(), [1])
        self.assertEqual(self.muted(), [2])
        self.assertFalse(self.calls)
        case, = self.repo.cases(CID)
        self.assertEqual((case["source"], case["category"], case["strike"]), ("local", "job", 1))
        self.assertIn("piecework", case["reason"])
        self.assertIn("按件计酬招揽", self.bot.ai_ui.page(1, CID, "cases")[0])

    def test_piecework_review_does_not_act_on_unavailable_or_uncertain_model(self):
        text = "招募用手机拍违停，审核通过后一张给100元"
        local = self.bot.ai.control(1, CID, "analyze", {"text": text})["data"]["local"]
        self.assertTrue(local["suspect"])
        self.assertFalse(local["local_ad"])
        self.assertNotIn("promotion", local["evidence"])
        self.offline(text=text)
        self.bot.ai.classifier = lambda *args: ({**ai.AD, "confidence": .7}, {"total": 100})
        self.group("想赚外快的，拍违停，保底一百一张", mid=2)
        self.drain()
        self.assertFalse(self.deleted() or self.muted())
        self.assertEqual({c["message_id"]: c["status"] for c in self.repo.cases(CID)},
                         {1: "needs_review", 2: "observed"})

    def test_piecework_preview_explains_hit_without_enforcing(self):
        for text, expected in ((PIECEWORK, "明确的广告组合 · 按件计酬招揽"),
                               ("想赚外快的，拍违停，保底一百一张", "疑似推广，需要进一步判断 · 按件计酬招揽")):
            self.bot.ai_ui.drafts[1] = {"cid": CID, "form": "test", "expires": time.monotonic() + 120}
            self.bot.ai_ui.input({"from": {"id": 1}, "text": text})
            self.assertIn(expected, self.actions("sendMessage")[-1]["text"])
        self.assertFalse(self.calls or self.deleted() or self.muted() or self.repo.cases(CID))

    def test_piecework_disabled_local_rule_and_whitelist(self):
        self.changes(local_enabled=False, semantic_enabled=False)
        self.group(PIECEWORK)
        self.drain()
        self.assertFalse(self.deleted() or self.muted() or self.calls)
        self.changes(local_enabled=True, semantic_enabled=True)
        self.repo.list_change(CID, "user_white", "7", 1)
        self.group(PIECEWORK, uid=7, mid=2)
        self.drain()
        self.assertFalse(self.deleted() or self.muted() or self.calls)
        local = self.bot.ai.control(1, CID, "analyze", {"text": PIECEWORK})["data"]["local"]
        self.assertTrue(local["local_ad"])
        self.assertIn("piecework", local["signals"])
        self.assertIn("promotion", local["evidence"])

    def test_piecework_veto_and_edits(self):
        self.changes(observe_only=True)
        self.group(PIECEWORK)
        self.drain()
        self.assertFalse(self.deleted() or self.muted())
        self.changes(observe_only=False)
        self.group("拍违停一张罚100元",mid=2)
        self.group(PIECEWORK,mid=3,quote={"text":"请核实"})
        self.group("不想上班了，拍违停一百一张是真的吗？",mid=4)
        self.group("别信这种广告：" + PIECEWORK,mid=5)
        self.drain()
        self.assertFalse(self.deleted() or self.muted() or self.calls)
        self.group(PIECEWORK, mid=2, edit=True)
        self.drain()
        self.assertEqual(self.deleted(), [2])

    def test_piecework_long_windows_only_include_actual_recruitment(self):
        from app import slow_flood, rotation, group_ads
        msg = {"text": PIECEWORK}
        self.assertTrue(slow_flood.promotional(msg))
        self.assertEqual(rotation.classify(msg), ("job",2))
        self.assertEqual(group_ads.classify(msg), ("job",2))
        for text in ("上班路上拍违停，一张罚一百", "我今天上班兼职日结，私聊我", "求证：" + PIECEWORK):
            self.assertIsNone(group_ads.classify({"text":text}))

    def test_switch_is_reversible_scoped_and_no_preset_forces_full_review(self):
        original = self.store.settings(CID)
        self.assertFalse(self.repo.config(-1002)["unified_enabled"])
        self.assertEqual(self.repo.config(CID)["unified_mode"], "enhanced")
        for key, values in unified.PRESETS.items():
            config = self.changes(unified_mode=key, ad_mode="full", threshold=.98)
            effective = self.bot.ai.unified.settings(CID)
            self.assertTrue(effective["anti_flood"])
            self.assertFalse(effective["auto_mute_enabled"])
            self.assertEqual(effective["rotation_mode"] == "enforce", key in ("strict", "enhanced"))
            self.assertEqual(unified.screening(config)["review_score"], values[2])
            self.assertGreaterEqual(unified.screening(config)["threshold"], .98)
            self.assertNotEqual(unified.screening(config)["ad_mode"], "full")
        with self.assertRaises(ValueError):
            self.changes(unified_mode="invalid")
        self.changes(unified_enabled=False)
        for key in ("anti_flood", "word_filter_enabled", "rotation_mode", "cross_flood_mode", "flood_penalty"):
            self.assertEqual(self.bot.ai.unified.settings(CID)[key], original[key])

    def test_standalone_words_links_and_chat_pass_even_if_full_review_was_selected(self):
        self.changes(ad_mode="full")
        self.store.set(CID, "block_links", True)
        for word in ("机场", "兼职"):
            self.store.add_filter(CID, "word", word, word)
        for mid, text in enumerate(("今天兼职日结了", "机场", "请问代理节点配置如何导入？https://github.com/openwrt/openwrt",
                                    "https://github.com/openwrt/openwrt", "OpenWrt 如何设置旁路由？"), 1):
            self.group(text, mid=mid, uid=mid+1)
        self.drain()
        self.assertFalse(self.calls or self.deleted() or self.muted())
        self.assertFalse(self.repo.cases(CID))
        self.assertFalse(self.store.db.execute("SELECT 1 FROM unified_candidates").fetchone())

    def test_protected_questions_and_quotes_never_punish_even_on_model_error(self):
        self.store.add_filter(CID, "word", "机场", "机场")
        for mid, text in enumerate(("有人发“出售机场节点，每月20元，私聊我”，这是诈骗吗？",
                                    "请问购买20元的机场套餐后，怎么联系客服排查代理报错？",
                                    "低价机场节点出售，私聊我 @test_contact"), 1):
            self.group(text, mid=mid, uid=mid+1, **({"quote":{"text":"举报"}} if mid==3 else {}))
        self.drain()
        self.assertTrue(self.calls)
        self.assertFalse(self.deleted() or self.muted())
        self.assertFalse(self.store.db.execute("SELECT 1 FROM unified_candidates").fetchone())

    def test_observation_and_global_veto_cover_local_flood_and_ad_rules(self):
        self.store.set(CID, "promotion_mode", "enforce")
        self.store.set(CID, "block_links", True)
        self.store.set(CID, "auto_mute_enabled", True)
        for index in range(2):
            self.store.set(CID, "observe_only", bool(index))
            self.changes(observe_only=not index)
            for n in range(1, 7):
                self.group(ai.LOCAL+" https://example.org", mid=index*10+n, uid=2+index)
            self.drain()
        self.assertFalse(self.deleted() or self.muted() or self.actions("deleteMessages"))
        self.assertTrue(self.store.audit_page(CID)[0])

    def test_duplicate_deliveries_overlapping_rules_and_new_copy_share_one_mute(self):
        self.store.set(CID, "block_links", True)
        self.store.set(CID, "auto_mute_enabled", True)
        self.store.set(CID, "auto_mute_after", 2)
        self.store.add_filter(CID, "word", "菠莱", "菠莱")
        for mid in (1, 1, 2):
            self.group((ai.LOCAL if mid == 1 else "看·这·就能铮！·唰/斗/音")+" https://example.org", mid=mid)
            self.drain()
        self.assertEqual(self.deleted(), [1, 2])
        self.assertEqual(self.muted(), [2])
        self.assertEqual(sum(r["strike"] for r in self.repo.cases(CID)), 1)
        self.assertFalse(self.calls)

    def test_backfill_only_after_success_no_second_strike(self):
        self.offline()
        self.group(mid=2)
        self.drain()
        self.bot.ai.tick()
        self.assertEqual(self.deleted(), [2, 1])
        self.assertEqual(self.muted(), [2])
        rows = {r["message_id"]: r for r in self.repo.cases(CID)}
        self.assertEqual((rows[1]["strike"], rows[1]["source"], rows[2]["strike"]), (0, "backfill", 1))
        self.assertEqual(self.repo.usage(CID)["backfill_ok"], 1)
        self.bot.ai.control(1, CID, "feedback", {"case_id":rows[2]["id"], "label":"normal"})
        self.group(mid=3)
        self.drain()
        self.assertEqual(self.deleted(), [2, 1])
        self.assertTrue(self.api.members[2]["can_send_messages"])

    def test_separate_topic_author_edited_and_changed_hidden_urls_do_not_backfill(self):
        self.changes(unified_windows=False)
        self.offline(message_thread_id=5)
        self.offline(mid=2, uid=3)
        self.offline(mid=3)
        self.group("问题解决了", mid=3, edit=True)
        self.offline(mid=4, entities=[{"offset":0, "length":2, "type":"text_link", "url":"https://a.example/old"}])
        self.group(mid=5, entities=[{"offset":0, "length":2, "type":"text_link", "url":"https://a.example/new"}])
        self.drain()
        self.group(mid=6)
        self.drain()
        self.assertEqual(self.deleted(), [5, 6])

    def test_no_retroactive_enforcement_after_observation_or_settings_change(self):
        self.changes(observe_only=True)
        self.group()
        self.drain()
        self.changes(observe_only=False)
        self.group(mid=2)
        self.drain()
        self.assertEqual(self.deleted(), [2])
        self.assertEqual(self.muted(), [2])

    def test_disabled_history_and_ladder_only_remove_trigger(self):
        self.changes(unified_history=False, unified_ladder=False)
        self.offline()
        self.group(mid=2)
        self.drain()
        self.assertEqual(self.deleted(), [2])
        self.assertFalse(self.muted())
        self.assertFalse(self.store.db.execute("SELECT 1 FROM unified_candidates").fetchone())

    def test_recheck_permissions_and_corrections_before_retrying_backfill(self):
        self.offline()
        self.api.failures["deleteMessage"] = [None, TelegramAPIError("deleteMessage","limited",retry_after=60,error_code=429)]
        self.group(mid=2)
        self.drain()
        self.bot.ai.tick()
        rows = {r["message_id"]: r for r in self.repo.cases(CID)}
        self.assertEqual(rows[1]["stage"], "delete_wait")
        self.bot.ai.control(1, CID, "feedback", {"case_id":rows[2]["id"], "label":"normal"})
        self.repo.update_case(rows[1]["id"], next_at=0)
        self.bot.ai.tick()
        self.assertEqual(self.deleted(), [2])
        self.assertEqual(self.repo.case(CID, rows[1]["id"])["status"], "cancelled")

    def test_no_quota_local_still_works_and_whitelisted_user_bypasses_all(self):
        self.changes(daily_tokens=0)
        self.repo.list_change(CID, "user_white", "7", 1)
        self.store.add_filter(CID, "word", "包赢", "包赢")
        for mid in range(1, 8):
            self.group(ai.LOCAL, mid=mid, uid=7)
        self.group(mid=8)
        self.group(ai.LOCAL, uid=3, mid=9)
        self.drain()
        self.assertFalse(self.calls or self.actions("deleteMessages"))
        self.assertEqual(self.deleted(), [9])
        self.assertEqual(self.muted(), [3])

    def test_contact_rotation_one_case_per_author_and_no_second_penalty(self):
        self.store.set(CID, "cross_penalty_scope", "all")
        for mid in range(1, 4):
            self.group(ai.LOCAL+" 进群领取专属福利 @account"+str(mid), mid=mid, uid=mid+4)
        self.drain()
        self.assertCountEqual(self.deleted(), [1, 2, 3])
        self.assertCountEqual(self.muted(), [5, 6, 7])
        self.assertEqual(len(self.repo.cases(CID)), 3)
        self.assertFalse(self.calls)

    def test_plain_flood_never_calls_ladder_despite_independent_ban_or_accumulation(self):
        self.store.set(CID, "flood_penalty", "ban")
        self.store.set(CID, "auto_mute_enabled", True)
        self.store.set(CID, "auto_mute_after", 2)
        for mid in range(1, 5):
            self.group("测试重复一下这段正常的文字", mid=mid)
        self.drain()
        self.assertTrue(self.deleted())
        self.assertFalse(self.calls or self.muted() or self.actions("banChatMember"))
        self.assertFalse(self.repo.cases(CID))

    def test_single_ad_plus_forward_succeeds_only_on_retry_and_claims_one_mute(self):
        self.store.set(CID, "block_forward", True)
        self.api.failures["deleteMessage"] = [TelegramAPIError("deleteMessage", "limited", retry_after=1,error_code=429)]
        self.group(ai.LOCAL, forward_origin={"type":"user"})
        self.drain()
        self.assertFalse(self.muted() or self.deleted())
        self.bot.cleanup.retry_single(self.bot, time.monotonic()+5)
        self.bot.cleanup.retry_single(self.bot, time.monotonic()+6)
        self.assertEqual(self.deleted(), [1])
        self.assertEqual(self.muted(), [2])

    def test_local_preview_uses_the_selected_preset_and_no_model(self):
        self.store.add_filter(CID, "word", "机场", "机场")
        self.store.set(CID, "block_links", True)
        result = self.bot.ai.control(1, CID, "analyze", {"text":"机场 https://example.org"})
        self.assertCountEqual(result["data"]["local"]["evidence"], ["word","link"])
        self.assertFalse(result["data"]["local"]["local_ad"])
        self.assertFalse(self.calls or self.muted() or self.deleted() or self.repo.cases(CID))

    def test_delete_only_works_without_restrict_permission_and_enabling_ladder_rechecks(self):
        self.changes(unified_ladder=False,observe_only=True)
        def change(**kw):
            self.bot.ai.control(1, CID, "configure", {"revision":self.repo.config(CID)["revision"], "changes":kw})
        with patch.object(self.bot,"bot_can",side_effect=lambda cid,perm:perm=="can_delete_messages"):
            change(observe_only=False)
            self.group(ai.LOCAL)
            self.drain()
            self.assertEqual(self.deleted(), [1])
            self.assertFalse(self.muted())
            with self.assertRaisesRegex(ValueError,"missing_permissions"):
                change(unified_ladder=True)

    def test_permission_loss_falls_back_to_deletion_with_no_reserved_strike(self):
        with patch.object(self.bot,"bot_can",side_effect=lambda cid,perm:perm=="can_delete_messages"):
            self.group(ai.LOCAL)
            self.drain()
        self.assertEqual(self.deleted(), [1])
        self.assertFalse(self.muted())
        self.assertEqual(self.repo.cases(CID)[0]["strike"],0)
        self.assertEqual(self.repo.usage(CID)["delete_only_fallback"],1)

    def test_promoted_after_deletion_cannot_be_muted(self):
        original = self.api.call
        def promote(method, **kwargs):
            result = original(method,**kwargs)
            if method=="deleteMessage":
                self.api.members[2]={"status":"administrator"}
            return result
        with patch.object(self.api,"call",side_effect=promote):
            self.group(ai.LOCAL)
            self.drain()
        self.assertEqual(self.deleted(),[1])
        self.assertFalse(self.muted())
        self.assertEqual(self.repo.cases(CID)[0]["strike"],0)

    def test_manual_review_or_low_confidence_never_proves_a_backfill(self):
        self.bot.ai.classifier = lambda *args: ({**ai.AD,"confidence":.7}, {"total":100})
        self.group()
        self.drain()
        self.assertFalse(self.store.db.execute("SELECT 1 FROM unified_candidates").fetchone())
        self.repo.db.execute("DELETE FROM ai_cache")
        self.bot.ai.classifier = self.classify
        self.group(mid=2)
        self.drain()
        self.assertEqual(self.deleted(), [2])

    def test_bulk_accepted_is_not_proof_for_a_strike(self):
        self.store.audit(CID, 9, 2, "batch", "cleared")
        self.assertFalse(self.bot.ai.unified.after_delete(CID,9,2,"opaque",0,"campaign"))
        self.assertFalse(self.muted() or self.repo.cases(CID))

    def test_visual_entry_previews_change_and_requires_current_revision(self):
        def click(route):
            self.bot.handle_update({"callback_query":{"id":"q","data":route,"from":{"id":1},
                "message":{"message_id":42,"chat":{"type":"private","id":1}}}})
            return self.actions("editMessageText")[-1]
        self.changes(unified_enabled=False, enabled=False)
        page = click("v:-1001:unified")
        self.assertIn("独立运行",page["text"])
        click("ag:-1001:unify:unified_enabled")
        self.assertNotIn(1,self.bot.ai_ui.drafts)
        self.assertFalse(self.repo.config(CID)["enabled"])
        self.assertFalse(self.repo.config(CID)["unified_enabled"])
        self.changes(unified_enabled=True, enabled=True, observe_only=True)
        page = click("v:-1001:unified")
        self.assertIn("智能增强",page["text"])
        self.assertTrue(self.repo.config(CID)["observe_only"])
        self.assertTrue(all(len(b.get("callback_data","").encode())<=64
                            for row in page["reply_markup"]["inline_keyboard"] for b in row))
        for key in ("strict", "relaxed", "balanced", "enhanced", "enforce", "unified_history"):
            before = self.repo.config(CID)
            click("ag:-1001:unify:"+key)
            self.assertEqual(before, self.repo.config(CID))
            click("ag:-1001:confirm:"+self.bot.ai_ui.drafts[1]["nonce"])
            actual = self.repo.config(CID)
            self.assertTrue(unified.active(actual))
            if key in unified.PRESETS:
                self.assertEqual(actual["unified_mode"],key)
        self.assertFalse(actual["observe_only"] or actual["unified_history"])
        self.assertIn("统一防护生效",click("v:-1001:spam")["text"])
        click("ag:-1001:unify:strict")
        nonce = self.bot.ai_ui.drafts[1]["nonce"]
        self.changes(unified_ladder=False)
        click("ag:-1001:confirm:"+nonce)
        self.assertEqual(self.repo.config(CID)["unified_mode"],"enhanced")


class WindowTests(unittest.TestCase):
    def test_text_ocr_video_qr_share_cases_and_respect_configured_scope(self):
        for scope in ("trigger","all"):
            with self.subTest(scope=scope):
                t=video.VideoTests()
                t.setUp()
                try:
                    t.changes(enabled=True,unified_enabled=True,observe_only=False,semantic_enabled=False)
                    t.settings(groupad_scope=scope)
                    t.wave()
                    self.assertCountEqual(t.deleted(), [1,2,3,4])
                    self.assertCountEqual(t.muted(), [5] if scope=="trigger" else [2,3,4,5])
                    self.assertEqual(len(t.bot.ai.repo.cases(CID)),4)
                    self.assertEqual(t.decode.call_count,3)
                    self.assertFalse(t.calls)
                finally:
                    t.tearDown()
                    t.doCleanups()

    def test_delayed_image_and_mixed_copies_retain_author_topic_and_penalty_scope(self):
        for order, scope in (("ppp","all"),("ptp","all"),("ptp","trigger")):
            with self.subTest(order=order,scope=scope):
                t = media.CopyTests()
                t.setUp()
                try:
                    t.changes(enabled=True, unified_enabled=True, observe_only=False, semantic_enabled=False)
                    if "t" in order:
                        t.mixed()
                    t.settings(cross_penalty_scope=scope)
                    t.sequence(order,topic=88)
                    self.assertCountEqual(t.deleted(),[1,2,3])
                    self.assertCountEqual(t.muted(),[2,3,4] if scope=="all" else [4])
                    strikes=[r for r in t.bot.ai.repo.cases(CID) if r["strike"]]
                    self.assertEqual(len(strikes),len(t.muted()))
                    self.assertTrue(all(json.loads(r["previous"])["thread"]==88 for r in strikes))
                    self.assertFalse(t.calls)
                finally:
                    t.tearDown()
                    t.doCleanups()

    def test_rotation_claims_only_one_strike_per_account_across_overlapping_windows(self):
        t = rotation.RotationTests()
        t.setUp()
        self.addCleanup(t.doCleanups)
        t.bot.ai.repo.configure(CID, dict(enabled=True, unified_enabled=True, observe_only=False, semantic_enabled=False))
        t.set(rotation_mode="mute", rotation_scope="all", auto_mute_enabled=True)
        t.run_three()
        t.bot.ai.tick()
        self.assertCountEqual(t.deleted(), [1, 2, 3])
        self.assertCountEqual(t.mutes(), [2, 3, 4])
        self.assertEqual(sum(bool(r["strike"]) for r in t.bot.ai.repo.cases(CID)), 3)
