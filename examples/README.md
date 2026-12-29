# 配置模板

[项目首页](../README.md) · [向导准备清单](../docs/deploy.md#向导开始前) · [手动安装](../docs/deploy.md#分步安装)

先确认每份文件属于哪台机器、哪个账号。把 `__...__` 替换为自己的值，填写后的文件保存在对应机器的配置目录。保留仓库里的原始模板，向导会读取它们。

## 向导运行前

将下列 SSH 配置按 Host 块合并到对应账号的 `~/.ssh/config`，保留已有条目。分别核对主机公钥，只把登录公钥交给目标机器。

| 模板 | 放在哪台机器 | 连接用途 |
| --- | --- | --- |
| [mac-ssh.config](mac-ssh.config) | Mac 日常账号 | `CLAUDE-VPS` → VPS 的 root，供安装和维护使用 |
| [mac-session-ssh.config](mac-session-ssh.config) | Mac 日常账号 | `CLAUDE-SESSION` → VPS 的 `claude`，供日常对话使用 |
| [vps-ssh.config](vps-ssh.config) | VPS 的 `claude` 账号 | `mac-project` → Mac 项目账号，供命令和文件访问使用 |
| [vps-ssh-second.config](vps-ssh-second.config) | VPS 的 `claude` 账号 | 第二台使用 `mac-project-2` 和独立密钥与主机校验。第三台起按[多机接入](../docs/deploy.md#接入更多-mac)逐台修改编号 |

详细步骤见 [Mac 侧 SSH](../docs/setup-mac.md#3-mac-到-vps-的管理入口)与 [VPS 回连 Mac](../docs/setup-vps.md#4-vps-到-mac-的-ssh)。旧版沿用管理入口时，先验证新的日常 SSH，再调整启动器。

两份 Mac 模板中的 `HostName` 都填同一 VPS 的 Tailscale IPv4。`HostKeyAlias` 保留已核对的主机密钥名称。v2.0.0 的[自动向导](../docs/deploy.md#自动识别安装方式)可以从这两个别名推导启动器配置。

## 连接登记

首次使用向导时，它会在确认安装后创建缺少的登记文件。手动安装时按下表填写，已有文件先备份并核对。

| 模板 | 目标路径 | 用途 |
| --- | --- | --- |
| [launcher.json](launcher.json) | Mac 的 `~/.config/claude-mac/launcher.json` | [启动器](../docs/setup-mac.md#4-准备启动器配置)使用的 SSH 别名、Tailscale 地址与主机密钥别名 |
| [mac-connection.json](mac-connection.json) | VPS 的 `~/claude-vps-mac/mac-connection.json` | 核对 Mac 回连账号、主目录和私网地址 |
| [mac-connection-dual.json](mac-connection-dual.json) | 同一个登记文件的双机格式 | [接入向导](../docs/deploy.md#接入第二台-mac)自动保留原机为 `primary`，把第二台登记为 `secondary`，无需手填 |

## Claude 用户设置

以下 JSON 都是 VPS 普通账号 `claude` 的 `~/.claude/settings.json` **片段**。手动安装时按键合并，保留其他 Hook、环境变量和个人偏好。先按[会话环境](../docs/setup-vps.md#固定-claude-会话环境)单独设置时区和语言。

| 模板 | 向导行为 |
| --- | --- |
| [claude-settings.json](claude-settings.json) | 必需。`PreToolUse` 路由 Bash 和 Monitor，路由执行失败时阻止调用。`PostToolUse` 处理 [Bash 返回](../docs/operations.md#bash-返回脱敏)，两项均按[安装说明](../docs/setup-vps.md#5-cli-设置与全局规则)合并同版模板的 `command` 和 `args`。关闭 Git 快照由项目启动器负责 |
| [claude-statusline.json](claude-statusline.json) | 默认选中。[中文状态栏](../docs/setup-vps.md#7-可选中文状态栏)显示上下文、缓存和额度等信息 |
| [claude-preferences.json](claude-preferences.json) | 默认选中关闭可选遥测、错误报告和反馈。压缩窗口和缓存时长分别询问，向导不写入模板里的模型和思考强度 |
| [claude-auto-approve.json](claude-auto-approve.json) | 默认不选。`bypassPermissions` 会影响同一账号下的其他项目，先看[权限说明](../docs/setup-vps.md#5-cli-设置与全局规则) |

[CLAUDE.md](CLAUDE.md) 是可选的工作约定。需要时把适用段落合并到 VPS 的 `~/.claude/CLAUDE.md`，向导会保留已有规则。
