"""Read-only, local feature guides. Callback callers retain their existing auth checks."""
from urllib.parse import quote

from .i18n import msg as _ui
from .flood_ui import cleanup_label, CLEANUP_HINT, match_hint, scope_details, safety_summary, template_summary, trigger_summary
from . import promotion
from .flood_ui import SLOW_HINT, slow_summary
from .flood_ui import ROTATION_HINT, ROTATION_HELP, rotation_summary, GROUPAD_HINT, GROUPAD_HELP, GROUPAD_AI, GROUPAD_MEDIA, video_summary


DOCS_URL = "https://slobys.github.io/telegram-group-manager/"

# Telegram messages use short paragraphs instead of Markdown tables. Numbers
# are formatted from the selected group's settings, never from another group.
GUIDES = {
    "spam": (_ui("""📖 智能反垃圾 · 功能说明

• 智能反垃圾：检查正文和图片说明中的批量显式@与隐藏提及，不是所有防护的总开关，也不使用大模型理解广告。
• 链接拦截：检查普通、隐藏和按钮链接；同时开启智能反垃圾后，增强识别 t[.]me、hxxps:// 等伪装网址。域名白名单仍有效。
• 禁止转发：检查Telegram转发来源，不包含复制粘贴或截图重发。
• 拆字识别：增强已有包含词，例如刷·单·返·佣；拼音和同音另到中文变体识别设置。
• 自动禁言：同一成员10分钟内累计成功删帖达到门槛后尝试禁言。不是必须连续发违规，中间正常聊天不清零。
• 仅观察内容过滤：只记录，不删帖或执行对应自动处罚；不暂停新人验证和手动管理。
• 外部频道发言：可拦截外部频道代发，保留本群匿名管理员和关联频道自动转发。

当前参数示例：一条消息超过{mention_limit}次提及，从第{mention_trigger}次触发；自动禁言开启时，累计{auto_mute_after}次实际删帖后尝试禁言{auto_mute_minutes}分钟。

只开智能反垃圾、其余防护全关时，主要检查超量提及，不会仅凭推广文案、普通链接或转发自动判为广告。违禁词、防刷屏、图片防刷和OCR需要各自设置。"""), "moderation/anti-spam.html"),
    "links": (_ui("""📖 链接管理 · 功能说明

• 开启后检查正文、图片说明、文字背后的隐藏链接及按钮网址。
• 白名单中的精确域名及真实子域名放行；example.com允许help.example.com，不允许evil-example.com。
• 配合智能反垃圾，才增强检测t[.]me、hxxps://等部分伪装写法。
• 不自动展开所有短链接，不判断每个落地网站是否安全。

这里与智能反垃圾页的“链接拦截”共用同一个开关。只开链接拦截也可工作，不会自动开启违禁词或禁止转发。全局观察开启时只记录；实际删除需要删除消息权限，管理员豁免。"""), "moderation/anti-spam.html#能检查什么"),
    "forward": (_ui("""📖 禁止转发 · 功能说明

开启后拦截带Telegram转发来源的消息。复制粘贴文字、截图后重发，不能仅凭本项判断为转发。

• 本项与智能反垃圾页的“禁止转发”共用开关，不要求智能反垃圾主开关开启。
• 链接、关键词仍按各自规则检查，不会随着本项一起开启。
• 关联频道自动转发、本群匿名管理员保留；外部频道身份另用“拦截外部频道发言”。
• 全局观察开启时只记录；删除需要对应权限，管理员豁免。

例如成员转发一条带来源的普通文字，可命中；把同一文字复制后发送，不会因本项命中。"""), "moderation/anti-spam.html#转发和频道身份"),
    "domains": (_ui("""📖 域名白名单 · 功能说明

让指定域名的链接通过链接拦截；支持精确域名及真实子域名。例如example.com允许help.example.com，不允许evil-example.com或example.com.evil.org。

• 批量添加：每批最多80个域名，先预览确认再保存；可粘贴网址，保存时提取域名，不按网址路径放行。
• 删除：点击条目，核对并确认后移出白名单；不会自动删除已经发送的链接。
• 白名单只豁免链接规则，不豁免违禁词、转发或刷屏。

链接拦截关闭时，白名单本身不拦截任何内容。智能反垃圾识别的伪装链接也遵守白名单；不自动展开所有短网址或证明网站安全。"""), "moderation/anti-spam.html#域名白名单"),
    "photo": (_ui("""📖 图片防刷 · 功能说明

检查同一成员短时间重复发送同一Telegram照片。当前参数：{repeat_photo_window}秒内达到{repeat_photo_limit}次，从第{repeat_photo_limit}次触发。

• 独立开关：不依赖防刷屏或智能反垃圾主开关。
• 按照片标识比较，不检查广告文字；裁剪、重新编码或换一张相似图片可能避开。
• 默认只删除当前触发图片，不回删此前图片，不跟随防刷屏惩罚；另开全局累计禁言时，符合累计条件仍可能禁言。

与媒体连发不同：媒体连发合计各种媒体次数，不要求内容相同。要识别图片内文字需另设OCR。全局观察优先，管理员豁免，删除需对应权限。"""), "moderation/anti-flood.html#图片与相册"),
    "ocr": (_ui("""📖 图片OCR · 功能说明

识别Telegram照片中的部分文字，再检查已启用的关键词，不理解广告意图、不识别二维码，不扫描文件图片或视频画面。

• 服务器引擎：先在SSH运行gg ocr启用；仅切换群模式不能安装引擎。
• 关闭：不扫描本群，不影响图片说明、媒体频率和重复图片检测。
• 仅审核：符合条件时记录，可发管理日志，不自动删除。
• 自动删除：需引擎、违禁词总开关及对应基础词同时有效；命中词至少4字符，可信度达标，且不受观察模式或例外保护。

当前最低可信度{ocr_confidence}，是文字识别质量门槛，不是广告概率。新增上下文缩写和同音增强不参与OCR自动删除。

OCR删除不追加违禁词/防刷屏的禁言、踢出、封禁，也不计全局累计禁言。图片说明命中文字规则时另按文字处理。先仅审核并用真实图片测试，确认适合后再自动删除。"""), "moderation/ocr.html"),
    "flood": (_ui("""📖 防刷屏 · 功能说明

• 主开关：检查同一成员短时消息过多及重复文字。
• 媒体连发：另开后合计图片、视频、贴纸、文件、语音等发送次数，需要主开关同时开启。
• 相册按一条计数：同一相册在消息与媒体频率中算一组，说明文字仍检查。
• 跨账号重复：另行设置模式，检查多人同内容，需要主开关开启。
• 图片防刷：独立开关，关闭防刷屏主开关后仍可生效。

按当前参数：同一成员{flood_window}秒内超过{flood_limit}条，从第{flood_trigger}条触发；{repeat_window}秒内相同文字达到{repeat_limit}次触发。

只开主开关会检查个人频率和重复文字，不自动开启媒体、图片或跨账号规则。个人规则默认只删触发消息，不回删此前正常聊天；处罚在“惩罚”设置，全局观察优先。"""), "moderation/anti-flood.html"),
    "floodrepeat": (_ui("""📖 重复消息判断 · 功能说明

按同群同账号的完整规范化文字比较，正文和媒体说明可参与，不只比较开头。不同账号不会在这里合计。

当前参数：{repeat_window}秒内相同文字达到{repeat_limit}次，第{repeat_limit}次即触发；需要防刷屏主开关开启。

编辑不增加次数，同一消息重复投递在窗口内去重。窗口按最近一段时间滚动计算，不按整分钟清零。

默认只删除当前触发消息，再按防刷屏惩罚处理；多人发送相同广告应另开跨账号重复检测。全局观察开启时只记录。"""), "moderation/anti-flood.html#个人规则参数"),
    "floodmedia": (_ui("""📖 媒体连发 · 功能说明

合计同一成员发送的照片、视频、动图、贴纸、文件、语音、音频和视频留言，不要求内容相同。纯文字不计媒体次数，中间穿插文字也不清空窗口。

当前参数：{media_flood_window}秒内超过{media_flood_limit}条，从第{media_trigger}条触发。媒体连发与防刷屏主开关必须同时开启。

开启“相册按一条计数”后，同一相册在频率统计中算一组；每条说明仍检查关键词和文字重复。

默认只删除触发消息，不因媒体连发回删此前媒体；成员处罚跟随防刷屏惩罚。全局观察优先，删除失败不追加处罚。"""), "moderation/anti-flood.html#图片与相册"),
    "crossflood": (_ui("同群同话题内，每项的人数和条数都要达标。仅观察只记录。自动清理先删触发消息，成功后再清理窗口内的匹配副本。重启或改设置后重新计数。"),
                   "cross-account-flood.html"),
    "penalties": (_ui("""📖 防刷屏惩罚 · 功能说明

触发消息成功删除后，再执行选中的成员处罚：
• 仅撤回消息，不处罚：不追加成员处罚，本次刷屏不计全局累计禁言。
• 警告：累加本群警告，达到{warn_limit}次后尝试禁言{flood_mute_minutes}分钟；成功才清零，失败保留。
• 禁言：限制目标成员{flood_mute_minutes}分钟。
• 踢出：移出，允许重新加入。
• 踢出＋封禁：阻止重进，到期或解封后才能加入；0分钟表示永久。

适用于个人频率、重复文字、媒体连发和跨账号重复，不控制违禁词、链接或独立图片防刷。选择处罚不会自动启用检测。

删除失败不追加处罚；全局观察只记录。成员处罚需要超级群及对应权限。警告与手动警告共用计数；明确刷屏处罚不重复叠加全局累计。超级群封禁还会撤销该成员其他历史消息。"""), "moderation/penalties.html"),
    "durations": (_ui("""📖 禁言与封禁时长 · 功能说明

禁言限制发言；封禁阻止重新加入。先在防刷屏惩罚中选中对应方式，再设置其时长。

• 预设有10分钟、1小时、1天、7天、30天和365天。
• 自定义1–525600分钟；封禁可设0表示永久，禁言不能用0表示永久。
• 当前防刷屏禁言：{flood_mute_minutes}分钟；封禁：{flood_ban_minutes}分钟（0为永久）。

改变设置只影响今后的处罚，不重算已经执行的限制。预览十分钟有效只限制本次确认按钮，不是功能十分钟后失效。封禁可能撤销成员其他历史消息；只想限制发言可选择禁言。"""), "moderation/penalties.html#设置时长"),
    "notices": (_ui("""📖 删除提醒 · 功能说明

成功删帖后，可发送一条简短原因提示，并在所选秒数后尽量撤回；不显示成员身份。默认关闭，适合静默管理。

• 10/30/60秒是提醒消息的保留时间，不是禁言时间或检测窗口。
• 提醒按群限频，约30秒内不重复发送；删除失败不发送成功提醒。
• 违禁词提醒与防刷屏提醒分别设置，不控制防护本身是否开启。
• 全局观察不实际删帖，因此不产生对应删帖成功提醒。

例如设为10秒，成功删除违规消息后出现短提示，约10秒后尝试撤回；原违规消息不会因此恢复。"""), "moderation/penalties.html"),
    "words": (_ui("""📖 违禁词 · 功能说明

检查正文、图片说明及可见按钮文字，管理员豁免。

• 总开关：控制自定义词、已开启分类和中文变体；关闭保留配置，OCR也依赖它。
• 自定义词：添加本群规则，可选包含、整词或整句。
• 分类词库：按类别启用内置词，更新不会自动开启。
• 中文变体：扩展基础包含词的拆字、繁简、拼音与部分同音写法，不凭空增加规则。
• 精确例外：放行某条规则对指定完整正常文本的命中，不豁免其他规则。
• 文字测试：查看命中，不删帖、不禁言，不模拟刷屏次数。

只开总开关、没有自定义词也没启用分类时，不会凭空命中广告。关键词处罚独立于防刷屏；全局观察优先，真实删除需要权限。"""), "moderation/keywords.html"),
    "wordmodes": (_ui("""📖 关键词匹配方式 · 功能说明

• 包含：出现该词即命中。刷单也会命中“警惕刷单骗局”，不理解引用意图。
• 整词：两侧不能紧邻字母、数字、下划线或汉字。ad命中ad!，不命中bad或汉ad字；不做中文分词。
• 整句：整段规范化文字与规则相同。联系客服不命中“请联系客服”。

均统一大小写、全半角与零宽字符。中文变体和拆字只扩展包含模式，不放宽整词、整句。

修改或删除需按预览确认。搜索只筛选已保存词，不会添加新词。合法引用可改整句、添加精确例外，或排除过宽泛内置词；同名自定义规则需单独处理。"""), "moderation/keywords.html#包含整词整句有什么区别"),
    "wordpacks": (_ui("""📖 分类词库 · 功能说明

按类型启用项目内置词条，13类均默认关闭，更新不会自动开启。

• 关闭：该分类不参与匹配。
• 仅观察：记录词条与分类，不执行该分类处罚。
• 执行处罚：按违禁词处罚处理，仍受总开关和全局观察约束。
• 排除内置词：只影响本群内置词，同名自定义词仍有效。

例如只开启虚假投资分类，其他分类不会一起开启；分类处罚但全局观察开启，仍只记录。基础分类仅观察时，变体不能把它升级为处罚。

两字短词及宽泛扩展词更容易误伤，应先观察正常聊天，再选择分类和排除词。一个分类观察不豁免其他链接、刷屏或可处罚关键词。"""), "moderation/word-packs.html"),
    "variants": (_ui("""📖 中文变体识别 · 功能说明

只增强已启用的包含规则，六项默认关闭：
• 繁简字形：刷單→刷单。
• 定向同音/拼音：唰单、shuadan等维护的指定别名。
• 短词拆字：刷⭐单，识别有限间隔，不跨换行或按钮。
• 拼音＋中文：shua单返yong，支持多音字完整读音，保留原汉字。
• 拼音缩写：sdfy、刷d返y，需要附近独立招揽提示；纯缩写至少对应四个汉字，短词需保留原字及专用提示。
• 同音增强：刷单返拥，需要足够原字、有限替换及附近招揽提示，不泛化任意同音字。

基础分类或组合所需变体任一观察，该组合只观察；全局观察优先。整词、整句保持精度，没基础词时只开增强也无效。

新增缩写与同音增强保护部分代码、技术缩写及反诈引用，不参与OCR自动删除，仍可能漏判或误判。先测试正常聊天，再开启处罚。"""), "moderation/variants.html"),
    "imports": (_ui("""📖 词库导入导出与例外 · 功能说明

• 导入：UTF-8文件，每行一词，或JSONL保留匹配方式；单文件最多1 MiB，可分批追加。整批预览确认后保存，错误行拒绝整批，已有同名规则保留，不覆盖模式。
• 导出：分段下载自定义词、标签和匹配方式；不包含分类开关、排除词或精确例外，不是完整配置备份。
• 精确例外：原关键词＋完整允许文本，例如“刷单 | 警惕刷单骗局”。只豁免这个规则对这段完整文字的命中。

导入不会自动开启过滤或修改处罚。要完整迁移群设置、积分和订单，请备份数据库；变体例外仍填写原关键词与实际发送的原文。"""), "moderation/import-export.html"),
    "wordpenalty": (_ui("""📖 违禁词处罚 · 功能说明

• 仅删除：删除命中的消息；若另开全局累计禁言，符合累计条件时仍可能禁言。
• 删除并禁言：成功删除后，尝试按本群违禁词时长限制发送者。
• 当前时长：{word_mute_minutes}分钟，可调5–1440分钟。

本项只控制关键词违规，不跟随防刷屏的警告、踢出或封禁。已经执行关键词禁言时，不再重复追加全局累计禁言。

只选处罚不会开启词库。需要总开关、基础词和对应处罚模式有效，且全局观察关闭；管理员豁免。禁言需超级群与限制成员权限，删除失败不追加成员处罚。"""), "moderation/keywords.html#处罚和提醒"),
    "verify": (_ui("""📖 新人验证 · 功能说明

开启后，新加入的普通成员先被限制发言，答对本人的题目后解除本次验证限制；不重新验证全部老成员。

当前参数：验证时限{verify_timeout}秒，最多答错{verify_attempt_limit}次。答错次数用完后保持受限，不能继续猜；到截止时间移出，允许重新加入，不永久封禁。

需要超级群与限制成员权限。题目独立于欢迎语限频；内容过滤“仅观察”不会暂停验证。验证未完成时不能签到、兑换或报名抽奖。

只开本项即可要求新人答题，不要求智能反垃圾或集中入群防护；验证通过后发广告，仍需内容规则检查。"""), "members/verification.html"),
    "raid": (_ui("""📖 集中入群防护 · 功能说明

短时大量不同普通成员入群后，暂时对触发者与后续新人要求答题，不追溯此前成员。

当前门槛：{raid_window}秒达到{raid_join_limit}人，从第{raid_join_limit}个符合条件的新人起触发，保护{raid_duration}分钟。管理员、机器人、已有个人限制者不计，重复事件不重复计人。

• 自动检测：人数达到门槛时开始保护。
• 立即开始保护：无需等人数，确认后手动开始。
• 停止额外保护：停止对后续新人的额外要求。

保护时长不是每人的答题时间，题目使用新人验证参数。关闭自动检测不取消已有保护；到期或停止后，已发题的成员仍需验证。

常规验证关闭时，平时不要求答题，仅保护期间要求；常规验证开启时，保护结束后仍验证。全局观察不暂停本项。"""), "members/raid.html"),
    "members": (_ui("""📖 新成员昵称限制 · 功能说明

入群阶段检查普通新人的昵称长度，超过上限时临时限制发言30分钟；不持续检查老成员改名，不检查昵称诈骗关键词。

当前上限{name_length_limit}个字符，超过才触发；复杂表情可能占多个字符，不等于屏幕字块数。

默认关闭，需要超级群及限制成员权限，管理员豁免。若本次需要常规或集中入群验证，优先走验证流程，不叠加昵称限制。

只开昵称限制不会清理消息广告。内容过滤“仅观察”不暂停本项，开启前可用测试账号检查正常长昵称。"""), "members/management.html#超长昵称限制"),
    "bots": (_ui("""📖 机器人防护 · 功能说明

开启后清退新加入的其他机器人，本机器人受保护。只处理新的入群事件，不扫描或批量清理已经在群里的机器人。

需要超级群和相应管理权限。内容过滤“仅观察”不会暂停本项；这里也不是关键词或普通成员防护的总开关。

例如开关开启后有人邀请新的第三方机器人，会尝试清退；之前已在群中的机器人应由管理员另行检查。"""), "members/management.html#其他机器人入群"),
    "manage": (_ui("""📖 成员管理 · 功能说明

选择操作，输入数字用户ID，核对目标与群组，再确认；@用户名不能代替数字ID。

• 警告/清除警告：本群计数；达到{warn_limit}次后尝试禁言60分钟。与防刷屏警告共用计数，但两者达到门槛后的时长不同。
• 禁言/解禁言：限制或解除发言限制，不等于解除入群封禁。
• 移出：允许重进；当前手动流程先封禁再解封，可能撤销超级群历史消息。解封失败需手动解除封禁。
• 封禁/解封：阻止或允许重进；解封不自动把人拉回群。

管理员和本机器人受保护，每次重新核验身份和权限。全局内容观察不暂停手动管理。防刷屏“踢出”使用不同流程，不能混用历史消息范围。"""), "members/management.html#手动管理成员"),
    "welcome": (_ui("""📖 欢迎消息与群规 · 功能说明

• 欢迎开关：新人加入时发送欢迎内容；关闭不删除群规、不关闭验证。
• 编辑欢迎语：{{name}}替换新人名字，最多1500字。
• 编辑群规：成员通过/rules或成员菜单阅读；不会自动把群规文字转成关键词或处罚条件。
• 欢迎限频：最近60秒最多{welcome_limit}条，超出直接略过，不排队补发。

只开欢迎语会发送问候，不会要求新人答题。验证题独立于欢迎额度；欢迎被限频不跳过验证。自定义欢迎语与群规保持原文，不随界面语言自动翻译。"""), "operations/welcome.html"),
    "replies": (_ui("""📖 自动回复 · 功能说明

普通成员文字正文包含任一配置关键词时，发送保存的答案；没有需要另开的总开关。

• 每条规则1–8个词，每词2–50字符，包含匹配，不继承违禁词的拼音、同音或整句模式。
• 可回复文字、图片、视频、动图、文件，附最多3个HTTPS跳转按钮，不生成新内容。
• 每人每条规则60秒冷却，全群最近60秒最多{reply_group_limit}次；超出略过，不排队补发，同条消息最多回复一条规则。

例如“帮助,教程”可匹配“哪里有教程”；同人30秒后再次触发该规则会略过。管理员消息、图片说明和/命令不走普通文字触发，先被内容防护命中的消息也不继续回复。"""), "operations/replies.html"),
    "schedules": (_ui("""📖 定时公告 · 功能说明

• 单次：未来指定日期发一次，最多未来一年。
• 每日：每天指定时间发送，如09:00。
• 每周：指定星期与时间发送，如每周一19:30。
• 暂停/恢复：保留配置，停止或重新启用；恢复按规则计算下次时间。
• 删除：停止今后发送，不撤回已经发出的公告。

使用页面显示的机器人时区，默认北京时间；每群最多20条任务。今天10:00创建每日09:00，首次是明天09:00。

不依赖欢迎语或智能反垃圾，全局观察不暂停公告。离线超过原计划6小时会跳过过期发送；创建者确定失去管理身份会暂停。发送可能延迟，极少数异常可能重复；自定义正文不自动翻译。"""), "operations/schedules.html"),
    "stats": (_ui("""📖 今日与近7天统计 · 功能说明

查看本群已记录的消息、删除、入群和处罚数量；近7天包含今天，各群独立。

• 从机器人实际收到的事件开始累计，不读取安装前群历史。
• 消息计数不等于活跃排行有效文字数，也不是独立访客或实时在线人数。
• 单条删除成功与批量清理已提交分别记录，批量接口成功不证明每个ID逐条删掉。

查询不会改变规则，不要求智能反垃圾开启。需要看具体原因与失败详情时打开防护记录；需要积分排名时打开积分签到排行。"""), "operations/statistics.html"),
    "activity": (_ui("""📖 活跃排行 · 功能说明

按最近7天记录的未被拦截文字或媒体说明消息数排序，仅保存日期、用户ID和消息数，不保存聊天正文。

命令、机器人消息等不按普通文字活跃统计；不是积分排行榜、独立人数或安装前历史统计。各群独立，历史明细最多保留30天。

查看排行不会启用积分奖励，也不会给发言自动加分。显示数字用户ID时，可结合群成员身份核对。"""), "operations/statistics.html#今日近7天和活跃排行"),
    "overview": (_ui("""📖 规则总览 · 功能说明

查看当前群已保存的开关和参数，适合更新后检查沿用的配置。这里只读取，不一键开启推荐规则。

智能反垃圾不是全部防护总开关；违禁词、个人刷屏、跨账号、图片、OCR和入群验证有各自条件。

开关开启也可能因全局观察、缺少权限或未启用基础词而不执行。先看总览，再到对应功能页调整；实际命中与处理结果以防护记录为准。不同群的设置不会自动同步。"""), "guide/features.html#先看开关之间的关系"),
    "audit": (_ui("""📖 防护记录 · 功能说明

核对命中原因、消息/成员ID、词条、分类、识别类型和执行结果：
• 观察：命中，只记录，没执行该项删除或处罚。
• 已删除：单条删除接口成功。
• 批量清理已提交：接口接受请求，不代表逐条确认删除。
• 失败：检查权限、网络与目标状态；成员处罚结果与删帖分开记录。
• 已复核：仅标记管理员看过，不恢复消息、不撤销处罚、不自动修改规则。

记录保留30天，每群最多1000条，只存元数据，不存原文或图片。不能从记录恢复已删消息；发现误伤后需另行调整例外、白名单或阈值。"""), "operations/statistics.html#防护记录"),
    "logs": (_ui("""📖 管理日志 · 功能说明

将管理事件、部分自动处理及OCR审核信息发到独立日志群或频道，便于管理员查看。

先把机器人加入日志目标并授予相应权限，管理员本人也需有该目标管理身份。获取负数群ID，回原群设置；不能把原群自己设为目标。

输入0或/setlog off关闭发送，不关闭本地防护记录，也不暂停群防护。是否实际收到还取决于对应功能模式、发送权限和网络。日志群不是公开文档站或网页看板。"""), "operations/statistics.html#独立管理日志群"),
    "permissions": (_ui("""📖 权限检查 · 功能说明

查看群类型、机器人管理身份、删除消息与限制成员权限，以及OCR引擎状态；只查看，不自动授权。

• 删除广告：机器人需删除消息权限。
• 禁言、新人验证、集中入群：需要超级群和限制成员权限等对应条件。
• 欢迎语、自动回复、公告：需发送相应文字/媒体权限。

缺少权限请到Telegram群管理界面授予后重新检查。查询失败不等于已授权，功能开关开启也不代表可以执行。管理员豁免自动内容过滤，测试实际删帖请用普通测试账号。"""), "guide/permissions.html"),
    "points": (_ui("""📖 签到积分 · 功能说明

积分按群和成员独立保存，默认关闭；开启可签到，也允许转赠与商城兑换，不自动按发言次数加分。

当前基础奖励{checkin_award}分。连续第2天额外1分、第3天额外2分，最多额外6分；断签重算。每日按机器人时区计算自然日，不要求隔24小时，同天重复不再加分。

管理员可单次加减最多10000分，不能扣成负数。转赠需回复同群成员发送/transfer 数量，5分钟内本人确认后才扣分。

关闭保留余额与订单，管理员仍可调分或处理订单。开启不会自动上架奖励或创建抽奖；免费抽奖不依赖积分，奖励无现金提现。"""), "community/points.html"),
    "shop": (_ui("""📖 积分商城 · 功能说明

• 上架：设置名称、积分价、库存及人工领取说明，不自动发奖；每群最多30个上架奖励。
• 兑换：积分开启、余额足够且有库存时，成员确认后扣分、减1份库存，生成待核销订单。库存0是售罄，不是无限。
• 核销：确认已人工发放，只改状态，不再扣分。
• 退款：仅未核销订单，退回原扣积分并恢复1份库存，不能重复退款。
• 下架：停止新兑换，已有订单仍需处理。

例如余额100、单价30，确认后余额70；待核销时退款恢复100。只查看或预览不扣分，群内/buy 编号则直接兑换。

只上架但未开积分不能兑换。没有现金支付或自动发货，完整数据需数据库备份。"""), "community/shop.html"),
    "orders": (_ui("""📖 商城订单 · 功能说明

• 待核销：成员已扣积分与库存，等待管理员人工发放。
• 核销：标记人工发放完成，不自动发奖、不再扣积分。
• 退款：只处理未核销订单，退回积分并恢复1份库存。

管理员页面查看最近40笔待处理订单，处理前核对订单号、成员及奖励。已核销或已退款不能重复处理；下架商品不自动撤销订单。

关闭积分后仍可核销或退款原订单；成员私聊只能查看本人最近20笔订单，不能代替管理员处理。"""), "community/shop.html#管理员核销和退款"),
    "raffle": (_ui("""📖 免费抽奖 · 功能说明

• 创建：开放本群报名，每群同一时间仅一个开放活动，不自动报名所有人。
• 报名：当前已验证成员一人一份，重复点击不增加机会，不扣积分。
• 开奖：管理员确认后，从有效报名中随机选1名，保存结果并尝试发公告。
• 取消：结束当前活动，不产生中奖者。
• 历史：查看保存的结果，不重新开奖。

不要求积分或商城开启，没有定时自动开奖，奖励需管理员兑现。开奖前复核在群与验证状态，没有参与者不能开奖；公告发送失败时结果仍保存，先查历史再判断是否完成。"""), "community/raffle.html"),
    "language": (_ui("""📖 界面语言 · 功能说明

目前支持中文、English及法语、德语、西班牙语、俄语等共26种界面语言，两类设置分别保存：
• 个人语言：改变本人私聊管理页、成员服务和系统按钮，不改变其他人。
• 群内提示语言：改变选中群的系统提示、验证和命令回复，需该群管理员权限。

在群控制面板点击“语言 / Language”，选择后立即切换并返回当前群面板；“单独设置群内提示语言”另行修改群内提示。

例如个人English、群中文时，你的私聊按钮英文，群里验证仍中文。自定义欢迎语、群规、公告、自动回复、奖励、关键词和昵称保留原文，不自动翻译。

切换不改变防护规则、积分或时区；不是语音识别、群聊翻译。重启后保留，命令名称不变；服务器gg菜单与在线文档仍为中文。"""), "guide/languages.html"),
    "help": (_ui("""📖 命令指南 · 功能说明

查询本项目已实现的群内命令，查看用法不会执行命令。多数管理操作也可在私聊选择群组后按按钮完成。

普通成员使用/menu进入成员服务；管理员使用/panel或私聊/start配置群组。群设置、余额、订单和活动分别按群保存。

成员管理需要数字ID和权限核验；部分命令会直接操作，例如/buy直接扣分兑换。需要先预览确认时，优先使用对应按钮。

每个功能页的“功能说明”可查看用途、触发条件和开关关系，在线详细文档提供完整步骤。"""), "commands.html"),
    "membermenu": (_ui("""📖 成员服务 · 功能说明

• 签到：管理员开启积分后，每自然日领取一次本群积分。
• 积分/排行：查看本群余额与积分排名，不是聊天活跃排行。
• 商城：看奖励、预览后确认兑换；需积分开启、余额和库存足够。
• 订单：查看本人最近20笔兑换记录与状态。
• 抽奖：查看活动后另点报名，免费，不要求积分开启。
• 群规/我的ID：查看本群规则和数字ID。

每次点击核验在群和验证状态；不同群余额、订单及报名独立。这里不会代替管理员开启积分、上架奖励或创建活动。转赠在群内回复对方/transfer 数量，再本人确认。"""), "community/menu.html"),
    "memberpoints": (_ui("""📖 我的签到与积分 · 功能说明

管理员开启积分后，每自然日可签到一次，当前基础奖励{checkin_award}分，连续签到最多额外6分；当天重复点击不再加分，断签后重算连续天数。

积分和排名只属于当前群，不按聊天次数自动奖励；关闭积分保留余额，私聊仍可查询。奖励可用于本群管理员上架的虚拟项目，没有现金提现。

转赠请在群里回复接收者消息发送/transfer 数量，单次最多1000分。只有发起者能确认，5分钟内有效，确认前不扣分；不能给自己、机器人或其他群的人转赠。

阅读说明不会替你签到、转赠或扣分；返回积分页面只查询余额。"""), "community/points.html"),
    "membershop": (_ui("""📖 成员商城与订单 · 功能说明

选择奖励先看价格、说明和扣分预览，点击“确认扣分兑换”才扣积分、减库存并生成待核销订单；预览5分钟有效，过期或库存变化需重新查看。

例如余额100分、单价30分，确认后余额70分；等待管理员人工发奖，核销不再扣分。待核销时管理员退款可恢复原扣积分，已核销订单不能重复退款。

库存0表示售罄；管理员未开积分、余额不足、奖励下架时不能兑换。订单页仅显示本人最近20笔，不自动发货。群内/buy编号直接兑换；需要确认请使用按钮。

阅读说明不会下单或扣分，返回商城后重新选择奖励。"""), "community/shop.html"),
    "memberraffle": (_ui("""📖 成员免费抽奖 · 功能说明

先查看当前活动，再点击免费报名才算参与；重复报名仍只有一份机会，不扣积分，不要求积分功能开启。

需要仍在本群且完成新人验证；离群会移除开放活动中的报名，开奖前也会复核。管理员手动随机选1名获胜者并兑现奖励，不是定时自动开奖或自动发奖。

没有活动时请联系管理员创建。阅读说明或返回活动只查看，不替你报名；查看活动也不代表已经报名。"""), "community/raffle.html"),
    "memberrules": (_ui("""📖 群规 · 功能说明

展示管理员为当前群保存的规则，也可在群内用/rules查询。关闭欢迎消息不影响群规查询。

群规是供成员阅读的文字，不会自动变成机器人的关键词、链接或处罚条件；实际防护由管理员分别配置。

自定义群规保留原文，不随个人语言自动翻译。不同群的群规独立，发现内容需要修改时联系管理员。"""), "operations/welcome.html#编辑群规"),
    "id": (_ui("""📖 我的ID · 功能说明

查看自己的数字用户ID和当前选择的群ID。数字ID与可更改的@用户名不同，管理员手动管理、积分调整等通常需要数字ID。

本页面只查询，不更改身份、昵称、积分或管理权限。私聊/id也可查看本人ID；目标成员ID需管理员在群内回复对方消息发送/id。

不同群使用同一个Telegram用户ID，但群ID、群配置和积分余额分别保存。"""), "guide/permissions.html#查看群-id-和成员-id"),
}

GUIDES["promotion"] = (_ui('📖 功能说明') + "\n" + promotion.TITLE + "\n\n" + promotion.DESCRIPTION
                       + "\n\n" + promotion.HINT + "\n\n" + promotion.EFFECT, "moderation/anti-spam.html#广告组合识别")
GUIDES["spam"] = (GUIDES["spam"][0] + "\n\n" + promotion.TITLE + ": " + promotion.DESCRIPTION
                  + "\n" + promotion.HINT, GUIDES["spam"][1])
GUIDES["unified"] = (_ui('📖 功能说明') + "\n" + _ui('🛡 统一智能防护'), "moderation/unified.html")
GUIDES["aiguard"] = (_ui('📖 功能说明') + "\n" + _ui('🧠 AI 智能群管') + "\n\n"
                    + _ui('默认智能增强，仅送审可疑内容。全量审核也会提交普通文字。默认仅检测，自动处罚需要删帖和限制成员权限，管理员豁免。') + "\n\n"
                    + _ui('模型密钥通过服务器环境变量配置。低置信度、请求失败或额度耗尽均不处罚。') + "\n\n"
                    + _ui('禁言阶梯默认24小时、7天、永久；误判可复核并撤销本模块禁言。'), "moderation/ai-guard.html")

# Route names are allowlisted independently of content keys. Help cannot jump
# to arbitrary callbacks, or turn a member's back button into a write action.
ADMIN_PAGES = {key: key for key in (
    "spam", "promotion", "aiguard", "unified", "links", "forward", "flood", "floodrepeat", "floodmedia", "crossflood", "slowflood", "rotation", "groupads", "groupvideo",
    "words", "wordpacks", "wordpenalty", "verify", "raid", "members", "bots", "photo", "ocr", "domains",
    "manage", "welcome", "replies", "schedules", "stats", "activity", "overview",
    "audit", "logs", "permissions", "points", "shop", "orders", "raffle", "language", "help",
)}
GUIDES["slowflood"] = (SLOW_HINT, "moderation/anti-flood.html#低频刷屏")
GUIDES["groupvideo"] = (GROUPAD_MEDIA + "\n" + GROUPAD_HINT + "\n" + GROUPAD_HELP, "cross-account-flood.html#视频广告检测")
GUIDES["groupads"] = (GROUPAD_HINT + "\n\n" + GROUPAD_MEDIA + "\n" + GROUPAD_AI + "\n\n" + GROUPAD_HELP, "cross-account-flood.html#全群广告行为检测")
GUIDES["rotation"] = (ROTATION_HINT + "\n\n" + ROTATION_HELP, "cross-account-flood.html#跨账号低频广告")
GUIDES["crossimg"] = (GUIDES["crossflood"][0], "cross-account-flood.html#图片广告模板识别")
GUIDES["crosscopy"] = (GUIDES["crossflood"][0], "cross-account-flood.html#图片广告文案识别")
GUIDES["crossmixed"] = (GUIDES["crossflood"][0], "cross-account-flood.html#跨媒体广告识别")
GUIDES["crosstpl"] = (GUIDES["crossflood"][0], "cross-account-flood.html#广告模板识别")
ADMIN_PAGES.update({
    "crosscopy": "crosscopy", "crossmixed": "crossmixed",
    "crossnormal": "crossflood", "crossad": "crossflood", "crosstpl": "crosstpl", "crossimg": "crossimg",
    "floodcount": "flood", "floodinterval": "flood", "floodpenalty": "penalties",
    "floodmutetime": "durations", "floodbantime": "durations", "floodnotice": "notices",
    "wordnotice": "notices", "wordvariants": "variants", "wordlist": "wordmodes",
    "wordexport": "imports", "stats7": "stats",
})

MEMBER_PAGES = {
    "home": ("membermenu", "home"), "checkin": ("memberpoints", "balance"),
    "balance": ("memberpoints", "balance"), "top": ("memberpoints", "top"),
    "shop": ("membershop", "shop"), "orders": ("membershop", "orders"),
    "raffle": ("memberraffle", "raffle"), "rules": ("memberrules", "rules"), "id": ("id", "id"),
}


class FeatureHelp:
    def __init__(self, bot):
        self.bot = bot

    def add_admin(self, keyboard, cid, page):
        if page not in ADMIN_PAGES:
            return
        data = f"fh:{cid}:{page}"
        if not any(b.get("callback_data") == data for row in keyboard for b in row):
            keyboard.append([self.bot._button(_ui("📖 功能说明"), data)])

    def add_member(self, keyboard, cid, page):
        if page in MEMBER_PAGES:
            keyboard.append([self.bot._button(_ui("📖 功能说明"), f"pc:{cid}:help:{page}")])

    def _show(self, uid, cid, topic, mid, back, links=()):
        template, document = GUIDES[topic]
        values = dict(self.bot.store.settings(cid)) if cid is not None else {}
        if values:
            values.update(mention_trigger=values["mention_limit"]+1,
                          flood_trigger=values["flood_limit"]+1,
                          media_trigger=values["media_flood_limit"]+1)
        text = template.format(**values)
        if topic == "aiguard":
            text = (_ui("📖 功能说明") + "\n\n" + self.bot.ai_ui.text(uid,
                "用「AI 群管总开关」单独启停本群 AI。原反垃圾、违禁词和防刷屏优先，按各自设置处理。AI 仅检测不暂停原规则。"
                "\n\n本地 Ollama 可在「防护模式」应用 AI 主动审核推荐参数。每 1 分钟或满 10 条审核符合条件的文字和媒体说明，无需命中关键词。"
                "推荐配置会缓存脱敏片段最多 24 小时，每 3 小时增量复查。全量审核也会提交普通文字，请提前告知成员。"
                "\n\n在「违规记录」核对效果，到「处罚设置」选只删除或累计禁言。全局观察优先。AI 推荐参数、名单和助手在「高级设置」。",
                "The master switch controls this group's AI. Original filters act first with their own settings, even in AI detection only."
                "\n\nWith local Ollama, apply proactive settings in Protection. Review eligible text and captions every minute or 10 posts, even without keywords."
                " Masked snippets are kept up to 24h and rechecked incrementally every 3h. Full review also sends ordinary text. Inform members first."
                "\n\nCheck Cases and choose delete only or repeat mutes under Actions. Global observation takes priority. See Advanced for rules, lists and assistant."))
        if topic == "unified":
            text += "\n\n" + self.bot.ai_ui.text(uid,
                "这里保留旧群的统一防护设置。选择「切换为独立运行」并确认后，原反垃圾、违禁词、防刷屏和处罚恢复，AI 继续审核放行的消息。",
                "Legacy protection for existing groups. Confirm separation to restore original filters and penalties. AI checks messages that pass.")
        if topic == "groupvideo":
            text = _ui("📖 功能说明") + "\n\n" + video_summary(values) + "\n\n" + text
        if topic in ("rotation", "groupads"):
            text = _ui("📖 功能说明") + "\n\n" + rotation_summary(values, group=topic == "groupads") + "\n\n" + text
        if topic == "slowflood":
            text = _ui("📖 功能说明") + "\n\n" + slow_summary(values) + "\n\n" + text
        if topic in ("crosstpl","crossimg","crosscopy","crossmixed"):
            text = _ui("📖 功能说明") + "\n\n" + template_summary(values,topic) + "\n\n" + text
        if topic in ("crossflood", "crosstpl", "crossimg", "crosscopy", "crossmixed", "penalties", "flood"):
            text += "\n\n" + scope_details(values)
        if topic == "crossflood":
            text = (_ui("📖 功能说明") + " · " + _ui("👥 跨账号重复") + "\n\n"
                    + trigger_summary(values) + "\n" + text)
            text += "\n\n" + safety_summary(values) + "\n\n" + match_hint(values)
        if topic in ("flood", "floodmedia", "floodrepeat", "photo", "penalties"):
            text += "\n\n" + _ui("🚦 防刷屏") + " → " + _ui("⚖️ 惩罚") + "\n🧹 " + cleanup_label(values) + "\n" + CLEANUP_HINT
        keyboard = [[self.bot._button(label, data) for label, data in row] for row in links]
        keyboard += [[{"text": _ui("🌐 在线详细文档"), "url": DOCS_URL+quote(document, safe="/#")}],
                     [self.bot._button(_ui("⬅️ 返回本功能"), back)]]
        return self.bot._edit_or_send(uid, mid, text, keyboard)

    def admin(self, uid, cid, page, mid):
        if page not in ADMIN_PAGES:
            raise ValueError(_ui("未知功能说明，请重新打开功能页。"))
        back = (f"wl:{cid}:0" if page == "wordlist" else
                f"ad:{cid}:orders:0" if page == "orders" else
                f"v:{cid}:words" if page == "wordexport" else f"v:{cid}:{page}")
        return self._show(uid, cid, ADMIN_PAGES[page], mid, back)

    def member(self, uid, cid, page, mid):
        if page not in MEMBER_PAGES:
            raise ValueError(_ui("未知功能说明，请重新打开功能页。"))
        topic, target = MEMBER_PAGES[page]
        links = ()
        if page == "home":
            # Read individual guides before pressing action buttons such as check-in.
            links = (
                ((_ui("🪙 积分签到"), f"pc:{cid}:help:balance"),
                 (_ui("🎁 积分商城"), f"pc:{cid}:help:shop")),
                ((_ui("🎉 免费抽奖"), f"pc:{cid}:help:raffle"),
                 (_ui("📖 群规"), f"pc:{cid}:help:rules")),
                ((_ui("🆔 我的ID"), f"pc:{cid}:help:id"),),
            )
        return self._show(uid, cid, topic, mid, f"pc:{cid}:{target}:0", links)

    def language(self, uid, owner, mid, *, back=None):
        back = back or (f"lang:group:{owner}" if owner < 0 else "lang:self")
        return self._show(uid, owner if owner < 0 else None, "language", mid, back)
