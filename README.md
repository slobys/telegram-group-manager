# 群卫士 GroupGuard

自托管的 Telegram 群管理机器人，支持中文、English等26种界面语言。通过私聊按钮配置违禁词、反垃圾、防刷屏、新人验证和成员管理，也支持积分、自动回复、公告与免费抽奖。使用 SQLite 保存数据，通过长轮询连接 Telegram，无需域名或开放入站端口。

**[在线使用文档](https://slobys.github.io/telegram-group-manager/) · [全部功能导航](https://slobys.github.io/telegram-group-manager/guide/features.html) · [常见问题](https://slobys.github.io/telegram-group-manager/guide/faq.html)**

## 安装到服务器

使用 Debian / Ubuntu，通过 SSH 登录服务器后执行。需要 root 或 sudo 权限，并能访问 GitHub、Docker Hub 和 Telegram；缺少 `curl` 时先按 [部署指南](docs/server-one-click.md#三一键安装复制一条命令) 安装。

```bash
bash -o pipefail -c 'curl -fsSL https://raw.githubusercontent.com/slobys/telegram-group-manager/main/install.sh | bash'
```

安装器自动准备 Git、Docker 和 Compose，提示隐藏输入 BotFather Token，然后构建并启动机器人。已有安装再次执行这条命令，会先备份数据库，再更新 main 并补齐快捷命令。无需登录 GitHub；可先查看 [安装脚本](install.sh)。

安装目录默认 `~/groupguard`，备份默认 `~/groupguard-backups`。普通版建议至少 1 vCPU、512 MB 可用内存、1 GB 可用磁盘空间。NAS、手动部署和故障处理见 [服务器部署指南](docs/server-one-click.md)。

旧版若在容器显示 `Running` 后反复从头安装，按 [重复安装恢复步骤](docs/server-one-click.md#容器已-running却反复进入安装) 更新源码并补齐快捷命令。

## 打开菜单与更新

安装成功后，在任意目录输入以下命令打开中文菜单；`GG` 同样可用：

```bash
gg
```

| 序号 | 操作 |
| --- | --- |
| 1 | 安装 / 修复部署 |
| 2 | 更新机器人：先备份，再拉取 main、重建并启动 |
| 3 | 查看运行状态 |
| 4 | 查看最近日志 |
| 5 | 修改 BotFather Token |
| 6 | 启动 / 停止 / 重启服务 |
| 7 | 卸载，默认保留数据 |
| 8 | 服务器迁移：A导出加密包，B校验、备份并导入 |
| A | [接入 Windows 本地 Ollama](docs/moderation/ollama.md)，运行 `gg ollama pair` 配对，[下载 Windows 连接工具](https://slobys.github.io/telegram-group-manager/GroupGuard-Link.cmd) |
| A → 10 | [仅卸载 SSH 隧道](https://slobys.github.io/telegram-group-manager/moderation/ollama.html#uninstall)，服务器运行 `gg ollama uninstall`，Windows 连接工具选 **5** |
| 0 | 退出 |

也可直接更新，无需进入菜单：

```bash
gg update
```

更新失败会显示原因；备份失败或源码有本地改动时停止更新。升级保留 `.env`、群配置、积分和订单。旧版还没有 `gg` 时，重新运行上面的安装命令即可；[更多维护命令](docs/server-one-click.md#五日常中文管理菜单) 放在部署指南中。

**更换服务器：** A运行 `gg migrate export` 导出带密码的迁移包，成功后保持机器人停止；B先用安装器的 `prepare` 模式准备环境，再执行 `gg migrate import 文件路径`，沿用原Token、群配置、词库、积分和订单。[服务器迁移完整步骤](docs/maintenance/migration.md)。

## 在 Telegram 中开始使用

1. 向 [@BotFather](https://t.me/BotFather) 创建机器人，将 Token 填入安装器
2. 在服务器执行 `gg owner id`，把生成的整条命令私聊发给机器人，拿到个人数字 ID 后执行 `gg owner` 完成绑定
3. 私聊发送 `/access` 管理授权。**默认私有**，由所有者亲自邀请机器人或预先授权群 ID，也可切换审核或公开模式
4. 把机器人加入测试群，授予删除消息和限制成员权限。群内发送 `/check` 检查权限，`/panel` 打开管理入口，或私聊 `/start` 选择群组

**私有模式下，陌生人私聊 `/start` 或其他命令不会收到回复。** 已授权群的管理员和成员照常使用，已绑定的所有者无需重新绑定。

升级会保留所有已登记群的授权和原有数据。原 `OWNER_IDS` 账号将获得全局授权管理权限。请核对所有者和「已授权」名单，撤销不使用的群。[机器人授权管理教程](docs/guide/access.md)

各功能页点击 **📖 功能说明**，可直接查看用途、当前参数示例和开关关系，再点 **在线详细文档** 查看完整教程。成员服务也有说明入口，跟随个人界面语言。

新防护建议先观察，再启用处罚。**跨账号重复检测、分类词库和中文变体识别默认关闭**，更新代码不会替你开启。

群控制面板底部的 **🌐 语言 / Language** 切换你自己的整套面板，选中后立即刷新；也可私聊 `/language`。选择页里的 **单独设置群内提示语言** 另行修改当前群提示。支持中文、英语及法语、德语、俄语、阿拉伯语等26种语言；新增24种为机器辅助译文，欢迎纠正术语。[语言用法](docs/guide/languages.md)

**违禁词 → 中文变体识别** 支持多音字混写，并提供独立的 **拼音缩写（上下文）**、**同音字增强（上下文）** 开关；先观察、测试正常聊天，再启用处罚。[识别范围与开启步骤](docs/moderation/variants.md)

| 功能 | 支持内容 |
| --- | --- |
| 违禁词 | 自定义规则、13类词库、繁简/拆字/多音字混写/上下文缩写及同音、搜索、导入导出、精确例外 |
| [旧版统一防护](docs/moderation/unified.md) | 已接管的群升级后保持原状，可确认切换为独立运行 |
| 智能反垃圾 | 伪装链接、隐藏链接、批量提及、可选广告组合识别、域名白名单、观察模式与防护记录 |
| [AI 智能群管](docs/moderation/ai-guard.md) | 支持[主动审核](docs/moderation/ai-guard.md#ai-主动审核)，无需命中关键词也能分批筛查广告和刷屏。原反垃圾、违禁词和防刷屏独立生效。单独选择仅检测、只删除或删除并累计禁言，支持复核、解禁、管理 API 和 OpenClaw Skill |
| 防刷屏 | 个人频率、重复文字和图片、媒体连发。[普通刷屏和协同广告](docs/cross-account-flood.md#双重触发)可分别设置，[广告模板识别](docs/cross-account-flood.md#广告模板识别)可合并更换联系方式或推广链接的文案。支持[智能首发保护](docs/cross-account-flood.md#智能首发保护)、[事件复核与解禁](docs/cross-account-flood.md#刷屏事件与误判处理) |
| [图片广告模板识别](docs/cross-account-flood.md#图片广告模板识别) | 按群开启，可一起清理更换客服账号或二维码的同款推广海报。支持本地识别，首次开启仅观察 |
| [图片广告文案识别](docs/cross-account-flood.md#图片广告文案识别)、[跨媒体广告识别](docs/cross-account-flood.md#跨媒体广告识别) | 用本地 OCR 比对不同版式的海报，也能合并纯文字和图片中的同款推广。两项独立设置，默认关闭 |
| 入群与成员 | 新人验证、集中入群保护、昵称限制、机器人拦截、手动成员管理 |
| 群运营 | 欢迎语、群规、自动回复、定时公告、统计与活跃排行 |
| 成员服务 | 签到积分、确认转赠、虚拟奖励兑换、订单核销退款、免费抽奖 |
| 可选扩展 | 本地图片 OCR、只读网页看板，配置方法见部署指南 |

内容过滤采用本地规则，可能误判或漏判；OCR 只识别部分文字，不识别广告意图。管理员豁免自动过滤。真实群权限、网络和图片质量仍需在测试群验证。

## 使用文档

| 文档 | 内容 |
| --- | --- |
| [服务器部署与维护](docs/server-one-click.md) | 安装、旧版升级、gg/GG、备份恢复准备、OCR、看板和排障 |
| [服务器迁移](docs/maintenance/migration.md) | A导出加密包、B准备与导入、数据核对及失败恢复 |
| [AI智能群管](docs/moderation/ai-guard.md) | [AI 独立判定](docs/moderation/ai-guard.md#ai-独立判定)、[AI 累计禁言](docs/moderation/ai-guard.md#ai-累计禁言)、[阶梯处罚与解禁后再犯](docs/moderation/ai-guard.md#解禁后又发广告怎么办)、[昵称与短句联合判断](docs/moderation/ai-guard.md#昵称与短句联合判断)、定时和立即筛查、[历史消息深度筛查](docs/moderation/ai-guard.md#历史消息深度筛查)与[每 3 小时自动深度筛查](docs/moderation/ai-guard.md#自动深度筛查)、模型配置、处罚、广告记忆、用量与 OpenClaw Skill |
| [Ollama 本地助手](docs/moderation/ollama.md) | SSH 反向隧道、Tailscale、WireGuard 和 HTTPS 可按群切换，支持[多人协同对话](docs/moderation/ollama.md#多轮对话记忆)、群规复核和总结 |
| [中文按钮操作](docs/button-management.md) | 管理员与成员各项功能入口、表单、预览确认 |
| [词库与中文变体](docs/word-library.md) | 启用分类、短词/同音识别、例外、导入格式及来源 |
| [跨账号防刷屏与惩罚](docs/cross-account-flood.md) | 检测阈值、清理范围、五种惩罚和时长 |
| [群内命令与功能用法](docs/commands.md) | 命令速查、积分、商城、抽奖、公告和自动回复 |
| [管理按钮延迟排查](docs/slow-buttons.md) | 权限请求、网络与服务器耗时诊断 |
| [功能检查与测试记录](docs/function-audit-2026-10-10.md) | 检查结果、修复范围和验证边界 |

文档站支持中文搜索、按功能导航和手机阅读；[维护与本地预览](docs/reference/documentation.md)。

Token 仅保存在服务器本地，请勿上传 `.env` 或数据库。卸载默认保留数据；删除数据需要额外确认。独立开发的项目，功能参考公开资料，不是其他机器人的官方版本。

## 本地开发验证

使用 Python 3.12 或更高版本；完整测试包含 Linux 部署脚本测试，请在 Linux / WSL 中运行：

```bash
python3 -m pip install -r requirements.txt
python3 -m unittest discover -s tests -v
```
