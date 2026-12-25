# claude-vps-mac

**在 Mac 终端输入 `claude`，让 VPS 上的官方 Claude Code 直接修改 Mac 上的项目。**

[首次部署](docs/deploy.md) · [日常使用](#日常使用) · [升级](docs/operations.md#升级部署) · [文档](docs/README.md) · [更新日志](CHANGELOG.md)

![Mac 通过 SSH 或 Mosh 连接 VPS。VPS 上的 Claude Code 回连 Mac 操作项目，模型请求发往 Anthropic。](docs/assets/overview.svg)

让 Claude 修一个 Bug，改动会直接出现在 Mac 的编辑器里。它用本机已有的依赖跑测试，你可以用 `git diff` 查看结果。**项目只保留一份，无需同步。**

官方 Claude Code 在 VPS 上登录、保存会话，模型请求走 VPS 的网络。Tailscale 负责连通 Mac 和 VPS，Mac 日常上网仍走原来的网络。使用期间，发起会话的 Mac 要保持唤醒，项目盘也要在线。

> **[v1.3.1](https://github.com/a1461750564/claude-vps-mac/releases/tag/v1.3.1) · 按目录授权，减少本机信息外露**
>
> 在 Mac 哪个项目目录输入 `claude`，就临时授权哪个目录。最后一个本地启动器退出后，授权失效。Bash 返回的混合日志和常见 `ls -la` 清单会隐藏敏感字段，源码和补丁保留原文。
>
> **升级前请看[迁移步骤](#升级到-v131)。** 从 v1.2.0 或更早版本升级，要先在每台 Mac 配置受限回连入口。启动器只走 Tailscale，已移除公网 SSH 回退。

**[两台 Mac 共用一台 VPS](docs/deploy.md#接入第二台-mac)**　在哪台 Mac 输入 `claude`，VPS 就回连哪台。两台可以同时工作，即使项目路径相同，也各自读写、搜索、跑测试和续聊。

双机只接受已登记的 Tailscale 来源。设备无法识别或回连失败时会停止，不会改连另一台。适用于同一个人的两台可信 Mac，Claude 登录、额度、全局配置和 VPS 资源共用。[使用边界与验收](docs/operations.md#双机验收与回退)

## 快速开始

已有部署请先看[升级步骤](docs/operations.md#升级部署)。第一次安装先配好一台 Mac 和一台 VPS，需要时再[接入第二台](docs/deploy.md#接入第二台-mac)。

### 1. 准备两台机器

| 准备项 | 需要什么 |
| --- | --- |
| [Mac](docs/setup-mac.md) | 远程登录、项目专用强制命令、系统 Python 3、`sandbox-exec`、Git 和 ripgrep。项目工具需要在受限环境里复验。 |
| [VPS](docs/setup-vps.md) | Debian 12，x86_64 或 ARM64，至少 4 GB 内存。需要 root 管理 SSH、TUN、支持 [`contain_symlinks`](docs/setup-vps.md#检查-sshfs-链接保护) 的 SSHFS 和普通用户可用的 FUSE 挂载及私有挂载命名空间。 |
| [双向连接](docs/deploy.md#向导开始前) | 两端加入同一 Tailscale 私网。新装分别配置管理、日常登录和 VPS 回连 Mac 的 SSH 密钥与主机校验。Mosh 可选。 |
| Claude 账号 | 准备自己的账号和可用订阅。等向导提示后，在 VPS 的普通账号 `claude` 下登录。当前桥接要求 Claude Code 2.1.314 或更高版本。 |

**安装或登录 Claude Code 前**，先核实 VPS 访问 Anthropic 时实际使用的出口 IP 和地区，按该地区设置[时区和 UTF-8 语言环境](docs/setup-vps.md#配置-claude-出口的时区与语言)，确认系统时钟已同步。向导会核对设置，实际出口地区需要自己确认。

### 2. 在 Mac 下载并预览

首次安装用 Git 获取 v1.3.1。安装器依赖 `.git`，请保留仓库元数据。两台 Mac 共用 VPS 时，两边选用同一标签。

```bash
git clone --branch v1.3.1 https://github.com/a1461750564/claude-vps-mac.git
cd claude-vps-mac
scripts/cvm install mac --dry-run
```

最后一条命令只在本机检查启动器冲突。Mac 已装 Claude Code 或预览显示 `unmanaged` 时，先看[如何保留原生入口](docs/setup-mac.md#与本机原生-cli-共存)。

### 3. 运行向导并验收

按[向导准备清单](docs/deploy.md#向导开始前)完成两端配置后，在仓库目录逐条运行。

```bash
scripts/cvm setup --dry-run
scripts/cvm setup
```

第一条联网验证双向 SSH、启动账号和临时授权，预览安装计划。确认无冲突后再运行第二条。按提示选择偏好、确认写入并完成官方登录，向导会运行基础体检。

向导默认启用[中文状态栏](docs/operations.md#中文状态栏)并[关闭可选遥测](docs/setup-vps.md#5-cli-设置与全局规则)。272K 自动压缩窗口、1 小时提示词缓存、跳过工具权限询问均需单独选择。已有个人设置会保留，遇到冲突时向导会停下。

[模型配置示例](examples/claude-preferences.json)使用 `opus` 别名，Opus 5.6 的推理等级示例为 `medium`。向导不会写入模型和推理等级。选用 Opus 5.6 时，Claude Code 需为 [2.1.354 或更高版本](https://code.claude.com/docs/en/model-config)。

安装完成后，在仓库里运行深度体检并查看结果。

```bash
scripts/cvm doctor --deep
scripts/cvm status
```

深检用临时项目验证读写、符号链接限制、搜索、命令路由和断连清理，分别核对 Mac 项目和 VPS 直登的启动参数及 VPS 用户设置，不发送模型对话。确认两端版本一致、`status` 显示本次深检通过时间后，再开新会话完成[真实工具验收](docs/operations.md#首次验收)。

## 日常使用

**进入想让 Claude 操作的目录**，按需选择一条命令。比如在 `app/src` 启动，授权范围就只有 `src`。要操作整个仓库，请从仓库根目录启动。

```bash
claude          # 开始对话
claude -c       # 继续这个项目最近的会话
claude --resume # 选择一条旧会话
claude-ssh      # 指定使用 SSH
claude-mosh     # 临时尝试 Mosh
```

同一目录的多个窗口共享授权和 SSHFS 挂载，关闭其中一个不影响其余窗口。避免同时写同一文件。不同项目请从各自目录启动，父子目录不允许同时授权。

`claude` 只走 Tailscale。Mosh 暂时断网但本地进程还在时可恢复。正常退出用 `/exit`。最后一个本地启动器退出或被强制结束后，VPS 可能暂时保留空闲挂载，但旧授权已经失效。重新运行 `claude -c` 会申请新的授权。

**续接旧会话**　旧会话的提示快照和历史中可能保留以前的环境说明。升级后想确认新的启动行为，请新开会话。启动器保留你手动指定的 CLI 参数。

[中文状态栏](docs/operations.md#中文状态栏)第一行紧凑显示模型、英文推理等级（如 `xhigh`）、缓存剩余时间、命中率和输出速度（`t/s`），省去项目目录和 Git 分支。第二行用一长两短的进度条显示**上下文、5 小时额度和 7 天额度的已用比例**。上下文用量和窗口上限以 `k` 显示，例如 `108k/272k`。56 列窄窗仍保留三条进度和两项额度的重置倒计时。

第一次可以让 Claude 用 Bash 执行 `uname -s`。返回 `Darwin` 表示命令跑在 Mac 上，无需打印项目路径。需要在 VPS 上执行某条命令时，在末尾加 `#vps`，例如 `uname -s #vps` 应返回 `Linux`。

### 工具在哪里运行

| 操作 | 执行位置 |
| --- | --- |
| Bash、Monitor 的项目命令 | 默认回到 Mac，使用本机依赖和工具链 |
| 项目内的 Git、Glob、Grep | 通常在 Mac 调用 Git 和 `rg`，把结果传回 VPS |
| Read、Edit、Write、NotebookEdit | 在 VPS 执行。通过 SSHFS 读写 Mac 项目，也能按 VPS 权限访问服务器文件 |
| 登录、模型请求、会话记录 | VPS 上的官方 Claude Code |
| 项目 Hook、MCP、插件 | 取决于各自配置，需单独核对 |

### Claude 在项目会话里能看到什么

VPS 挂载项目时显式启用 `contain_symlinks`。普通相对链接（如 `src/main.py`）可用。目标为绝对路径或含 `..` 路径段的链接，即使最终指向项目内部，SSHFS 也会拒绝解析。部分依赖目录可能受影响。Mac 上直接运行的项目命令仍按 Mac 沙箱规则访问文件。

**Mac 上的文件**　从哪个目录启动，Mac 就只授权这个项目。回连命令、SFTP 和搜索继续受 Mac 动态目录沙箱约束。其他 Mac 项目和个人主目录不会因此开放。

**VPS 上的文件**　从 Mac 开新会话、续聊或直接登录 VPS，都沿用 Claude Code 和 VPS 账号的权限。可以让 Claude 维护 VPS 的 `/home/claude/.claude/CLAUDE.md`、Skills 和 Hooks。登录同一账号的两台 Mac 共用这些配置。

**权限变化**　VPS 原生文件工具也可能访问项目外的其他文件，包括该账号有权读取的凭据。免确认模式下尤其要注意。旧版升级需[核对两个全局开关](docs/setup-vps.md#5-cli-设置与全局规则)，再重开会话。

回到 Mac 的项目命令及其子进程默认使用 VPS 的时区和语言。每个项目在仓库外有自己的 `HOME`、缓存和临时目录，SSHFS 不共享这些目录。项目盘重新挂载后，只要卷 UUID、路径和目录编号不变，就能复用缓存。临时目录和缓存缺失时自动补建。当前用户重建的目录权限过宽时，下次调用会收紧到 `0700`，保留已有文件。符号链接和其他用户的目录仍会被拒绝。

启动器只带入 Mac 全局 Git 姓名和邮箱，项目自己的署名优先。使用固定工具路径，Homebrew 的 `lib` 只读。允许 IP 联网和系统 DNS 解析，限制 Docker 和 SSH 代理套接字、Apple Events 和 `open`。依赖个人凭据、全局 Git 钩子或其他目录的工具需要复验，详见[动态目录沙箱](docs/setup-mac.md#动态目录沙箱)。Mac 普通终端和桌面应用保持原样。

| 场景 | Claude 看到的内容 |
| --- | --- |
| 打开项目 | 启动器默认只追加一句「当前项目命令运行于 macOS，使用 Bash 3.2 和 BSD 命令行工具。」两台机器的工作目录均使用 `projects/<摘要>`，不显示 A/B 标签。[自动 Git 快照](docs/operations.md#自动注入的上下文)和内置提交、PR 提示仍关闭 |
| 用 Bash 查询路径和身份 | `pwd` 在项目根目录显示 `[project]`，这是显示占位符。用户名和主机名显示 `[redacted]`，常见 Git 提交头显示 `Author: [name] <[email]>` |
| 用 Bash 查看 Git 历史 | `git log`、`git show` 的常见日期头和 `git blame` 默认时间按 VPS 时区显示，按提交时刻处理夏令时。原始提交、作者身份和时间戳保持不变 |
| 查询本机环境 | 回连工具不能直接读取 `/etc/localtime` 和常用全局语言偏好。常见主机和网卡查询、单独返回的 IP、可识别的定位 JSON 和认证头会被遮住 |
| 查看运行日志和文件清单 | 日志前后夹着完整 JSON 或单行 Python 字典时，按字段隐藏 IP、定位、邮箱和令牌等信息。`ls -la` 的常见长列表显示 `[owner]`、`[group]`，保留文件名、权限和大小 |
| 查看项目文件 | SSHFS 和 Mac 搜索通道拒读[指定的凭据文件](docs/setup-mac.md#凭据文件)。例如 `.env` 和 `.npmrc` 受限，`.env.example` 正常。Mac 构建仍可加载项目配置 |

**仍需信任运行的项目代码。** Mac 命令联网仍走本机出口，远端服务可以看到来源 IP。脚本可以读取构建所需的配置并输出或发送内容。个人规则、历史会话、源码和补丁里已有的敏感内容不会被清洗。[返回脱敏](docs/operations.md#bash-返回脱敏)只处理可识别的结果，另对部分失败命令的标准错误提前过滤。不会修改真实文件、Git 署名、管道或重定向。

`scripts/cvm doctor --deep` 会[检查工具环境与隐私设置](docs/operations.md#隐私隔离检查)。Mac 沙箱不可用、VPS 无法隔开挂载、隔离后 SSH 回连失败或能打开测试项目的父目录时停止。默认自动批准仍会提示风险。

[架构与路由细节](docs/architecture.md) · [组件安装位置](docs/architecture.md#组件) · [多会话使用](docs/operations.md#多会话与容量)

## 维护与升级

**在 Mac 的 `claude-vps-mac` 仓库目录里**运行维护命令。

| 命令 | 用途 |
| --- | --- |
| `scripts/cvm status` | 查看双向连接、两端版本、CLI 版本和上次深检结果 |
| `scripts/cvm setup --add-mac --dry-run` | 在第二台 Mac 预检回连和本机安装，保留 VPS 现有设置 |
| `scripts/cvm sessions` | 查看本机的活跃项目、会话和 VPS 可用内存 |
| `scripts/cvm list-old-workspaces` | 只读查看 Mac [新版运行目录](docs/operations.md#核对项目运行目录)对应的项目路径、占用、最后使用时间和原项目状态 |
| `scripts/cvm doctor` | 检查启动器、脚本、账号和路由设置 |
| `scripts/cvm doctor --deep` | 在临时项目验证两端协作 |
| `scripts/cvm upgrade --dry-run` | 预览两端脚本将如何更新 |
| `scripts/cvm rollback VERSION --dry-run` | 预览回到 `status` 列出的共同历史版本 |
| `scripts/cvm uninstall --dry-run` | 预览移除桥接脚本和匹配的设置 |

### 升级到 v1.3.1

在旧版仓库用 `scripts/cvm status` 记录版本和回退点，备份个人配置。退出项目会话，正常卸载空闲挂载。先按[升级与回退](docs/operations.md#升级部署)核对当前部署，尤其是旧版 SSH 授权和 Hook。

| 当前部署 | 迁移注意事项 |
| --- | --- |
| v1.2.0 或更早 | 确认 Tailscale 双向连通和 [SSHFS 链接保护](docs/setup-vps.md#检查-sshfs-链接保护)。每台 Mac 先配置[受限入口](docs/setup-mac.md#动态目录沙箱)，替换旧的项目专用宽权限授权并关闭旧复用连接。第二台 Mac 已有会话时，提前记下会话 ID |
| v1.2.1 开发版 | 逐台备份并更新 Mac 受限入口。升级启动器后，按[旧版设置迁移](docs/setup-vps.md#5-cli-设置与全局规则)核对 VPS 的两项文件读写限制 |
| v1.3.0 开发版 | 保留已有 Mac 受限入口、SSH 授权、Hook 注册和权限模式。预期只有 VPS 的 Bash 路由脚本内容变化 |

在第一台 Mac 用 v1.3.1 仓库运行 `scripts/cvm upgrade --dry-run`，核对后执行 `scripts/cvm upgrade`。共享 VPS 只升级一次。第二台 Mac 使用同一版本，预览 `scripts/cvm install mac --dry-run` 后执行 `scripts/cvm install mac`。安装器不会替换管理员安装的 Mac 受限入口，也不会改写 Claude 个人设置。

逐台运行 `scripts/cvm doctor --deep` 和 `scripts/cvm status`，确认本次深检通过后再启动项目。脱敏检查用虚构样例，无需查询真实 IP 或账号。[验证记录](docs/validation.md#v131-发布前验证) · [安装记录与备份](docs/operations.md#维护命令)

## 实测效果

原部署在同一仓库做过以下对照。把 Git 和搜索放回 Mac，可以减少跨网逐个读取文件的次数。

| 操作 | VPS 经 SSHFS 扫描 | 在 Mac 执行 Git 或搜索 |
| --- | ---: | ---: |
| 从启动到发出首个模型请求 | 42.4 秒 | 5.6–7.2 秒 |
| Glob 枚举文件 | 73.9 秒 | 0.80 秒 |
| Grep 搜索文本 | 13.7 秒 | 0.75 秒 |

以上是 2026 年 10 月的历史样本。启动测试使用 30 个文件的仓库，搜索只计 `rg` 阶段，取 3 次中位数。Read 和 Edit 仍经 SSHFS 读写，不缓存文件内容，跨网操作可能需要数秒。[测量方法](docs/deployment-experience.md) · [原始数据](docs/validation.md#搜索路由测量)

## 常见问题

**输入 `claude` 仍打开本机版本，或者要求输入服务器密码？**

用 `type -a claude` 核对实际入口，再检查[日常 SSH 别名和密钥](docs/setup-mac.md#日常-ssh-入口)。旧配置可能仍沿用管理入口。

**终端能对话，为什么项目打不开？**

私网预检失败时启动器会停止。已连接的 Mosh 可能暂时保留画面，文件和命令通道仍需要有效的 Mac 启动器、Tailscale 和在线的项目盘。见[诊断顺序](docs/operations.md#诊断顺序)。

**怎么确认升级后还能正常改代码？**

先跑深检，再按[更新后复检](docs/operations.md#cli-更新后复检)检查真实工具。如果普通项目命令返回 `Linux`，先暂停构建和写入，检查[路由 Hook](docs/operations.md#故障处理)。

## 项目目录

| 目录 | 内容 |
| --- | --- |
| [docs/](docs/README.md) | 安装、使用、维护、架构与验证记录 |
| [examples/](examples/README.md) | SSH、启动器、路由和个人偏好的配置模板 |
| [scripts/](scripts/) | [管理命令](scripts/cvm)、[Mac 启动器](scripts/mac/)和 [VPS 脚本](scripts/vps/) |
| [tests/](tests/) | Python 标准库测试，见[运行方式](docs/validation.md#开发与测试)和 [CI](https://github.com/a1461750564/claude-vps-mac/actions/workflows/ci.yml) |
