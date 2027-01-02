"""Real reported ad text, conservative counterexamples and private UI flow."""
import time
import unittest
from unittest.mock import patch

from app.moderation import evaluate
from app.promotion import detect, hit, REASON
from app.service import GroupBot
from app.store import Store
from tests.test_moderation_hardening import entity
from tests.test_service import FakeTelegramAPI

WHOLESALE = "六.折..出.水.果.机，正.品.全.新.批.发.价"
ENERGY = ("⚡ 转 USDT 别再烧 TRX!\n"
          "旺旺租波场能量，65K 能量 1 小时约 1.98 TRX，每笔省约 4.5 TRX。\n"
          "🎁 每天免费 1 次：转 0.01 TRX 领 131K 能量\n"
          "🌍 另售 eSIM：东南亚 5 地 300GB 只要 20.9 USDT\n"
          "👉 @TRXGO_APP")
GAMBLING = "菠莱足球篮球包赢 日赚5千"
VIDEO = "看·这·就能铮！·唰/斗/音"
PIECEWORK = "不想靠上班挣钱的，来做拍违停，最低都是一百一张"


LATE_PITCH = "拍违停🚗，一百一张。手机像素高的来就行哦！"
ASK_PITCH = "有想拍挪车🚗电话的吗？待遇一百一张"
INCOME_PITCH = "我踏马，还在抱怨大环境不好？一天5万多，保底都3万，来几个不忙的兄弟，一个月包提奔驰大G，看我简届"


# Visible text transcribed from the incident. The IDs below are synthetic.
INVOICES = (
    "◆‘代’开增值.税 ' 专.用·发.票¸🎊",
    "🌻‘代·开?增值税专”用发‘票” c",
    "🧡‘代·开?增值税专”用发‘票” 💚",
    "j代,开#增值.税专用.发/票*✌️",
    "🎁代,开#增值.税专用-发/票*s",
    "○‘代·开增值.税 ' 专.用·发.票¸c",
    "b‘代·开|增值税·专用“发票 * ~",
    "*‘代’开;增值税’专用‘发票’💯",
    "s·代·开/增值税-专用‘发票 . ▪️",
)
MINUTES = (0,0,2,6,9,12,14,14,16)
AUTHORS = (21,22,23,24,25,26,22,21,23)
EARLIER_INVOICE = "n代＊开．增值税·专用-发/票¸n"


class PromotionRulesTests(unittest.TestCase):
    def test_native_contact_needs_a_complete_promotion_in_the_display_name(self):
        card={"first_name":"精仿💵","last_name":"包过验钞机（可面交）","phone_number":"+10000000000"}
        for title,code in (("精仿💵 包过验钞机（可面交）","card_counterfeit"),
                           ("高仿钞 保过银行点钞机","card_counterfeit"),
                           ("某国际客服（注册送38u彩金）","card_gambling"),
                           ("开·户 即 送８８元 彩 金","card_gambling"),
                           ("注册赠送彩金","card_gambling"),
                           ("低价代开增值税专用发票","card_promotion"),
                           ("洗米I天1000O","card_promotion")):
            self.assertEqual(detect({"contact":{**card,"first_name":title,"last_name":""}}),code,title)
        self.assertEqual(detect({"contact":card}),"card_counterfeit")
        for title in ("张医生","银行客服","验钞机维修","包过验钞机","精仿服饰","注册赠送38元",
                      "客服（彩金）","注册有礼","注册就送积分","反诈提示注册送彩金",
                      "警惕精仿包过验钞机","“精仿包过验钞机”","注册送38u彩金？","群规禁止注册送彩金",
                      "招聘顾问","代开增值税专用发票","随手拍违停一百一张","波场出租能量1TRX"):
            self.assertIsNone(detect({"contact":{**card,"first_name":title,"last_name":""}}),title)
        for extra in ({"forward_origin":{"type":"user"}},{"via_bot":{"id":5}},
                      {"reply_to_message":{"message_id":12}},{"quote":{"text":"疑似诈骗"}}):
            self.assertIsNone(detect({"contact":card,**extra}))
        for malformed in (1,{},{"first_name":"注册送38u彩金"},{**card,"first_name":123}):
            self.assertIsNone(detect({"contact":malformed}))
        self.assertIsNone(detect({"from":card,"contact":{"first_name":"小李","phone_number":"123",
                                                        "vcard":"NOTE:注册即送38u彩金"}}))

    def test_coded_pay_requires_the_entire_offer_and_no_context_veto(self):
        for title in ("洗米I天1000O","洗米丨天10000","洗米|天10000","洗米1天10000",
                      "洗·米１天１０００Ｏ","洗 米 一 天 1 0 0 0 0","洗码日赚5000元"):
            self.assertEqual(detect({"text":title}),"daily_bait",title)
            self.assertEqual(detect({"caption":title}),"daily_bait",title)
        for title in ("洗米","洗米一天","洗米一天10000次","洗米一天10000克","每天洗米10000",
                      "洗米一天10.00","洗米1天1000O？","洗米一天100","警惕洗米I天1000O",
                      "「洗米I天1000O」","一天10000元","手机跑分一天10000","跑分日10000"):
            self.assertIsNone(detect({"text":title}),title)
        for extra in ({"forward_origin":{"type":"user"}},{"reply_to_message":{"message_id":1}},
                      {"entities":[{"type":"code","offset":0,"length":9}]}):
            self.assertIsNone(detect({"text":"洗米I天1000O",**extra}))

    def test_invoice_pitches_require_independent_visible_evidence(self):
        from app import slow_flood, rotation, group_ads, similar_ads
        for text in (*INVOICES, EARLIER_INVOICE, "代.開增值稅-專用發票", "代\u200b开·增值税/普通发票",
                     "代-開-增值稅-專票", "低价代开增值税专用发票，联系我", "全国代开增值税专用发票 私聊我"):
            with self.subTest(text=text):
                msg={"text":text}
                self.assertEqual(detect(msg),"invoice_service")
                self.assertEqual(detect({"caption":text}),"invoice_service")
                self.assertTrue(slow_flood.promotional(msg))
                self.assertEqual(rotation.classify(msg),("invoice",2))
                self.assertEqual(group_ads.classify(msg),("invoice",2))
                self.assertTrue(similar_ads.first_signals(msg))

    def test_invoice_avoid_false_positives_even_with_split_letters(self):
        from app import slow_flood, rotation, group_ads, similar_ads
        for text in ("发票", "增值税专用发票", "代开发票", "代开增值税专用发票", "代开 增值税 专用发票",
                     "增值税专用发票代开流程", "如何代开增值税专用发票？", "税务局可以代开增值税专用发票吗",
                     "代·开增值税-专用发票？", "“代·开增值税-专用发票”", "「代·开增值税-专用发票」",
                     "举报："+INVOICES[1], "不要相信"+INVOICES[6], INVOICES[4]+"是骗子", "⚠️"+INVOICES[0],
                     "/ask "+INVOICES[5], "代开增值税专用发票.md", "URL https://example.org/"+INVOICES[0],
                     "代开"+chr(10)*2+"增值税·专·用发票", "qwe代·开增值税-专用发票", "代·开增值税-专用发票靠谱吗"):
            with self.subTest(text=text):
                msg={"text":text}
                self.assertIsNone(detect(msg))
                self.assertFalse(slow_flood.promotional(msg))
                self.assertIsNone(rotation.classify(msg))
                self.assertIsNone(group_ads.classify(msg))
        for extra in ({"reply_to_message":{"message_id":17}}, {"forward_origin":{"type":"user"}},
                      {"quote":{"text":"举报"}}, {"via_bot":{"id":99}}, {"sender_chat":{"id":9}},
                      {"entities":[{"type":"code","offset":0,"length":6}]},
                      {"entities":[{"type":"blockquote","offset":0,"length":8}]}):
            msg={"text":INVOICES[0],**extra}
            self.assertIsNone(detect(msg))
            self.assertFalse(slow_flood.promotional(msg))
            self.assertIsNone(group_ads.classify(msg))
            self.assertIsNot(similar_ads.first_signals(msg),True)


    def test_sales_and_piece_rates_require_complete_unquoted_offers(self):
        job="拍路边违停车辆🚗，壹佰一张有人做吗？"
        sale="五。折。出。苹.果。折.叠。屏"
        for text,rule in ((job,"piecework"),("有想拍挪车🚗电话的吗？工资一百一张","piecework"),
                          (sale,"phone_sale"),("買手機可以找我 1 8 pm 七。折","phone_sale")):
            self.assertEqual(detect({"text":text}),rule)
            self.assertEqual(detect({"caption":text}),rule)
            for extra in ({"forward_origin":{"type":"user"}},{"reply_to_message":{"message_id":1}},
                          {"entities":[{"type":"code","offset":0,"length":len(text)}]}):
                self.assertIsNone(detect({"text":text,**extra}),extra)
            for variant in ("举报"+text,"“"+text+"”","⚠"+text,"《"+text+"》",text+"靠谱吗？"):
                self.assertIsNone(detect({"text":variant}),variant)
        for text in ("半价出苹果","五折出小米","18pro只要6k","寻手机店合作",
                     "拍路边违停车辆一百一张","拍路边违停车辆有人做吗？","折叠屏只要半价？",
                     "我看见有人发五折出苹果折叠屏","发财还得靠这个"):
            self.assertIsNone(detect({"text":text}),text)

    def test_wholesale_phone_pitch_requires_a_complete_sale(self):
        from app import slow_flood, rotation, group_ads, similar_ads
        for text in (WHOLESALE, "📱６·折 出 水\u200b果機 全新正品 批發價", "七折出售全新苹果手机，厂家直销",
                     "原装苹果机半价出，一手货源", "5折卖全新iPhone 18 Pro，批发价", "正品全新水果机六折出售",
                     "六折出水果机", "全新正品，六折出水果手机", "半价出华为手机，正品全新"):
            with self.subTest(text=text):
                message={"text":text}
                self.assertEqual(detect(message),"phone_sale")
                self.assertEqual(detect({"caption":text}),"phone_sale")
                self.assertTrue(slow_flood.promotional(message))
                self.assertEqual(rotation.classify(message),("phone",2))
                self.assertEqual(group_ads.classify(message),("phone",2))
                self.assertTrue(similar_ads.first_signals(message))

    def test_phone_shop_discussion_and_fragments_do_not_trigger_cleanup(self):
        from app import slow_flood, rotation, group_ads, similar_ads
        for text in ("水果机", "苹果机", "批发价", "手机六折", "全新正品批发价", "水果机六折靠谱吗？",
                     "店里新机只要六折", "这个水果机是正品吗", "正品水果批发价", "六折出水果",
                     "华为手机的批发价多少钱", "求购全新水果机", "六折出水果机？", "请问"+WHOLESALE,
                     "举报："+WHOLESALE, "别信"+WHOLESALE, "“"+WHOLESALE+"”", "⚠"+WHOLESALE,
                     "有人发"+WHOLESALE+"是真的吗", "六折出水果机，正品全新批发价是骗局"):
            with self.subTest(text=text):
                message={"text":text}
                self.assertIsNone(detect(message))
                self.assertFalse(slow_flood.promotional(message))
                self.assertIsNone(rotation.classify(message))
                self.assertIsNone(group_ads.classify(message))
                self.assertIsNot(similar_ads.first_signals(message),True)
        for extra in ({"reply_to_message":{"message_id":12}},{"forward_origin":{"type":"user"}},
                      {"quote":{"text":"举报"}},{"media_group_id":"123"},
                      {"entities":[{"type":"code","offset":0,"length":len(WHOLESALE)}]},
                      {"entities":[{"type":"blockquote","offset":0,"length":len(WHOLESALE)}]}):
            self.assertIsNone(detect({"text":WHOLESALE,**extra}),extra)

    def test_job_pitch_order_and_question_boundaries(self):
        for text in (LATE_PITCH, ASK_PITCH, "有想拍挪車電話的嗎？待遇100/張",
                     "拍·违停，一张100元，手机清晰的来！", "有没有想拍违停的？每张给八十元"):
            self.assertEqual(detect({"text": text}), "piecework", text)
            self.assertEqual(detect({"caption": text}), "piecework", text)
        for text in (INCOME_PITCH, INCOME_PITCH.replace("简届", "简屇"),
                     "一天五万，保底三万，招几个兄弟，详情看我简介"):
            self.assertEqual(detect({"text": text}), "income_recruitment", text)
        for text in ("当前有空", "清纯甜美风", "主页展示着最新项目的情况。", "有想拍挪车电话的吗？",
                     "拍违停，一百一张，手机像素高的来就行哦？", "有想拍违停的吗？一百一张靠谱吗？",
                     "提前说一下，" + LATE_PITCH, "我看到" + ASK_PITCH, "曝光：" + INCOME_PITCH,
                     ASK_PITCH + "？", "拍违停，手机像素高的来", "一天5万，保底3万，看我简介",
                     "想招几个兄弟帮忙看我简介", "保底三万一天五万，来几个兄弟，看看这是骗局吗？"):
            self.assertIsNone(detect({"text": text}), text)
        for text in (LATE_PITCH, ASK_PITCH, INCOME_PITCH):
            for extra in ({"quote":{"text":"举报"}}, {"reply_to_message":{"message_id": 5}},
                          {"entities":[{"type":"code","offset":0,"length":2}]}):
                self.assertIsNone(detect({"text": text, **extra}))

    def test_piecework_requires_recruitment_task_and_pay_per_item(self):
        for text in (
            PIECEWORK,
            "不想靠上班掙錢的，來做拍違停，最低都是一百一張",
            "不想上班的来做，拍·违/停，每张至少１００元！",
            "想赚外快的，来拍违停，一张给八十块",
            "招募随手拍违停兼职，每单100元",
            "想赚钱的来拍违章，最低100一张，详情看我签名",
            "不想打工的，来做拍违停，最低100元/张",
            "来做拍违停，一张赚100元",
            "想赚外快的来拍违停，100/张",
            "招募随手拍违停，每拍一张 100",
            "招聘拍违停，一张100元 @example_hr",
            "不想靠上班挣\u200b钱的\n来做拍违停\n最低都是一百一张 #23",
        ):
            with self.subTest(text=text):
                self.assertEqual(detect({"text": text}), "piecework")
                self.assertEqual(detect({"caption": text}), "piecework")

    def test_piecework_excludes_discussion_and_fragments(self):
        for text in (
            "上班路上拍了违停，罚单一百一张", "不想靠上班挣钱的", "拍违停一百一张",
            "不想上班了，来拍照，最低一百一张", "拍违停上传到哪里？", "来做拍违停",
            "想赚钱的来做拍违停，罚款100元一张", "不想上班的来拍违停，一张照片有100辆车",
            "招募用手机拍违停，审核通过后一张给100元", "想赚外快的，拍违停，保底一百一张",
            "来了个拍违停的，一张100", "招聘拍违停，每张100像素", "100张违停照片",
            "靠上班挣钱也能买车，今天违停罚了100元", "不想上班挣钱的来做拍违停，最低100",
            "我朋友说" + PIECEWORK, "大家别信" + PIECEWORK, "“" + PIECEWORK + "”",
            PIECEWORK + "这是真的吗", PIECEWORK + "？", "有人发：" + PIECEWORK,
            "https://example.org/" + PIECEWORK, "/ask " + PIECEWORK,
            "来做拍违停\n\n一百一张", "来做拍违停，最低100张", "来做拍违停，一张不给钱",
        ):
            self.assertIsNone(detect({"text": text}), text)
        for extra in (
            {"reply_to_message": {"message_id": 12}}, {"quote": {"text": "诈骗"}},
            {"entities": [entity(PIECEWORK, PIECEWORK, "blockquote")]},
            {"entities": [entity(PIECEWORK, PIECEWORK, "code")]},
        ):
            self.assertIsNone(detect({"text": PIECEWORK, **extra}))
        self.assertIsNone(detect({"text": "来做拍违停", "from": {"first_name": "HR经理 看我签名 一百一张"},
                                  "reply_markup": {"inline_keyboard": [[{"text": "一百一张"}]]}}))

    def test_photo_rates_require_the_service_unit_price_and_direct_invitation(self):
        for text in ("拍照单张一百块起，来拍。","拍照一百块一张起，来拍就行。",
                     "拍照单张一百快起，来拍。","拍照一百快一张起，来拍就行。",
                     "拍·照，每张壹佰元起，欢迎预约","约拍100元一张起步，私聊预约"):
            self.assertEqual(detect({"text":text}),"piecework",text)
            self.assertEqual(detect({"caption":text}),"piecework",text)
            for extra in ({"quote":{"text":"举报"}},{"forward_origin":{"type":"channel"}},
                          {"reply_to_message":{"message_id":9}},{"reply_markup":{"inline_keyboard":[]}}):
                self.assertIsNone(detect({"text":text, **extra}),text)
        for text in ("我之前拍照一百块一张起，来拍过一次","拍照一百块一张起","拍照单张一百块起来拍？",
                     "拍照单张一百快起","快来拍照，每人一张","请问拍照一百快一张起是真的吗",
                     "照片拍得不好，重拍","有人发拍照单张一百块起，来拍","拍照单张1.00元起来拍",
                     "刚拍照一百块一张起，来拍就行吗","“拍照单张100元起，来拍”","拍照单张100元起\n来拍"):
            self.assertIsNone(detect({"text":text}),text)

    def test_video_pitch_requires_a_direct_hook_profit_and_video_task(self):
        for text in (
            VIDEO,
            "就能挣！看·这*·刷/斗/音",
            "就能赚，刷短视频，点我主页",
            "看·这·就能铮！·刷/斗/音",
            "看·这·就能挣！·刷/斗/音",
            "看这里就能赚钱，刷抖音",
            "看·这·就能铮！·涮/抖/音",
            "看這就能錚！唰/鬥/音",
            "看这就能zheng！shua dou yin",
            "👉 看\u200b這就能掙！刷／鬥／音",
            "刷抖音，看这就能赚",
            "看 这 就 能 zheng！刷/dou/音",
            "看这就能赚！刷/抖/yin #23",
            "刷短视频就能赚钱，点我头像",
            "刷抖音就能挣，看我简介",
            "看这就能争 · 刷/斗/音 358",
            "看这就能挣\n刷抖音",
        ):
            with self.subTest(text=text):
                self.assertEqual(detect({"text": text}), "video_earnings")
                self.assertEqual(detect({"caption": text}), "video_earnings")

    def test_video_pitch_excludes_discussion_quotes_and_non_visible_signals(self):
        for text in (
            "刷抖音",
            "唰/斗/音",
            "涮火锅",
            "刷斗音就能赚钱",
            "看这就能挣",
            "看我简介",
            "看这就能赚，刷牙",
            "你真的觉得刷抖音能赚钱吗",
            "我刷抖音看这就能学会",
            "看这就能挣脱，刷抖音",
            "看这就能挣？刷抖音",
            "“" + VIDEO + "”",
            VIDEO + "❓",
            VIDEO + "靠谱吗",
            "反诈提醒\n\n" + VIDEO,
            "举报：" + VIDEO,
            "别信" + VIDEO,
            "广告样本 " + VIDEO,
            "如何过滤" + VIDEO,
            VIDEO + "是假的",
            "https://example.org/" + VIDEO,
            "看这就能挣\n\n刷抖音",
            "看这就能挣。这里讨论 OpenWrt。刷抖音",
            "看这就能挣！刷斗音 20元",
        ):
            with self.subTest(text=text):
                self.assertIsNone(detect({"text": text}))
        for extra in (
            {"reply_to_message": {"message_id": 123}},
            {"quote": {"text": "广告"}},
            {"external_reply": {"message_id": 1}},
            *(
                {"entities": [entity(VIDEO, VIDEO, kind)]}
                for kind in ("code", "pre", "blockquote", "expandable_blockquote")
            ),
        ):
            self.assertIsNone(detect({"text": VIDEO, **extra}))
        self.assertIsNone(
            detect(
                {
                    "text": "看这就能赚",
                    "reply_markup": {"inline_keyboard": [[{"text": "刷抖音", "callback_data": "test"}]]},
                }
            )
        )
        self.assertIsNone(detect({"text": "大家好", "from": {"first_name": VIDEO}}))
        self.assertEqual(
            detect({"text": VIDEO, "message_thread_id": 9, "reply_to_message": {"message_id": 9}}),
            "video_earnings",
        )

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

    def test_wholesale_phone_with_ai_off_obeys_original_switches(self):
        self.assertFalse(self.bot.ai.repo.config(-1001)["enabled"])
        self.store.set(-1001,"anti_flood",False)
        for mid,mode in enumerate(("off","observe","enforce"),1):
            self.store.set(-1001,"promotion_mode",mode)
            self.group(WHOLESALE,mid=mid)
        self.group("举报："+WHOLESALE,mid=4)
        self.group(WHOLESALE,mid=5,uid=1)
        self.store.set(-1001,"spam_guard_enabled",False)
        self.group(WHOLESALE,mid=6)
        self.assertEqual(self.deletes(),[3])

    def test_direct_card_and_disguised_daily_offer_follow_spam_switches(self):
        card={"first_name":"某客服 注册送38u彩金","phone_number":"+10000000000"}
        for mid,mode in enumerate(("off","observe","enforce"),1):
            self.store.set(-1001,"promotion_mode",mode)
            self.group("",mid=mid,contact=card)
            self.group("洗米丨天10000",mid=mid+10)
        self.group("",mid=4,contact=card,uid=1)
        self.group("",mid=5,contact={**card,"first_name":"普通联系人"})
        self.assertEqual(self.deletes(),[3,13])

    def test_invoice_first_post_observe_enforce_and_localized_reason(self):
        self.store.set(-1001, "promotion_mode", "observe")
        self.group(INVOICES[0])
        self.assertFalse(self.deletes())
        self.store.set(-1001, "promotion_mode", "enforce")
        self.group(INVOICES[2],mid=2)
        self.group(INVOICES[3],mid=3,uid=1)
        self.group("请问代开增值税专用发票需要哪些材料？",mid=4,uid=7)
        self.assertEqual(self.deletes(),[2])
        self.assertEqual(self.store.audit_page(-1001)[0][0]["rule_key"],"代开发票推广")
        self.store.set_ui_language(1,"en")
        self.click("v:-1001:promotion")
        self.assertIn("Invoice service promotion", self.page()["text"])

    def test_piecework_first_post_respects_settings_and_audit(self):
        self.group(PIECEWORK)
        self.store.set(-1001, "promotion_mode", "observe")
        self.group(PIECEWORK, mid=2)
        self.store.set(-1001, "promotion_mode", "enforce")
        self.group(PIECEWORK, mid=3, uid=1)
        self.group(PIECEWORK, mid=4, uid=4)
        self.assertEqual(self.deletes(), [4])
        rows = self.store.audit_page(-1001)[0]
        self.assertEqual({(r["rule_key"], r["outcome"]) for r in rows},
                         {("按件计酬招揽", "observed"), ("按件计酬招揽", "deleted")})

    def test_slow_video_pitch_is_removed_on_first_post_and_after_long_gaps(self):
        self.store.set(-1001, "promotion_mode", "enforce")
        self.store.set(-1001, "cross_flood_mode", "enforce")
        self.store.set(-1001, "cross_ad_enabled", True)
        start = int(time.time()) - 161 * 60
        for mid, minutes in enumerate((0, 42, 83, 122, 161), 1):
            stamp = start + minutes * 60
            with patch("time.time", return_value=stamp), patch("time.monotonic", return_value=stamp):
                self.group(VIDEO, mid, uid=2 if mid <= 3 else mid, date=stamp)
                self.assertEqual(self.deletes(), list(range(1, mid + 1)))
        self.assertFalse(any(m in ("restrictChatMember", "banChatMember") for m, _ in self.api.calls))
        records = self.store.audit_page(-1001)[0]
        self.assertEqual(len(records), 5)
        self.assertEqual({(r["rule_key"], r["outcome"]) for r in records}, {("刷视频赚钱引流", "deleted")})

    def test_video_settings_audit_and_text_preview(self):
        self.group(VIDEO)
        self.store.set(-1001, "promotion_mode", "observe")
        self.group(VIDEO, mid=2)
        event = self.store.audit_page(-1001)[0][0]
        self.assertEqual((event["outcome"], event["rule_key"]), ("observed", "刷视频赚钱引流"))
        self.store.set(-1001, "promotion_mode", "enforce")
        self.click("ad:-1001:begin:spam_test")
        self.bot.handle_update(
            {
                "message": {
                    "message_id": 10,
                    "text": VIDEO,
                    "from": {"id": 1},
                    "chat": {"id": 1, "type": "private"},
                }
            }
        )
        self.assertIn("刷视频赚钱引流", self.page()["text"])
        self.assertFalse(self.deletes())
        self.group(VIDEO, mid=3, uid=1)
        self.store.set(-1001, "observe_only", True)
        self.group(VIDEO, mid=4)
        self.store.set(-1001, "observe_only", False)
        self.group(VIDEO, mid=5, edit=True)
        self.group(VIDEO, mid=5, edit=True)
        self.assertEqual(self.deletes(), [5])

    def test_video_pitch_label_in_guide_and_localized_audit(self):
        self.store.set_ui_language(1, "en")
        self.store.set(-1001, "promotion_mode", "observe")
        self.group(VIDEO)
        for page in ("v:-1001:promotion", "fh:-1001:promotion"):
            self.click(page)
            self.assertIn("video earnings pitches", self.page()["text"])
        self.click("v:-1001:audit")
        self.assertIn("Earn money by watching videos", self.page()["text"])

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
