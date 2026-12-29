# 链路与边界

[项目首页](../README.md) · [部署准备](deploy.md) · [工具如何运行](#工具如何运行) · [组件与安装位置](#组件) · [失败与回退](#失败与回退)

在 Mac 项目目录启动会话后，VPS 运行官方 Claude Code，Mac 负责项目文件、依赖、构建和测试。终端对话由 Mac 发起，项目操作由 VPS 回连 Mac。VPS 使用已有的出站网络访问 Anthropic。

## 架构

```mermaid
flowchart TB
    T["Mac 终端 · claude"] -->|"SSH / Mosh"| L["VPS · claude-mac"]
    C["Mac 仓库 · scripts/cvm"] -.->|"管理 SSH"| L
    L -->|"校验账号、挂载项目"| CLI["官方 Claude Code"]
    CLI -->|"HTTPS"| A["Anthropic"]
    CLI -->|"Bash / Monitor"| H["路由 Hook → mac-run"]
    CLI -->|"项目 Git / Glob / Grep"| W["mac-git / mac-rg"]
    CLI -->|"读写文件"| M["SSHFS"]
    H --> MP["mac-project"]
    W --> MP
    MP -->|"SSH 回连"| GATE["Mac 目录授权 · 强制命令"]
    GATE --> G["受限进程组 · Bash"]
    M -->|SFTP| GATE
    GATE -->|受限 SFTP| P["Mac 授权项目"]
    G --> P
    G -->|"项目命令的两路输出"| F["Mac 过滤器 · v1.8.0"]
    F -->|"SSH 回传"| CLI
```

新装通过日常 SSH 直接登录普通账号 `claude`。旧版管理入口会先由 root 分发器切换到这个账号。图中的虚线表示安装和维护，命令执行与文件读写共用 Tailscale 私网。

## 四条通道

| 通道 | 路径 | 作用 |
| --- | --- | --- |
| 对话 | Mac → Mosh 或 SSH → VPS CLI | 按键和终端画面 |
| 操作 | VPS → SSH/Tailscale → Mac | 项目命令、Git、搜索和 SSHFS 文件读写 |
| 模型 | VPS CLI → 官方服务 | 使用 VPS 原有出站网络 |
| 部署 | Mac 仓库 → 独立管理 SSH → VPS | 安装、升级、回退、体检和卸载 |

Tailscale 不设出口节点、不接受子网路由、不接管 DNS。Mosh 仅监听 VPS 的 Tailscale IPv4；其私网 UDP 端口与 Tailscale 公网直连的 41641/UDP 是两层不同用途的端口。

## 一次启动

1. Mac 启动器读取本机私有 JSON，取得当前目录的真实路径和 CLI 参数。
2. 通过 Tailscale 私网预检 OpenSSH 连接。准备使用 Mosh 时，同时检查服务端程序和端口池占用，复用 SSH 主连接。
3. Mac 验证命令与 SFTP 两种沙箱，启动器持锁并把本轮授权传给 VPS。新配置固定日常 SSH 用户为 `claude`，与管理连接分开复用。旧配置没有日常别名时由 root 分发器通过 runuser 切换到 `claude`。
4. VPS 启动器检查 Bash 与 Monitor 路由 Hook 和 CLI 版本，拒绝用户目录和整盘根目录。回连前对照登记与 `ssh -F ~/.ssh/config -G`，在实际连接上核对 Darwin、登录账号、主目录和项目可访问性。
5. 用设备登记和项目路径确定稳定挂载点。SSH 固定公钥验证主机。每次执行命令或多机重连时，桥接会核对登记、实际 SSH 目标和项目绑定。
6. 按设备、目录和授权代次挂载或复用 SSHFS。VPS 在会话私有的挂载命名空间里只映射本轮 SSHFS，设置 `MAC_PROJECT_DIR`、`MAC_PROJECT_MOUNT`，把 git/rg 包装目录放到 PATH 最前，以 `USE_BUILTIN_RIPGREP=0` 启动官方 CLI。

启动器默认只追加一句 macOS 命令环境说明，不描述设备、网络和回连机制。路由由 Hook、命令包装和挂载完成。CLI 进程环境仍保留两项路径和项目绑定供桥接使用，移除终端连接的 `SSH_CLIENT`、`SSH_CONNECTION`、`SSH_TTY` 和 `SSH_AUTH_SOCK`。进程可见的变量与模型收到的文本是两回事。已有会话历史不会重写。

状态目录默认是 `~/claude-vps-mac`。启动器解析符号链接后，以实际路径确定挂载点；已有部署可将这个名称链接到原状态目录，保留会话身份。不要直接搬移正在使用的挂载目录，升级步骤见[操作手册](operations.md#已有部署的状态目录)。

### 两台 Mac 如何分开

双机登记下，VPS 从启动 SSH 的 `SSH_CONNECTION` 读取来源。Mosh 也按建立会话时的 SSH 来源选择，恢复终端时不重新选设备。两台都不传目标别名。发起地址匹配 `primary` 用 `mac-project`，匹配 `secondary` 用 `mac-project-2`。缺少来源、来源未登记、地址重复、从公网进入都会停止。单机登记也必须匹配 Tailscale 来源。

| 项目 | Mac A | Mac B |
| --- | --- | --- |
| 维护命令核验的登记身份 | `a-<摘要>` | `b-<摘要>` |
| CLI 工作目录 | `projects/<路径摘要>`，保留原路径 | `projects/<项目绑定与路径的摘要>` |
| 会话登记与启动锁目录 | `.` | `devices/b-<摘要>/` |
| SSH 连接复用路径 | `~/.ssh/cvm-a-%C` | `~/.ssh/cvm-b-%C` |

v1.8.3 候选版保留 A、B 的算法，后续设备按 `mac-N` 登记，使用 `mac-project-N`、`mN-<摘要>`、`devices/mN-<摘要>/` 和 `~/.ssh/cvm-mN-%C`。挂载目录摘要再包含编号。同路径项目在不同设备上独立，同一设备的同项目窗口继续复用。工具通过挂载目录和项目绑定找出候选设备，只对该设备运行一次 `ssh -G` 核实目标。详见[接入更多 Mac](deploy.md#接入更多-mac)。

v2.0.0 候选版在移除设备后保留其余编号。原格式能表达剩余编号时继续沿用。若缺少 A 或 B 且无法沿用旧格式，使用 `slots` 按原编号登记，例如仅剩 B 仍使用 `mac-project-2`。接入新设备取现存最大编号加一，可能再次用到已移除的末尾编号。复用别名前先核对对应的授权和主机密钥。

多机模式下，`MAC_PROJECT_PEER` 存放按设备身份和项目路径计算的摘要。工作目录、挂载来源和传入 CLI 的绑定值均不含设备编号。两个同路径项目有不同的目录和挂载锁。清理空闲挂载时按来源核对归属。SSHFS 每次建立或重建 SFTP 通道都经 `mac-project sftp` 复查同一绑定。登记或 SSH 目标变了，旧会话会停止相关调用。共享账号仍有权使用已授权的项目，详见[使用边界](operations.md#双机验收与回退)。

启动器和维护命令使用直连 SSH，以免把跳板当成发起机器。排查不同版本的行为时可对照 [Mosh 服务端的 SSH 来源与子进程启动](https://github.com/mobile-shell/mosh/blob/master/src/frontend/mosh-server.cc) 和 [SSHFS 3.7.3 的 ssh_command 处理](https://github.com/libfuse/sshfs/blob/sshfs-3.7.3/sshfs.c#L3680-L3698)。

## 工具如何运行

- Read/Edit/Write/NotebookEdit 使用原生工具，在 VPS 挂载路径读写 Mac 文件。Mac 的 SFTP 和搜索通道共用[凭据文件规则](setup-mac.md#凭据文件)。`mac-rg` 通过 `mac-project search` 请求 `cvm-search-v3` 沙箱，遍历时排除受保护文件，显式路径和符号链接仍受 Mac 策略限制。命中正文和偏移量不做字符串替换。
- 普通开发命令继续使用 `cvm-tool-v2`。`mac-run` 将简单文件查看命令交给搜索沙箱。两种命令和 SFTP 在 Mac 上共用凭据读写限制。普通程序打开项目凭据读取数据时收到 `ENOENT`，保留 Git 所需的文件元数据。v1.5.0 把[日志脱敏](operations.md#bash-返回脱敏)放到 Mac 端。受限入口将同目录的过滤代码交给沙箱内的进程守护程序。它只处理 `mac-run` 发起的命令，分别读取标准输出和标准错误，保留退出码。守护程序分别维护两路输出的状态。先区分文件正文、Git 元数据和日志。处理日志时先识别完整 JSON，再从可见文本定位各个敏感值，合并重叠范围后替换。终端颜色控制符不参与匹配。多行 JSON 最多等待 1 秒，下一行明显不属于当前记录时立即继续。命令内部和写盘的数据不变。CLI 内部的 Git、rg 和 SFTP 仍按各自协议传输。

  设计参考了 [Magpie](https://github.com/yetone/magpie/blob/main/README.zh-CN.md) 在本地替换敏感值的思路、[Presidio](https://github.com/microsoft/presidio/blob/main/presidio-anonymizer/presidio_anonymizer/core/engine_base.py) 按位置处理文本的方式，以及 [Gitleaks](https://github.com/gitleaks/gitleaks/blob/master/README.md#configuration) 的关键词预筛选。实现只用 Python 标准库，无需安装这些项目，也不保存替换前后的映射。
- VPS 上的 `PostToolUse` 只处理成功事件里 SSH 自身产生的复用提示路径和临时授权值。Mac 回传无需等待返回 Hook。没有新增 SSH 往返、后台服务或模型代理。此处理不防范能够自行构造回连请求的 VPS 账号，目录访问仍由 Mac 沙箱约束。
- `Bash|Monitor` 的 PreToolUse Hook 保留 timeout、run_in_background 等输入字段，将 shell 命令包装为 mac-run。Monitor 的 WebSocket 监听不改写。改写后按[当前权限模式](setup-vps.md#5-cli-设置与全局规则)请求确认或自动批准。
- v1.8.2 按命令分隔符和引号定位 `git commit` 的字面说明。先 `git add` 再提交、多次 `-m`、`-am`、`-qm`、`--message` 和 `"$(cat <<'EOF' …)"` 里的纯文本均保留原文。文件参数、重定向目标和可执行脚本仍走原路径转换。动态生成的说明不保证保留字面路径。只有真实的首尾标记注释才触发 `#vps` 路由。
- Mac 进程守护程序只对内部 Git、rg 包装的标准错误单独做路径替换。项目根目录显示为 `[project]`，其他常见本机用户目录、卷名及临时目录前缀显示为 `[local]`。分块时先拼完整行，超过 64 KiB 的单行诊断只返回提示。标准输出仍按原协议传输，搜索命中、补丁、二进制和 SFTP 不套用这项处理。
- mac-run 按 VPS 当前目录定位 Mac 目录。命令中的挂载路径根据所在单引号、双引号或无引号环境转义。当前目录在挂载外，或项目路径含特殊字符且命令含无法可靠解析的命令替换、heredoc、`bash -c` 或 `eval` 等语法时，停止执行并提示回到项目目录或改用相对路径。
- mac-project 通过固定 SSH 别名调用 Mac 系统 Python 守护，同一次连接内先核对实际账号，再在 `/bin/bash` 独立进程组中执行命令，转发 stdin/stdout/stderr 和退出码。
- `mac-project exec` 在项目会话中从 VPS 用户设置选取 `TZ`、`LANG`、`LC_ALL`、`LANGUAGE`。受限入口优先使用固定工具路径，在末尾加入本轮授权的[只读工具入口](setup-mac.md#本机开发工具)。Mac 按目录身份分配独立的 HOME、缓存和临时目录。项目命令可读取启动器按姓名、邮箱生成的 Git 配置，SSHFS 仅映射项目。守护程序只保留必要的账号、路径、Git 和时区语言变量，`mac-run` 再导出两个项目路径变量。
- 启动器只在项目会话的 CLI 进程环境中设置 `CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS=1`，关闭启动时的 [Git 上下文](operations.md#自动注入的上下文)。两个同步 Hook 均可直接启动隔离模式的 Python，避免经由 shell。返回处理发生在命令结束后，不替换 Git 配置或修改提交对象。
- CLI 自身的 git 调用（如 diff、worktree 和旧版的启动快照）经 PATH 上的 mac-git 包装，用同一通道在 Mac 执行。挂载外的目录、参数或环境变量含 VPS 路径、`--version`/`help` 时仍用 VPS git。`rev-parse`、`worktree` 输出中的 Mac 项目路径换回挂载路径；Mac 上设置 `GIT_CEILING_DIRECTORIES`，仓库查找止于项目目录，与挂载上的结果一致。
- Glob/Grep 使用 PATH 上的 mac-rg，在 Mac 本地运行 rg；只映射文件参数与结果中的路径，保留正则、glob、命中文本、JSON 偏移和退出码。VPS 路径、版本/帮助、主机专用处理器或非标准输出格式仍使用 `/usr/bin/rg`。已选择 Mac 路由的调用若 SSH 失败，不会在 VPS 重新搜索。两端都需要 rg；切换设置只属于 Mac 项目会话。[官方环境变量说明](https://code.claude.com/docs/en/env-vars)
- 启动前注册断线监听，监听失败报错退出，已启动的命令按进程组清理。命令结束、超时或通道关闭时清理整个进程组；持续服务需让主进程保持前台，并使用工具的 run_in_background。
- 命令首行或末行末尾的 `#vps`、单独 cd 不走 Mac 包装。单独 cd 用来保存原生 Bash 的 cwd；export 不跨调用保存。
- hook 按 shell 词法找出各简单命令的程序（解释器取其脚本，heredoc 正文视为数据）。可识别 `env`、`command`、`timeout` 及它们的组合。无法确定这些包装实际执行的程序，又混有 VPS 专属程序时，拒绝并提示拆分。程序只在 VPS 存在时整条留在 VPS：mac-project、`~/.claude` 下的技能脚本、VPS 家目录或 Claude 临时目录中挂载外的文件。这类程序在 Mac 上必然找不到，路由到 Mac 只会失败。同一条命令若还含项目工具链（包管理、构建、测试或项目脚本）则拒绝并提示拆分，不在 VPS 执行项目工作；其余命令（文本处理、`python3 -c` 等）随之在 VPS 执行。无法解析且含 `mac-project` 的命令会被拒绝，其他解析失败的命令交给 Mac 的 shell 报错。

路由不提供安全隔离。挂载路径的转换只处理传给 Bash 的这一层命令，数据文本中的完整挂载路径也可能被换掉。嵌套脚本请传位置参数或环境变量，避免把绝对路径写进另一层代码字符串。rg 的命中文本保持原样。项目 hooks、MCP、插件、语言服务器仍按它们自己的执行主机运行，不能从“工具全保留”推导为“全部在 Mac 执行”。

## 组件

安装路径以 [`scripts/cvm`](../scripts/cvm) 的文件清单为准。`~claude` 表示 VPS 上普通账号 `claude` 的主目录。仓库中的维护工具直接从 Mac 发起，日常会话无需手动运行这些工具。

### 日常运行的文件

| 源文件 | 安装位置 | 用途 |
| --- | --- | --- |
| [project_gate.py](../scripts/mac/project_gate.py) | Mac 的 `/Library/ClaudeMac/project_gate.py` | 管理员安装，启动账号执行。核对启动器存活状态，对命令和 SFTP 强制应用目录沙箱 |
| [output_filter.py](../scripts/mac/output_filter.py) | Mac 的 `/Library/ClaudeMac/output_filter.py` | v1.5.0 起由管理员与入口一起安装，处理命令最终输出 |
| [Mac 启动器](../scripts/mac/claude) | Mac 的 `~/.local/bin/claude` | 传入项目路径，选择对话通道。`claude-ssh` 和 `claude-mosh` 是同目录的链接 |
| [claude-mac-root.sh](../scripts/vps/claude-mac-root.sh) | `/root/.local/bin/claude-mac` | 兼容旧版管理入口。root 通过 `runuser` 切换到 `claude` |
| [claude-mac.py](../scripts/vps/claude-mac.py) | `~claude/.local/bin/claude-mac` | 预检、挂载项目、启动 CLI |
| [route-bash-hook.py](../scripts/vps/route-bash-hook.py) | `~claude/.claude/hooks/route-bash-to-mac.py` | 判断 Bash 和 Monitor 的命令在哪一端执行，处理 SSH 提示路径和临时授权值 |
| [mac-run.py](../scripts/vps/mac-run.py) | `~claude/.local/bin/mac-run` | 转换当前工作目录与命令中的挂载路径 |
| [mac-project.py](../scripts/vps/mac-project.py) | `/usr/local/bin/mac-project` | 通过 SSH 在 Mac 启动进程组，断连时清理子进程 |
| [mac-git.py](../scripts/vps/mac-git.py) | `~claude/.local/libexec/claude-mac/git` | 在 Mac 执行 CLI 的项目 Git 操作 |
| [mac-rg.py](../scripts/vps/mac-rg.py) | `~claude/.local/libexec/claude-mac/rg` | 在 Mac 搜索，转换返回路径 |
| [claude-statusline-zh.py](../scripts/vps/claude-statusline-zh.py) | `~claude/.claude/statusline-zh.py` | 可选的 Python 中文状态栏 |

Mac 启动器由当前用户运行。除了兼容旧入口的 root 分发器，其余 VPS 组件都以普通账号 `claude` 运行。回连后使用已登记的 Mac 账号。

### 从仓库运行的维护工具

这些文件无需单独安装。管理 SSH 使用 root，日常会话与项目测试使用普通账号。

| 源文件 | 职责 |
| --- | --- |
| [cvm](../scripts/cvm) | Mac 端命令入口，协调安装、体检、升级、回退和卸载 |
| [cvm_devices.py](../scripts/cvm_devices.py) | 预览和确认设备移除、验证目标 VPS 并备份切换本机入口 |
| [cvm_setup.py](../scripts/cvm_setup.py) | 在 Mac 上引导用户预览、选择偏好、确认安装 |
| [setup_vps.py](../scripts/setup_vps.py) | 经管理 SSH 在 VPS 检查环境，为普通账号安装 CLI、合并设置 |
| [cvm_files.py](../scripts/cvm_files.py) | 在两端核对清单、备份原文件、记录安装进度和恢复文件 |
| [cvm_checks.py](../scripts/cvm_checks.py) | 在 VPS 查询会话和内存，检查回连并执行临时项目测试 |

## 一致性和权限

SSHFS 用 `direct_io` 避免文件内容缓存，同步写入等待 Mac 返回，元数据缓存仍可能短暂滞后。它避免双向副本同步，却没有解决本地编辑器、多个 Claude 会话同时写同一文件的竞争。

项目挂载显式使用 [`contain_symlinks`](setup-vps.md#检查-sshfs-链接保护)。SSHFS 在 VPS 解析链接前检查 Mac 的 SFTP 返回值。绝对目标和含 `..` 路径段的目标会被拒绝，即使最终仍指向项目内。复用时核对当前用户的 SSHFS 进程、挂载点、本轮挂载来源和参数，跳过同路径的旧授权进程。

Mac 动态目录沙箱约束回连命令、搜索和 SFTP。VPS 的私有挂载命名空间只展示当前项目挂载，保留 VPS 用户自身的文件系统视图。启动器不再给原生工具添加工作目录外读写限制，用户可按 VPS 账号与 CLI 的权限维护 [VPS 全局规则和工具配置](setup-vps.md#5-cli-设置与全局规则)。这也意味着同账号可读的其他 VPS 文件可能进入会话。

启动器持锁时先检查同目录会话，再进入私有命名空间、登记当前会话，执行 `execve` 时释放锁。读取 [`/proc/<pid>/environ`](https://man7.org/linux/man-pages/man5/proc_pid_environ.5.html) 受 [ptrace 权限检查](https://man7.org/linux/man-pages/man2/ptrace.2.html)约束，进入另一个用户命名空间后即使 UID 相同也可能读不到旧会话。状态目录的 `session-pids/` 用空文件登记进程号和随机标识，不保存项目路径。查询仅核对登记过的普通账号进程，匹配 `CVM_SESSION_ID` 和挂载目录摘要，排除子进程及被复用的进程号。退出后立即不再计数，下一次启动时清理失效标记。同一目录已有会话时提示，不阻止多开。范围见[多会话与容量](operations.md#多会话与容量)。

Mac 的[受限入口](setup-mac.md#动态目录沙箱)由专用公钥的 `command=` 强制执行。每个启动器持有一把不可继承的系统文件锁。同一真实路径、卷和目录编号的活跃启动器共享一轮挂载授权。v1.8.1 为每个启动器另生成随机窗口标识。Claude 进程只拿到挂载授权的摘要和自己的窗口标识。Mac 回连入口用它们核对命令和搜索，拒绝用这份凭据新建 SFTP 通道。SSHFS 使用独立的共享挂载授权。每次回连都核对锁和目录身份，存量通道也定期复查。系统重启或强制退出释放锁，磁盘记录不能单独授权。[Apple 文件锁说明](https://developer.apple.com/library/archive/documentation/System/Conceptual/ManPages_iPhoneOS/man2/flock.2.html)

VPS 上 [Linux 挂载命名空间](https://man7.org/linux/man-pages/man7/mount_namespaces.7.html)隔开不同会话的挂载视图。同一目录、同一轮授权仍用同一个底层挂载。每个会话在挂载目录下只看到自己的 Mac 项目，旧进程也不会因同路径重挂而自动获得新挂载。授权只传给桥接和相关 VPS 进程，不加入模型提示、挂载名和 Mac 工具环境。项目内代码、同账号下的其他凭据、主动索取其他会话授权的 VPS 管理者仍需信任。

CLI 的 bypassPermissions 不授予 Linux root，也不关闭模型安全规则。VPS 保存订阅令牌、会话记录和读过的代码上下文，项目“不建副本”不等于“内容从不离开 Mac”。

## 失败与回退

非交互调用、help/version/print、任一端缺少 Mosh、端口池已满或端口检查失败时使用 SSH。Mosh 条件不满足时保留原私网入口和账号。私网 SSH 预检失败直接停止，不尝试公网 SSH。

启动器验证用户配置中的路由命令及 `onFailure=block`，并检查常见的禁用参数与配置。命令路由脚本内部错误返回拒绝，脚本无法启动或超时由已加载该配置的 CLI 处理。启动检查无法覆盖所有受管策略、插件或会话中途的配置变化，升级后仍要核对真实工具行为。

SSHFS 新挂载和复用时都对随机子路径做限时只读查询。挂载来源带本轮授权的摘要。重开同一目录时，只有同一设备、同一项目、不同代次且再次通过 Mac 验证的旧挂载才允许延迟卸载，旧进程占用不会卡住新授权。进入私有挂载视图前，启动器取得项目锁并持有到启动 CLI。其他项目清理空闲挂载时，先取得该项目的排他锁，再查活跃会话。同一轮授权的忙挂载保留，外部文件系统和非空本地目录不会被覆盖。

只传 `--version` 或 `-v` 时，启动器核对路由和 Mac 授权后在 VPS 状态目录运行 CLI，跳过挂载。其他项目会话各有一个独立等待进程。它在原挂载视图持有精确指向本次 CLI 的 Linux 进程句柄 `pidfd`。

**v1.8.1**　等待进程通过一条独立的 SSH 连接监听发起窗口，只发送窗口凭据的摘要。启动前须收到匹配的存活回执。Mac 监听进程退出事件，每 15 秒复查授权锁并报告存活。SSH 意外断开、超时、回执不符或非零退出，VPS 都会保留已启动的会话并重连，每次等待 1 至 15 秒。Mosh 仍使用原来的恢复机制。工具调用没有新增网络往返。

确认窗口关闭后，等待进程通过原句柄发送 `SIGTERM`，2 秒后仍未退出才发送 `SIGKILL`。启动器在执行 Claude 前交出本窗口私有挂载命名空间的文件描述符。主进程退出后，等待进程只清理同账号、仍在该私有视图且能再次核实身份的进程。主动进入其他命名空间或无法核实的进程不处理。此机制用于正常回收，不隔离同一 VPS 账号上的恶意进程。

v1.8.2 的状态查询先核对设备、项目和挂载来源，再在 Mac 用启动器持有的锁匹配窗口。查询只传输用于比较的摘要，不输出窗口凭据。旧窗口单列，不能确定时报告无法核实。启动时的并发提醒只排除明确属于上一轮的进程。同一轮中正在退出的进程仍可能占用挂载。

进程退出后，清理程序核对维护锁、项目锁、挂载来源及登记会话。遇到维护锁冲突或普通卸载暂忙，只在后台等待进程中有限重试，每次重新加锁并复查。新窗口正在使用、来源变化或状态不明时停止。日常工具执行和 Mosh 恢复路径无需等待这轮重试。[如何核对](operations.md#退出后核对挂载)

v2.0.0 候选版在重新收到窗口存活回执后将下次等待恢复为 1 秒。SSHFS 复用检查要求已有挂载明确使用 `reconnect`。手动查 `status` 时，对本机当前活跃挂载分别查一个随机路径，复查前后挂载来源。查询失败时不给扩容建议，也不卸载、重建或重放写入。日常工具不执行这项检查。

Mosh 启动后 UDP 握手失败不会自动再启动一个 SSH 会话，避免未知状态下产生重复进程。手动用 claude-ssh 重新进入前，核对遗留会话。Mosh 终端恢复也不代表离线期间的文件操作成功。[Mosh 官方说明](https://mosh.org/)
