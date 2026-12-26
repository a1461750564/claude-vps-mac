# claude-vps-mac

**在 VPS 上运行官方 Claude Code，在 Mac 上改代码、跑测试。**

在 Mac 的项目目录输入 `claude`。模型请求从 VPS 发出，文件改动直接写入本地工作区。你可以继续用熟悉的编辑器查看 diff，无需同步仓库，也不用在 VPS 上重装项目依赖。

[安装](#安装) · [日常使用](#日常使用) · [权限与隐私](#权限与隐私) · [升级](#升级到-v131) · [架构](docs/architecture.md) · [更新日志](CHANGELOG.md)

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

```bash
git clone --branch v1.3.1 https://github.com/a1461750564/claude-vps-mac.git
cd claude-vps-mac
scripts/cvm install mac --dry-run
```

最后一条命令只检查本机入口。如果已安装本地 Claude Code，先看[如何保留原来的启动命令](docs/setup-mac.md#与本机原生-cli-共存)。

### 2. 按部署指南准备两端

先完成[向导前的准备](docs/deploy.md#向导开始前)。向导会检查连接和环境，SSH 授权与系统设置需要你提前配置。

- **[Mac](docs/setup-mac.md)** 需要系统 Python 3、Git、`rg`、远程登录和可用的目录沙箱。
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

**本机工具（开发版）**　已经装在 Mac 上的 Moli 等命令，可以直接让 Claude 运行 `moli --version`。启动器自动识别[支持的安装方式](docs/setup-mac.md#本机开发工具)，无需复制工具或开放整个主目录。找不到 Node 工具链时，也会检查 EnvKit 当前选用的 Node、npm 和 npx。当前稳定版 v1.3.1 尚未包含这项改动。

**断线与退出**　Mosh 短暂断网时保留终端窗口，等网络恢复。正常退出用 `/exit`。同一目录的多个窗口共享授权和挂载，最后一个本地启动器退出后，Mac 收回授权。重新进入原目录，用 `claude -c` 续聊。

**两台 Mac 共用 VPS**　从哪台 Mac 启动，VPS 就连回哪台。两台可以同时操作各自的项目，但共用服务器账号、Claude 登录和额度。只接入互相信任的设备。[接入第二台 Mac](docs/deploy.md#接入第二台-mac)

## 权限与隐私

- **Mac 访问范围**由本机沙箱控制。项目命令使用独立的 HOME、缓存和临时目录，时区和语言跟随 VPS。沙箱不可用时停止启动。依赖 Docker socket 或 ssh-agent 的流程会受限。[沙箱规则](docs/setup-mac.md#动态目录沙箱)
- **VPS 文件权限**由服务器账号和 Claude Code 的权限设置决定。Mac 的目录限制不保护 VPS 上的其他文件。开启免确认模式前请核对[工具权限](docs/setup-vps.md#5-cli-设置与全局规则)。
- **代码和命令输出**会经过 VPS，也可能随对话发送给 Anthropic。部分 Bash 输出会[自动脱敏](docs/operations.md#bash-返回脱敏)，源码和补丁保留原文。
- **凭据文件**按文件名保护。稳定版 v1.3.1 的文件工具和搜索会拒读 `.env`、`.npmrc` 等[指定文件](docs/setup-mac.md#凭据文件)，项目脚本仍能读取。

**v1.5.0 开发版**沿用 v1.4.1 的 Mac 沙箱。免确认会话里的命令和子进程也不能读写受保护的凭据文件。项目需要配置时，请准备[不含密钥的开发参数](docs/setup-mac.md#凭据文件)。普通 Mac 终端不受影响。

**命令成功或失败，Mac 都先处理输出再发给 VPS。** 例如构建报错时，`user=demo logged in token=fake order=17` 会显示为 `user=[redacted] logged in token=[redacted] order=17`。报错原因、订单号、测试通过数和退出码保留。

**字段名和内容一起判断。** 快捷键 `hotkey: ctrl+k`、排序字段 `sortKey: createdAt` 和缓存索引 `cacheKey=user:12` 保留原样。`APP_KEY`、`--master-key`、`SMTP_PASS` 和 `支付密码` 等凭据字段会隐藏值。无法确认用途的 `xxxKey` 也优先隐藏。

**查代码时保留原文。** 例如 `cat a.py; python3 build.py` 会保留文件里的 `password = "example"`，同时隐藏构建日志里同样的密码值。循环读文件、`nl -ba`、`git show HEAD:文件` 和真实补丁也有对应检查。用 `git log --format='%h %an %s' | head -3` 查看最近提交时，提交号和标题保留，作者显示为 `[name]`。可识别的 Git 日期统一按 UTC 显示。提交记录和写入磁盘的数据不变。

**查日志要注意入口。** 用 Bash 单独 `cat app.log` 会经过过滤。原生 Read 会读到文件原文，包括日志里的真实密钥。提交说明里的签名也可能包含真实邮箱。复杂脚本里分不清源码和日志时，会优先过滤日志。请只用虚构值验收。[覆盖范围和例外](docs/operations.md#bash-返回脱敏)

## 升级到 v1.3.1

验证 v1.5.0 开发版要先[更新每台 Mac 的两个受限入口文件](docs/operations.md#v150-mac-回传脱敏)，再更新 VPS。以下步骤适用于稳定版。

先备份个人配置，退出项目会话，按[升级与回退手册](docs/operations.md#升级部署)卸载空闲挂载。根据当前版本检查迁移要求。

- **v1.2.0 及更早版本**需要迁移每台 Mac 的 SSH 授权，确认双向私网连接。第二台 Mac 如需续聊，请提前记下会话 ID。
- **v1.2.1 开发版**需要先更新每台 Mac 的受限入口，再升级 VPS 并核对[旧版文件权限](docs/setup-vps.md#5-cli-设置与全局规则)。
- **v1.3.0 开发版**可沿用已有入口和 SSH 授权。

1. 在第一台 Mac 的新版仓库运行 `scripts/cvm upgrade --dry-run`，核对后运行 `scripts/cvm upgrade` 升级这台 Mac 和 VPS。
2. 如果有第二台 Mac，在它的同版本仓库运行 `scripts/cvm install mac --dry-run`，核对后运行 `scripts/cvm install mac`，只更新本机。
3. 在每台 Mac 上分别运行 `scripts/cvm doctor --deep` 和 `scripts/cvm status`。

[故障排查](docs/operations.md#诊断顺序) · [完整文档](docs/README.md) · [配置示例](examples/README.md) · [开发与测试](docs/validation.md#开发与测试) · [v1.3.1 发布页](https://github.com/a1461750564/claude-vps-mac/releases/tag/v1.3.1)
