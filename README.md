<h1 align="center">claude-vps-mac</h1>

<p align="center">官方 Claude Code 运行在 VPS 上，源码、依赖、构建和测试留在 Mac。</p>

在 Mac 的项目目录输入 `claude`，对话的是 VPS 上以普通用户运行的官方 CLI。订阅登录和模型请求使用 VPS 的网络出口；Bash 命令、git、搜索和文件读写都落在 Mac 的同一个项目目录上。项目只在 Mac 保留一份，不做同步副本。

仓库提供两端桥接脚本、Mac 本地启动器、部署向导和体检命令，以及可按自己环境填写的配置模板。每套部署连接一台 Mac 和一台 VPS，使用者在 VPS 上登录自己的 Claude 账号。

**v1.0.0** · [版本变更](CHANGELOG.md) · [升级已有部署](docs/operations.md#升级部署) · [测试及验收范围](docs/validation.md#稳定版验收清单)

## 一眼看懂怎么用

```text
你在 Mac 终端输入 claude
        │
        │  通过 SSH 或 Mosh 对话
        ▼
VPS 上的官方 Claude Code ── 模型请求 ──→ Anthropic
        │
        │  通过 Tailscale 回连
        ▼
Mac 上的项目目录 ── 读写文件、搜索、运行命令和测试
```

例如让 Claude 改一个测试，改动会直接出现在 Mac 的编辑器里。Mac 需要保持唤醒，项目盘也要在线。VPS 会保存会话，Claude 读到的代码可能进入模型上下文。

## 快速开始

**已有部署升级** 请先看[升级步骤](docs/operations.md#升级部署)。VPS 上的 Claude Code 至少需要 2.1.295，更新前先退出项目会话。用 `cvm setup` 迁移本项目的 Hook，或按[手动配置](docs/setup-vps.md#5-cli-设置与全局规则)将它单独注册为 `Bash|Monitor` 并设置 `"onFailure": "block"`。`install` 和 `upgrade` 只处理桥接文件。

先确认两端满足以下条件。用户名、项目路径、SSH 端口和工具安装位置按自己的机器填写。

| 对象 | 准备条件 |
| --- | --- |
| Mac | Tailscale、远程登录、`/usr/bin/python3`、Git 和 ripgrep。登录账号可读写项目及其所在磁盘，非交互登录环境能找到项目工具链。 |
| VPS | Debian 12，x86_64/ARM64、至少 4 GB 内存，检查 CLI、日志与备份所需的磁盘余量。可通过 SSH 以 root 登录，具备 TUN、`/dev/fuse` 和普通用户 FUSE 挂载能力。官方 CLI 使用固定账号 `claude` 与 `/home/claude`。[系统准备](docs/setup-vps.md#1-系统与网络前提) |
| Claude 出口 | **安装和登录 Claude Code 前必须完成：** 确认实际公网出口 IP 及地区，将服务器时区、语言与之匹配，使用 UTF-8 并确认时钟同步。再固定 VPS 用户的 CLI 环境，防止 SSH/Mosh 传入的 Mac 语言覆盖它。[配置步骤](docs/setup-vps.md#配置-claude-出口的时区与语言) |
| 连接与账号 | 两端加入同一 tailnet，核对并固定主机密钥。新装分开准备[日常 SSH](docs/setup-mac.md#日常-ssh-入口)、管理 SSH 和 VPS 回连 Mac 的授权。准备自己的 Claude 账号与可用订阅，Mosh 可选。 |

在 Mac 上用 Git 克隆仓库。安装器需要 Git 历史来识别版本，直接解压 GitHub 的源码压缩包无法完成安装。

```bash
git clone --branch v1.0.0 https://github.com/a1461750564/claude-vps-mac.git
cd claude-vps-mac
```

**先看本机入口有没有冲突。** 在仓库目录运行 `scripts/cvm install mac --dry-run`。这一步可离线执行，无需 `launcher.json`，也不会改动现有入口。看到 `unmanaged` 时先看[入口共存](docs/setup-mac.md#与本机原生-cli-共存)。

**新装推荐使用部署向导。** 按[部署准备](docs/deploy.md#向导开始前)配置两端系统、Tailscale、双向 SSH 和 VPS 普通账号。在持有项目的 Mac 上运行下面两条命令，先联网预览，再交互安装。

```bash
scripts/cvm setup --dry-run
scripts/cvm setup
```

向导通过 VPS 回连 Mac，实际读取本仓库的 `README.md`，再展示待安装文件与可选偏好。实际出口地区由你核实，时区或语言不匹配、时钟未同步都会停止。输入 `setup` 确认后，向导才会按需安装官方 CLI、两端脚本和启动器，按键合并用户设置。安装使用预览时的文件。等待 CLI 安装或登录时，如果仓库换了提交或启动器配置发生变化，向导会停止。先核对已完成的步骤，再重新预览。

**日常使用普通账号。** 新装时 `claude` 和 `claude-ssh` 直接登录 VPS 的 `claude`，管理操作单独认证。希望限制回连 Mac 的权限，可在预览和安装时都加 `--mac-user 开发账号名`，先按[独立开发账号](docs/setup-mac.md#独立开发账号)准备好项目访问权限。

中文状态栏和关闭可选遥测默认选中。272K 压缩窗口、1 小时缓存和跳过权限询问默认不选。普通模式下，Bash 和 Monitor 的 shell 命令改写后都请求确认。只有 CLI 报告当前模式为 `bypassPermissions` 时才返回自动批准。旧设置会保留，请核对[权限模式](docs/setup-vps.md#5-cli-设置与全局规则)。

首次官方登录由你在 VPS 的 `claude` 账号下完成，随后向导执行 `scripts/cvm doctor`。需要手动安装或只更新桥接文件时，见[分步安装](docs/deploy.md#分步安装)。

体检核对两端脚本、私网路由接口、官方 CLI、回连账号、Mac 的 Git/rg、当前 PATH 中的启动入口和 Hook。实际终端还应运行 `type -a claude` 与 `type -a claude-ssh`，确认优先使用本地启动器。首次使用在临时项目目录运行 `claude-ssh --version` 和 `claude-ssh`，按 [首次验收](docs/operations.md#首次验收) 完成读写、搜索、执行主机与进程清理检查。配置 Mosh 后再验交互会话。

部署前先核实 Claude 的实际出口，按出口地区设置 VPS 时区与语言。安装后，`status` 和 `doctor` 会复查时钟同步，以及系统和 Claude 用户设置中的时区、语言是否一致。实际 IP 归属和会话生效值仍需按 [SSH/Mosh 运行环境验收](docs/operations.md#运行环境验收) 核对。后续升级、回退或卸载按 [维护步骤](docs/operations.md#升级部署) 操作，保留官方 CLI、账号数据与共享服务。

路由 Hook 的配置与模型、压缩窗口、缓存、隐私等个人偏好分别提供在 [claude-settings.json](examples/claude-settings.json) 和 [claude-preferences.json](examples/claude-preferences.json)。后者可按需合并，已有设置按键保留。

可选的 Python 中文状态栏显示上下文、输出速度、缓存倒计时和额度。通过 VPS 用户设置启用，SSH 和 Mosh 都可显示。[启用中文状态栏](docs/setup-vps.md#7-可选中文状态栏)

## 安装后的维护

在持有项目的 Mac 上进入仓库目录。开多个终端时，先用 `sessions` 看当前谁在用同一目录。维护前看 `status`，安装或更新后再做深度体检。

| 想做什么 | 命令 |
| --- | --- |
| 查看活跃项目、会话 PID 和 VPS 可用内存 | `scripts/cvm sessions` |
| 查看 Mac、VPS 的安装版本、双向连接、官方 CLI 和中断进度 | `scripts/cvm status` |
| 检查脚本、挂载入口和路由配置 | `scripts/cvm doctor` |
| 用临时项目检查读写、Git/rg 执行位置、Bash 和 Monitor 的 Hook、并发回连与断连清理 | `scripts/cvm doctor --deep` |
| 预览从当前仓库升级两端桥接脚本 | `scripts/cvm upgrade --dry-run` |
| 预览回到两端都有记录的版本 | `scripts/cvm rollback VERSION --dry-run` |
| 预览卸载桥接，保留原生 Claude、订阅登录和个人数据 | `scripts/cvm uninstall --dry-run` |

深度体检前后核对两端清单、链接、属主和权限。记录缺失、文件偏离或项目 Git/rg 测试留在 VPS 都会失败。体检不发模型对话，真实工具调用仍需[首次验收](docs/operations.md#首次验收)。

把 `VERSION` 换成 `status` 列出的完整历史版本名。最后三项去掉 `--dry-run` 后仍需在终端确认。卸载前须先退出会话、解除项目挂载，之后单独撤销专用 SSH 授权。详见[维护流程和中断恢复](docs/operations.md#维护命令)。

## 架构

```mermaid
flowchart LR
    subgraph MAC["Mac：源码与工具链"]
        T["终端<br/>claude 启动器"]
        P[("项目目录<br/>依赖 · 构建 · 测试")]
        G["进程组守护<br/>/bin/bash"]
        C["scripts/cvm<br/>安装 · 体检 · 维护"]
    end
    subgraph VPS["VPS：官方 CLI 与订阅登录"]
        D["旧配置的 root 分发器<br/>runuser → claude"]
        L["claude-mac<br/>校验 · 挂载 · 会话环境"]
        CLI["Claude Code CLI"]
        H["路由 Hook → mac-run"]
        W["PATH 包装<br/>mac-git · mac-rg"]
        MP["mac-project"]
        M["SSHFS 挂载"]
    end
    A(["Anthropic"])

    T -->|"对话：Mosh / SSH 登录 claude"| L --> CLI
    T -.->|"旧入口"| D --> L
    CLI -->|"Bash / Monitor 命令"| H --> MP
    CLI -->|"内部 git、Glob / Grep"| W --> MP
    CLI -->|"Read / Edit / Write"| M
    MP -->|"操作：SSH（Tailscale）"| G --> P
    M -->|"SFTP"| P
    CLI -->|"模型：HTTPS，VPS 出口"| A
    C -.->|"部署：管理 SSH"| VPS
```

### 四条通道

| 通道 | 路径 | 承载 |
| --- | --- | --- |
| 对话 | Mac 终端 → Mosh（已配置时优先）或 SSH，经 Tailscale → VPS | 按键和终端画面 |
| 操作 | VPS → SSH，经 Tailscale、固定主机密钥 → Mac | 命令通道承载 Bash、CLI 内部 git、Glob/Grep；SFTP 挂载承载文件读写 |
| 模型 | VPS 上的 CLI → HTTPS → Anthropic | 订阅登录与模型请求，使用 VPS 原有出口 |
| 部署 | Mac 仓库 → 管理 SSH（root）→ VPS | `cvm` 安装与体检，不参与日常对话 |

Tailscale 只连通两端私网，不设出口节点、不接管 DNS。Mosh 只监听 VPS 的 Tailscale 地址。

### 每种工具在哪里执行

| 调用 | 执行位置 | 机制 | 实测 |
| --- | --- | --- | --- |
| Bash、Monitor 的 shell 命令（默认） | Mac 的 `/bin/bash`，独立进程组 | PreToolUse hook → mac-run → mac-project | Bash 约 0.5 s/次，Monitor 未单测 |
| 命令首行或末行末尾带 `#vps`、单独 `cd`，或运行只在 VPS 存在的程序（mac-project、`~/.claude` 下的技能脚本、scratchpad 脚本） | VPS | 显式 `#vps` 原样执行；自动识别的 VPS 程序与项目工具链或项目脚本混写时拒绝 | — |
| Read / Edit / Write / NotebookEdit | VPS 进程读写 Mac 文件 | SSHFS 实时挂载，不缓存内容，同步写入 | 读写链路：Read 约 3 s，Edit 约 3–4 s；Write / NotebookEdit 未单独测量 |
| CLI 内部 git（会话上下文、diff、worktree） | Mac | PATH 上的 mac-git | 约 0.5 s/次 |
| Glob / Grep | Mac 上的 rg | `USE_BUILTIN_RIPGREP=0` 加 PATH 上的 mac-rg | 本仓库 rg 阶段约 0.8 s；完整工具耗时另计 |
| 模型请求、会话记录、订阅登录 | VPS | 官方 CLI | — |
| 项目 hooks、MCP、插件 | 按各自配置与执行方式 | 本项目不自动路由 | — |

路由靠两种机制，都不修改 CLI 本身：

- **Bash 和 Monitor** 通过官方 PreToolUse Hook 改写 shell 命令。Monitor 的 WebSocket 监听仍由 VPS 上的 CLI 处理。
- **CLI 自己调用的 git 和 rg** 都从 PATH 查找，所以只需在 Mac 项目会话的 PATH 最前放包装程序。

项目目录名可以包含中文、空格和引号。命令里优先用相对路径。复杂 Shell 语法无法安全替换挂载路径时，改用 `"$MAC_PROJECT_DIR/文件名"`。`mac-project check` 与 `env CI=1 pnpm test` 这类需要在不同主机执行的命令要分开发。

包装程序只接管挂载内的调用：先把文件路径换成 Mac 路径，经 mac-project 在 Mac 执行，再把结果中的文件路径映射回挂载路径。rg 的正则、glob 和命中文本保持原样。涉及 VPS 路径的调用、版本查询等，仍交给 VPS 上的原程序。

### 一次启动

1. Mac 启动器预检 Tailscale 入口，选择 Mosh 或 SSH。只有明确的私网连接超时或网络不可达才尝试公网 SSH。认证、主机密钥校验失败或原因不明时停止，显示原始错误和路由接口。
2. 新配置直接以 `claude` 启动。旧配置缺少 `session_ssh_alias` 时沿用 root 分发器切换到 `claude`。日常入口认证失败会停止。
3. `claude-mac` 检查 CLI 版本、Hook、Mac 身份和项目路径，拒绝整盘或用户主目录。按项目路径保留会话目录，只复用来源匹配且可访问的 SSHFS 挂载。旧挂载或失效挂载只尝试一次普通卸载和重挂，忙时保留原会话并停止本次启动。
4. 设置 `MAC_PROJECT_DIR`、`MAC_PROJECT_MOUNT` 和 `USE_BUILTIN_RIPGREP=0`，把包装目录放在 PATH 最前。若同一目录已有会话，先提示并发写入风险，再启动官方 CLI。

### 组件

| 仓库文件 | 安装位置 | 运行身份 | 作用 |
| --- | --- | --- | --- |
| `scripts/mac/claude` | Mac `~/.local/bin/claude`，以及 `claude-ssh`、`claude-mosh` 链接 | Mac 用户 | 入口：选择通道、传入项目路径 |
| `scripts/vps/claude-mac-root.sh` | `/root/.local/bin/claude-mac` | root | 只用 `runuser` 切换到 claude |
| `scripts/vps/claude-mac.py` | `~claude/.local/bin/claude-mac` | claude | 校验、挂载、会话环境，启动 CLI |
| `scripts/vps/route-bash-hook.py` | `~claude/.claude/hooks/route-bash-to-mac.py` | claude | Bash 与 Monitor 命令路由，出错时拒绝执行 |
| `scripts/vps/mac-run.py` | `~claude/.local/bin/mac-run` | claude | 映射 cwd 与命令中的挂载路径 |
| `scripts/vps/mac-project.py` | `/usr/local/bin/mac-project` | claude | 固定主机密钥的 SSH；Mac 端进程组守护，断连时清理整组进程 |
| `scripts/vps/mac-git.py` | `~claude/.local/libexec/claude-mac/git` | claude | CLI 内部 git 路由 |
| `scripts/vps/mac-rg.py` | `~claude/.local/libexec/claude-mac/rg` | claude | Glob/Grep 路由，保留命中文本与 JSON 输出 |
| `scripts/vps/claude-statusline-zh.py` | `~claude/.claude/statusline-zh.py` | claude | 可选中文状态栏，随终端宽度调整进度条和换行 |
| `scripts/cvm` | 不安装，在 Mac 仓库目录运行 | Mac 用户；VPS 部分经管理 SSH 以 root 执行 | 向导入口、安装、备份、记录所装提交、体检 |
| `scripts/cvm_setup.py`、`scripts/setup_vps.py` | 不安装，后者通过管理 SSH 在 VPS 内存中运行 | Mac 用户，VPS 检查管理身份后切换至 `claude` | 环境检查、双向连接验证、官方 CLI 安装和设置合并 |
| `scripts/cvm_files.py` | 不安装，两端按需运行 | Mac 用户、VPS root | 清单、备份、版本记录、逐文件校验和恢复 |
| `scripts/cvm_checks.py` | 不安装，通过 SSH 运行 | VPS 普通账号 `claude` | 会话与内存、回连检查、临时项目深度体检 |

### 设计取舍与边界

- **文件走 SSHFS，不做同步副本。** 项目只有一份，不需要处理同步副本的冲突合并；代价是原部署 Read 约 3 s、Edit 约 3–4 s 的链路等待。为了不读到旧内容，只缓存元数据。
- **命令在 Mac 执行。** 使用 Mac 现有的依赖和工具链，避免 Linux 产物（如原生模块、`.venv`）写进 Mac 项目。
- **CLI 保持官方原版。** 路由只改变执行位置，更新后仍需 doctor 和真实工具验收。拦截 Read/Edit 的插件原型未纳入默认链路。
- **路由异常时停止。** 已加载的路由 Hook 遇到脚本异常、丢失或超时时阻止命令执行。启动检查不能证明所有策略下 Hook 都已生效，升级后要核对真实工具的执行主机。已转到 Mac 的 git/rg 调用失败时不在 VPS 重跑。
- **这不是安全沙箱。** Mac 端继承登录账号的全部权限，不限于项目目录。VPS 会保存会话记录和读过的代码，相关上下文也会发送给模型。

详见 [链路与边界](docs/architecture.md)。

## 实测效果

| 指标 | 之前 | 现在 |
| --- | --- | --- |
| 新会话第一个模型请求（30 个文件的仓库） | 启动后 42.4 s，要等 VPS git 经挂载扫描 | 5.6–7.2 s |
| 文件枚举（Glob 的 rg 阶段） | 经 SSHFS 73.9 s | 经 Mac 0.80 s |
| 文本搜索（Grep 的 rg 阶段） | 经 SSHFS 13.7 s | 经 Mac 0.75 s |
| 按键往返 | 经代理绕行约 308 ms | Tailscale 直连约 181 ms |

以上是原部署（Debian 12，2 vCPU / 2 GiB；macOS 15.8；CLI 2.1.296）在 2026-10-13 测得的样本。搜索以 16 个 Python 文件、147 行匹配为负载，各 3 次中位数；这些耗时不包含模型响应及 CLI 后续处理。启动样本为 3 次，按键往返为 60 次。方法和原始数据见 [部署经验与测量](docs/deployment-experience.md) 和 [验证记录](docs/validation.md)。

## 日常使用

在 Mac 的具体项目目录中：

```bash
claude        # 自动选择 Mosh / SSH
claude -c     # 继续本项目最近的会话
claude-ssh    # 强制使用 SSH
```

在对话里执行 `uname -s; pwd`，应返回 `Darwin` 和 Mac 项目路径。确实需要在 VPS 执行的命令，在首行或末行末尾加 `#vps`。正常退出用 `/exit`。

## 常见问题

| 看到什么 | 先怎么做 |
| --- | --- |
| 输入 `claude` 仍打开本机版本，或提示输入服务器密码 | 运行 `type -a claude` 查入口。新装的日常入口用密钥登录，核对[日常 SSH 别名和授权](docs/setup-mac.md#日常-ssh-入口)。 |
| 提示尝试公网 SSH，或能对话却打不开项目 | 先确认 Mac 醒着、项目盘在线。用 `scripts/cvm status` 分别检查两个方向。公网 SSH 只能替代对话入口，[VPS 回连 Mac](docs/operations.md#诊断顺序) 仍需 Tailscale。 |
| 提示本次使用私网 SSH | 可以继续用。运行 `scripts/cvm doctor` 查 Mosh 服务端和端口。如果已进入 UDP 连接阶段才卡住，先查 `scripts/cvm sessions`，避免重复开会话。 |
| Bash 或 Monitor 的 `uname -s` 返回 Linux | 暂停项目命令，确认没有加 `#vps`，运行 `scripts/cvm doctor` 检查入口与路由 Hook。正常应返回 Darwin。 |
| 预览显示 `modified` 或 `unmanaged` | 先核对脚本改动或[原生入口](docs/setup-mac.md#与本机原生-cli-共存)，保留原文件，别直接加 `--adopt`。 |
| `status` 或 `doctor` 报时钟、时区或语言异常 | 按 [VPS 环境检查](docs/setup-vps.md#配置-claude-出口的时区与语言) 核对时间同步、系统语言和用户设置，确认实际出口后再复检。 |
| 升级检查工具、更新 CLI 或调整时区语言后提示缺少深度体检记录 | 运行 `scripts/cvm doctor --deep`，再按[更新后复检](docs/operations.md#cli-更新后复检)验证真实工具。 |

## 文档

| 主题 | 内容 |
| --- | --- |
| [从准备到首次验收](docs/deploy.md) | 按顺序安装官方 CLI、两端桥接脚本与 Mac 启动器 |
| [链路与边界](docs/architecture.md) | 通道、工具路由、一致性、权限与失败回退 |
| [配置 VPS](docs/setup-vps.md) | 普通用户、CLI 登录、SSHFS、hook 与防火墙 |
| [配置 Mac](docs/setup-mac.md) | Tailscale、远程登录、固定主机密钥与启动器 |
| [使用、验收与回退](docs/operations.md) | 环境和工具验收、诊断、升级、定点回退与完整撤除桥接 |
| [部署经验与测量](docs/deployment-experience.md) | 瓶颈、改进、代价及待验收项 |
| [验证记录](docs/validation.md) | 原部署实测、仓库测试与线上切换记录 |
| [变更记录](CHANGELOG.md) | 各版本内容 |

## 开发与测试

测试只用 Python 标准库，不联网、不调用模型：

```bash
python3 -W error::ResourceWarning -m unittest discover -s tests
```

CI 在 Ubuntu 24.04 与 macOS 15（系统 Python）上运行同一套测试。Mac 端进程守护依赖 kqueue，相关用例只在 macOS 上运行。真实 rg 对照用例要求 PATH 中有 `rg`，缺少时会跳过，测试输出会列出原因。真实部署还需完成[首次验收](docs/operations.md#首次验收)，验证自己机器上的读写、工具路由与断连清理。

## 项目范围

项目只部署 Claude 工作流及所需的连接。使用者自己准备可登录的 VPS 和 Mac、双向 SSH 授权与 Claude 订阅；仓库不包含凭据、会话记录或业务项目。

项目依赖和运行环境沿用 Mac 上的现有配置，远程登录进程需要相应的路径与目录权限。[多会话提醒](docs/operations.md#多会话与容量)只比较启动目录，不锁文件。并行修改请分开工作树或指定一个写入者。
