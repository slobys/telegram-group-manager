# AI 智能群管

在已有机器人中增加的可选模块，复用同一个 Bot Token、长轮询和数据卷。**不会新建 Telegram 监听服务。默认模块关闭；开启后默认仅检测，不删除或禁言。** 在广告审核中，模型只负责分类，实际操作由原机器人再次核验身份、权限和消息版本后执行。

家里有运行 Ollama 的电脑？查看 [Windows 配对与本地助手](ollama.md)。推荐 SSH 加密反向隧道，也支持 Tailscale、WireGuard 和 HTTPS。在 **Ollama 本地助手 → 连接线路** 按群选择和测速，可单独开启[多人协同对话](ollama.md#多轮对话记忆)、群规复核、私聊总结和群日报。这些功能与广告语义识别共用模型额度，问答和日报会在群内发言。

## 开启步骤

按 ID 授权、审核通过、恢复授权和其他人公开接入的群默认只能使用本地识别。需要模型时，由机器人所有者私聊 **/access → 已授权 → 选择群组 → AI 模型调用** 并确认。升级前已登记的群保留模型使用权限。[机器人授权管理](../guide/access.md)

1. 更新并重启机器人，私聊 `/start` → 选择群 → **🧠 AI 智能群管**。
2. 打开总开关，保留 **仅检测**。本地组合和已确认记忆可以直接工作；尚未配置模型时，不调用第三方服务。
3. 如需语义识别，按下面步骤在服务器配置供应商、模型及密钥。每群分别选择配置、设置额度和阈值。
4. 用普通成员在测试群发送广告和正常技术讨论，查看 **违规处理记录**、**今日用量**。管理员、群主和本群匿名管理员豁免日常自动识别。
5. 确认合适后，选择 **自动处罚**，核对预览并确认；还需关闭原有的全局观察。检查机器人在超级群内具有删除消息和限制成员权限。

## 三级处理与费用控制

| 层级 | 处理方式 |
| --- | --- |
| 本地 | 管理员/用户白名单、正常反馈指纹、组合规则、安全正则、域名信号、已确认广告记忆、重复内容缓存。正常讨论直接放行；明确的多信号广告可在本地判断 |
| 文字AI | 仅疑似内容进入有界队列；相同群、配置和内容共用请求，不带聊天历史，不使用Agent工作流。JSON结果必须通过字段、类型、置信度和推广意图校验 |
| 图片 | 先用本地图片指纹、二维码和OCR筛选；只有带推广疑点的图片才考虑多模态请求。第三方图片缩到512像素并重新编码，去掉元数据 |

VPN、机场、代理节点、OpenWrt、软路由、GitHub、VPS、AI 等话题或一个链接，不足以触发自动处罚。报价、销售/招揽意图、联系或引流等信号要结合判断。纯二维码先在本地检查，不直接按广告处罚；不打开二维码里的网址。已识别的 Wi-Fi、OTP 等敏感二维码不外发图片或其OCR内容。

请求前按保守估计预留 Token，包含提示词、输入、最大输出和图片预算；并发请求共用每群额度和供应商配置额度。供应商返回用量时记录实际值；费用不明的失败请求保留估算，防止失败重试绕过上限。请求失败不自动重试付费推理，短暂降级后继续本地防护。

供应商计费和分词方式可能不同，客户端估算不能保证第三方账单的绝对上限。建议同时在供应商后台设消费限额。看板区分记账Token、实际输入/输出和含估算的请求数。

## 服务器模型配置

不增加 OpenAI/Gemini 等大型SDK，使用已有 Requests。支持以下协议：

| provider | Base URL 示例 | 说明 |
| --- | --- | --- |
| `openai` | `https://api.openai.com/v1` | 原生 Responses API，结构化输出，`store=false` |
| `gemini` | `https://generativelanguage.googleapis.com/v1beta` | 原生 generateContent，JSON Schema |
| `deepseek` | `https://api.deepseek.com/v1` | Chat Completions JSON模式；图片需选择实际支持的模型 |
| `compatible` | 你信任的兼容服务 `/v1` | Chat Completions JSON模式；服务须支持相应参数 |
| `ollama` | `http://你的Ollama地址:11434` | `/api/chat`，可使用本地文字或视觉模型 |

模型名以实际账号可用模型为准。不要原样保留示例中的 `YOUR_...`。图片模型可以单独指定；留空则只使用本地二维码/OCR和文字模型，不向不支持视觉的模型发送图片。

在已部署服务器的项目目录执行：

```bash
cd ~/groupguard
cp ai-config.example.json ai-config.json
chmod 600 ai-config.json
nano ai-config.json
```

只保留需要的供应商配置，填写 `provider`、`base_url`、`model` 和可选 `vision_model`。`key_env` 是环境变量名称，不能填实际密钥。配置还支持 `timeout`（1–60秒）、`concurrency`（1–8）、`daily_tokens`（该供应商配置跨群额度）、`output_tokens`（最大输出，默认256）、`queue_size`（全局队列，1–128）。

本地 Ollama/私有模型地址需显式设置 `allow_private: true`；普通配置只允许公网HTTPS，拒绝私有地址和重定向。供应商配置文件只有服务器操作者可改，群管理员不能借设置模型地址访问任意内网。

在 `.env` 加入配置路径和对应密钥，不更改原 Bot Token：

```dotenv
GROUPGUARD_AI_CONFIG=/app/data/ai-config.json
GROUPGUARD_AI_KEY=填入你自己的模型密钥
# 如使用这些配置，再分别填写：
GROUPGUARD_AI_GEMINI_KEY=
GROUPGUARD_AI_DEEPSEEK_KEY=
```

将配置放进现有持久数据卷，设定机器人用户可读且其他用户不可读，再重新创建容器加载环境变量：

```bash
docker compose cp ai-config.json groupbot:/app/data/ai-config.json
docker compose exec -T --user 0 groupbot chown 10001:10001 /app/data/ai-config.json
docker compose exec -T --user 0 groupbot chmod 600 /app/data/ai-config.json
docker compose up -d --build groupbot
```

若曾改过安装用户名/镜像UID，应使用实际运行用户。不要把真实 `.env`、私有配置或管理凭据提交到Git。配置解析失败时新模块降级，原有功能继续；不会在日志打印配置原文、密钥或供应商错误响应。

## 图片与二维码

默认不下载图片用于此模块。需要时在 `.env` 增加：

```dotenv
WITH_AI_IMAGES=1
```

执行 `docker compose up -d --build groupbot`，安装可选 Pillow、ZBar 和本地 Tesseract，再在各群开启 **图片与二维码识别**。基础机器人不强制安装这些依赖。支持 Telegram照片和JPEG/PNG/WebP图片文件，输入最多3MB，并限制解码像素；不识别视频内画面。

图片说明始终按文字流程检查。二维码或图片指纹可在本地处理；没有推广疑点的普通图片不提交AI。模型缺失、工具不可用、图片过大或损坏时，只降级/记录，不处罚。图片识别与原OCR模式分别配置，不替你开启原OCR自动删除。

## 处罚、解除与纠正

默认阶梯为第1次1440分钟、第2次10080分钟、第3次0（永久），以后沿用最后一级。**模型与策略 → 修改禁言阶梯** 输入如 `60,1440,10080` 可修改，`0`明确表示永久。修改只影响以后新处罚，不更改现有期限。

先成功删除，再限制发言；每个群/消息只计一次，编辑或重复投递不会重复加重。明确的Telegram限流/可恢复失败会持久化等待阶段，使用固定到期时间重试，不阻塞轮询等待；每次处理前复查成员、机器人权限和设置。禁止处罚群主或管理员。有限禁言快过期时不再提交，防止Telegram把过短期限解释为永久。

**同一批广告如何计次？** 同群同话题、同一成员在个人重复窗口内（默认45秒）连续发送相同指纹的广告，若首条仍在等待处理或对应禁言仍生效，后续确认的副本逐条删除，不额外升级禁言。解除禁言后再次发送会按下一次违规处理。已由个人或跨账号防刷屏批量清理的消息，不会因稍后返回的 AI 结果再处罚一次。

**也可以从[刷屏事件](../cross-account-flood.md#刷屏事件与误判处理)加入广告记忆。** 管理员在 24 小时内核对脱敏样本并确认，保存该条广告的指纹和脱敏片段。开启 AI 群管和本地规则后，记忆参与后续广告判断。独立的[智能首发保护](../cross-account-flood.md#智能首发保护)也会在跨账号规则达标后核对本群已确认的广告指纹，无需开启 AI 群管，不消耗模型额度。不会自动拉黑整个域名或补罚过去的消息。事件样本过期不会删除已确认的记忆，可在记忆库单独移除。

AI 群管按消息判断，禁言本身不会清空之前的发言。要清理达到刷屏阈值前的重复内容，在 [防刷屏 → 惩罚 → 清理范围](anti-flood.md#清理范围) 选择「相同内容」。这一设置不会把未确认的 AI 疑似广告升级为违规。

低置信度、无法判断、服务错误或额度不足只记录；看 **违规处理记录** 的 `status`，不要把 `pending`、`retrying` 或 `needs_review` 当成完成禁言。进程中断时结果不明的操作转人工复核，已知限流等待可在复核条件后继续。

- **确认广告**：将该记录加入持久记忆，不会因点击确认就在观察模式追罚。
- **误判正常**：停用相关记忆、清理缓存，加入精确正常指纹，并尝试撤回仍由本模块拥有的禁言。
- **解除禁言**：只解除本模块有成功回执、期限和权限仍匹配的限制；若其他管理员后来改过，不覆盖其操作。

原有 `/unmute` 仍可由有权限的管理员使用。被纠正的违规不再计入本模块后续阶梯。

记忆按群隔离，保存确认的广告片段、内容和图片指纹、规范化网址/域名及确认者。相似文字还要求同一非空推广目标和较高文本相似度；相似图片要求其他内容/目标配合，避免仅因相近画面误伤。模型自行判断的结果仅短期缓存，不自动永久加黑；低置信度必须人工确认。

默认只留疑似消息最多800字符的裁剪片段，去掉电话号码、长标识及网址查询参数，不保存图片文件，不保存正常聊天原文。疑似片段和未确认网址默认7天清理，可调1–30天；已人工确认的广告记忆保留到移除。用量明细保留90天，处罚必要元数据保留用于去重、阶梯及恢复。

## 与原有规则的关系

AI 群管默认保留链接拦截、违禁词、防刷屏、广告组合、OCR 和验证设置。其他规则已经删除的消息不会再交给 AI 群管重复处罚。若开启链接拦截，技术链接仍可能先被删除，科技群可按需配置域名白名单。

AI 群管的本地规则也能识别能量租赁、博彩包赢和[刷视频赚钱引流](./anti-spam.md#刷视频赚钱引流)。本地组合明确命中时无需请求模型。想使用 AI 群管的阶梯处罚，可将 **智能反垃圾 → 广告组合识别** 设为关闭或仅观察，再单独配置 AI 群管的本地规则与执行模式。两处的观察开关各自生效，全局观察优先。

本群用户白名单和已标记正常的内容还会用于[协同广告](../cross-account-flood.md#双重触发)和[广告模板识别](../cross-account-flood.md#广告模板识别)的排除检查，以及[智能首发保护](../cross-account-flood.md#智能首发保护)。域名白名单只约束 AI 模块。普通刷屏、链接拦截等原有防护仍按各自配置执行，全局观察优先。

[图片广告模板识别](../cross-account-flood.md#图片广告模板识别)默认走本地识别。运行 `gg images on` 安装图片工具不会开启模型调用。可选择复用本群已有的高置信度图片分类结果，无需额外 AI 请求。两处的观察开关分别控制各自的规则。

[图片广告文案识别](../cross-account-flood.md#图片广告文案识别) 和 [跨媒体广告识别](../cross-account-flood.md#跨媒体广告识别) 也使用这套本地图片工具。两者不需要开启 AI 群管或单独的图片 OCR 处罚，共用一次图片读取和文字识别，不额外请求模型。群里另行开启的 AI 图片分析仍按其设置运行。

## 管理入口与只读网页

Telegram私聊页提供开关、本地/语义/图片识别、模式、供应商配置选择、阈值、额度、禁言阶梯、安全正则、黑白名单、记忆、记录、纠正及解禁。AI专属管理文案提供中英，其他界面语言在新增页面使用英语回退；原26种界面语言不变。模型Base URL、API Key等敏感配置使用服务器文件/环境变量。

原网页看板保持只读：群详情 → **AI 智能群管** 查看开关、用量、名单、记忆和处理记录，沿用原登录与样式。不会给看板数据卷增加写权限。

## 认证管理 API 与 OpenClaw

默认不开HTTP管理，不需要对外端口。启用时，在配置的 `management` 中设置：

```json
{
  "enabled": true,
  "bind": "127.0.0.1",
  "port": 8766,
  "principals": [{
    "token_env": "GROUPGUARD_AI_MANAGEMENT_TOKEN",
    "actor_id": 12345678,
    "chats": [-1001234567890],
    "scopes": ["read", "write"]
  }]
}
```

生成至少32字符的独立随机管理密钥并放到 `.env` 的 `GROUPGUARD_AI_MANAGEMENT_TOKEN`，不能使用Bot Token。`actor_id` 必须是对应群真实管理员；请求时重新核验，退出管理后凭据也不能继续操作。每个凭据绑定群范围和读写权限。

Docker用户如需让宿主机通过SSH隧道访问容器内管理API：将 `compose.ai.example.yaml` 复制为 `compose.override.yaml`；将 `management.bind` 改为 `0.0.0.0`、增加 `allow_non_loopback: true`，重建容器。示例只映射宿主机 `127.0.0.1:8766`。已有自定义override文件应手动合并，不直接覆盖。

在自己的电脑或OpenClaw主机创建隧道：

```bash
ssh -N -L 8766:127.0.0.1:8766 用户@服务器IP
```

API只接受认证JSON请求，无Cookie认证、无跨域浏览器调用、禁止重定向；修改请求必须带16–80字符 `Idempotency-Key`。实际写入排队回到原机器人主循环。

| 方法 | 路径 `/v1/groups/{群ID}/...` | 内容 |
| --- | --- | --- |
| GET | `status`、`usage`、`cases`、`lists`、`memory` | 配置/健康、用量、记录、名单、记忆 |
| POST | `configure` | `{"changes":{"enabled":true,"observe_only":true},"revision":当前版本}` |
| POST | `list` | `{"kind":"user_white","value":"用户ID","remove":false}`；也支持domain_white/domain_black |
| POST | `feedback` | `{"case_id":记录ID,"label":"normal"}`；ad为人工确认 |
| POST | `unmute` | `{"user_id":用户ID}` 或 `{"case_id":记录ID}` |
| POST | `memory_remove` | `{"id":记忆ID}` |
| POST | `analyze` | `{"text":"文案"}`，只分析本地特征，不调用AI |

`GET /v1/groups` 列出凭据允许的群ID。API不返回模型密钥，不能修改服务器Base URL或密钥。修改配置要求与当前版本一致，避免覆盖其他管理员的变更；错误或主循环繁忙时检查实际回执，并用同一幂等编号续查/重试。

可安装Skill及完整脚本位于仓库 `integrations/openclaw/groupguard-manager/`。复制到实际OpenClaw账号的 `~/.openclaw/skills/`，按其中 `SKILL.md` 配置管理凭据和隧道；Skill只在用户提出管理或分析请求时调用，日常逐条审核完全由机器人本地模块执行。

## 更新、迁移与关闭

普通更新使用 `gg update`。所有AI数据库表和卷内配置会随现有加密迁移包迁移；管理端口的宿主机override和外部Ollama地址需在新服务器核对。关闭群总开关立即阻止待处理结果执行；使用过快捷设置的先运行 `gg ollama off`，再清空 `GROUPGUARD_AI_CONFIG` 并重建容器可关闭模型与管理 API，原机器人继续运行。回退旧代码前先备份数据；新增表不会删除原群配置、积分或词库。

供应商协议参考：[OpenAI结构化输出](https://developers.openai.com/api/docs/guides/structured-outputs)、[Gemini结构化输出](https://ai.google.dev/gemini-api/docs/structured-output)、[DeepSeek JSON模式](https://api-docs.deepseek.com/guides/json_mode/)、[Ollama Chat API](https://docs.ollama.com/api/chat)、[OpenClaw Skill目录](https://docs.openclaw.ai/tools/skills)。这些协议适配经过本地模拟HTTP验证；实际模型可用性、计费和真实群权限需使用自己的模型凭据与测试群验收。
