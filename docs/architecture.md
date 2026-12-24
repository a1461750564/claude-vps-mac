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
    MP -->|"SSH 回连"| G["Mac 进程组 · Bash"]
    M -->|"SFTP"| P["Mac 项目目录"]
    G --> P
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

1. Mac 启动器读取本机私有 JSON，传入当前项目路径和 CLI 参数。
2. 通过 Tailscale 私网预检 OpenSSH 连接。准备使用 Mosh 时，同时检查服务端程序和端口池占用，复用 SSH 主连接。
3. 新配置固定日常 SSH 用户为 `claude`，与管理连接分开复用。旧配置没有日常别名时由 root 分发器通过 runuser 切换到 `claude`。
4. VPS 启动器检查 Bash 与 Monitor 路由 Hook 和 CLI 版本，拒绝用户目录和整盘根目录。回连前对照登记与 `ssh -G`，在实际连接上核对 Darwin、登录账号、主目录和项目可访问性。
5. 用设备登记和项目路径确定稳定挂载点。SSH 固定公钥验证主机。每次执行命令或双机重连时，桥接会核对登记、实际 SSH 目标和项目绑定。
6. 挂载或复用 SSHFS，设置 `MAC_PROJECT_DIR`、`MAC_PROJECT_MOUNT`，把 git/rg 包装目录放到 PATH 最前，以 `USE_BUILTIN_RIPGREP=0` 启动官方 CLI。

启动器默认只追加一句 macOS 命令环境说明，不描述设备、网络和回连机制。路由由 Hook、命令包装和挂载完成。CLI 进程环境仍保留两项路径和项目绑定供桥接使用，移除终端连接的 `SSH_CLIENT`、`SSH_CONNECTION`、`SSH_TTY` 和 `SSH_AUTH_SOCK`。进程可见的变量与模型收到的文本是两回事。已有会话历史不会重写。

状态目录默认是 `~/claude-vps-mac`。启动器解析符号链接后，以实际路径确定挂载点；已有部署可将这个名称链接到原状态目录，保留会话身份。不要直接搬移正在使用的挂载目录，升级步骤见[操作手册](operations.md#已有部署的状态目录)。

### 两台 Mac 如何分开

双机登记下，VPS 从启动 SSH 的 `SSH_CONNECTION` 读取来源。Mosh 也按建立会话时的 SSH 来源选择，恢复终端时不重新选设备。两台都不传目标别名。发起地址匹配 `primary` 用 `mac-project`，匹配 `secondary` 用 `mac-project-2`。缺少来源、来源未登记、地址重复、从公网进入都会停止。原单机登记仍支持公网对话回退，通过 Tailscale 连接的其他 Mac 不会自动接管它。

| 项目 | Mac A | Mac B |
| --- | --- | --- |
| 维护命令核验的登记身份 | `a-<摘要>` | `b-<摘要>` |
| CLI 工作目录 | `projects/<路径摘要>`，保留原路径 | `projects/<项目绑定与路径的摘要>` |
| 会话登记与启动锁目录 | `.` | `devices/b-<摘要>/` |
| SSH 连接复用路径 | `~/.ssh/cvm-a-%C` | `~/.ssh/cvm-b-%C` |

双机模式下，`MAC_PROJECT_PEER` 存放按设备身份和项目路径计算的摘要。工作目录、挂载来源和传入 CLI 的绑定值均不含 A/B 标签。两个同路径项目有不同的目录和挂载锁。清理空闲挂载时按来源核对归属。双机 SSHFS 每次建立或重建 SFTP 通道都经 `mac-project sftp` 复查同一绑定。登记或 SSH 目标变了，旧会话会停止相关调用。共享账号仍有权访问两台机器，详见[使用边界](operations.md#双机验收与回退)。

启动器和维护命令使用直连 SSH，以免把跳板当成发起机器。排查不同版本的行为时可对照 [Mosh 服务端的 SSH 来源与子进程启动](https://github.com/mobile-shell/mosh/blob/master/src/frontend/mosh-server.cc) 和 [SSHFS 3.7.3 的 ssh_command 处理](https://github.com/libfuse/sshfs/blob/sshfs-3.7.3/sshfs.c#L3680-L3698)。

## 工具如何运行

- Read/Edit/Write/NotebookEdit 使用原生工具，在 VPS 挂载路径读写 Mac 文件。
- VPS 上的同一脚本处理 `Bash` 的 [PostToolUse 返回](operations.md#bash-返回脱敏)。它根据 CLI 事件识别命令来源和文本类型。遇到可识别的 Git 时间时才读取 VPS 用户设置中的 `env.TZ`。命中后用 `updatedToolOutput` 替换模型可见的结果。没有变化时不输出替换值。它不读项目文件，不再调用 SSH，也不接管 Git 和 rg 包装的字节流。
- `Bash|Monitor` 的 PreToolUse Hook 保留 timeout、run_in_background 等输入字段，将 shell 命令包装为 mac-run。Monitor 的 WebSocket 监听不改写。改写后按[当前权限模式](setup-vps.md#5-cli-设置与全局规则)请求确认或自动批准。
- mac-run 按 VPS 当前目录定位 Mac 目录。命令中的挂载路径根据所在单引号、双引号或无引号环境转义。当前目录在挂载外，或项目路径含特殊字符且命令含无法可靠解析的命令替换、heredoc、`bash -c` 或 `eval` 等语法时，停止执行并提示回到项目目录或改用相对路径。
- mac-project 通过固定 SSH 别名调用 Mac 系统 Python 守护，同一次连接内先核对实际账号，再在 `/bin/bash` 独立进程组中执行命令，转发 stdin/stdout/stderr 和退出码。
- `mac-project exec` 在项目会话中从 VPS 用户设置选取 `TZ`、`LANG`、`LC_ALL`、`LANGUAGE`，通过原 SSH 命令传给守护程序。登录 Zsh 初始化后，守护程序只把核验过的 `HOME`、登录 `PATH` 和这四项交给 Bash，不增加日常 SSH 往返或子进程。Bash 自行设置工作目录等变量，`mac-run` 仍导出两个项目路径变量。Git 包装会按命令传入 Git 所需的参数与变量。会话外的手动调用和安装预检沿用登录环境。
- 启动器只在项目会话的 CLI 进程环境中设置 `CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS=1`，关闭启动时的 [Git 上下文](operations.md#自动注入的上下文)。两个同步 Hook 均可直接启动隔离模式的 Python，避免经由 shell。返回处理发生在命令结束后，不替换 Git 配置或修改提交对象。
- CLI 自身的 git 调用（如 diff、worktree 和旧版的启动快照）经 PATH 上的 mac-git 包装，用同一通道在 Mac 执行。挂载外的目录、参数或环境变量含 VPS 路径、`--version`/`help` 时仍用 VPS git。`rev-parse`、`worktree` 输出中的 Mac 项目路径换回挂载路径；Mac 上设置 `GIT_CEILING_DIRECTORIES`，仓库查找止于项目目录，与挂载上的结果一致。
- Glob/Grep 使用 PATH 上的 mac-rg，在 Mac 本地运行 rg；只映射文件参数与结果中的路径，保留正则、glob、命中文本、JSON 偏移和退出码。VPS 路径、版本/帮助、主机专用处理器或非标准输出格式仍使用 `/usr/bin/rg`。已选择 Mac 路由的调用若 SSH 失败，不会在 VPS 重新搜索。两端都需要 rg；切换设置只属于 Mac 项目会话。[官方环境变量说明](https://code.claude.com/docs/en/env-vars)
- 命令结束、超时或通道关闭时清理整个进程组；持续服务需让主进程保持前台，并使用工具的 run_in_background。
- 命令首行或末行末尾的 `#vps`、单独 cd 不走 Mac 包装。单独 cd 用来保存原生 Bash 的 cwd；export 不跨调用保存。
- hook 按 shell 词法找出各简单命令的程序（解释器取其脚本，heredoc 正文视为数据）。可识别 `env`、`command`、`timeout` 及它们的组合。无法确定这些包装实际执行的程序，又混有 VPS 专属程序时，拒绝并提示拆分。程序只在 VPS 存在时整条留在 VPS：mac-project、`~/.claude` 下的技能脚本、VPS 家目录或 Claude 临时目录中挂载外的文件。这类程序在 Mac 上必然找不到，路由到 Mac 只会失败。同一条命令若还含项目工具链（包管理、构建、测试或项目脚本）则拒绝并提示拆分，不在 VPS 执行项目工作；其余命令（文本处理、`python3 -c` 等）随之在 VPS 执行。无法解析且含 `mac-project` 的命令会被拒绝，其他解析失败的命令交给 Mac 的 shell 报错。

路由不提供安全隔离。挂载路径的转换只处理传给 Bash 的这一层命令，数据文本中的完整挂载路径也可能被换掉。嵌套脚本请传位置参数或环境变量，避免把绝对路径写进另一层代码字符串。rg 的命中文本保持原样。项目 hooks、MCP、插件、语言服务器仍按它们自己的执行主机运行，不能从“工具全保留”推导为“全部在 Mac 执行”。

## 组件

安装路径以 [`scripts/cvm`](../scripts/cvm) 的文件清单为准。`~claude` 表示 VPS 上普通账号 `claude` 的主目录。仓库中的维护工具直接从 Mac 发起，日常会话无需手动运行这些工具。

### 日常运行的文件

| 源文件 | 安装位置 | 用途 |
| --- | --- | --- |
| [Mac 启动器](../scripts/mac/claude) | Mac 的 `~/.local/bin/claude` | 传入项目路径，选择对话通道。`claude-ssh` 和 `claude-mosh` 是同目录的链接 |
| [claude-mac-root.sh](../scripts/vps/claude-mac-root.sh) | `/root/.local/bin/claude-mac` | 兼容旧版管理入口。root 通过 `runuser` 切换到 `claude` |
| [claude-mac.py](../scripts/vps/claude-mac.py) | `~claude/.local/bin/claude-mac` | 预检、挂载项目、启动 CLI |
| [route-bash-hook.py](../scripts/vps/route-bash-hook.py) | `~claude/.claude/hooks/route-bash-to-mac.py` | 判断 Bash 和 Monitor 的命令在哪一端执行，并处理 Bash 返回脱敏 |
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
| [cvm_setup.py](../scripts/cvm_setup.py) | 在 Mac 上引导用户预览、选择偏好、确认安装 |
| [setup_vps.py](../scripts/setup_vps.py) | 经管理 SSH 在 VPS 检查环境，为普通账号安装 CLI、合并设置 |
| [cvm_files.py](../scripts/cvm_files.py) | 在两端核对清单、备份原文件、记录安装进度和恢复文件 |
| [cvm_checks.py](../scripts/cvm_checks.py) | 在 VPS 查询会话和内存，检查回连并执行临时项目测试 |

## 一致性和权限

SSHFS 用 direct_io 避免文件内容缓存；同步写入等待 Mac 返回，元数据缓存仍可能短暂滞后。它避免双向副本同步，却没有解决本地编辑器、多个 Claude 会话同时写同一文件的竞争。

启动器在最终检查和 `execve` 之间短暂持锁，启动后即释放。状态目录的 `session-pids/` 用空文件登记进程号和随机标识，不保存项目路径。查询仅核对登记过的普通账号进程，匹配 `CVM_SESSION_ID` 和挂载目录摘要，排除子进程及被复用的进程号。退出后立即不再计数，下一次启动时清理失效标记。同一目录已有会话时提示，不阻止多开。范围见[多会话与容量](operations.md#多会话与容量)。

Mac 回连公钥限制来源地址、禁用转发和 PTY，普通 SSH 仍继承登录账号的文件权限。只挂载项目不能阻止 Bash 访问该账号可读的其他目录。可以使用[独立开发账号](setup-mac.md#独立开发账号)，实际访问范围由 macOS 授权决定。

CLI 的 bypassPermissions 不授予 Linux root，也不关闭模型安全规则。VPS 保存订阅令牌、会话记录和读过的代码上下文，项目“不建副本”不等于“内容从不离开 Mac”。

## 失败与回退

非交互调用、help/version/print、任一端缺少 Mosh、端口池已满或端口检查失败时使用 SSH。Mosh 条件不满足时保留原私网入口和账号。仅预检明确报告私网地址连接超时或网络不可达时才尝试一次公网 SSH，保持严格主机密钥校验。认证失败、主机密钥异常、拒绝连接和无法分类的错误都停止。Mac 操作仍依赖 Tailscale。

启动器验证用户配置中的路由命令及 `onFailure=block`，并检查常见的禁用参数与配置。命令路由脚本内部错误返回拒绝，脚本无法启动或超时由已加载该配置的 CLI 处理。启动检查无法覆盖所有受管策略、插件或会话中途的配置变化，升级后仍要核对真实工具行为。

SSHFS 新挂载和复用时都对随机子路径做限时只读查询，避免仅命中挂载根目录的属性缓存。旧版本、登记变化或失效的已有挂载只尝试一次普通卸载，成功后重挂并复查。忙挂载、外部文件系统和非空本地目录不会被强制替换。进入目录后再次核对挂载来源，其他空闲挂载也仅回收能识别为本项目的条目。

Mosh 启动后 UDP 握手失败不会自动再启动一个 SSH 会话，避免未知状态下产生重复进程。手动用 claude-ssh 重新进入前，核对遗留会话。Mosh 终端恢复也不代表离线期间的文件操作成功。[Mosh 官方说明](https://mosh.org/)
