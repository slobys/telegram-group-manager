"""Real reported ad text, conservative counterexamples and private UI flow."""
import unittest
from unittest.mock import patch

from app.moderation import evaluate
from app.promotion import detect, hit, REASON
from app.service import GroupBot
from app.store import Store
from tests.test_moderation_hardening import entity
from tests.test_service import FakeTelegramAPI

ENERGY = ("⚡ 转 USDT 别再烧 TRX!\n"
          "旺旺租波场能量，65K 能量 1 小时约 1.98 TRX，每笔省约 4.5 TRX。\n"
          "🎁 每天免费 1 次：转 0.01 TRX 领 131K 能量\n"
          "🌍 另售 eSIM：东南亚 5 地 300GB 只要 20.9 USDT\n"
          "👉 @TRXGO_APP")
GAMBLING = "菠莱足球篮球包赢 日赚5千"


class PromotionRulesTests(unittest.TestCase):
    def test_reported_ads_and_contextual_homophones(self):
        self.assertEqual(detect({"text": ENERGY}), "energy_rental")
        self.assertEqual(detect({"text": GAMBLING}), "gambling_profit")
        for alias in ("菠菜", "菠菜", "波莱", "菠来", "bo cai", "bocai", "bo菜", "菠cai"):
            with self.subTest(alias=alias):
                self.assertEqual(detect({"text": GAMBLING.replace("菠莱", alias)}), "gambling_profit")
        self.assertEqual(detect({"text": "體育博彩包贏，日賺五千"}), "gambling_profit")
        self.assertEqual(detect({"text": ENERGY.replace("TRX", "ＴＲＸ").replace("能量", "能\u200b量")}), "energy_rental")
        self.assertEqual(detect({"text": "足球篮球包赢，日赚5000，私聊我"}), "gambling_profit")

    def test_normal_chat_single_signals_questions_and_warnings(self):
        normal = ("转 USDT 怎么省 TRX？", "波场能量消耗了65K，本次花了1.98 TRX。",
                  "能量租赁价格1.98TRX", "@TRXGO_APP", "只要20.9USDT",
                  "今天足球篮球比赛谁会赢？", "球队说包赢", "做销售日赚5千",
                  "菠菜和白菜哪个好吃？", "菠菜足球篮球频道", "足球教学，日赚5000并不现实",
                  "警惕"+GAMBLING, "谨防"+ENERGY, "反诈提醒："+GAMBLING,
                  "詐騙警示："+GAMBLING,
                  "不要参与"+GAMBLING, "请问租波场能量1.98TRX安全吗？@friend01")
        for text in normal:
            with self.subTest(text=text):
                self.assertIsNone(detect({"text": text}))
        # A warning in an unrelated paragraph does not exempt a separate ad.
        self.assertEqual(detect({"text": "反诈提醒。\n\n"+GAMBLING}), "gambling_profit")

    def test_paragraphs_distant_contacts_and_nicknames_are_not_joined(self):
        for text in ("菠菜足球篮球\n\n包赢日赚5千", "租波场能量1.98TRX\n\n@friend01",
                     "租波场能量1.98TRX" + "普通文字"*600 + "@friend01"):
            self.assertIsNone(detect({"text": text}), text)
        self.assertIsNone(detect({"text": "大家好", "from": {"first_name": GAMBLING}}))
        self.assertIsNone(detect({"photo": [{"file_id": "photo"}]}))

    def test_captions_buttons_hidden_contacts_and_invalid_entities(self):
        self.assertEqual(detect({"caption": ENERGY}), "energy_rental")
        text = "⚡ 租波场能量，1小时1.98TRX，点这里"
        self.assertEqual(detect({"text": text, "entities": [entity(text, "这里", "text_link", url="https://bad.example")]}), "energy_rental")
        self.assertIsNone(detect({"text": text, "entities": [{"type": "text_link", "offset": 9999, "length": 2}]}))
        self.assertEqual(detect({"text": "欢迎", "reply_markup": {"inline_keyboard": [
            [{"text": GAMBLING, "callback_data": "x"}]]}}), "gambling_profit")
        self.assertEqual(detect({"caption": "租波场能量，1小时1.98TRX", "reply_markup": {
            "inline_keyboard": [[{"text": "购买", "url": "https://bad.example"}]]}}), "energy_rental")

    def test_explicit_opt_in_master_and_observation(self):
        message = {"text": ENERGY}
        for conf in ({}, {"spam_guard_enabled": True}, {"promotion_mode": "enforce"},
                     {"spam_guard_enabled": True, "promotion_mode": "off"}):
            self.assertIsNone(hit(message, conf))
            self.assertIsNone(evaluate(message, conf, [], []))
        conf = {"spam_guard_enabled": True, "promotion_mode": "observe"}
        self.assertTrue(hit(message, conf)["observe"])
        self.assertIsNone(evaluate(message, conf, [], []))
        self.assertEqual(evaluate(message, {**conf, "promotion_mode": "enforce"}, [], []), REASON)

    def test_targeted_gambling_variant_respects_existing_keyword_modes(self):
        store = Store()
        try:
            store.ensure_chat(-1001, "测试群")
            store.add_filter(-1001, "word", "博彩", "博彩")
            policy = store.word_policy(-1001)
            self.assertIsNone(policy.hit({"text": GAMBLING}, settings=store.settings(-1001)))
            store.set(-1001, "word_homophone_mode", "observe")
            self.assertTrue(policy.hit({"text": GAMBLING}, settings=store.settings(-1001))["observe"])
            store.set(-1001, "word_homophone_mode", "enforce")
            self.assertFalse(policy.hit({"text": GAMBLING}, settings=store.settings(-1001))["observe"])
            self.assertIsNone(policy.hit({"text": "今天菠菜足球篮球一起聊"}, settings=store.settings(-1001)))
        finally:
            store.close()


class PromotionWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.store.ensure_chat(-1001, "测试群")
        self.store.ensure_chat(-1002, "另一群")
        self.api = FakeTelegramAPI()
        self.bot = GroupBot(self.api, self.store, 999, "MyBot")
        self.store.set(-1001, "spam_guard_enabled", True)

    def tearDown(self):
        self.bot.ocr.shutdown()
        self.store.close()

    def click(self, data, uid=1, mid=42):
        self.bot.handle_update({"callback_query": {"id": "q", "from": {"id": uid}, "data": data,
            "message": {"message_id": mid, "chat": {"id": uid, "type": "private"}}}})

    def group(self, text, mid=1, uid=2, edit=False, **extra):
        self.bot.handle_update({"edited_message" if edit else "message": {
            "message_id": mid, "text": text, "from": {"id": uid},
            "chat": {"id": -1001, "type": "supergroup"}, **extra}})

    def page(self):
        return [p for m, p in self.api.calls if m in ("sendMessage", "editMessageText")][-1]

    def confirm(self):
        d = dict(self.bot.admin_ui.drafts[1])
        self.click(f"ac:{d['cid']}:{d['nonce']}", mid=d["prompt_id"])
        return d

    def deletes(self):
        return [p["message_id"] for m, p in self.api.calls if m == "deleteMessage"]

    def test_observe_does_not_mask_enforce_and_preserves_other_modules(self):
        self.store.set(-1001, "promotion_mode", "observe")
        self.group(ENERGY)
        event = self.store.audit_page(-1001)[0][0]
        self.assertEqual((event["reason"], event["outcome"], event["pack_id"]), (REASON, "observed", "promotion"))
        self.assertEqual(event["rule_key"], "能量租赁推广")
        self.assertFalse(self.deletes())
        self.group(ENERGY+" https://bad.example", mid=2)
        self.assertEqual(self.deletes(), [2])
        self.store.add_filter(-1001, "word", "菠莱", "菠莱")
        self.group(GAMBLING, mid=3)
        self.assertEqual(self.deletes(), [2, 3])

    def test_enforce_global_observe_master_admin_edits_and_group_scope(self):
        self.store.set(-1001, "promotion_mode", "enforce")
        self.group(ENERGY)
        self.group(GAMBLING, mid=2)
        self.group(GAMBLING, mid=3, uid=1)
        self.store.set(-1001, "observe_only", True)
        self.group(GAMBLING, mid=4)
        self.store.set(-1001, "observe_only", False)
        self.store.set(-1001, "spam_guard_enabled", False)
        self.group(GAMBLING, mid=5)
        self.store.set(-1001, "spam_guard_enabled", True)
        self.group(GAMBLING, mid=6, edit=True)
        self.assertEqual(self.deletes(), [1, 2, 6])
        self.assertEqual(self.store.settings(-1002)["promotion_mode"], "off")
        self.assertFalse(any(m in ("banChatMember", "restrictChatMember") for m, _ in self.api.calls))

    def test_mode_preview_confirmation_refresh_stale_permissions_and_replay(self):
        self.click("v:-1001:spam")
        self.assertIn("v:-1001:promotion", str(self.page()["reply_markup"]))
        self.click("ad:-1001:promotion:enforce")
        self.assertEqual(self.store.settings(-1001)["promotion_mode"], "off")
        d = self.confirm()
        self.assertEqual(self.store.settings(-1001)["promotion_mode"], "enforce")
        self.assertIn("✅ 自动清理", str(self.page()["reply_markup"]))
        self.store.set(-1001, "promotion_mode", "off")
        self.click(f"ac:-1001:{d['nonce']}", mid=d["prompt_id"])
        self.assertEqual(self.store.settings(-1001)["promotion_mode"], "off")
        self.click("ad:-1001:promotion:enforce")
        self.store.set(-1001, "promotion_mode", "observe")
        self.confirm()
        self.assertEqual(self.store.settings(-1001)["promotion_mode"], "observe")
        self.click("ad:-1001:promotion:enforce")
        with patch.object(self.bot, "bot_can", return_value=False):
            self.confirm()
        self.assertEqual(self.store.settings(-1001)["promotion_mode"], "observe")
        self.click("ad:-1001:promotion:enforce", uid=2)
        self.assertNotIn(2, self.bot.admin_ui.drafts)
        with self.assertRaises(ValueError):
            self.store.set(-1001, "promotion_mode", "invalid")

    def test_private_test_has_real_reason_mode_and_no_side_effects(self):
        for mode, label in (("observe", "仅观察"), ("enforce", "自动清理")):
            self.store.set(-1001, "promotion_mode", mode)
            self.click("ad:-1001:begin:spam_test")
            self.bot.handle_update({"message": {"message_id": 10, "text": GAMBLING,
                "from": {"id": 1}, "chat": {"id": 1, "type": "private"}}})
            self.assertIn("博彩包赢招揽", self.page()["text"])
            self.assertIn(label, self.page()["text"])
        self.assertFalse(self.deletes())
        self.assertEqual(self.store.audit_page(-1001)[1], 0)

    def test_english_page_guide_and_audit_restore_only_known_system_labels(self):
        self.store.set_ui_language(1, "en")
        self.store.set(-1001, "promotion_mode", "observe")
        self.group(ENERGY)
        self.click("v:-1001:promotion")
        self.assertIn("Combined ad detection", self.page()["text"])
        self.click("fh:-1001:promotion")
        self.assertIn("Requires Smart anti-spam", self.page()["text"])
        self.click("v:-1001:audit")
        self.assertIn("Energy rental promotion", self.page()["text"])


if __name__ == "__main__":
    unittest.main()
