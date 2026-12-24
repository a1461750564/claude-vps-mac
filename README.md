# claude-vps-mac

**在 Mac 终端输入 `claude`，让 VPS 上的官方 Claude Code 直接修改 Mac 上的项目。**

[首次部署](docs/deploy.md) · [日常使用](#日常使用) · [升级](docs/operations.md#升级部署) · [文档](docs/README.md) · [更新日志](CHANGELOG.md)

![Mac 通过 SSH 或 Mosh 连接 VPS。VPS 上的 Claude Code 回连 Mac 操作项目，模型请求发往 Anthropic。](docs/assets/overview.svg)

让 Claude 修一个 Bug，改动会直接出现在 Mac 的编辑器里。它用本机已有的依赖跑测试，你可以用 `git diff` 查看结果。**项目只保留一份，无需同步。**

官方 Claude Code 在 VPS 上登录、保存会话，模型请求走 VPS 的网络。Tailscale 负责连通 Mac 和 VPS，Mac 日常上网仍走原来的网络。使用期间，发起会话的 Mac 要保持唤醒，项目盘也要在线。

> **权限与隐私**　建议让 VPS 回连[独立的 Mac 标准账号](docs/setup-mac.md#独立开发账号)，只授权需要的项目。日常账号继续使用原来的终端和启动器。共用账号时，Bash 也能访问该账号可读的其他文件。文件内容和命令输出可能进入会话记录及模型上下文。

**v1.2.0 开发版 · [两台 Mac 共用一台 VPS](docs/deploy.md#接入第二台-mac)**　在哪台 Mac 输入 `claude`，VPS 就回连哪台。两台可以同时工作，即使项目路径完全相同，也各自读写、搜索、跑测试和续聊。无需手动切换 IP。

双机只接受已登记的 Tailscale 来源。设备无法识别或回连失败时会停止，不会改连另一台。适用于同一个人的两台可信 Mac，Claude 登录、额度、全局配置和 VPS 资源共用。[使用边界与验收](docs/operations.md#双机验收与回退)

## 快速开始

已有部署请先看[升级步骤](docs/operations.md#升级部署)。第一次安装先配好一台 Mac 和一台 VPS，需要时再[接入第二台](docs/deploy.md#接入第二台-mac)。

### 1. 准备两台机器

| 准备项 | 需要什么 |
| --- | --- |
| [Mac](docs/setup-mac.md) | 开启远程登录。登录账号能读写项目，能运行系统 Python 3、Git、ripgrep 和项目工具。 |
| [VPS](docs/setup-vps.md) | Debian 12，x86_64 或 ARM64，至少 4 GB 内存。需要 root 管理 SSH、TUN 设备和普通用户可用的 FUSE 挂载。 |
| [双向连接](docs/deploy.md#向导开始前) | 两端加入同一 Tailscale 私网。新装分别配置管理、日常登录和 VPS 回连 Mac 的 SSH 密钥与主机校验。Mosh 可选。 |
| Claude 账号 | 准备自己的账号和可用订阅。等向导提示后，在 VPS 的普通账号 `claude` 下登录。已有 CLI 需为 2.1.295 或更高版本。 |

**安装或登录 Claude Code 前**，先核实 VPS 访问 Anthropic 时实际使用的出口 IP 和地区，按该地区设置[时区和 UTF-8 语言环境](docs/setup-vps.md#配置-claude-出口的时区与语言)，确认系统时钟已同步。向导会核对设置，实际出口地区需要自己确认。

### 2. 在 Mac 下载并预览

在 [GitHub 发布页](https://github.com/a1461750564/claude-vps-mac/releases)确认目标标签后，在 Mac 终端用 Git 下载对应版本。以下命令以单机版 `v1.1.1` 为例。双机需使用包含 v1.2.0 功能的同一份干净提交。安装器需要 Git 版本记录，请保留 `.git` 目录。

```bash
git clone --branch v1.1.1 https://github.com/a1461750564/claude-vps-mac.git
cd claude-vps-mac
scripts/cvm install mac --dry-run
```

最后一条命令只在本机检查启动器冲突。Mac 已装 Claude Code 或预览显示 `unmanaged` 时，先看[如何保留原生入口](docs/setup-mac.md#与本机原生-cli-共存)。

### 3. 运行向导并验收

按[向导准备清单](docs/deploy.md#向导开始前)完成两端配置后，在同一个仓库目录逐条运行。把 `dev` 换成已准备好的 Mac 开发账号短名。若选择共用当前账号，两条命令都去掉 `--mac-user dev`。

```bash
scripts/cvm setup --mac-user dev --dry-run
scripts/cvm setup --mac-user dev
```

第一条联网验证双向 SSH、检查回连账号能否读取本仓库，并预览安装计划。确认无冲突后再运行第二条。按提示选择偏好、确认写入并完成官方登录，向导会运行基础体检。

向导默认启用[中文状态栏](docs/operations.md#中文状态栏)并[关闭可选遥测](docs/setup-vps.md#5-cli-设置与全局规则)。272K 自动压缩窗口、1 小时提示词缓存、跳过工具权限询问均需单独选择。已有个人设置会保留，遇到冲突时向导会停下。

[模型配置示例](examples/claude-preferences.json)使用 `opus` 别名，Opus 5.6 的推理等级示例为 `medium`。向导不会写入模型和推理等级。选用 Opus 5.6 时，Claude Code 需为 [2.1.354 或更高版本](https://code.claude.com/docs/en/model-config)。

安装完成后，在仓库里运行深度体检并查看结果。

```bash
scripts/cvm doctor --deep
scripts/cvm status
```

深检用临时项目验证读写、搜索、命令路由和断连清理，不发送模型对话。确认两端版本一致、`status` 显示本次深检通过时间后，再用临时项目完成[真实工具验收](docs/operations.md#首次验收)。

## 日常使用

**在 Mac 终端进入要修改的项目目录**，按需选择一条命令。启动器会拒绝个人主目录和整块磁盘的根目录。

```bash
claude          # 开始对话
claude -c       # 继续这个项目最近的会话
claude --resume # 选择一条旧会话
claude-ssh      # 指定使用 SSH
claude-mosh     # 临时尝试 Mosh
```

`claude` 按配置使用 Mosh 或 SSH。退出会话用 `/exit`。

**续接旧会话**　旧会话的提示快照和历史中可能保留以前的环境说明。升级后想确认新的启动行为，请新开会话。启动器保留你手动指定的 CLI 参数。

[中文状态栏](docs/operations.md#中文状态栏)第一行紧凑显示模型、英文推理等级（如 `xhigh`）、缓存剩余时间、命中率和输出速度（`t/s`），省去项目目录和 Git 分支。第二行用一长两短的进度条显示**上下文、5 小时额度和 7 天额度的已用比例**。上下文用量和窗口上限以 `k` 显示，例如 `108k/272k`。56 列窄窗仍保留三条进度和两项额度的重置倒计时。

第一次可以让 Claude 用 Bash 执行 `uname -s`。返回 `Darwin` 表示命令跑在 Mac 上，无需打印项目路径。需要在 VPS 上执行某条命令时，在末尾加 `#vps`，例如 `uname -s #vps` 应返回 `Linux`。

### 工具在哪里运行

| 操作 | 执行位置 |
| --- | --- |
| Bash、Monitor 的项目命令 | 默认回到 Mac，使用本机依赖和工具链 |
| 项目内的 Git、Glob、Grep | 通常在 Mac 调用 Git 和 `rg`，把结果传回 VPS |
| Read、Edit、Write、NotebookEdit | VPS 上的原生工具通过 SSHFS 直接读写 Mac 文件 |
| 登录、模型请求、会话记录 | VPS 上的官方 Claude Code |
| 项目 Hook、MCP、插件 | 取决于各自配置，需单独核对 |

### Claude 在项目会话里能看到什么

回到 Mac 的命令及其子进程默认使用 VPS 的时区和语言。桥接只从 Mac 登录环境保留 `HOME` 和 `PATH`。Mac 系统设置、普通终端和桌面应用保持原样。依赖其他个人环境变量的构建工具需要单独验证。

| 场景 | Claude 看到的内容 |
| --- | --- |
| 打开项目 | 启动器默认只追加一句「当前项目命令运行于 macOS，使用 Bash 3.2 和 BSD 命令行工具。」两台机器的工作目录均使用 `projects/<摘要>`，不显示 A/B 标签。[自动 Git 快照](docs/operations.md#自动注入的上下文)和内置提交、PR 提示仍关闭 |
| 用 Bash 查询路径和身份 | `pwd` 在项目根目录显示 `[project]`，这是显示占位符。用户名和主机名显示 `[redacted]`，常见 Git 提交头显示 `Author: [name] <[email]>` |
| 用 Bash 查看 Git 历史 | `git log`、`git show` 的常见日期头和 `git blame` 默认时间按 VPS 时区显示，按提交时刻处理夏令时。原始提交、作者身份和时间戳保持不变 |

官方 CLI 仍可提供工作目录和系统信息。个人 `CLAUDE.md`、项目规则、记忆和工具输出仍可能包含环境细节。升级不会改动这些内容。[返回脱敏](docs/operations.md#bash-返回脱敏)只处理能识别的 Bash 成功结果。文件、管道和重定向保留原文。直接查询系统仍可看到实际执行环境。

`scripts/cvm doctor --deep` 会[检查工具环境与隐私设置](docs/operations.md#隐私隔离检查)，包括 1 月和 7 月的 UTC 偏移、Git 时间换算和源码对照。共用日常 Mac 账号或默认自动批准时会提示风险。

[架构与路由细节](docs/architecture.md) · [组件安装位置](docs/architecture.md#组件) · [多会话使用](docs/operations.md#多会话与容量)

## 维护与升级

**在 Mac 的 `claude-vps-mac` 仓库目录里**运行维护命令。

| 命令 | 用途 |
| --- | --- |
| `scripts/cvm status` | 查看双向连接、两端版本、CLI 版本和上次深检结果 |
| `scripts/cvm setup --add-mac --dry-run` | 在第二台 Mac 预检回连和本机安装，保留 VPS 现有设置 |
| `scripts/cvm sessions` | 查看本机的活跃项目、会话和 VPS 可用内存 |
| `scripts/cvm doctor` | 检查启动器、脚本、账号和路由设置 |
| `scripts/cvm doctor --deep` | 在临时项目验证两端协作 |
| `scripts/cvm upgrade --dry-run` | 预览两端脚本将如何更新 |
| `scripts/cvm rollback VERSION --dry-run` | 预览回到 `status` 列出的共同历史版本 |
| `scripts/cvm uninstall --dry-run` | 预览移除桥接脚本和匹配的设置 |

**升级到 v1.2.0**　从第一台 Mac 升级共享 VPS。单机用户保留原登记文件和启动方式。双机用户再从第二台 Mac 运行接入向导。[完整升级步骤](docs/operations.md#升级部署)

- 已使用 v1.1.0 的两项 Hook，先用 `scripts/cvm upgrade --dry-run` 预览。此次只需更新桥接文件，不用重新配置模型或 Hook。
- 从 v1.0.0 升级，先用 `scripts/cvm setup --dry-run` 预览，再用 `scripts/cvm setup` 合并两项 Hook。独立回连账号沿用原来的 `--mac-user` 参数。也可[手动迁移](docs/setup-vps.md#5-cli-设置与全局规则)。

升级后运行 `scripts/cvm doctor --deep` 和 `scripts/cvm status`。遇到文件冲突时先核对[安装记录与备份](docs/operations.md#维护命令)。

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

单机可临时用公网 SSH 接通对话，VPS 回连 Mac 仍需要 Tailscale。双机要从各自的 Tailscale 地址发起连接，公网入口无法选择设备。确认 Mac 已唤醒、项目盘在线，再看[诊断顺序](docs/operations.md#诊断顺序)。

**怎么确认升级后还能正常改代码？**

先跑深检，再按[更新后复检](docs/operations.md#cli-更新后复检)检查真实工具。如果普通项目命令返回 `Linux`，先暂停构建和写入，检查[路由 Hook](docs/operations.md#故障处理)。

## 项目目录

| 目录 | 内容 |
| --- | --- |
| [docs/](docs/README.md) | 安装、使用、维护、架构与验证记录 |
| [examples/](examples/README.md) | SSH、启动器、路由和个人偏好的配置模板 |
| [scripts/](scripts/) | [管理命令](scripts/cvm)、[Mac 启动器](scripts/mac/)和 [VPS 脚本](scripts/vps/) |
| [tests/](tests/) | Python 标准库测试，见[运行方式](docs/validation.md#开发与测试)和 [CI](https://github.com/a1461750564/claude-vps-mac/actions/workflows/ci.yml) |
