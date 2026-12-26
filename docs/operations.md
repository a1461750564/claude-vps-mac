# 使用、验收与回退

[项目首页](../README.md) · [首次验收](#首次验收) · [日常使用](#日常使用) · [维护命令](#维护命令) · [故障处理](#故障处理) · [升级部署](#升级部署) · [完整撤除](#完整撤除桥接部署)

## 日常使用

在 Mac 终端进入要修改的项目目录。首次使用先在临时项目完成[验收](#首次验收)。下表中的 `claude` 系列命令都从 Mac 发起，`scripts/cvm` 系列命令则在工具仓库根目录运行。

| 操作 | 在哪里输入 | 命令 |
| --- | --- | --- |
| 开始会话 | Mac 终端 | `claude` |
| 继续当前项目最近的会话 | Mac 终端 | `claude -c` |
| 选择当前项目的旧会话 | Mac 终端 | `claude --resume` |
| 强制使用 SSH | Mac 终端 | `claude-ssh` |
| 临时尝试 Mosh | Mac 终端 | `claude-mosh` |
| 查看命令在哪台机器运行 | 让 Claude 用 Bash 执行 | `uname -s` |
| 指定在 VPS 执行 | 让 Claude 用 Bash 执行 | `uname -s #vps` |
| 正常退出 | Claude 对话框 | `/exit` |

`uname -s` 正常返回 `Darwin`。需要在 VPS 执行时，把 `#vps` 加在命令首行或末行的末尾，例如 `uname -s #vps` 会返回 `Linux`。macOS 使用 bash 3.2 与 BSD 工具；export 不跨调用持久保存。持续开发服务应以前台进程配合 run_in_background，`command &` 后立即退出会被 Mac 进程守护清理。

Bash 命令优先用项目相对路径，或写成 `cat "$MAC_PROJECT_DIR/README.md"`。用 Read、Edit、Write 操作 Mac 项目时，传入 VPS 挂载目录下的绝对路径。维护 VPS 用户规则时直接指定 `/home/claude/.claude/CLAUDE.md`，无需给文件路径加 `#vps`。heredoc 脚本仍转换挂载路径。含特殊字符且引号无法安全解析时会停止，优先使用项目相对路径。提交说明支持普通 `-m` 参数和带引号定界符的 `cat` 纯文本写法，其他文本不要依赖自动识别。`mac-project check` 与 `env CI=1 pnpm test` 分成两条调用，后者才能按项目命令路由到 Mac。

同目录的多个窗口共享授权和 SSHFS。Mosh 短暂掉线时，只要本地启动器仍在运行，目录授权就还在。最后一个启动器关闭或被强制结束后，旧会话无法重新申请授权。重新进入该目录运行 `claude -c` 可续聊。VPS 的 Mosh 进程仍可能保留到超时，正常退出用 `/exit`。

### 续接旧会话

启动器默认通过 `--append-system-prompt` 追加一句命令环境说明，不关闭系统提示快照。手动指定系统提示或追加提示（含文件形式）时，启动器原样传递参数，不再加上默认说明。默认情况下，Claude Code 首次请求时保存系统提示，之后用 `claude -c`、`claude --continue` 或 `claude --resume` 续接时可能复用已保存的内容。[官方续接规则](https://code.claude.com/docs/en/cli-reference#system-prompt-flags-in-resumed-conversations)

- 旧进程、已有快照和聊天记录可能保留旧说明。用新会话验证启动行为，并单独核对全局和项目规则。
- 更改工具定义、系统提示或先前消息都可能使后续思考块失效。快照可减少其中一类变化，无法找回已丢弃的内容。详见[历史思考的前缀检查](https://platform.claude.com/docs/en/build-with-claude/preserved-thinking/prefix-checks)。
- 系统提示快照与[自动 Git 快照](#自动注入的上下文)用途不同。后者仍然关闭。Bash 返回中的占位符和换算日期只用于显示，具体范围见[返回脱敏](#bash-返回脱敏)。

### 多会话与容量

从 Mac 仓库运行 `scripts/cvm sessions`。使用新配置时只需日常 SSH，直接走 Tailscale，不启动 CLI、不新建挂载。输出按项目绝对路径分组，列出进程号和 VPS 可用内存。双机只列发起查询的 Mac 的会话。维护共享 VPS 前需在两台分别查看。路径可能包含私人信息，对外分享前先遮盖。

- 同一目录开第二个会话，启动器和查询结果都会提示写入冲突。用不同工作树，或只让一个会话写入。提醒不会给文件加锁，也识别不了从不同子目录进入、编辑器或其他机器上的写入。
- 只统计当前普通账号可见、由新版入口启动且带进程标识的项目会话。历史记录、空闲挂载和子进程不计入。进程退出后下次查询即消失。VPS 启动器与当前仓库不匹配时显示无法核实，先核对版本。
- `MemAvailable` 低于 `MemTotal` 的 10% 时提示减少并发。这是经验提醒，不会结束进程。请在实际多开时再看内存，不能用空闲读数推算能开多少个 Claude。
- `scripts/cvm doctor --deep` 在临时 SSHFS 挂载期间同时保持两个回连命令通道，采样 VPS 内存后关闭测试通道。失败时查 Mac 回连日志、连接复用和 [OpenSSH MaxSessions](https://man.openbsd.org/sshd_config#MaxSessions)。结果只代表当时能否并发执行两条命令，不测 SSH 连接上限。

### 双机验收与回退

[接入第二台 Mac](deploy.md#接入第二台-mac)后，A 和 B 各自运行 `scripts/cvm doctor --deep`，再运行 `scripts/cvm status`。看“VPS → Mac”显示的 A 或 B 是否与发起机器一致。深检用本机生成的随机内容验证挂载和工具读写，两次分别通过后，再验证并发。

1. 两台各自在本机建一个**实际独立**的临时项目，绝对路径完全相同。各自创建 `device.txt`，A 写入 `only-A`，B 写入 `only-B`。不要使用同一个 SMB 共享目录。
2. 在两个目录同时启动 `claude-ssh`。按需在真实会话里让 Claude 用 Read、Bash 和 Grep 分别读取标记，再用 Edit 为本机标记加上 `-ok`。真实对话会消耗额度。回到两台 Mac 的本地终端，确认各自只出现自己的标记。
3. 分别运行 `scripts/cvm sessions`，同名目录不应互报并发冲突。退出 B 后，在 A 再读一次文件。B 再次进入时用 `claude -c` 核对项目历史。使用 Mosh 的机器再从 `claude-mosh` 验证一次。

它们共用 VPS 的同一 Linux 用户和 Claude 全局数据。分开的工作目录可以区分日常续聊，手动指定其他会话 ID、`#vps`、插件和共享设置仍可能跨设备生效。同一份网络盘文件也会互相影响。不要用于不互信的用户。

**只撤回 B**　不要运行 `cvm uninstall`，它会撤掉共享 VPS 的桥接。两台退出会话和后台任务，在 VPS 正常卸载对应的空闲挂载，核对 `projects/` 和 `devices/*/projects/` 两处。关闭双机复用连接时，使用 `claude` 账号分别运行 `ssh -S ~/.ssh/cvm-a-%C -O exit mac-project` 和 `ssh -S ~/.ssh/cvm-b-%C -O exit mac-project-2`。另核对已建立的 B 登录连接、手动测试连接及授权。

仅撤销 B 使用的双向 SSH 授权、配置和启动器，保留 A 的密钥。核对当前 `primary` 和接入向导输出的 `mac-connection.json.cvm-backup-*`，备份当前双机登记后，将 A 的有效登记还原为[原单机格式](../examples/mac-connection.json)，保持属主与权限。用 A 重新深检。若还需回退到 v1.1.1，须先恢复单机登记，旧脚本不认识双机格式。

## 维护命令

在 Mac 仓库目录使用 `scripts/cvm --help` 查看命令。管理操作使用已核验的私网管理 SSH，不尝试公网回退。

### 核对项目运行目录

在 Mac 仓库中运行 `scripts/cvm list-old-workspaces`。保留原命令名，现只列出本机 `~/.local/state/claude-mac/projects/v2-<摘要>/`，显示对应项目的绝对路径、运行目录实际占用（KiB）、最后使用时间和状态。命令不连接 VPS，不修复权限、不清理授权记录，也没有删除选项。路径可能包含个人信息，分享输出前请遮盖。

最后使用时间取本机启动器最近一次正常申请授权或结束会话的时间，显示本地时区。强制终止不会记录退出时间。体检、版本检查和查看清单不刷新时间。早期 `v2-` 目录只有摘要时显示「未记录」，从原项目正常启动一次即可补齐。

「使用中」表示仍有启动器持锁。「原项目已不存在」表示原路径已找不到，项目也可能只是改名或搬走。同路径换了目录会标为「原项目已被替换」。外置卷未挂载或无法核实时，先接回数据盘或核实访问权限。确需清理时先退出相关会话，重新列出并核对文件，再由本人将确认无用的单个运行目录移到废纸篓。不要删除原项目或整个 `projects` 目录。

### 先查看状态

`scripts/cvm status` 同时显示会话和内存、仓库与两端安装版本、文件偏差、共同历史版本、日常及管理 SSH、VPS 回连、路由 Hook 和官方 CLI 版本。启动器和 Hook 与仓库一致时，才运行 `--check-routing`。当前版本要求 CLI 至少为 2.1.314 并注册 `Bash|Monitor`。基础项通过后，它通过 Tailscale 管理 SSH 复查 VPS 时钟同步，以及系统时区、语言与 Claude 用户设置是否一致。复查失败时返回非零，不展示旧的深检通过结果。它不建立 SSHFS 挂载，不写入体检结果。回连程序内容与当前仓库不同会跳过执行。版本不一致、存在未完成记录、文件偏离清单或连接失败时返回非零。尚未安装或已经卸载的设备也不会显示为正常部署。

运行 `scripts/cvm doctor --deep` 会先做基础体检。两端都要有完整的 `cvm` 安装清单，版本一致，文件、链接目标、属主和权限与仓库匹配，且没有未完成操作。手动复制文件的部署可先做基础检查。要记录深检通过，先核对两端 `install --dry-run` 和原生入口备份，按[分步安装](deploy.md#分步安装)建立清单。Mac 的 `doctor.json` 记录通过时间（UTC）、官方 CLI 版本，以及启动器配置、两端安装记录、回连目标、体检仓库路径和已核对的时区语言的组合摘要。旧版记录缺少环境信息，升级后需重新深检。重新深检会先清除旧的通过标记，全部成功后再写回。换回连账号、重新安装或更新 CLI 后，单独运行基础体检不能替代新的深检。

向导、安装预检、基础体检及 `status` 的回连检查只授权新建的临时空目录，部署仓库本身不开放。深检另外在仓库内新建随机的 `.cvm-…/cvm-check-…` 目录，仅授权该测试项目。预检或深检时，请先退出与测试目录有父子关系的项目会话。不会给实际项目或账号修改权限。

深检在上述临时目录创建独立 Git 项目。VPS 以 `claude` 用户核对回连登记并挂载，另起进程进入私有挂载命名空间，运行 `mac-project check` 验证回连。结果同时标注 `/etc/ssh/ssh_config.d/*.conf` 是否存在，未发现时不能据此认定带系统片段的环境已通过。随后读取随机内容，写入测试文件。Mac 通过 `mac-run` 核对文件并等长改写，VPS 立即重新打开，必须读到新内容。发起者也会从 Mac 读回复核。还会模拟 Bash 和 Monitor 两种 Hook 事件，核对普通与自动批准模式、Darwin 与 `#vps` 的 Linux 输出，并查并发回连和断连清理。

深检还通过 `mac-run` 读取 Mac 命令子进程的四个环境变量、实际语言和字符集。它比较两端在当年 1 月和 7 月相同 UTC 时刻的时区偏移，兼顾夏令时和全年固定偏移的地区。不匹配时不记录深检通过。先核对 VPS 用户设置，再查 [Mac 时区库和语言支持](setup-mac.md#1-私网与远程登录)。

Git 根路径和 rg 文件搜索、内容命中及无匹配检查都先核对 PATH 上的项目包装。仅在这些检查中禁止包装回退到 VPS。遇到 `GIT_CONFIG_GLOBAL` 等指向 VPS 文件的变量或 `RIPGREP_CONFIG_PATH` 导致搜索留在 VPS 时，先检查环境来源。日常命令仍按参数和环境选择执行位置。

临时挂载只做普通卸载，来源变化或忙时停止并保留挂载现场。异常断网时请核对实际挂载和临时目录。深检在卸载后复核 CLI 版本、路由注册、时钟同步、时区语言、启动器配置和两端实际文件与清单。前后版本或环境变化、时钟失去同步时，不记录通过。整个过程不发起模型对话，也不验证订阅额度、Mosh 交互或模型实际选择的工具。

### 隐私隔离检查

`scripts/cvm doctor --deep` 使用同一次临时项目验收，不向模型发消息。按下表区分命令运行成功与目录隔离情况。

| 检查 | 如何看结果 |
| --- | --- |
| 启动参数与环境 | 检查新建和 `-c` 续聊时默认只追加指定的一句，项目工作目录和会话绑定不含设备标签，自动 Git 快照已关闭。不会读取个人规则、账号邮箱或历史会话。 |
| 本机信息 | Mac 命令沙箱中 `readlink` 和打开两处 `localtime` 均须返回权限错误。`defaults read -g` 不能返回 `AppleLanguages` 或 `AppleLocale`。只回传检查结论，不回传偏好值。 |
| 凭据文件 | v1.4.1 开发版先在 Mac 临时项目创建带随机标记的 `.env`、`sub/.env.local`、`sub/.npmrc` 和指向 `.env` 的相对链接。普通命令的 Python 子进程、搜索沙箱和 SSHFS 均不能打开它们读写，且 `.env.example` 可读。缺文件、原始标记变化或免确认 `cat .env` 未提前拒绝均判失败。旧版深检允许普通程序读取测试配置。 |
| Mac 回传 | v1.5.0 通过 `mac-run` 运行虚构样例，在返回 Hook 之前逐项核对标准输出、标准错误和退出码（0、17）。测试同行多字段、Shell 前缀、彩色日志、中文口令与城市、CSV 和 TSV 令牌列、先给值后给字段名的 YAML、多行对象、转义 JSON、嵌套路径、认证头和状态码、时区、SSH 提示、属主和常见凭据。同时检查报错原因、包版本和业务字段是否保留。另用不存在的测试文件核对合并输出后的报错路径。无需查询真实 IP 或制造 SSH 冲突。 |
| 源码与工具 | 在临时项目混合输出源码与日志。检查 `tee` 回显中的密码已隐藏，`cat` 读回的磁盘内容仍为原文。在独立临时仓库核对带命令替换、分页、作者计数和分支格式的 Git 输出。另检查读文件后运行 `pwd`、用 `echo ---` 隔开两次读取的结果、`diff` 原文、开发工具路径、模拟的普通、图形和 `commit --amend` 提交头、虚构 Git 署名和 1 月、7 月的时区换算。 |
| 持续输出 | 在残缺记录后打印完整 JSON，再输出未闭合的私钥头和 `READY`，先核对下一条日志和就绪提示，再允许命令退出。 |
| VPS 返回 | 分别检查普通文件原文、SSH 复用提示中的路径和临时授权值。 |
| Hook 耗时 | v1.5.0 在 VPS 分别记录六次 `PreToolUse`、三次 `PostToolUse` 和[三条并发调用前样例](#hook-耗时排查)的毫秒数。含进程启动和事件处理，不含 CLI 调度、Mac 命令或模型请求。只在深检显示，不记录命令原文。 |
| 命令环境 | 核对项目专用 `HOME`、缓存、`TMPDIR` 的位置和可写性，以及 `PATH` 各项和顺序、独立 Git 配置、时区语言、Bash 自身和桥接变量。额外导出项会导致失败。 |
| 本机开发工具 | 核对只读入口位于 PATH 末尾，检查链接、可执行和不可写权限，用临时包验证按名称查找与运行。用虚构数据验证路径脱敏。只返回检查结果，不上传工具清单，不逐个运行本机应用。 |
| 目录沙箱 | 在临时项目通过 `..` 和指向父目录的链接尝试打开项目外目录，不枚举内容。能打开任一路径或缺少结果都判 `FAIL`。 |
| SSHFS 链接保护 | 核对本轮挂载进程显式带有 `contain_symlinks`。从 VPS 挂载点读取普通相对链接并核对随机内容。绝对链接和 `links/parent → ../source.txt` 必须在 `readlink` 时都返回 `EPERM`。后者仍指向项目内，专门验证 `..` 限制。链接缺失、读取成功或其他错误都不能算作成功拦截。 |
| VPS 原生文件工具 | 深检核对新建、续接、自定义提示和 VPS 直登参数，确保启动器没有添加[工作目录外读写限制](setup-vps.md#5-cli-设置与全局规则)，且调用者的 `--settings` 原样保留。检查前后读取 VPS 用户设置，旧开关应缺省或为布尔值 `false`。任一仍为 `true`、格式错误或配置了额外工作目录时判 `FAIL`。不调用模型，无法判断具体项目或管理策略的最终权限。 |
| 自动批准 | VPS 用户配置默认使用 `bypassPermissions` 时显示 `WARN`，不会更改设置。实际会话模式另行核对。 |

`WARN` 不阻断已有部署的功能验收。隐私结果只记录 Mac 沙箱、工具入口、SSHFS 链接保护、VPS 文件工具配置、隐私脱敏检查是否通过以及是否默认自动批准。`status` 显示上次深检的结果。过去要求启用文件限制的深检记录不再适用。修改权限或配置后要重新深检。

入口由管理员维护，见[动态目录沙箱](setup-mac.md#动态目录沙箱)。日常换目录直接运行 `claude`。深检不扫描私人文件，不验证每个 SSH 授权条目、网络出口或模型实际收到的内容。另核对旧密钥不能登录、普通 SSH 与默认 SFTP 被拒绝、同级测试文件不能经命令或文件通道访问。

### 自动注入的上下文

启动时，Claude Code 可在第一次 Bash 调用前把 Git 用户名、分支、工作区状态和近期提交放入 `gitStatus`。返回 Hook 在这一步尚未运行。从 v1.1.0 起，项目启动器设置 [`CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS=1`](https://code.claude.com/docs/en/env-vars)，同时关掉 Git 快照和内置的提交、PR 工作流提示。需要时仍能运行 `git status`、提交或创建 PR。正常启动只提取 Mac 全局 Git 姓名和邮箱，项目设置优先。项目工具能读取署名，返回脱敏不会改写真正的提交。个人凭据和全局 Git 钩子不随署名复制。

| 来源 | 仍需注意的内容 |
| --- | --- |
| 项目启动器 | 默认只追加「当前项目命令运行于 macOS，使用 Bash 3.2 和 BSD 命令行工具。」命令自动路由，手动指定的 `#vps` 仍有效。CLI 进程保留桥接所需的路径与项目绑定，详见[双机工作目录](architecture.md#两台-mac-如何分开)。 |
| 官方 CLI | 仍可能提供 Linux 环境、VPS 工作目录和日期。账号邮箱 `userEmail` 与 Git 姓名、邮箱来源不同，关闭 Git 快照不处理账号信息。[官方更新日志](https://code.claude.com/docs/en/changelog) |
| 用户或项目配置 | 检查 `CLAUDE.md`、自动记忆、技能、其他 Hook、MCP 和插件提供的说明或附加内容。只保留工作必要的信息。项目不能替第三方组件过滤这些输入。 |

**部署后验收**　使用只有虚构作者、邮箱和提交的临时仓库，新建会话，避免恢复旧记录。只在 VPS 内核对新会话记录中可见的 `session_context`，检查 `gitStatus` 里是否仍有测试身份或提交，单独核对 `userEmail` 和工作目录的来源。不要外传完整记录。缺少对应字段时标为未验证。已有会话不会回写，日志也不能证明完整的网络请求内容。

### Bash 返回脱敏

**v1.5.0 开发版**　项目命令在 Mac 运行。Mac 的进程守护程序先处理最终的标准输出和标准错误，再经 SSH 发送给 VPS。命令成功、报错或主动退出都走这条路径。命令内部的管道、重定向、磁盘数据和 Git 历史不变。没有新增常驻服务或网络往返。

稳定版 v1.3.1 依靠 VPS 的同步 [PostToolUse](https://code.claude.com/docs/en/hooks#posttooluse-decision-control) 处理成功返回。v1.5.0 保留这项注册，只在成功事件中处理 SSH 自身产生的复用提示路径和会话授权值。

| 常见命令 | 模型看到的结果 |
| --- | --- |
| `pwd`、`realpath`、`git rev-parse --show-toplevel` | 项目根和挂载根统一显示为 `[project]`。保留子路径和行号，常见用户主目录前缀显示为 `~`。`[project]` 仅供显示，命令仍使用实际路径或相对路径。 |
| `command -v moli`、`which moli`、`ls -l "$(command -v moli)"` | v1.4.0 开发版将常规用户主目录下的项目工具路径显示为 `[tools]/moli`。命令执行、管道和重定向仍用真实路径。 |
| `git config user.name`、`git config user.email` | 直接查询姓名显示 `[redacted]`，常见邮箱显示 `[email]`。配置列表的姓名值显示 `[name]`。 |
| `git log`、`git show` 提交头、`git var`、`git shortlog`、`git blame` | 常见姓名和邮箱显示为 `[name]`、`[email]`，保留标准提交号、补丁和 blame 源码列。指定 `%an`、`%cn` 等姓名格式时，整行元数据可能显示为 `[identity]`。带补丁的结果经筛选可能丢失边界，`git show --format=…` 后的对象哈希也可能指向文件内容。这些情况优先保留原文。 |
| `env`、`printenv`、`whoami`、`hostname` | 环境列表仅保留时区、语言和部分路径变量的处理结果，其他值和直接身份查询显示为 `[redacted]`。 |
| Git 远端地址、部分构建诊断和请求头 | 隐藏常见 URL 凭据、令牌参数、认证头、Cookie 及内网 IPv4 地址。网络接口查询可显示为 `[local network]`。 |
| `scutil --get ComputerName`、`uname -a`、`networksetup` | 常见身份和设备查询整段替换，单独的 `uname -s` 仍能确认 Darwin。 |
| `curl`、Python 等返回的地址或 JSON | 单独的非回环 IP 显示为 `[ip]`，常见令牌、主机名和时区字段会被替换。含 IP 的定位响应中，常见城市、坐标等字段显示为 `[location]`。纯文本日志中的 `location=…` 和明确的经纬度也会隐藏。没有网络信息的业务 JSON 会保留 `location`。同名字段仍可能被误判。 |
| `ls -la`、`mkdir -p demo && ls -la demo` | 常见长列表的两列显示为 `[owner]` 和 `[group]`。保留文件名、大小和权限。`ls -la && cat sample.py` 只处理开头连续的清单，遇到正文即停止。 |
| `pwd && cat example.py` | 将首行项目路径替换为 `[project]`，保留后续文件正文。 |
| 直接展示凭据文件 | 调用前拒绝常见 `cat .env`、`head .npmrc`、`cat "$GIT_CONFIG_GLOBAL"` 等读取请求。v1.4.1 开发版还在 Mac 拒绝普通命令和子进程读写[指定凭据文件](setup-mac.md#凭据文件)。项目专用 Git 署名仍可供 Git 使用。 |

常见身份查询与 `date` 或 `locale` 的组合，如 `whoami && date`、`hostname; date; locale`，整组结果显示为 `[redacted]`。单独查日期和语言仍显示命令环境。Mac 上的网络请求使用本机出口，服务端仍能观察来源地址。返回过滤无法限制程序发送的内容。

**Git 时间**　[Git 默认日期](https://git-scm.com/docs/git-log)保留提交时的时区。v1.5.0 的 Mac 过滤器把可识别的时间统一换算到 UTC。换算不读取设备时区或 `env.TZ`，不更改提交对象、Git 配置或命令的运行环境。

覆盖 `git log`、`git show` 的标准日期头、`--format=fuller`、独占一行的 `%ai`、`%cI` 等带偏移时间、`%h %ai %s` 这样的前缀，以及默认 `git blame` 的归属时间。原始格式中的 Unix 秒数不变，只换算对应的偏移。没有时区的短日期不做推算。核对跨时区的提交建议用 `git log -1 --format=fuller --date=iso-strict`。

**Git 署名与标题**　过滤器按 Git 输出的结构识别提交头。覆盖 `git commit --amend`、通过变量调用的 `git log`、`--graph`、`format-patch --stdout`、`cat-file -p HEAD`、`shortlog` 和常见的 `blame` 输出。图形补丁和 `blame --line-porcelain` 的源码列保留原文。提交说明里的 `Signed-off-by`、`Co-authored-by` 等签名仍可能带出姓名和邮箱。

直接执行 `git log --format='%h %an %s'` 时，Mac 让 Git 在姓名位置输出 `[name]`，保留提交号和标题。前面切换目录、加载配置脚本、检查仓库，后面再接 `git log --oneline` 时，每条命令单独处理。姓名、邮箱和日期可以调整顺序，也可以放进括号或 JSON 字段。常见的 `%ae`、`%cn`、`%ce` 和带时区的日期同样按字段处理。同一条命令前面有 `$(...)`、条件或循环时，也会分别识别直接显示的 Git 字段。支持 `branch`、`for-each-ref` 和 `reflog` 的常用署名和日期字段。

直接分页查看提交时，`git log --format='%h %an %s' | head -3` 保留标题。统计时，`git log --format='%an' | sort | uniq -c` 先按原姓名分组，最终显示计数和 `[name]`。写盘、变量赋值和传给 `tee` 的数据保持原文。检测到自定义身份字段但无法确定姓名边界时，回显可能只剩提交号或 `[identity]`。需要后续处理时，建议用 `%h%x09%an%x09%s` 明确分隔。脚本内部生成的未知格式和提交正文不保证隐藏身份。

**混合输出**　v1.3.1 在可识别的程序输出和日志中按记录处理完整 JSON（可跨行）和单行 Python 字典（最多 32,768 个字符）。支持记录独占一行、前后另有日志，以及 `[INFO]`、`response:` 等常见前缀。只替换命中的值，保留原有缩进、普通字段及字符串内的代码。

**v1.4.1 开发版**　常见 `printf`、`echo`、Python、Node 和构建输出共用字段识别。比如 `username=demo ip=203.0.113.7 ok=true` 会显示为 `username=[redacted] ip=[ip] ok=true`。支持常见的键值行、独占一行的用户路径、日期里的时区和带 `set -e` 的多行文件列表。单独运行 `date` 仍可查看当前命令环境。

**v1.5.0 的多字段日志**　同一行出现 `user=demo logged in token=fake order=17` 时，用户名和令牌分别替换，保留 `logged in` 和订单号。也检查带颜色的字段、多行 Node 对象和 Python 字典的常见写法、JSON 数组和嵌套编码的日志、命令行密码、设备标识及有明确标记的私钥块。普通 `diff` 正文、包名版本、`token: null` 等状态保留。裸数字可能有多种含义。`version 1.2.3.4` 和单独执行 `工具名 --version` 打印的四段版本号会保留。普通日志里没有上下文的 `1.2.3.4` 按 IP 处理。

**带前缀的日志**　运行时打印的 `export API_TOKEN=fake` 会显示为 `export API_TOKEN=[redacted]`。`+`、`#`、`//` 等行首标记也不会单独触发原文保留。支持 `stdout`、`worker`、带终端颜色的级别、`[时间] [INFO]`、`response=` 和 `body=` 等常见前缀。完整 JSON 后面可以用空白分隔请求编号等文字。键值日志中也会检查 `level=error msg="password: fake"` 这样的消息字段。比如 `stdout {"password":"fake","order":17}` 会显示为 `stdout {"password":"[redacted]","order":17}`。

普通消息中的邮箱、IPv4、IPv6 和用户路径也会处理。例如 `From 203.0.113.7 in /Users/demo/src` 显示为 `From [ip] in ~/src`。时间里的 `TST +0900`、`+09:00 Test/Zone` 会显示为 `[timezone]`。常见的 `ControlSocket` 和 `muxserver_listen` 提示中的 SSH 路径会显示为 `[ssh-path]`。连接方式和并发上限不变。

**成功和失败命令**　例如 `printf '%s\n' 'worker {"password":"fake","order":17}' | sed -n 1p; exit 17` 会返回 `worker {"password":"[redacted]","order":17}`，退出码仍为 17。换成 `exit 0` 或写到标准错误，敏感字段的处理相同。分组、循环、函数、命令替换和 heredoc 也会检查。

例如 `Authorization: Bearer fake status=401` 显示为 `Authorization: [redacted] status=401`。Cookie 或无法确定结束位置的认证头可能连带隐藏后续文字。`server zone TST +0900` 显示为 `server zone [timezone]`。时间、JSON 的普通字段和数值格式仍保留。

**表格和分块**　常见的 `console.table`、Markdown、CSV、TSV、psql 和按空格对齐的表格需要有可识别的表头。Mac 分开处理标准输出和标准错误，表头只对同一通道的后续行生效。没有表头、单元格跨行或分隔符不规则时可能漏掉或误判。

**配置与日志**　Mac 会处理运行时打印的 `PGPASSWORD`、常见 XML 字段、转义 JSON、YAML 多行密码和 TOML 凭据列表。YAML 中相邻的 `name` 和 `value` 可以互换顺序。如果先收到一个短的 `value:` 行，最多等一秒看下一行的字段名。超时会隐藏这个值。单独用文件工具打开普通配置文件时仍能看到原文。不要把真实凭据写进源码、测试数据或提交说明。

**密码和令牌**　按字段结尾和完整单词匹配。中文支持密码、口令、令牌、密钥和授权码。英文支持驼峰、下划线及连接号，例如 `clientSecret`、`SMTP_PASS`、`--db-pass`。单个减号也能引出凭据字段。真实补丁按块头中的行数保留增删行，补丁结束后紧接的 `-token=example` 会隐藏值。

**业务字段与密钥**　同时核对完整字段名和值的格式。例如 `storageKey=theme` 原样保留，`APP_KEY=theme` 显示为 `APP_KEY=[redacted]`。常见的快捷键、列名、翻译键、消息路由和缓存索引可以保留。如果值像令牌、格式不符或字段用途不明，优先隐藏。`cacheKey=user:12 user=demo` 只保留缓存索引，后面的用户名仍会隐藏。

**诊断提示**　保留 `# pass 12`、`PASS src/a.test.js`、`Unexpected token 'export'`、`password is too short` 和 `token has expired`。单独一行的 `pass: 10` 按测试计数处理，带引号或较长的数字仍会隐藏。相同文本有时代表不同含义，勿用这些格式输出真实凭据。

**明确给出口令的日志**　覆盖 SQL 的 `IDENTIFIED BY` 和带列名及对应字面量的单行 `INSERT ... VALUES`、PHP 的 `print_r` 和 `var_dump`、Rust 的 `Some("…")`，以及“初始密码为…”这样的中文句子。带引号的 SQL 用户名也可能被替换。未指定列名、用表达式或占位符传值、跨行 SQL 和任意对象格式不保证识别。

**文件与路径**　`cat data.json; pwd`、`git status --short; cat data.json` 和 `cat data.json | jq .` 保留读取或格式化后的文件内容。`pwd` 返回的项目根目录显示为 `[project]`。常见的缺文件、权限不足等错误会隐藏项目和用户路径，包括 `2>&1` 合并的输出。

**日志和源码混在一起时**　例如 `cat a.py; python3 build.py` 中，Mac 单独识别直接读取的文件内容，只过滤后面的程序输出。前面有 `$(...)` 或向其他明确文件重定向时，也会识别直接读取。命令先重定向输出、再回读同一文件时，回显按运行日志处理。支持列出文件名的简单循环、`cat -n`、`nl -ba`、`sed -n '3,6p'` 和 `git show HEAD:svc.py`。程序生成的内容即使经过 `cat <(python3 app.py)` 或 `python3 app.py | sed -n 1p`，仍按日志处理。

复杂脚本、动态文件名或来源不明的文本可能误判。例如单独打印 `password: string` 会隐藏类型名。核对源码请直接读取文件。Bash 单独用 `cat` 查看 `.log` 或 `.jsonl` 会过滤日志。原生 Read 直接读取文件，日志里的凭据也会保持原文。直接查询身份或输出敏感变量可能整段隐藏。

**边界**　过滤器只处理经 `mac-run` 回传的项目命令。像 `operator`、`owner`、`server`、`登录名` 这样的字段仍可能显示真实身份或主机名。普通文件读取、原生文件工具、内部 Git、rg 搜索命中和 `#vps` 命令不做通用日志替换。Mac 沙箱继续保护[指定凭据文件](setup-mac.md#凭据文件)。程序自己发出的网络请求、命令参数、历史记录和文件内的真实密钥不受输出过滤保护。VPS 本地产生的 SSH 失败提示也可能保留原文。

**分块与异常**　两路输出分别按行或完整 JSON 记录处理，未换行的末段等到流关闭时再返回。遇到疑似跨行 JSON 时，下一行明显不属于它就立即分开处理。多行记录从首行起最多等 1 秒。孤立的左括号保留，含引号的不完整记录显示 `[redacted: incomplete output]`，可能的续行会被丢弃。单条运行日志超过 1 MiB 时显示 `[redacted: oversized output]`。普通文件直接读取不受这项上限影响。截断、交错、未识别的前缀及自定义输出仍可能误判。过滤器加载失败时，项目命令停止，不回退到直传。

真实验收只用临时项目和虚构身份。先按[首次验收](#首次验收)确认路由，再分别让 Claude 调用 Bash 执行 `pwd`、`git config user.name`、`git log -1` 和 `cat sample.txt`，要求它复述结果。前三项应分别隐藏根路径、姓名和提交头中的身份，最后一项保留文件中的同样字符。用不同偏移的测试提交核对显示时间，再在 Mac 终端用 `git cat-file commit HEAD` 对照原始秒数和偏移，确认文件、Git 姓名、作者和提交者未变。

### Hook 耗时排查

先看 `scripts/cvm doctor --deep` 单独启动每个 Hook 的耗时，再看同一临时挂载中并发启动的三个调用前 Hook，固定按 `pwd`、`whoami`、`hostname` 的顺序显示。并发组只检查路由和权限，三条命令不会执行。单次样本仅用于定位，不设置速度门槛。

需要继续排查时，可在临时项目只对一次会话启用分段计时，退出后照常启动即可。请用虚构数据，CLI 自身的调试日志可能包含项目内容。

```bash
claude --settings '{"env":{"CVM_HOOK_TIMING":"1"}}' --debug
```

Hook 默认不输出计时。启用后，在 [Claude Code 调试日志](https://code.claude.com/docs/en/hooks) 的标准错误记录里找 `cvm-hook-ms`。其后四个数字依次为脚本开始执行时的 Unix 毫秒、脚本初始化耗时、等待并解析输入耗时、处理和刷新输出耗时，单位均为毫秒。计时行不含命令、路径、工具 ID 或输出正文。Hook 自身不保存日志。

若 CLI 记录了数秒而后三项总和很小，继续查脚本开始前的等待、解释器启动、CLI 调度与结束后的输出收集。只有最后一项偏高时才重点查命令解析和返回处理。记录缺失时不可当成零耗时。真实 CLI 是否保留该行需在对应版本复验。

### CLI 更新后复检

1. 在 Mac 仓库运行 `scripts/cvm status`。核对两端版本、当前 CLI 和双向 SSH。缺少有效记录会显示 `WARN`，此时即使退出码为 0，也不能认定新版本通过深检。
2. 运行 `scripts/cvm doctor --deep`，处理失败项，再用 `scripts/cvm status` 核对本次通过时间。只看到版本号能正常输出，还不能确认工具可用。
3. 在新的临时项目中按[首次验收](#首次验收)验证真实 Bash、读写、Git、Glob 和 Grep，并检查权限提示。这一步需要实际对话。启用 Mosh 时，另验 Mosh 连接、短时断网后的恢复和正常退出。失败时先停用有问题的入口，记录版本与失败步骤，按[升级部署](#升级部署)区分处理官方 CLI 和桥接脚本。

### 预览和执行

| 操作 | 预览 | 执行 |
| --- | --- | --- |
| 使用当前仓库更新两端 | `scripts/cvm upgrade --dry-run` | `scripts/cvm upgrade` |
| 回到已安装过的版本 | `scripts/cvm rollback VERSION --dry-run` | `scripts/cvm rollback VERSION` |
| 卸载桥接文件和匹配的设置 | `scripts/cvm uninstall --dry-run` | `scripts/cvm uninstall` |

执行命令会再预览一次两端，输入对应的 `upgrade`、`rollback` 或 `uninstall` 才写入。正式执行要求仓库 `scripts/`、`examples/` 干净。先退出相关会话，保存预览和个人配置备份。任一端发现未接管的冲突、手工改动或目标备份损坏时停止。三条命令都不接受 `--adopt`。

**升级和回退**　升级只读取当前仓库，不拉取 Git 或触碰官方 CLI。用 `status` 列出的完整名称替换 `VERSION`，不要输入任意分支、缩写或猜测的发布标签。回退使用两端各自保存的历史脚本和链接，要求目标清单与当前管理路径兼容。同一版本名对应多份不同历史清单时会分别保留，不把重名记录作为可选回退目标。旧版仅有 `manifest.json` 时，首次通过新版更新之前，会保存与旧清单完全一致的版本。更早的历史无法凭单份清单重建。回退不切换本地 Git，不恢复旧设置或令牌。完成后用与部署版本匹配的仓库体检，旧版没有 `--deep` 时使用基础体检和手动验收。

**回退到 v0.3.0**　该标签的 VPS 清单只含 7 个脚本。升级时会保存这 7 个脚本，另记中文状态栏路径的原状。回退时仅撤销后来安装的状态栏文件，原先已有的文件或链接按记录恢复。先单独恢复与旧版匹配的路由 Hook 设置，若启用过状态栏，也要核对 `statusLine`。缺失其他路径、记录不全或原文件备份不符时停止，不继续卸载或回退。

**中断恢复**　Mac 记录目录为 `~/.local/state/claude-vps-mac/`，VPS 为 `/var/lib/claude-vps-mac/`。两端分别记录，不保证同时完成。

- `manifest.json` 表示上一次完成的安装。`pending.json` 在开始换文件前写入，保留本轮路径和改动前后的指纹。`status` 重新读取文件区分已完成、待处理和冲突。替换或移除旧文件后，还要核对本次备份才能计为已完成。若提示“备份缺失或已变化”，暂停维护，按[定点回退](#定点回退)核对原文件，不能用新文件补作原备份。
- `records/` 保存完成的逐文件记录。若存在与安装时间对应的完成记录，清单必须与该记录的安装结果一致，避免将丢失原生入口信息的清单当成旧版。`backups/` 保存替换前的文件和链接，`versions/` 与 `objects/` 保存回退清单和脚本。不要为重试而清空这些目录。
- 确认没有仍在执行的操作后，用原仓库提交、原命令和参数重新预览。续跑安装或升级时会重新核对全部目标文件的内容、链接、权限与属主，版本名相同也不能替代核对。没有冲突时再执行，已经达到目标的路径会跳过。若只有一端完成，`status` 会显示两端版本差异。发现冲突时保留现场，按[定点回退](#定点回退)核对文件，勿强行删除未完成记录。
- 记录覆盖桥接脚本和链接。向导的官方 CLI 安装、用户设置合并、登录和卸载时撤销设置是独立步骤，需另查 CLI、设置备份与操作输出。

## 首次验收

先在 Mac 仓库目录运行 `scripts/cvm doctor`。它核对两端脚本、VPS CLI、Mac 路由接口、双向连接与账号、Hook 注册和改写、git/rg 包装及 Mosh 端口。脚本与仓库不一致时跳过对应的执行检查。前置检查通过后，它会通过安装路径执行 `claude --version`，走实际挂载流程，包括回收空闲挂载。体检还会经 `mac-project exec` 验证受限回连环境的 Git/rg。只使用临时目录，不运行模型或修改项目源码。CLI 版本变化时会提示重做验收。

安装 CLI 前先按 [VPS 配置](setup-vps.md#配置-claude-出口的时区与语言) 核实实际出口，配置时区、语言和时钟同步。`doctor` 会复查系统和用户配置，发现不一致时跳过 Mac 真实入口和深检。它无法判断实际出口地区，也无法覆盖会话内的项目设置或管理策略，仍要完成下方的[运行环境验收](#运行环境验收)。

使用独立测试目录，不直接以业务项目试错。以下既是首次安装验收，也是 CLI 更新后的最低回归范围：

1. 在 Mac 新建两个并列的空项目 A 和 B，在各自目录运行 `git init --template=` 并写入不同的测试标记。用两个窗口打开 A，另一个窗口打开 B。验证各自的 Bash 和 Read 都只能读取自己的标记，包括直接传入对方绝对路径和经符号链接访问。关闭 A 的一个窗口，另一个应能继续读写。退出最后一个 A 窗口后立即重新进入，核对原文件内容，B 应不受影响。
2. 在实际使用的 Mac 终端，用 `type -a claude`、`type -a claude-ssh` 核对入口。进入临时目录运行 `claude-ssh --version`，验证启动器能以 VPS 普通用户建立项目挂载并运行官方 CLI。再运行 `claude-ssh` 核对订阅、权限模式，并完成下方运行环境验收；启用 Mosh 后再验一次。
3. 在对话中调用 Bash 执行 `uname -s`，检查 Hook 自动路由。当前 CLI 提供 Monitor 时，让它也执行一次短命令 `uname -s`。两者都应返回 `Darwin`。执行 `uname -s #vps` 应返回 Linux。`command -v git #vps` 应返回 `~/.local/libexec/claude-mac/git`，`git rev-parse --show-toplevel #vps` 应返回临时项目在 VPS 上的挂载路径。
4. 准备一个文本夹具和独立测试，让 Claude 原生 Read、Edit、Write；Mac 本机独立读回 diff，运行测试并核对退出码和 Darwin，不修改测试断言。
   在 VPS 以同一普通账号新建一个独立临时目录，在里面创建 `.claude/CLAUDE.md`，写入虚构标记。记下绝对路径，确保它位于 Mac 项目挂载之外。不要改动真实规则文件、读取凭据或将临时目录加为工作目录。
   从 Mac 新开项目会话，让 Claude 只用原生 Read、Edit 将该测试标记替换，再用 Write 在同一测试目录新建测试文件。正常权限询问按当前模式处理。在 VPS 终端核对两个文件内容，最后清理本次创建的文件和临时目录。禁止改用 Bash 或 MCP 代替原生文件工具。若出现 `blockReadsOutsideWorkingDirectories` 或 `blockWritesOutsideWorkingDirectories`，按[旧版迁移步骤](setup-vps.md#5-cli-设置与全局规则)核对。此项只验证项目外普通文件，真实用户配置仍受 CLI 的[受保护路径规则](https://code.claude.com/docs/en/permission-modes#protected-paths)约束。
5. 如需图像、子 agent、Notebook、MCP、项目 hooks，逐项验证真实工具调用和执行主机。基本文本验收不能代表这些能力全部可用。
   搜索路由需在独立目录实际调用 Glob 与 Grep，核对文件列表、命中文本、中文空格路径及无匹配结果；直接运行 rg 不能替代模型工具调用的验收。
6. 在无业务影响的 sleep 测试中验证超时和停止后 Mac 子进程结束；对真实编辑中断先读回状态，再决定重试。

验证 v0.4.0 的故障保护时，只在独立测试环境操作。先确认正常 Bash 返回 Darwin，再分别模拟路由脚本缺失、异常退出和超过 Hook 超时。启动前缺失应在预检停止。已加载 Hook 后出现故障，使用无副作用的 `uname -s` 确认调用被阻止，不能返回 Linux。同一轮授权内，已有会话的挂载探测失败时，新窗口应停止并保留原挂载。最后一个启动器异常退出后，重开同一项目应更换失效挂载，旧窗口不能再读写。不要为了故障测试改动日常会话配置。

全新 VPS、其他 CLI 版本和新增能力都按上列步骤独立验收；历史结果见 [验证记录](validation.md)。

### 运行环境验收

先在 VPS 管理终端检查 `timedatectl show -p Timezone -p NTPSynchronized`：系统时区应符合已确认的实际出口地区，`NTPSynchronized=yes`。然后在 Mac 临时项目中分别使用 `claude-ssh` 和配置好 Mosh 后的 `claude` 新开会话，在各自会话的 Bash 工具中执行：

```bash
id -un; uname -s; date '+%F %T %Z %z'; locale; locale charmap #vps
```

`#vps` 必须保留，否则默认测到的是 Mac。两次都应返回 `claude`、`Linux`、符合出口地区的时间与偏移，以及预期的语言和 `UTF-8` 字符集。例如洛杉矶示例应使用 `en_US.UTF-8`，时间偏移随夏令时变化。Mosh 可能因未安装或端口占满回退 SSH；只有实际进入 Mosh 并确认 `mosh-server` 监听对应 Tailscale 地址时，才记录为 Mosh 验收通过。

**Mac 回连验收**　在同一会话的 Bash 工具里另执行以下命令，这次不加 `#vps`。

```bash
uname -s; date '+%Z %z'; printf '%s\n' "$TZ" "$LANG" "$LC_ALL" "$LANGUAGE"; locale charmap
```

应返回 `Darwin`，当前 UTC 偏移、时区名、语言和字符集应与 VPS 配置一致。在 Mac 普通终端另跑一次，与部署前本机的输出比较，确认没有变化。会话外的 VPS 终端不持有目录授权，直接运行 `mac-project exec` 应被拒绝。

这项设置影响回连命令及其子进程的默认值，包括测试、构建和新 Git 提交。命令可自行覆盖变量。历史提交和日志保留原来的时间信息。[Bash 返回](#bash-返回脱敏)只换算可识别的 Git 时间。v1.3.0 限制本机时区链接和全局偏好读取，无法保证所有系统接口都隐藏地区。它不改变 SSHFS 文件内容，也不接管单独运行的插件或 MCP 服务。

核对实际 CLI 访问 Anthropic 的代理/路由日志与准备阶段一致；不以 Mac 出口、root shell 或普通 IP 查询站的出口代替。若语言或时区不一致，检查 VPS 用户 `settings.json` 中的 `env.TZ/LANG/LC_ALL/LANGUAGE`，以及项目、项目本地、受管设置和 `--settings` 的覆盖。按 [固定 Claude 会话环境](setup-vps.md#固定-claude-会话环境) 修正后新开会话复验；不要求把整台 Mac 改成服务器语言。

## 中文状态栏

按 [启用步骤](setup-vps.md#7-可选中文状态栏) 合并 `statusLine` 后，在 VPS 的 `claude` 用户 shell 中回放一份最小数据：

```bash
printf '%s\n' '{"model":{"display_name":"示例模型"}}' |
    COLUMNS=56 /usr/bin/python3 -I "$HOME/.claude/statusline-zh.py"
```

最小数据应有两行，尚无统计的指标显示 `—`。可以恢复已有会话核对实际数据，无需发送测试消息。以下是深色终端下的排版示例，进度条的已用部分用颜色区分。

```text
✻ Opus 5.5 xhigh  ● 缓存剩余 59分53秒  命中率  56%  速度  98 t/s
上下文 ▮▮▮▮▮▮▮▮▮▮▮▮  40% 108k/272k    5小时 ▮▮▮▮▮▮▮   3% 4时22分   7天 ▮▮▮▮▮▮▮   6%   5天5时
```

- **第一行**　模型和推理等级后紧接缓存与速度信息，不显示项目目录、VPS 挂载路径或 Git 分支。
- **缓存和速度**　缓存剩余时间在宽窗显示分和秒，窄窗显示整分钟，不足一分钟显示秒。剩余 5 分钟内转金色，到期显示「过期」。没有到期信息时显示当前冷缓存状态或占位。命中率是主会话累计值。速度（`t/s`，每秒输出的词元数）按最近一次可配对请求的输出词元数和起止时间估算。
- **上下文**　表示当前对话已经占用了多少可用窗口。示例中的 `108k/272k` 表示最近一轮普通输入与缓存读写合计约 108,000 个词元，占 272,000 个词元窗口的 40%。不足 1,000 时显示实际数量。百分比按未取整的数值计算。
- **额度**　「5小时」和「7天」分别显示对应周期的已用比例和距重置的时间。到期后清空旧数据。三条进度条的已用部分以薄荷青显示，达到 75% 转金色，达到 90% 转珊瑚色。
- **窗口宽度**　上下文进度条比两条额度进度条长。96 列时为 12、7、7 格，80 列时为 6、4、4 格。56 列时为 5、3、3 格，收起词元数量，仍显示缓存倒计时、命中率、速度和两项重置时间。窄窗中不足一天的额度倒计时用时、分表示，例如 `3:40` 表示还有 3 小时 40 分钟。极窄时按指标换行。

窗口优先读取进程里的 `CLAUDE_CODE_AUTO_COMPACT_WINDOW`，没有时再读同目录用户设置。下限为 100K，上限为模型窗口。CLI 2.1.304 起也识别 `272k`、`1M`。缺失或无效时显示模型窗口。其他来源设置的自动压缩点以 `/autocompact` 为准。

脚本最多扫描会话日志末尾 512 KiB。脚本旁的 `cache/statusline-zh/` 只缓存文件指纹、时间和 token 统计。遇到“速度 日志异常”时查看脚本的标准错误，再核对日志权限与格式。

回退时在 VPS 用户设置里恢复原 `statusLine` 值，原先没有该键时移除它。核对当前值仍是本次启用的配置，保留之后的手工修改。若需恢复脚本，使用 [定点回退](#定点回退) 中的安装备份。派生缓存可重建，会话日志保留在原处。

## 诊断顺序

先运行 `scripts/cvm doctor`，从 FAIL 项开始排查。

1. 核对 Mac 在线、项目目录可访问，确认报错来自 SSH 入口、回连还是文件挂载。
2. 查两端 `tailscale status` 和 `tailscale ping`，再验证实际 SSH。若 Tailscale 显示在线但 SSH 超时，用 Mac 的 `route -n get <目标 Tailscale IP>` 核对是否走隧道；若走本地网关，检查是否有其他 TUN 旁路覆盖 `100.64.0.0/10`。
3. 从 Mac 运行 `scripts/cvm status` 核对回连。确认私网来源、固定主机密钥、实际启动账号和项目专用强制命令匹配。会话外不手填授权或来源变量。
4. 首条回复前等待很久时，核对 `command -v git #vps`。旧版自动 Git 快照可能等待 `git status`。从 v1.1.0 起，项目会话已关闭自动 Git 快照。若会话记录显示 Hook 慢，先对照[独立和并发耗时](#hook-耗时排查)，再排查其他 Hook 与 CLI 调度。对话卡顿用 claude-ssh 做对照，文件操作慢则分别测 Mac 直接执行、mac-project、SSHFS 同一工作负载。
5. 查看 mosh-server 监听和端口池：VPS root 执行 ss -Hlun、pgrep -a mosh-server；核对是否只绑定 tailnet 地址。

## 故障处理

- **时钟、时区或语言异常** 时先核对实际出口，再检查 `timedatectl`、`/etc/default/locale` 及 `claude` 用户的 [四个环境变量](setup-vps.md#2-普通账号与官方订阅登录)。核实后重跑 `scripts/cvm doctor --deep`，并在新会话中复验。
- **连接失败** 时先看启动器保留的 SSH 错误与路由接口。单机和双机均只走 Tailscale 私网，见 [Mac 入口检查](setup-mac.md#4-准备启动器配置)。
- **Bash 路由预检失败** 时用 VPS 普通用户运行 `~/.local/bin/claude-mac --check-routing`，检查脚本、CLI 版本和 [Hook 配置](setup-vps.md#5-cli-设置与全局规则)。项目禁用 Hook 时先核实设置来源，不强行覆盖。
- Mosh UDP 失败：手动用 claude-ssh，先确认原会话是否仍在，不重复提交不确定是否执行过的修改。
- 重开同一目录时，启动器再次核验 Mac 授权，只对确认过的同设备、同目录、已过期代次做延迟卸载。其他忙挂载不会强制替换。仍有冲突时先核对设备和挂载来源，停止对应会话和任务后，再以 `claude` 用户运行 `fusermount3 -u` 普通卸载。
- 写入后断连：读取实际 Mac 文件、核对 diff 与测试，不能因报错就假设未执行，也不能无条件重放命令。
- 多会话改同一文件：指定一个写入者，或在 Mac 使用明确分工的工作树；SSHFS 不提供冲突合并。
- 主机密钥改变：停止，核对重装或换机事实后更新；不关闭固定校验。

## 已有部署的状态目录

新部署使用 `~/claude-vps-mac` 保存 Mac 登记信息和项目挂载。已有部署若使用其他名称，在 VPS 以普通 claude 用户核对原目录，再建立新名称的符号链接，之后才更新脚本：

```bash
EXISTING_STATE_DIR='/absolute/existing/state-directory'  # 替换为当前实际目录
test -f "$EXISTING_STATE_DIR/mac-connection.json" &&
    test ! -e "$HOME/claude-vps-mac" &&
    test ! -L "$HOME/claude-vps-mac" &&
    ln -s -- "$EXISTING_STATE_DIR" "$HOME/claude-vps-mac"
```

目标名称已存在时先核对，不覆盖。启动器解析符号链接后仍使用原目录作为挂载路径，原会话的 cwd 身份保持不变；mac-project 也从该链接读取原登记文件。此步骤不搬移状态、不卸载忙项目、不迁移 Claude 会话记录。建立链接属于部署配置变更，需在实际升级时执行；仅更新仓库不会改变线上路径。

## 定点回退

保留原文件及修改前指纹；只撤回对应新增项，避免恢复整份旧 settings 或防火墙。

- cvm 安装：每次替换前的文件按原路径存放在 VPS `/var/lib/claude-vps-mac/backups/<时间>/`、Mac `~/.local/state/claude-vps-mac/backups/<时间>/`。先退出受影响的会话，核对当前文件仍为本次安装内容，再从选定的备份恢复单个文件，保留链接、属主与权限；VPS 恢复由 root 执行。目标当前是符号链接时先核对并移开该链接，不让复制穿过链接改写其目标。撤回后 doctor 报告与仓库不同，这是预期。
- `cvm setup` 修改 VPS 个人设置前，以 `claude` 身份在原目录保存 `~/.claude/settings.json.cvm-backup-*`（权限 600）。首次安装可能分两次合并，分别对应 CLI 安装前的环境和桥接安装后的 Hook、偏好。按先后顺序比较备份和当前文件，只撤销本次加入的键。首次新建的连接 JSON、登记和设置文件不在桥接脚本的 manifest 中，请结合向导输出核对。备份可能含个人配置，仅保留在原机。
- 首次新增的文件没有旧备份：依据部署前保存的 dry run 中 `new` 项和安装清单，核对当前指纹后仅移除这些新增文件或链接。不能把“备份中没有”直接认定为本次新增；后续安装会重写 manifest，它不保存完整安装历史。
- Bash 路由撤销后，v0.4.0 项目入口会阻止启动。需要回退时一起恢复匹配的启动器、Hook 脚本及该条设置，保留其他 Hook。不要在失去路由后直接执行项目构建。
- Git 路由：删除 `~/.local/libexec/claude-mac/git`，新会话的 CLI 回到 VPS git（经挂载，较慢）；不需要改 settings 或启动器。
- 搜索路由：恢复备份中的 claude-mac（撤回 `USE_BUILTIN_RIPGREP=0`），新开会话恢复内置搜索；只删除 rg 包装会在 PATH 上缺少 rg 时导致工具报错。
- Mosh：先使用 `claude-ssh`；需要撤除时仅回退本项目加的 Mosh 端口规则。
- Mac 启动器：恢复自己备份的入口；保留已存在的官方 CLI，核对 PATH。
- CLI 登录：不执行 logout，不从历史备份恢复过期令牌。保留普通用户的现有登录与凭据权限。
- 状态路径：保留原目录和实际挂载路径，按上节建立名称链接；不要直接改名或搬移 projects，改变 cwd 身份会影响会话恢复。

## 升级部署

### v1.5.0 Mac 回传脱敏

本节适用于从 v1.4.3 或较早的 v1.5.0 开发快照切换到已审查、已提交的新版。请核对提交和文件内容，同一版本号也可能使用不同的过滤器。旧版本还需核对下方对应的凭据保护、工具和 SSH 授权迁移要求。不要在两端版本混用时启动会话。

1. 用原版本运行 `scripts/cvm status`，保存版本名和安装记录。备份每台 Mac 上的 `/Library/ClaudeMac/project_gate.py` 和已有的 `output_filter.py`。退出所有项目窗口，确认没有运行中的任务，再正常卸载空闲挂载。
2. 在每台 Mac 上由管理员按[受限入口要求](setup-mac.md#动态目录沙箱)先安装 `output_filter.py`，再替换 `project_gate.py`。逐一核对属主、权限和文件内容。两个文件都在安装清单之外，`cvm upgrade` 不会代装。保留个人设置、现有 SSH 授权、沙箱和免确认模式。
3. 第一台 Mac 运行 `scripts/cvm upgrade --dry-run`。核对 VPS 的 `mac-project` 和 `route-bash-to-mac.py`，确认后运行 `scripts/cvm upgrade`。第二台 Mac 在相同提交运行 `scripts/cvm install mac --dry-run`，核对后运行 `scripts/cvm install mac`。共享 VPS 只升级一次。
4. 每台 Mac 依次运行 `scripts/cvm doctor --deep` 和 `scripts/cvm status`。检查退出码 0、17 对应的双路回传、Git 身份与时间、报错路径、源码和写盘对照。确认能在测试命令退出前收到 `READY`。受限入口、过滤器或深检脚本内容变化后，旧深检结果失效。新会话只用虚构值复验。

**回退**　先退出项目会话、释放空闲挂载。按[定点回退](#定点回退)恢复原 VPS 脚本和两台 Mac 的用户侧入口。管理员再恢复旧版 `project_gate.py` 和原有过滤文件。原来没有过滤文件时，把本次新增的文件移到备份目录。用原版仓库逐台复查。回到 v1.4.3 后，失败命令的输出可能重新暴露原值。

### v1.4.3 日志脱敏

开发版尚未发布。已安装 v1.4.1 或 v1.4.2 时，Mac 受限入口、SSH 授权、Hook 注册、个人配置和免确认模式均可沿用。从 v1.3.1 或 v1.4.0 升级时，直接按[下一节](#v141-凭据保护和本机工具)更新到目标版本，无需先安装 v1.4.1。

1. 用原版本运行 `scripts/cvm status`，备份安装记录和原 VPS 返回 Hook。退出项目会话，正常卸载空闲挂载。
2. 在第一台 Mac 的目标提交上运行 `scripts/cvm upgrade --dry-run`。从 v1.4.1 或 v1.4.2 升级时，预期只有 VPS 的 `route-bash-to-mac.py` 内容变化。核对后执行 `scripts/cvm upgrade`。第二台 Mac 使用同一提交运行 `scripts/cvm install mac --dry-run`，核对后执行 `scripts/cvm install mac`。
3. 在每台 Mac 的普通终端运行 `scripts/cvm doctor --deep` 和 `scripts/cvm status`。核对复合命令两个输出通道的日志、SSH 提示路径、源码保真和凭据保护检查。新会话仅使用虚构样例验证，切勿查询真实账号、网络地址或凭据。

回退时按[定点回退](#定点回退)恢复前一版脚本和安装记录，再用原版本复查。回退到 v1.4.2 或更早版本后，复合命令或带文字前缀的日志可能重新暴露原值。

### v1.4.1 凭据保护和本机工具

开发版尚未发布。以下步骤适用于从 v1.3.1 或 v1.4.0 开发版切换到同一份已审查、已提交的代码。先确认项目支持[不含密钥的开发配置](setup-mac.md#凭据文件)。更早的版本先核对下方迁移要求。

1. 用原版本记录 `scripts/cvm status`，备份各台 Mac 的 `/Library/ClaudeMac/project_gate.py` 和安装记录。退出两台 Mac 的项目会话，正常卸载空闲挂载。已有进程不会自动切换到新沙箱。
2. 在每台 Mac 按[动态目录沙箱](setup-mac.md#动态目录沙箱)更新受限入口，核对文件与目标提交一致。这个文件由管理员维护，`cvm upgrade` 不会替换它。SSH 授权、个人配置、Hook 注册和权限模式保持原样。
3. 第一台 Mac 先执行 `scripts/cvm upgrade --dry-run`，检查 VPS 路由脚本及安装记录，再执行 `scripts/cvm upgrade`。第二台只需预览 `scripts/cvm install mac --dry-run`，核对后执行 `scripts/cvm install mac`。
4. 逐台执行 `scripts/cvm doctor --deep` 和 `scripts/cvm status`。确认工具只读、三条通道的凭据读写检查和日志脱敏均通过。旧深检记录不能替代本次检查。新开会话核对[本机开发工具](setup-mac.md#本机开发工具)，用虚构参数验证项目启动、构建和测试。

回退时退出项目会话，卸载空闲挂载，逐台恢复备份的 Mac 受限入口，按[定点回退](#定点回退)恢复同版桥接和记录。用原版本复查。回退后普通项目脚本将重新有权读取这些配置。无需删除工具、缓存或个人文件。

### v1.3.1 混合输出脱敏

从 v1.3.0 升级时，Mac 受限入口、SSH 授权、个人配置和两条 Hook 注册沿用原值。先用原版本记录 `scripts/cvm status`，退出项目会话并正常卸载空闲挂载。用同一份已提交的代码在第一台 Mac 执行 `scripts/cvm upgrade --dry-run`。预期只有 VPS 的 `route-bash-to-mac.py` 内容变化。核对后执行 `scripts/cvm upgrade`。若有第二台 Mac，只在该机预览并执行 `scripts/cvm install mac` 更新安装记录。

逐台执行 `scripts/cvm doctor --deep` 和 `scripts/cvm status`。确认显示混合日志和属主脱敏通过，旧深检记录不能替代本次检查。回退按[定点回退](#定点回退)恢复上一版桥接，旧版会失去这两项修复。从更早版本升级先看下节。

### v1.3.0 隐私保护

已完成 v1.2.1 受限回连迁移的用户沿用账号、项目权限、密钥、Claude 偏好和两条 Hook 注册。从更早版本升级时，同时完成下节迁移。以下步骤只在确定切换时进行。

1. 在原版本记录 `scripts/cvm status` 和可回退版本，备份每台 Mac 的 `/Library/ClaudeMac/project_gate.py`。两台都退出项目窗口，正常卸载空闲项目挂载，避免旧 SFTP 进程保留原策略。
2. 每台 Mac 先按[动态目录沙箱](setup-mac.md#动态目录沙箱)单独安装同一干净提交的受限入口。旧入口会拒绝 `cvm-search-v3`。`cvm upgrade` 不替换该文件。
3. A 执行 `scripts/cvm upgrade --dry-run`，核对后用 `scripts/cvm upgrade` 更新 A 和共享 VPS。B 使用同一提交执行 `scripts/cvm install mac --dry-run`，核对后执行 `scripts/cvm install mac`。单机省略 B。
4. 在共享 VPS 按[第 5 节](setup-vps.md#5-cli-设置与全局规则)核对并迁移旧版全局文件限制。先确认新启动器已安装，保留个人规则和确认模式。
5. 逐台运行 `scripts/cvm doctor --deep`、`scripts/cvm status`，确认本机偏好、凭据文件、返回脱敏和原有隔离检查全部通过，再开新会话。按[首次验收](#首次验收)核对 VPS 临时规则文件读写、Mac 项目隔离和普通开发流程。不要打印真实配置。

**回退**　先退出所有项目窗口，正常卸载挂载。若已迁移全局限制，先按备份恢复旧启动器所需的两项权限。按下节回退步骤恢复与旧版匹配的两端脚本和每台 Mac 受限入口，复核属主和权限后用原版仓库重新深检。回退会失去新增隐私保护。

### v1.2.1 受限回连迁移

先[检查 SSHFS 链接保护](setup-vps.md#检查-sshfs-链接保护)。同一轮授权下，无法确认挂载显式启用了 `contain_symlinks` 时，空闲挂载会正常卸载再重建。若仍有会话使用它，启动器保留挂载并拒绝新会话。退出该项目的所有窗口后再试，不要强制卸载。

升级前核对 VPS 的 Claude Code 至少为 2.1.314。直接升到 v1.3.0 时按上节处理文件工具权限。已经迁移受限回连、但仍使用隐式链接保护的开发版也要按下方步骤升级桥接脚本。受限入口和 SSH 授权已匹配时保留原配置。

旧授权无法直接使用新版命令和文件通道。每台已登记的 Mac 都要准备好再切换共享 VPS。调整 SSH 和安装受限入口前先取得机主确认。

1. 切换前在旧版仓库用 `scripts/cvm status` 记录两端实际版本、清单和可回退版本。按项备份两端 SSH 别名、授权条目、公钥指纹、回连登记及受限入口。保留独立管理通道，备份放在授权项目外。两台退出会话，停止相关任务，正常卸载全部项目挂载并关闭项目专用 SSH 复用连接。
2. 每台按[Mac 准备](setup-mac.md#动态目录沙箱)安装同版本的强制命令。回连用本机启动账号。按指纹核对并限制项目专用授权、撤销旧的宽权限回连和复用连接。保留设备槽位、其他密钥、个人偏好和项目权限。确认 VPS 允许普通用户创建私有挂载命名空间。按 [VPS 回连配置](setup-vps.md)核对显式指定用户配置后各别名的目标和主机密钥设置。
3. 两台使用同一干净提交。A 先执行 `scripts/cvm upgrade --dry-run`，B 也要独立核对新回连。在 A 确认后执行 `scripts/cvm upgrade`，共享 VPS 只升级一次。B 执行 `scripts/cvm install mac --dry-run`，核对后执行 `scripts/cvm install mac`。升级发现旧挂载时停止，不要强制卸载。
4. 分别运行 `scripts/cvm doctor --deep` 和 `scripts/cvm status`，核对[私有命名空间内 SSH 与同项目提醒](validation.md#开发与测试)。用无敏感内容的测试文件验证两个通道都只能操作授权项目，再做[双机验收](#双机验收与回退)和项目构建。权限或工具不符先停用，不把整个用户目录加入允许范围。

**回退步骤**

1. 先暂停入口，关闭新会话、挂载和专用复用连接。核对两台的安装记录和升级完成情况，保留个人配置、项目和运行目录。
2. 若 A 与 VPS 的 `status` 有对应的共同历史版本，在 A 运行 `scripts/cvm rollback VERSION --dry-run`，将 `VERSION` 换成切换前记录的版本。核对后再运行 `scripts/cvm rollback VERSION`。B 用原提交预览并恢复本机启动器，不重复回退 VPS。若只完成部分升级、清单不匹配或缺少共同历史，按备份[定点回退](#定点回退)。
3. 安装器不会回退手工安装的受限入口或 SSH 配置。按备份逐条核对本次变更的授权、别名、登记和受限入口。恢复旧的宽权限授权需要机主另行明确同意，否则保持回连停用。恢复后从原版本仓库分别运行 `scripts/cvm doctor --deep` 和 `scripts/cvm status`。

**减少自动提示的版本**　先退出项目会话再升级。A 和单机项目的路径不变。如果 B 已用过旧的 `devices/b-…/projects/` 挂载路径，先正常卸载其空闲挂载。新版 B 的工作目录会改变，`claude -c` 可能找不到原历史。提前记录该项目会话 ID，按需用 `claude --resume <会话ID>` 核对。升级不会移走或删除原会话。尚未接入 B 时无需迁移。

### 从 v1.1.1 升到 v1.2.0

先在 A 正常退出项目会话，备份连接登记和个人设置。用包含双机功能的干净仓库运行 `scripts/cvm upgrade --dry-run`，核对目标后运行 `scripts/cvm upgrade`，再执行 `scripts/cvm doctor --deep` 和 `scripts/cvm status`。原单机登记继续有效。只用一台 Mac 到这里就完成了。

要共用 VPS 时，按[接入第二台 Mac](deploy.md#接入第二台-mac)在 B 操作。以后升级共享脚本前两台都应退出会话，只从 A 升级一次 VPS 和 A。B 在同一版本的仓库运行 `scripts/cvm install mac --dry-run`，核对后再用 `scripts/cvm install mac` 更新本机入口。两台分别复验。

### 从 v1.1.0 升到 v1.1.1

两项 Hook 已注册时，无需重新运行向导或合并模型示例。正常退出会话和后台任务，备份个人设置，在干净的目标版本仓库中运行 `scripts/cvm upgrade --dry-run`。核对两端预览后运行 `scripts/cvm upgrade`，再用 `scripts/cvm doctor --deep` 和 `scripts/cvm status` 验证两端。

如果曾手动替换启动器，`upgrade` 可能报告 `modified`。先按[分步更新](#只更新桥接文件)比对现有脚本、安装清单与目标文件。若 `scripts/cvm install vps --dry-run` 显示所有文件均为 `same`，可用 `scripts/cvm install vps` 更新安装记录，随后重新预览两端升级。不要手改清单或强制接管有差异的文件。

### 从 v1.0.0 升到 v1.1.1

1. 在 Mac 上运行 `scripts/cvm sessions`，退出相关会话和后台任务。备份 VPS 普通用户的 `~/.claude/settings.json`，保留现有连接配置与两端安装记录。
2. 准备一份干净的[目标版本仓库](deploy.md#安装与验收)，在这个目录逐条运行以下命令，先核对预览再确认写入。沿用当前启动账号。

   ```bash
   scripts/cvm setup --dry-run
   scripts/cvm setup
   scripts/cvm doctor --deep
   scripts/cvm status
   ```

3. 向导将本项目的 `PreToolUse` 路由迁移为直接运行 Python，并为 `Bash` 注册 `PostToolUse`。若选择分步安装，先更新脚本，再按 [VPS 第 5 节](setup-vps.md#5-cli-设置与全局规则)合并两条注册。`upgrade` 和 `install` 都不改用户设置。
4. 核对 `status` 显示两端版本一致且有本次深检通过记录。在新的临时项目中按[运行环境验收](#运行环境验收)检查时区、语言和项目依赖，再按[返回脱敏](#bash-返回脱敏)核对 Git 显示。若回退到 v1.0.0，先恢复旧版的路由命令，移除本项目的返回 Hook，保留其他个人 Hook。

### 更早版本的升级记录

**升级到 v1.0.0**　先退出会话，备份并核对设置。`scripts/cvm setup` 可在确认后迁移本项目的路由注册。若只用 `upgrade` 或 `install`，还需按 [VPS 第 5 节](setup-vps.md#5-cli-设置与全局规则)将路由单独放入 `Bash|Monitor` 组，保留同组其他 Bash Hook 的原范围。CLI 2.1.314 及以上遇到旧注册时会阻止启动。核对 `claude-mac --check-routing` 后再做深检。旧版本启动器可能只认 `Bash`，回退时按目标版本恢复对应注册。

**升级到 v0.7.0** 时先退出旧会话，成套升级启动器、VPS 脚本和 Hook。普通模式开始请求确认改写的命令，已有自动批准设置会保留。旧版 `launcher.json` 仍兼容。先按[日常 SSH 入口](setup-mac.md#日常-ssh-入口)验证独立登录，再给原 JSON 增加 `"session_ssh_alias": "CLAUDE-SESSION"`，其余键保留。用 `doctor --deep`、`claude-ssh --version` 和 `sessions` 复验。回退旧版启动器会重新走管理别名，旧 Hook 也会直接放行改写的命令，回退前核对权限影响。

**仅适用于从 v0.3.x 或旧版 main 升到 v0.4.0 的历史步骤**　先确认 VPS 普通用户的官方 CLI 至少为 2.1.295，保留原登记、SSH 别名和会话路径。退出会话后，沿用 v0.4.0 模板的 `Bash` 匹配范围，在原路由 Hook 补 `"onFailure": "block"`，核对 [Mac 登记](setup-vps.md#4-vps-到-mac-的-ssh)。升级到 v1.0.0 请看上面的升级步骤。单独执行 `cvm install` 不会代改设置。更新后先运行 `~/.local/bin/claude-mac --check-routing` 和 `mac-project check`，再从 Mac 体检。首次启动会更换旧版空闲挂载的来源标识，原会话目录不变。回退到旧代码前也要普通卸载新格式的挂载。

### 只更新桥接文件

如果已按目标版本注册 Hook，或者计划另行手动迁移，可以使用下列方式。它们保留 VPS 用户设置。

**只更新 Mac** 时，先核对旧 VPS 支持现有的 `--mac-project` 入口和同一套 SSH 登录方式。先运行 `scripts/cvm install mac --dry-run`，确认预览只涉及预期入口后再运行 `scripts/cvm install mac`。在已有项目目录用 `claude-ssh --version` 检查连接。此操作保留 VPS 上的脚本与 Hook，Monitor 路由等服务端能力要等 VPS 升级后才能使用。两端版本不一致期间 `status` 会提示异常，无法通过完整深检。

**两端一起更新** 时推荐使用上方[维护命令](#维护命令)的 `upgrade`。若需要分开操作两端，可以按以下流程执行。

1. 在 Mac 仓库确认工作区、当前提交与目标版本，阅读变更说明；有本地修改时先处理，不覆盖。保留两端当前 `manifest.json`、本轮 dry run 输出和待修改配置的备份，记录实际 CLI 版本。备份留在自己的机器上，不提交仓库。
2. 使用干净、已验证的目标仓库提交。分别运行 `scripts/cvm install vps --dry-run` 和 `scripts/cvm install mac --dry-run`，核对所有 `new/update/modified/unmanaged` 项；后两者需明确接管，不能无差别加 `--adopt`。已有状态目录名称按前文处理。
3. 正常退出使用本桥接的 SSH/Mosh 会话及关联后台任务，然后依次执行 `scripts/cvm install vps`、`scripts/cvm install mac`。安装器逐文件替换，不提供整批事务；中途失败先核对实际文件与备份，不能假定整批都没有安装。
4. 新开临时项目，运行 `scripts/cvm doctor`、运行环境验收与首次工具验收。失败时先停用这次部署，按安装清单定点恢复，不改名或清空项目挂载状态目录。

官方 CLI 与桥接脚本分开更新。原生 CLI 默认会自动更新，因此桥接提交不变时 CLI 版本也可能变化；版本变化后同样执行首次验收。稳定更新通道、指定版本等能力按 [官方版本管理](https://code.claude.com/docs/en/setup#update-claude-code) 配置，不把历史实测版本当作所有环境的默认版本。需要回退 CLI 时使用官方安装方式选择已验证版本，不恢复旧订阅令牌。

## 完整撤除桥接部署

使用 `scripts/cvm uninstall` 时，先做下方第 1、2 步。它检查本项目挂载是否已解除，再代做第 3、4 步中能明确归属的部分。仅撤销与模板一致的 `Bash` 或 `Bash|Monitor` 路由 Hook、`Bash` 返回 Hook 和中文状态栏，修改前备份用户设置。其他 Hook、个人偏好和全局规则保留。卸载时先撤销设置，再按 VPS、Mac 顺序处理桥接文件。清单中记录了接管前文件或链接的，核对原备份后恢复。旧版清单没有原始信息时，只备份并移出与安装记录一致的桥接文件，按第 4 步核实并恢复旧原生入口。

**卸载命令不会撤销双向 SSH 权限。** 待停止回连后，另核对受限入口、账号和项目权限，只撤销本次新增的授权。需要彻底断开时，还要按第 5、6 步撤销专用授权和连接配置。使用独立日常入口时，另行核对并关闭该入口的私网和公网复用连接，仅从 VPS 普通账号的 `authorized_keys` 移除本项目的日常公钥。不要先删除管理 SSH 或启动器配置，否则无法继续用向导检查远端。

这里撤除的是本项目的桥接能力。项目源码、官方 CLI、订阅登录、Claude 会话、共享的 Tailscale/SSH 服务及其他业务配置保留；若还要删除账号数据或共享服务，另行确定范围。

1. **留好恢复依据并停止会话。** 保存两端安装清单、配置备份、专用 SSH 公钥指纹和原生入口信息。用 `/exit` 退出相关会话，停止这些会话的后台任务。关闭窗口不能证明 Mosh 已退出；按进程用户和命令核对本项目会话，不按进程名批量终止。
2. **解除挂载。** 在 VPS 核对本项目状态目录下的实际 SSHFS 挂载，以 `claude` 用户逐一执行 `fusermount3 -u '<已核对的具体挂载点>'`。忙挂载先查使用者并正常退出，不强制或懒卸载。尚有挂载时不得删除状态目录。
3. **撤除用户设置。** 仅撤销本项目的 Bash 路由和返回 Hook、中文状态栏和工作流提示，保留其他设置。专门为此部署加入的环境变量、模型偏好按修改前的值逐键恢复；如果 VPS 官方 CLI 仍按本方案使用出口，保留对应的时区和语言配置。系统时区、locale、时钟同步影响整台服务器，不随桥接卸载自动恢复。
4. **撤回安装文件。** 按 [组件与安装位置](architecture.md#组件) 与 manifest 核对脚本和链接。被替换的文件恢复已核实备份，本次新建且指纹未变的文件才移除；有后续修改的先保留处理。Mac 先移除确认属于本项目的 `claude-ssh`、`claude-mosh` 链接，再恢复原 `claude` 入口。使用过 `claude-local` 时核对其原生版本目标，不删除 `~/.local/share/claude` 或 `~/.claude`。新终端用 `type -a claude` 和原生入口的 `--version` 核验。
5. **撤销专用回连授权。** 确认任务已停止，在 VPS 的 `claude` 用户下执行 `ssh -O exit mac-project` 关闭这条专用复用连接（没有主连接时的报错不代表仍有连接）。在 Mac 的 `authorized_keys` 中按已记录的公钥内容/指纹，仅移除本项目那一行；删除公钥行不会终止已经建立的 SSH 会话，应另行核对本项目连接已结束。再逐项移除专用 `Host mac-project` 块、专用私钥/公钥、known_hosts 文件及登记 JSON。共享密钥或文件只撤销本项目条目，不整份删除。
6. **撤销 Mac 管理配置并收尾。** 移除专用 launcher JSON 与 SSH Host 块；管理公钥只有在确认本项目独占、且仍有独立可用的 VPS 管理入口时才撤销。关闭对应的专用复用连接，保留共享连接。只撤销本项目添加的 Mosh 端口规则，不关闭 SSH/Tailscale 服务。挂载全部解除后，空挂载目录可以移除；安装备份、清单、会话数据先保留。确认其他 SSH 和项目使用正常，再按自己的保留策略清理备份。
