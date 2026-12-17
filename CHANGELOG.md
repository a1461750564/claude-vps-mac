# 变更记录

格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循[语义化版本](https://semver.org/lang/zh-CN/)。

## [Unreleased]

- 中文状态栏改用双行布局。用量和倒计时改为中文，推理等级保留英文原值，输出速度使用 `t/s`。新增最近记录的 Git 分支，省去目录和美元估算。上下文和两项额度以一长两短的进度条并列显示，按已用比例变色。
- 重写项目首页，新增[文档导航](docs/README.md)和[配置模板说明](examples/README.md)。[验证记录](docs/validation.md)补充 v1.0.0 双端升级与深度体检结果。

## [1.0.0] — 2026-12-12

本版汇总 v0.3.0 标签以来的开发迭代。升级前先读[部署说明](docs/operations.md#升级部署)，尤其要核对 VPS 的路由 Hook 与 Mac 的启动入口。

### 命令路由与部署检查

- 修复 Mac 项目名含空格或引号时，Bash 重定向可能写错文件的问题。混合 VPS 命令与 `env`、`command`、`timeout` 包装的项目命令时提示拆分。
- 路由 Hook 覆盖 Bash 和 Monitor 的 shell 命令。向导可单独迁移旧注册。中文状态栏支持 `272k`、`1M` 和模型窗口上限。
- 向导使用预览时的桥接文件，等待 CLI 安装或登录时若仓库提交或启动器配置变化则停止。深检复核清单、文件和路由注册，要求 Git 和 rg 的项目测试经 Mac 执行。
- 修复从 v0.3.0 升级后无法在 VPS 回退的问题。回退恢复原状态栏路径，清单损坏时停止维护。
- 启动前检查 VPS 的 `mosh-server` 和端口占用。端口查询失败时保留同一私网 SSH 入口，并说明原因。
- 深度体检验证 Mac 等长改写后的读取。通过记录关联回连登记和 CLI 版本，显示 UTC 时间。两端安装版本不一致或检查中途 CLI 更新时停止深检。
- `install mac --dry-run` 可在创建启动器配置前离线检查原生入口冲突。向导对默认和独立回连账号都实际读取部署仓库的 README。
- `status` 和 `doctor` 复查 VPS 时钟同步、时区和语言。深检前后核对环境，通过记录绑定已验证的时区和语言。旧记录需重新深检。
- 向导与维护命令在确认后复核仓库提交、启动器配置、两端目标文件与安装记录。VPS 在计算目标和记录的摘要前检查父目录，遇到符号链接时停止。中断后续装会重新核对目标内容和原文件备份，避免误报成功。
- README 补充简图与常见问题，部署文档补充[更新后复检](docs/operations.md#cli-更新后复检)。[验收清单](docs/validation.md#稳定版验收清单)区分本地测试、现有设备预检与独立设备实测。

### v0.7.0 权限与多会话管理

- 新装分开日常 `claude` SSH 与 root 管理 SSH，旧配置保留原入口。向导支持通过 `--mac-user` 指定已有 Mac 开发账号。
- 普通模式下，改写的 Bash 命令请求确认。自动批准单独提供模板，只有当前权限模式为 `bypassPermissions` 才返回 `allow`。
- 新增 [`cvm sessions`](docs/operations.md#多会话与容量)，列出活跃项目、会话 PID 和可用内存。同一目录重复启动时提醒写入冲突。深度体检增加并发回连和两种权限决策检查。

### v0.6.0 维护与兼容性

- 新增 [`cvm status` 与 `cvm doctor --deep`](docs/operations.md#维护命令)。显示两端版本、连接和中断状态，提示官方 CLI 更新，在临时项目验证读写、搜索、命令路由与断连清理，无需模型对话。
- 新增 `upgrade`、`rollback VERSION`、`uninstall`，均支持双端预览。按安装记录保护原文件、记录替换进度，核对后可继续中断的操作。
- 卸载备份并撤销匹配的 Bash Hook 和中文状态栏注册，保留其他设置、登录、项目和共享服务。专用 SSH 授权仍需独立撤销。

### v0.5.0 引导式部署

- 新增 [`scripts/cvm setup`](docs/deploy.md#使用向导) 与 `--dry-run`，检查两端环境和双向 SSH。安装前核对已确认出口对应的时区、语言与时钟同步。
- 确认计划后以普通账号按需安装官方 CLI，安装两端桥接，补建连接登记，按键合并 Hook 和可选偏好。已有设置冲突时停止，替换前备份。登录后运行体检。
- Mac 启动器支持可选的 `"mosh": false`，保留 `claude-mosh` 临时入口和旧配置的默认行为。

### v0.4.0 稳定性改进

- Mac 启动器区分网络、认证、主机密钥和其他 SSH 失败，显示实际路由接口。只有明确的私网连接超时或网络不可达才能回退公网 SSH，沿用相同的主机密钥校验。
- Bash 路由启动前检查用户配置、脚本改写和 CLI 版本。升级需要 Claude Code 2.1.295 或更新版本，并按[升级步骤](docs/operations.md#升级部署)在原 Hook 加入 `"onFailure": "block"`。安装器不会覆盖用户设置。
- 回连前比对登记和 SSH 生效配置，命令执行前核对实际 Mac 账号和主目录。SSHFS 挂载标记回连目标，保留原会话路径。失效或旧版空闲挂载只尝试一次普通卸载和重挂，忙挂载和来源不明的挂载保留。
- `cvm doctor` 复用路由预检，报告私网接口和身份核验结果，版本不一致时跳过对应的执行检查。

### 新增

- 可选 Python 中文状态栏。随 VPS 脚本安装，通过用户设置启用，显示模型、上下文、输出速度、缓存、额度与费用估算。

### 变更

- 部署指南明确 root SSH、普通用户 FUSE 和 Mac 工具环境的前置要求。`doctor` 检查实际回连环境的 Git/rg 和 Mac PATH 入口，另用临时目录验收读写。
- 增加面向新用户的部署顺序；Bash 路由配置与可选 Claude 偏好分开。`doctor` 只检查本项目的组件和链路。
- 旧配置通过管理入口交互启动时仍允许 OpenSSH 提示密码。新装的日常 SSH 入口使用独立密钥，Mosh 和非交互调用要求免交互认证。
- 状态目录默认名称统一为 `~/claude-vps-mac`，解析符号链接后保留实际挂载与会话路径；已有部署需先建立指向原目录的链接再更新脚本。
- 测试使用通用账号和磁盘目录名，文档去除无关终端品牌叙述。
- Bash hook 能识别循环、管道或 `&&` 中的 `mac-project`，以及 VPS 上的技能和临时脚本。与项目工具链或直接执行的项目脚本混写时拒绝并提示拆分。引号或转义保护的标点按文本处理。经状态目录别名引用的项目文件仍在 Mac 执行。
- `examples/CLAUDE.md` 去掉与启动器追加提示重复的机制说明，补充技能脚本、`#vps` 位置与 Edit 往返成本。

## [0.3.0] — 2026-10-13

### 新增

- `scripts/vps/mac-git.py`（安装为 `~/.local/libexec/claude-mac/git`）：Mac 项目会话中，CLI 自身的 git 调用（会话上下文的 status/log、diff、worktree 等）在 Mac 执行，不再经 SSHFS 逐个文件读取。挂载外的目录、参数或环境变量中的 VPS 路径、`--version`/`help` 仍用 VPS git；`rev-parse`、`worktree` 输出里的 Mac 路径映射回挂载路径；Mac 端设置 `GIT_CEILING_DIRECTORIES`，仓库查找止于项目目录，与挂载上的结果一致。
- `scripts/vps/mac-rg.py`（安装为同一目录的 `rg`）：Mac 项目会话的 Glob/Grep 使用 PATH rg，在 Mac 搜索并映射结果路径，保留命中文本、NUL 文件名、JSON 数据和退出码；VPS 目录及主机专用调用仍用 VPS rg。
- `scripts/cvm`，在 Mac 仓库目录运行。`install vps|mac` 从仓库安装两端文件（VPS 经启动器的管理入口以 root 写入）：支持 `--dry-run`，替换前备份，记录所装提交；不是 cvm 装的或装后被改过的文件需 `--adopt` 才替换；源文件有未提交修改时拒绝安装。`doctor` 核对两端文件与仓库一致、CLI 版本变化、VPS → Mac、hook 路由与注册、git 包装、服务、Mosh 端口与内存，并经真实入口运行 `claude --version`。
- 42 项新增测试：git/rg 路由、参数及路径映射、保留命中文本与 JSON 偏移、真实命令输出和退出码、连接失败不重放、会话环境与脚本可执行位；cvm 的状态判定、连续更新保留备份、`--adopt`、远端运行和 doctor 判定。

### 变更

- claude-mac 只在 Mac 项目会话把 `~/.local/libexec/claude-mac` 放到 PATH 最前；非项目会话移除该目录和项目变量。

### 测量

- 30 个文件的本仓库：VPS git 经挂载执行 `status` 37–42 s、`log -n 5` 13 s。CLI 要等 git status 返回才发出第一个 API 请求，启动后 42.4 s 才发出；路由后每次 git 约 0.5 s，第一个请求在 5.6–7.2 s 发出。方法见[部署经验](docs/deployment-experience.md#cli-内部的-git)。
- 同一仓库的 rg 搜索（每组 3 次中位数）：列出文件经 SSHFS 73.9 s、经 Mac 0.80 s；内容搜索 13.7 s、0.75 s，结果排序后 SHA256 与退出码一致。见[验证记录](docs/validation.md#搜索路由测量)。

## [0.2.0] — 2026-10-13

### 新增

- `tests/`：51 项标准库单元测试，不联网、不调用模型。覆盖 Bash hook 路由与失败拒绝、mac-run 路径映射、启动器通道选择与配置校验、过宽目录与挂载参数、SSH/Mosh 参数经两层 shell 的引用往返、仓库密钥扫描；Mac 端进程守护的退出码、stdin、遗留进程、断开通道、TERM 清理和临时/持续权限错误在 macOS 上实际运行。
- GitHub Actions CI：Ubuntu 与 macOS（系统 `/usr/bin/python3`）各运行一遍测试。

### 变更

- mac-run 在 Mac 端导出 `MAC_PROJECT_DIR`、`MAC_PROJECT_MOUNT`（均为 Mac 项目路径），与原部署 2026-10-13 的线上版本一致。
- 抽出 `wants_mosh`、`mosh_ports_full`、`plan`、`cache_outdated` 等纯函数以便测试，行为不变。

### 修复

- macOS 进程组清理遇到僵尸进程导致的短暂 `EPERM` 时，在原有清理时限内回收并重试，避免断连退出码偶发变成 `1`；持续权限错误仍报告失败。

## [0.1.0] — 2026-10-13

- 首次整理：链路文档、配置模板与原部署脚本的便携版本。
