# claude-vps-mac

**在 VPS 上运行官方 Claude Code，在 Mac 上改代码、跑测试。**

在 Mac 的项目目录输入 `claude`。模型请求从 VPS 发出，文件改动直接写入本地工作区。你可以继续用熟悉的编辑器查看 diff，无需同步仓库，也不用在 VPS 上重装项目依赖。

[安装](#安装) · [日常使用](#日常使用) · [权限与隐私](#权限与隐私) · [升级](#升级到-v181) · [架构](docs/architecture.md) · [更新日志](CHANGELOG.md)

![Mac 通过 SSH 或 Mosh 发起会话，VPS 上的 Claude Code 通过 SSH 连回 Mac 操作项目。](docs/assets/mac-vps.webp)

## 工作方式

Mac 通过 Tailscale 私网连接 VPS，终端支持 SSH 和 Mosh。VPS 再通过受限的 SSH 连接访问 Mac 上的当前项目。

| 操作 | 在哪里执行 |
| --- | --- |
| Claude Code 登录、会话记录和模型请求 | VPS |
| Bash、Git、Glob、Grep | 项目命令默认在 Mac 上运行 |
| Read、Edit、Write | 工具在 VPS 上运行，通过 SSHFS 读写 Mac 上的原文件 |

**网络与可用性**　Claude Code 通过 VPS 访问 Anthropic。安装项目依赖、调用本地服务仍走 Mac 的网络。使用期间，Mac 需要保持唤醒和联网，项目盘也要保持连接。

**性能**　SSHFS 把 Mac 目录挂到 VPS 上。一次编辑需要多次网络往返，可能耗时数秒。搜索直接在 Mac 上执行，只传回结果。在本仓库的三轮对照中，同一条 `rg` 搜索经 SSHFS 执行耗时 **13.73 秒**，在 Mac 上执行耗时 **0.75 秒**。两者均为中位数，不含模型响应时间。[搜索测试](docs/validation.md#搜索路由测量) · [读写耗时](docs/deployment-experience.md#原部署测量)

## 安装

首次安装需要一台 Mac、一台 Debian 12 VPS 和可用的 Claude Code 账号。安装时需要 VPS 的 `root` SSH 权限，日常会话使用普通账号 `claude`。

### 1. 在 Mac 获取稳定版

以下命令获取稳定版 v1.8.1。已有部署请看[升级步骤](#升级到-v181)。

```bash
git clone --branch v1.8.1 https://github.com/a1461750564/claude-vps-mac.git
cd claude-vps-mac
scripts/cvm install mac --dry-run
```

最后一条命令只检查本机入口。如果已安装本地 Claude Code，先看[如何保留原来的启动命令](docs/setup-mac.md#与本机原生-cli-共存)。

### 2. 按部署指南准备两端

先完成[向导前的准备](docs/deploy.md#向导开始前)。向导会检查连接和环境，SSH 授权与系统设置需要你提前配置。

- **[Mac](docs/setup-mac.md)** 需要系统 Python 3、Git、`rg`、远程登录和可用的目录沙箱。由本机管理员[安装并核对两个受限入口文件](docs/setup-mac.md#动态目录沙箱)，先装 `output_filter.py`，再装 `project_gate.py`。
- **[VPS](docs/setup-vps.md)** 需要至少 4 GB 内存，支持 TUN、FUSE，允许普通用户创建用户命名空间和挂载命名空间。安装或登录 Claude Code 前，先核实实际出口地区，按该地区设置[时区和语言](docs/setup-vps.md#配置-claude-出口的时区与语言)，并同步时钟。
- **[双向 SSH](docs/deploy.md#向导开始前)** 两端加入同一个 Tailscale 私网。Mac 分别配置管理和日常登录，VPS 使用专用密钥连回 Mac 的[受限入口](docs/setup-mac.md#动态目录沙箱)。启动器不回退到公网 SSH。

### 3. 在 Mac 安装并验证

在 `claude-vps-mac` 仓库根目录预览安装内容。

```bash
scripts/cvm setup --dry-run
```

确认没有冲突后，启动[安装向导](docs/deploy.md#使用向导)。

```bash
scripts/cvm setup
```

向导会按需安装官方 Claude Code。已有版本需为 2.1.314 或更高。向导默认启用[中文状态栏](docs/operations.md#中文状态栏)，关闭可选遥测。免确认模式需要单独选择。

按提示在 VPS 上完成登录，回到 Mac 验证安装。

```bash
scripts/cvm doctor --deep
scripts/cvm status
```

深度检查使用临时项目，不发送模型请求。确认两端版本一致、`status` 显示本次检查通过，再做[首次会话验收](docs/operations.md#首次验收)。

## 日常使用

**在 Mac 的项目根目录运行 `claude`。** Mac 只授权当前目录及其子目录。以本仓库为例，从仓库根目录启动可以同时修改 `scripts/` 和 `tests/`。从 `scripts/` 启动就无法访问同级的 `tests/`。

| 命令 | 用途 |
| --- | --- |
| `claude` | 开始会话 |
| `claude -c` | 继续当前项目最近的会话 |
| `claude --resume` | 选择历史会话 |
| `claude-ssh` | 指定使用 SSH |
| `claude-mosh` | 尝试使用 Mosh |

**验证执行位置**　让 Claude 用 Bash 运行 `uname -s`，应返回 `Darwin`。需要在 VPS 执行时，在命令末尾加 `#vps`。例如 `uname -s #vps` 应返回 `Linux`。

**本机工具**　Mac 上已安装 Moli 时，可以让 Claude 直接运行 `moli --version`。启动器会识别[支持的独立程序、npm、pipx 和 uv 工具](docs/setup-mac.md#本机开发工具)。找不到 Node、npm 和 npx 时，也会检查 EnvKit 当前选用的版本。新装工具后，退出该项目的所有窗口再打开。

**断线与退出**　Mosh 短暂断网时，保留终端窗口，等网络恢复。正常退出用 `/exit`。同一目录的多个窗口共用一个挂载。最后一个本地启动器退出后，Mac 收回目录授权。回到原目录运行 `claude -c` 可以续聊。

**多台 Mac 共用 VPS**　从哪台 Mac 启动，VPS 就连回哪台。每台操作自己的项目，共用服务器账号、Claude 登录和额度。只接入自己信任的设备。稳定版支持[接入第二台 Mac](docs/deploy.md#接入第二台-mac)，v1.8.3 候选版可[继续接入更多 Mac](docs/deploy.md#接入更多-mac)。

## 权限与隐私

- **Mac 访问范围**由本机沙箱控制。项目命令使用独立的 HOME、缓存和临时目录，时区和语言跟随 VPS。沙箱不可用时停止启动。依赖 Docker socket 或 ssh-agent 的流程会受限。[沙箱规则](docs/setup-mac.md#动态目录沙箱)
- **VPS 文件权限**由服务器账号和 Claude Code 的权限设置决定。Mac 的目录限制不保护 VPS 上的其他文件。开启免确认模式前请核对[工具权限](docs/setup-vps.md#5-cli-设置与全局规则)。
- **凭据文件**由 Mac 按文件名保护。项目命令、子进程、搜索和文件工具都不能读写 `.env`、`.npmrc` 等[指定文件](docs/setup-mac.md#凭据文件)，免确认模式也一样。模板 `.env.example` 可以读取。项目需要真实凭据时，请在普通 Mac 终端完成相关步骤。
- **命令输出**会经过 VPS，也可能随对话发送给 Anthropic。Mac 在 SSH 回传前处理项目命令的标准输出和标准错误，成功和失败的命令都适用。磁盘文件、命令内部的管道数据和退出码保持不变。

例如，构建失败时，Claude 仍能看到排序字段和报错原因。

```text
原始日志  sortKey: createdAt APP_KEY=demo status=401
会话显示  sortKey: createdAt APP_KEY=[redacted] status=401
```

常见的源码查看和补丁保留原文。查看 Git 历史时，可识别的署名会隐藏，日期统一按 UTC 显示，实际提交记录不变。

**别把真实密钥写进日志。** 部分自然语句中的口令可能漏过过滤。原生 Read、搜索命中、提交说明和 `#vps` 输出也可能保留敏感原文。陌生的业务键和复杂管道里的源码可能被多隐藏。[脱敏范围与已知限制](docs/operations.md#bash-返回脱敏)

## v1.8.3 本地候选版

**能登记多少台，和能同时开多少个窗口，是两件事。** 新版取消两台的登记上限。已登记但没开项目的 Mac 不占用 Claude 会话。原有两台的项目路径和历史不变。

在仓库运行 `scripts/cvm sessions`，查看全服有几台 Mac 在用、共开了几个窗口、现在适不适合再开。还没有会话样本时先开一个，等实际工作一段时间再查。Mosh 端口用完仍可走私网 SSH。[容量怎么算](docs/operations.md#多会话与容量)

升级、回退和卸载共享脚本前会检查所有设备。只更新了文档，已安装的文件仍与仓库一致时，无需重装。[升级与回退](docs/operations.md#v183-升级与回退) · [验证范围](docs/validation.md#v183-本地验证)

## v1.8.2 本地候选版

当前稳定版仍是 v1.8.1。以下改动尚未发布。

- **提交说明保留原文。** 先 `git add` 再 `git commit -m` 时，说明里引用的 VPS 挂载路径会保留，真正的文件参数仍指向 Mac 项目。
- **退出后更容易判断谁还在工作。** `scripts/cvm sessions` 和 `status` 分开列出活跃会话、待退出的旧窗口和无法核实的窗口。最后一个会话退出时，遇到短暂占用会重试普通卸载。
- **Git 和 rg 报错少带本机信息。** 经 Mac 包装执行时，错误里的项目根路径显示为 `[project]`，搜索命中和补丁保持原文。
- **关闭首个窗口后，其他窗口能继续写。** 共享的 SSHFS 连接独立于首个终端。深检用两个测试进程打开同一文件，检查其中一个退出后另一个能否继续写入，最后核对子进程和挂载清理。

[升级与回退](docs/operations.md#v182-升级与回退) · [核对退出状态](docs/operations.md#退出后核对挂载) · [验证范围](docs/validation.md#v182-本地验证)

## v1.8.1 有哪些变化

**关掉一个窗口，只清理这个窗口的任务。** 同一项目的其他窗口可以继续使用原挂载。Mac 启动器异常退出时，Mac 拒绝该窗口的新命令，并停止它正在执行的工具。VPS 收到关闭确认后，回收对应的 Claude 进程及留在该窗口私有挂载视图中的子进程。最后一个会话退出后，VPS 尝试正常卸载。

每个窗口增加一条独立 SSH 连接，用于确认窗口是否还在。工具调用不增加网络往返。断网期间 VPS 会等待重连，无法保证立即清理。其他窗口仍在用共享挂载时，旧进程在退出前仍可能通过它读写文件。[核对退出状态](docs/operations.md#退出后核对挂载) · [双端验证记录](docs/validation.md#v181-窗口退出与断线恢复)

## v1.8.0 有哪些变化

以下变化适用于 v1.8.0。完整记录见[更新日志](CHANGELOG.md)。

| 使用场景 | 现在的行为 |
| --- | --- |
| 新装或换 VPS | 双向 SSH 准备好后，运行 `scripts/cvm setup --dry-run`。普通账号无法打开 FUSE 设备或[隔离两个临时项目](docs/setup-vps.md#检查项目隔离和退出监听)时，向导在写入前停止。 |
| 同一项目开多个窗口 | 关闭一个窗口不影响其他窗口。最后一个使用该挂载的 VPS 进程退出后尝试卸载。Mosh 短暂断网时任务仍在，挂载保留。用 [`scripts/cvm sessions`](docs/operations.md#退出后核对挂载) 分别查看会话和挂载。 |
| 升级或回退 | [`scripts/cvm status`](docs/operations.md#先查看状态) 列出文件差异和两端都能回退的版本。升级、重装和回退共享脚本前检查两台 Mac 的会话。确认期间备份变化会阻止[回退](docs/operations.md#预览和执行)。 |
| 看日志 | 常见的密码重置和令牌签发提示会隐藏凭据。普通业务字段如 `filterKey: price` 保留原值，疑似密钥仍会隐藏。 |

已有部署先用 `scripts/cvm upgrade --dry-run` 预检。查版本和基础体检不会挂载 Mac 项目。安装后用 `scripts/cvm doctor --deep` 验证真实读写和退出清理。

## 升级到 v1.8.1

**窗口凭据格式已变化，不能混用新旧入口。** 先更新每台 Mac 的受限入口，再升级共享 VPS。`cvm upgrade` 不会替换管理员维护的文件。

1. 在原版本运行 `scripts/cvm status`，备份配置和入口文件。退出所有项目会话，按[升级与回退手册](docs/operations.md#v181-升级与回退)核对会话和挂载均已清理。更早版本先核对 SSH 授权和旧版文件权限。
2. 每台 Mac 使用同一份 `v1.8.1` 代码，按[受限入口说明](docs/setup-mac.md#动态目录沙箱)核对 `output_filter.py` 并更新 `project_gate.py`。从 v1.8.0 升级时，内容一致的过滤器可保留。
3. 第一台 Mac 运行 `scripts/cvm upgrade --dry-run`，核对后运行 `scripts/cvm upgrade`。如果还有第二台已接入的 Mac，在该机只运行 `scripts/cvm install mac --dry-run` 和 `scripts/cvm install mac`。
4. 每台 Mac 分别运行 `scripts/cvm doctor --deep` 和 `scripts/cvm status`。确认版本一致、深检通过后，再开新会话。

[故障排查](docs/operations.md#诊断顺序) · [完整文档](docs/README.md) · [配置示例](examples/README.md) · [开发与测试](docs/validation.md#开发与测试) · [已发布版本](https://github.com/a1461750564/claude-vps-mac/releases)
