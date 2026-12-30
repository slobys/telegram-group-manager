# Windows 接入 Ollama 群助手

机器人继续在云服务器运行，家里的电脑只负责模型推理。两端首次配对推荐 **SSH 加密反向隧道**。电脑主动连到已有的服务器 SSH 端口，家里无需公网 IP、DDNS、端口转发或 Tailscale。已使用 Tailscale 的群可以沿用原配置。

<a href="https://slobys.github.io/telegram-group-manager/GroupGuard-Link.cmd" download="GroupGuard-Link.cmd">下载 Windows 连接工具 GroupGuard-Link.cmd</a> · [查看工具源码](https://github.com/slobys/telegram-group-manager/blob/main/docs/public/GroupGuard-Link.cmd)

## 1. 首次接入，推荐 SSH

### 在云服务器上更新

适用于使用官方 Docker Compose 和系统 OpenSSH 的 Debian / Ubuntu。新服务器先[部署机器人](../server-one-click.md)。已有机器人保持原 Token，用平常管理机器人的 SSH 账号执行以下命令。

```bash
gg update
gg ollama pair
```

保留窗口，等它提示粘贴 Windows 公钥。也可从 `gg → A → 1` 进入配对。

### 在运行 Ollama 的 Windows 电脑上双击启动

1. 打开 Ollama，确保本机 `ollama list` 能列出模型。下载上面的 `GroupGuard-Link.cmd`，确认来自本项目后双击。浏览器只显示源码时，请将链接另存为原文件名，确保没有多出 `.txt`。
2. 输入**云服务器** IP 或域名、SSH 端口（通常是 22）。从列表选本地模型，已下载 `qwen3.5:9b-q8_0` 时直接回车选用它。
3. 工具自动生成专用密钥。将显示的 **Windows 公钥** 粘贴到刚才的服务器窗口。再把服务器返回的 **服务器公钥** 粘贴回 Windows。两行均以 `ssh-ed25519` 开头。请通过你已信任的 SSH 终端交换公钥，不需要在工具中输入 root 密码或 Bot Token。
4. 按提示选择是否登录自启。看到“隧道在线”后可以关闭菜单窗口。再次双击可查看最近心跳、重连、暂停、更换模型或取消自启。

工具使用 Windows PowerShell 5.1 和 [Windows OpenSSH 客户端](https://learn.microsoft.com/windows-server/administration/openssh/openssh_keymanagement)，不另外安装服务。专用密钥、配置和运行状态位于 `%LOCALAPPDATA%\GroupGuardLink`，请勿分享该目录。登录自启只对当前用户生效，Windows 登录后还需保持 Ollama 运行。

### 回到服务器启用模型

```bash
gg ollama ssh
```

以上命令默认用 `qwen3.5:9b-q8_0`。若选择了其他模型，按 Windows 窗口给出的命令执行，例如 `gg ollama ssh qwen3.8:27b`。两端名称必须相同。

看到 `Ollama OK` 后，服务器会将它保存为默认线路 `home` 和固定线路 `home-ssh`，短暂重启机器人。测试失败会保留原配置。接下来[进入机器人面板](#在-telegram-选择线路)。

::: tip 安全边界
仅给专用系统账号 `gg-ollama` 写入这台电脑的公钥，使用 [OpenSSH 受限命令](https://man.openbsd.org/sshd.8) 并禁用常规 SSH 转发。该通道仅处理心跳、本地模型信息查询和对话。Windows 工具只调用本机 `127.0.0.1:11434`，不对公网开放模型接口。容器通过只读挂载的 Unix 套接字接入，核对 Linux 对端 UID。不要在其他容器挂载同一目录。
:::

## 在 Telegram 选择线路

1. 机器人所有者私聊 `/access` → **已授权 → 选择群 → AI 模型调用**。已有勾选就无需重复操作。
2. 管理员私聊 `/start` → **选择群 → AI 智能群管 → Ollama 本地助手 → 连接线路**，选择 **默认** 或已保存的固定线路，确认后生效。
3. 点 **连接测试与预热** 查看耗时，再打开 **AI 群管总开关**。建议先在测试群选择 **仅检测** 并开启 **指定问答**，试发 `/ask DHCP 有什么用？`。

选择 `home` 的群随服务器默认线路切换。固定线路只用对应配置，例如固定 `home-ssh` 的群不会跟随服务器切到 Tailscale。重新配置同一种线路会影响固定使用它的所有群。快捷线路之间切换保留助手开关，清空本群的总结素材，丢弃旧任务结果。切到其他模型配置会关闭助手功能。原有高级用户仍可在 **模型与策略** 中选择[自定义配置](ai-guard.md)。

## 2. 测速、预热和切换

| 操作 | 入口或命令 |
| --- | --- |
| 管理线路 | 云服务器运行 `gg ollama`，也可进入 `gg → A` |
| 测试默认线路，预热模型 | `gg ollama test`，不会重启机器人 |
| 切回已保存的线路 | `gg ollama use ssh`、`gg ollama use tailscale`、`gg ollama use wg`、`gg ollama use https`。测试成功后重建容器 |
| 单群切换或查看最近测速 | **Ollama 本地助手 → 连接线路**，无需重启容器 |
| 安装图片工具 | `gg images on`。已执行 `gg video on` 的部署包含图片工具 |
| 暂停模型调用 | 本群关闭 AI 群管总开关。服务器 `gg ollama off` 可停用全部快捷线路，保留参数和配对 |
| 换电脑或撤销信任 | Windows 菜单选择停用自启并断开。服务器运行 `gg ollama revoke`，按提示确认后撤销专用公钥并停止隧道。更换电脑时重新配对 |

**如何读测速结果** · SSH RTT 是已建立隧道的一次心跳往返。其他线路的 TCP 显示建立连接所需时间，可能包含 DNS 查询。接口耗时包含模型查询。加载、输入和生成耗时来自 [Ollama 返回的统计](https://docs.ollama.com/api/chat)，总计包含测试请求全过程。先预热，再在同一时间段复测两三次。反向隧道仍然受跨境网络和晚高峰影响。

模型请求会通过 [keep_alive](https://docs.ollama.com/faq) 请求保温 15 分钟。电脑睡眠或掉线后，Windows 工具会按 2 至 60 秒间隔重试，主机公钥不匹配时停止。机器人继续原有本地过滤，不会因为离线处罚用户，也不会把消息自动改投其他线路。恢复后用连接测试确认，失败期间跳过的消息不补发。

## 3. 其他接入方式

### 已有 Tailscale

两端分别安装 [Tailscale Windows 版](https://tailscale.com/download/windows) 和 [Linux 版](https://tailscale.com/download/linux)，登录同一个 Tailscale 网络。家里的公网 IP 变化不影响这种接法，**无需填写动态域名，也无需配置路由器端口转发**。

1. 在 Windows 打开 Tailscale 并登录。用 PowerShell 运行 `tailscale ip -4`，记下电脑的 `100.x.x.x` 地址。
2. 在云服务器通过 SSH 运行 `sudo tailscale up`，按终端链接完成登录。运行 `tailscale ip -4` 记下服务器的地址。
3. **先限制访问，再开启转发。** 在 Tailscale 管理后台的 [Access controls](https://tailscale.com/docs/features/access-control/acls) 中，只让这台服务器访问 Windows 电脑的 TCP 11435。检查已有的全放行规则，单独添加一条允许规则无法收窄其他规则已授予的访问权。保留你其他设备所需的访问权限。

例如，若服务器为 `100.88.0.1`，Windows 电脑为 `100.88.0.2`，以下是一条可放进现有 `grants` 数组的规则。请替换两个示例地址，并在后台预览访问结果。

```json
{ "src": ["100.88.0.1"], "dst": ["100.88.0.2"], "ip": ["tcp:11435"] }
```

::: warning 保护模型接口
[Ollama 的本地 API 默认无需认证](https://docs.ollama.com/api/authentication)。转发会让获准的设备访问整套模型接口。保留 [Ollama 默认回环监听](https://docs.ollama.com/faq)，不要把 11434 或 11435 开放给公网，不用 Funnel。若此前另开了局域网监听，单独检查原有防火墙范围。
:::

在 **Windows PowerShell** 开启 [Tailscale Serve 私网转发](https://tailscale.com/docs/reference/tailscale-cli/serve)，按提示完成首次授权。

```powershell
tailscale serve --bg --tcp=11435 tcp://127.0.0.1:11434
tailscale serve status
tailscale ip -4
```

在云服务器运行 `gg ollama 100.88.0.2`，请替换为 Windows 的 Tailscale 地址。需要指定模型时，把模型名称加在地址后。已经配置过旧版快捷方式的用户无需重新配对。停用该转发时，在 Windows 执行 `tailscale serve --tcp=11435 off`。

### 已有 WireGuard 私网

两端需已连通。让 Windows 仅在 WireGuard 私网地址上提供 TCP 11434 到本地 Ollama 的转发，用防火墙只允许机器人服务器访问。在服务器执行 `gg ollama wg:10.20.0.2`，替换为电脑的私网 IPv4。配置时会核对出站接口。请确保隧道断开后该地址不会走其他网络。

### 已有 HTTPS 网关或动态域名

域名解析本身不提供加密和认证。此方式需要你自管的 HTTPS 反向代理、有效证书和独立的 Bearer 密钥。只允许机器人服务器访问，只开放 POST `/api/show` 和 `/api/chat`，确认未认证请求被拒绝。代理和目标模型都能看到请求内容。

在服务器执行 `gg ollama https://ai.example.com`，按提示隐藏输入 24 至 512 个字符的密钥。只填公网域名，可带端口，不加路径、账号密码或查询参数。请保护服务器 `.env` 和备份，密钥不应发给机器人或放入命令行。没有现成的网关时建议使用 SSH。

## 4. 群内功能

| 入口 | 开启后会发生什么 |
| --- | --- |
| AI 智能群管 → 本地组合与广告记忆、AI 语义识别 | 本地先筛选，疑似广告再交给模型。先保留 **仅检测**，在 **违规处理记录** 核对后再决定是否启用[广告自动处罚](ai-guard.md) |
| AI 智能群管 → 图片与二维码识别 | 先在服务器安装图片工具。开启语义识别且模型支持视觉时，符合条件的可疑图片还可交给模型判断 |
| 本地助手 → 指定问答 | 群里发 `/ask OpenWrt 的 DHCP 有什么用？`，或在开头 @机器人 并提问。回复机器人的消息并以问号结尾也可触发。模型只收到当前问题和群规 |
| 本地助手 → 主动答疑 | 先开指定问答，再自动回答部分以问号结尾、带有“怎么”“如何”等提问词的短消息。建议先观察群里是否需要主动答疑 |
| 本地助手 → 编辑群规 | 每行写一条，预览确认后同步更新群里的 `/rules`。最多 30 行，每行最多 400 字，共 1500 字 |
| 本地助手 → 群规审核、审核提示词 | 命中内置辱骂、威胁等信号或额外提示词时对照群规判断。提示词每行一个，发 `-` 清空额外词。高置信度疑点在 **违规记录** 中显示条款编号和理由，可标记误判 |
| 本地助手 → 总结采样、立即总结 | 开启后开始积累片段。至少 3 条合格素材后，可按需生成，结果只私发给发起的管理员 |
| 本地助手 → 自动日报 | 先开总结采样，再设置整点。默认按机器人时区 `21:00` 在群里发出，每天最多安排一次。素材不足、离线或已错过该时段时可能跳过 |

**仅检测限制的是 AI 广告处罚。** 指定问答、主动答疑和自动日报打开后会在群里发言。群规审核始终交给管理员复核，不自动删帖、禁言或加入广告记忆。原有违禁词、链接拦截、防刷屏等规则仍然独立生效。

## 5. 隐私、用量和排查

- 总结只使用开启后通过筛选的近期文字，最多缓存 24 小时内的 60 条片段，每条最多 180 字，单次最多取 2400 字。命令、转发、话题消息和含明显联系方式的消息等会跳过。素材只保留在内存中，重启、关闭采样或撤销模型权限会清空。摘要可能遗漏或误解内容，重要结论请核对原消息。
- 提问、群规和片段会经过敏感信息过滤，仍请避免粘贴密钥或个人资料。违规记录按 AI 群管保留策略存储。开启前请向群成员说明使用范围。
- 问答每人至少间隔 30 秒，同群至少间隔 6 秒。广告审核优先。**今日用量** 统计模型请求和 Token，包含面板测试。默认每群每日 2 万 Token，全部快捷线路共享每日 50 万，单次并发 1。任务会先预留额度，剩余额度不够时可在 **模型与策略** 调整。
- 没有回答时检查群授权、总开关、模型、功能开关、用量和最近任务。AI 白名单成员会跳过本模块。电脑离线或超时，原有防护继续工作，不会因模型失败处罚成员，也不会自动转发给其他模型。可以先在 Windows 预热，再到服务器执行 `gg ollama test`。
- SSH 配对失败时，确认 Windows 已安装 OpenSSH 客户端，服务器允许本地账号通过公钥登录且有 Ed25519 主机密钥。只允许 OS Login 的云主机可改用 Tailscale，无需降低 SSH 安全策略。主机公钥变更时先核实服务器身份，再重新配对。
- 迁移时，SSH 专用账号、服务器主机密钥和 Windows 密钥不会随机器人数据库转移。在新服务器重新配对并测速，旧机执行 `gg ollama revoke`。高级配置避免与 `home`、`home-ssh`、`home-tailscale`、`home-wg` 和 `home-https` 同名。
