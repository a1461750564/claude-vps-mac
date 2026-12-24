# 从准备到首次验收

[文档导航](README.md) · [部署前确认](#部署前确认) · [向导开始前](#向导开始前) · [使用向导](#使用向导) · [分步安装](#分步安装) · [接入第二台 Mac](#接入第二台-mac) · [已有部署升级](operations.md#升级部署)

完成后，在 Mac 项目目录输入 `claude`，对话和模型请求由 VPS 上的官方 Claude Code 处理。文件、依赖、构建与测试仍使用 Mac 上原有的项目目录。

## 部署前确认

| 对象 | 准备与检查 |
| --- | --- |
| Mac | 能运行 Tailscale、`/usr/bin/python3`、Git 和 ripgrep；知道实际登录用户名和项目绝对路径。项目账号通过远程登录时也需要读写项目所在目录。 |
| VPS | Debian 12，x86_64/ARM64、至少 4 GB 内存，磁盘给 CLI、日志和备份留余量；可用的 root SSH 入口、Tailscale 所需的 TUN，以及普通用户可用的 FUSE。只有普通账号加 `sudo` 时，当前入口不能直接使用。[资源检查](setup-vps.md#1-系统与网络前提) |
| Claude 出口 | **CLI 安装前的必做项：** 核实实际出口 IP 及地区，配置匹配的服务器时区和语言（UTF-8），确认时钟同步，再固定 CLI 会话环境。未核实就不继续安装或登录。[配置步骤](setup-vps.md#配置-claude-出口的时区与语言) |
| 连接与登录 | 两台机器加入同一 tailnet，准备双向 SSH 授权和已核对的主机公钥。Claude 由使用者在 VPS 上登录自己的账号。先准备 SSH，Mosh 可选。 |

先部署一台 Mac 和一台 VPS。v1.2.0 支持同一个人的第二台 Mac 复用这台 VPS。每台 Mac 的用户名、SSH 端口、项目路径和工具安装位置按各自环境填写。

**项目提示**　启动器默认只追加一句「当前项目命令运行于 macOS，使用 Bash 3.2 和 BSD 命令行工具。」路由无需写入 `CLAUDE.md`。旧版个人规则和历史会话可能保留环境说明，升级会原样保留。双机用户升级前请看[工作目录变化](operations.md#升级部署)。

**项目环境**　Mac 项目命令从登录环境仅继承 `HOME` 和 `PATH`，另按 [VPS 用户设置](setup-vps.md#固定-claude-会话环境)指定时区和语言。先确认 [Mac 支持对应设置](setup-mac.md#1-私网与远程登录)，用开发账号核对 Git、rg、构建与测试依赖。项目启动器自动关闭 [Git 快照及内置提交和 PR 提示](operations.md#自动注入的上下文)，不用修改 Git 姓名、邮箱或全局环境。向导还会注册 [Bash 返回脱敏](operations.md#bash-返回脱敏)。常见 Git 提交时间按 VPS 用户设置中的 `env.TZ` 换算，不用改 Git 配置或 Mac 系统时区。若两项 Hook 已按当前模板注册，升级脚本即可，无需重复注册。旧部署升级时保留已匹配的四项设置，部署两端同一版本后按[隐私隔离检查](operations.md#隐私隔离检查)和[运行环境验收](operations.md#运行环境验收)复验。

**续接会话**　v1.1.1 恢复 Claude Code 默认的[系统提示快照](operations.md#续接旧会话)。它与 Git 快照相互独立，无需修改用户设置。

从 v0.4.0 起要求官方 Claude Code 2.1.295 或更新版本，以支持 Bash Hook 的 [`onFailure` 故障阻断](https://code.claude.com/docs/en/hooks#block-the-action-when-a-hook-fails)。Claude Code 2.1.314 起，旧的 `Bash` 匹配方式无法改写 Monitor 命令，须迁移本项目的 Hook。已有部署先按[升级步骤](operations.md#升级部署)检查回连登记、Hook 和旧挂载，避免新旧脚本混用。

## 安装与验收

在 Mac 上用 Git 获取目标版本。以下命令以单机版 v1.1.1 为例，使用前请在[发布页](https://github.com/a1461750564/claude-vps-mac/releases)确认标签。双机需要包含 v1.2.0 功能的版本。安装器依赖 `.git` 读取版本和检查本地修改，请保留仓库元数据。

```bash
git clone --branch v1.1.1 https://github.com/a1461750564/claude-vps-mac.git
cd claude-vps-mac
```

下文的 `scripts/cvm` 命令都在这个仓库目录运行。[配置模板](../examples/README.md)中的 `__...__` 换成自己的值；填写后的配置、SSH 私钥和登录凭据留在各自的机器上。

### 向导开始前

新装有两种走法。用向导时先完成下面三项，**不必提前安装 CLI、手填两份连接 JSON 或安装桥接脚本**。需要自己控制每一步时可直接看[分步安装](#分步安装)。

1. **准备 Mac。** 可在仓库中先运行 `scripts/cvm install mac --dry-run` 离线检查本机入口，无需连接配置。开启[远程登录](setup-mac.md#1-私网与远程登录)，确认登录环境能找到 Git 和 rg。若 `~/.local/bin/claude` 已是本机 CLI，先按[共存步骤](setup-mac.md#与本机原生-cli-共存)保存原入口。若出现 `unmanaged`，向导会停止。可按分步安装流程保留本机入口，在完成私有 `launcher.json` 配置后单独核对接管。
2. **准备 VPS。** 按 [VPS 第 1 节](setup-vps.md#1-系统与网络前提)补齐依赖和 Tailscale，按 Anthropic 实际出口设置系统时区、UTF-8 语言和时钟同步。按[第 2 节](setup-vps.md#2-普通账号与官方订阅登录)准备 `claude` 账号，确认该用户的实际出口路径，暂不安装或登录 CLI。代理仅在交互 shell 生效时，先按分步流程确认安装和日常运行使用的出口。
3. **准备密钥和 SSH。** 分别配置 [Mac → VPS 管理 SSH](setup-mac.md#3-mac-到-vps-的管理入口) 和[日常 SSH](setup-mac.md#日常-ssh-入口)，用[私网地址验证非交互认证](setup-mac.md#4-准备启动器配置)。按 [VPS 第 4 节](setup-vps.md#4-vps-到-mac-的-ssh)生成或复用专用回连密钥，完成[授权公钥](setup-mac.md#2-授权-vps-公钥)、`mac-project` 别名、固定主机公钥和 SSH 文件权限。先不用执行依赖登记文件和桥接脚本的命令。向导只支持通过 Tailscale IPv4 直接管理 VPS，既不生成私钥，也不替你信任主机或修改 SSH、系统语言、网络和防火墙。

### 使用向导

建议先准备[独立 Mac 开发账号](setup-mac.md#独立开发账号)。在日常账号的终端、仓库根目录运行，`dev` 换成实际短用户名。先看预览，确认准备完成后再运行第二条。

```bash
scripts/cvm setup --mac-user dev --dry-run
scripts/cvm setup --mac-user dev
```

Mac 启动器仍装在当前用户下，只有 VPS 回连使用开发账号。两条命令都省略 `--mac-user dev` 时使用日常账号，命令继承该账号的文件权限。向导不创建用户、不修改磁盘权限。已有登记不匹配时会停止，先按[回连账号迁移说明](setup-mac.md#独立开发账号)核对。

| 步骤 | 做什么 |
| --- | --- |
| 1. Mac | 检查登录环境、路由接口，读取已有 `launcher.json`。首次使用提示输入管理别名、日常别名、VPS 私网地址和已核对的 HostKeyAlias。单独验证日常登录为 `claude` 且主目录正确。 |
| 2. VPS | 检查 Debian 12、架构、工具、内存、磁盘余量、服务、TUN/FUSE、时钟同步、系统时区和 locale，验证普通账号能使用 UTF-8。正式安装要求输入根据实际出口核实的时区和 locale，与系统逐项比对。 |
| 3. 回连 | 从管理 SSH 来源地址和指定或当前 Mac 账号推导登记值，核对 `ssh -G mac-project`，再实际回连检查 Darwin、用户名、主目录和 Git/rg。默认账号和独立开发账号都要能读取部署仓库的 `README.md`，内容仅在 Mac 上读取并丢弃。已有登记必须匹配。 |
| 4. 安装预览 | 显示是否需要安装官方 CLI、桥接版本和两端文件清单。预览和执行共用同一份桥接文件内容。出现 `modified` 或 `unmanaged` 就停止，向导不使用 `--adopt`。 |
| 5. 偏好与执行 | 选偏好，核对设置冲突和磁盘余量。退出相关会话，输入 `setup` 确认。正式安装要求 `scripts/` 和 `examples/` 没有未提交的改动。确认后会复查仓库提交、启动器配置、两端待安装的文件、链接和安装记录。确认期间发生变化会在安装 CLI 前停止。执行中也会在安装桥接、合并设置和创建本地入口前复查仓库与启动器配置。发现变化时停止后续写入，保留已完成步骤和备份。VPS 管理账号检查目标和安装记录时，若父目录含符号链接，先核实实际路径。 |
| 6. 登录和验收 | 使用 [`claude auth status`](https://code.claude.com/docs/en/cli-reference) 的退出状态检查登录。需要登录时，另开 VPS 终端切到 `claude` 账号，由本人完成[官方登录](setup-vps.md#安装和登录)，退出后回到向导复查。复查登录和运行体检前会再次核对仓库提交及启动器配置。通过后运行 `doctor`，再按[首次验收](operations.md#首次验收)验证实际项目工具。 |

**`setup --dry-run` 会联网检查双向 SSH**，不写部署文件，不下载或调用 CLI，不运行 `doctor`，也不检查真实出口归属。非交互预览要求已有 `launcher.json`，按默认选项检查。预览不会保存选择。VPS 显示的是扣除内核保留量后的可见内存。低于 4096 MiB 且需要新装 CLI 时，须另行确认标称规格至少 4 GB。剩余磁盘空间会列出供人工核对。FUSE 设备权限通过后仍需实际挂载验证。

**偏好范围**　Git 和搜索路由随桥接启用。新建启动器时，两端装有 Mosh 才会询问是否优先使用它，未配齐时新配置默认使用 SSH。中文状态栏和关闭可选遥测默认选中。示例的 `272000` 压缩窗口、`1h` 缓存、`bypassPermissions` 默认不选，不改模型、全局规则和已有未选偏好。普通模式下路由 Hook 请求确认改写后的命令。自动批准单独选择，会影响该账号的其他项目。已有自动批准设置不会被取消。[权限和遥测说明](setup-vps.md#5-cli-设置与全局规则)

**确认后的顺序**　若缺少 `~/.local/bin/claude`，先为 VPS 普通账号写入时区、语言和已选环境变量，再以该账号运行[官方安装脚本](https://code.claude.com/docs/en/setup)。已有 CLI 只核对版本，不重装。然后安装 VPS 桥接脚本、合并路由 Hook 与所选偏好、补建缺失的回连登记与 Mac 启动器配置，最后安装 Mac 启动器。已有连接 JSON 保留原样。向导将本项目的 `PreToolUse` 从 `Bash` 迁移到 `Bash|Monitor`，补齐缺少的 `onFailure`。向导还会合并仅匹配 `Bash` 的 `PostToolUse`，其他 Hook 保持原匹配范围。发现值冲突、重复键或预览后设置变化时停止。

安装按阶段进行，失败时前面已完成的步骤会保留。先看输出、安装清单和[备份](operations.md#定点回退)，排除问题后重新预览。只有登录尚未完成时，可在登录后自行核对 `claude auth status`，再从 Mac 运行 `scripts/cvm doctor`。体检会实际挂载仓库并可能回收空闲挂载，不发送模型对话。

### 分步安装

1. **先准备 VPS 环境，再安装官方 CLI。** 补齐依赖并加入 Tailscale，核实实际公网出口 IP 及地区，配置匹配的系统时区、语言和时钟同步。切换到普通用户 `claude`，核对安装 shell 的环境，并在用户 settings 中固定同一组时区和语言；通过后才安装并登录官方 CLI。Mac 开启远程登录，确认非交互环境能找到工具、能读写项目。Mosh 可稍后配置。[VPS 准备](setup-vps.md#1-系统与网络前提) · [CLI 准备与安装](setup-vps.md#2-普通账号与官方订阅登录) · [Mac 准备](setup-mac.md#1-私网与远程登录) · [连接要求](setup-vps.md#6-本项目所需的端口)
2. **准备 Mac 到 VPS 的入口。** 按 [管理 SSH](setup-mac.md#3-mac-到-vps-的管理入口) 和[日常 SSH](setup-mac.md#日常-ssh-入口) 配置两个别名与已核对的主机密钥，再填写 [启动器配置](setup-mac.md#4-准备启动器配置)。用相同 Tailscale 地址和主机密钥别名验证非交互 SSH。使用原密码时，先建立可复用的已认证连接。
3. **安装两端脚本。** 逐条执行下列命令，保存 dry run 输出和已有安装清单，以便分清新增与替换文件。出现 `modified` 或 `unmanaged`，先核对归属，确认接管后才使用 `--adopt`。Mac 已有原生 `claude` 时，先完成 [入口共存](setup-mac.md#与本机原生-cli-共存)。

   ```bash
   scripts/cvm install vps --dry-run
   scripts/cvm install vps
   scripts/cvm install mac --dry-run
   scripts/cvm install mac
   ```

4. **验证 VPS 到 Mac 的回连。** 按 [回连配置](setup-vps.md#4-vps-到-mac-的-ssh) 建立专用密钥、固定 Mac 主机密钥，核对 `mac-connection.json` 与 `ssh -G mac-project` 的用户名和地址。在 VPS 以 `claude` 用户运行 `mac-project check`，应返回 `Darwin`、预期的 Mac 用户和主目录。管理 VPS 的认证与这个回连密钥相互独立。
5. **合并 CLI 配置。** 按 [CLI 设置](setup-vps.md#5-cli-设置与全局规则) 单独注册 `Bash|Monitor` 路由 Hook，确保 `PreToolUse` 命令上有 `"onFailure": "block"`。同时合并仅匹配 `Bash` 的 `PostToolUse`。按同版模板把两条命令改为 `command` 和 `args` 直接执行，替换旧项，保留个人 Hook。再用 VPS 普通用户运行 `~/.local/bin/claude-mac --check-routing`。保留第 1 步固定的时区和语言。可按需合并 `examples/claude-preferences.json` 的模型、压缩窗口、缓存和隐私偏好，也可 [启用中文状态栏](setup-vps.md#7-可选中文状态栏)。已有的用户配置按键保留。
6. **在临时项目完成验收。** 按 [首次验收](operations.md#首次验收) 核对实际终端入口、Mac 回连读写和 `cvm doctor`。先用 `claude-ssh` 验证挂载、实际运行环境和真实工具调用；配置 Mosh 后，再用 `claude` 复验。`doctor` 会复查 VPS 时钟同步、系统时区和语言与 Claude 用户配置的一致性，实际出口和会话内的环境仍须人工验证。

分步流程中的 `cvm install` 管理桥接脚本、启动器、链接和安装记录。官方 CLI 的安装与登录、SSH 授权、连接放行和用户设置由上面的步骤完成。已有部署先核对现状，保留原文件；替换时按安装清单与备份逐项回退。

## 接入第二台 Mac

原来的 Mac 记为 A，新加入的记为 B。两台都在自己的项目目录输入 `claude`。回连目标由 VPS 根据本次 SSH 的 Tailscale 来源自动选定，启动器里只填 VPS 地址。两台共享同一个 VPS 账号、Claude 登录、全局权限设置、额度和内存。只接入你自己信任的机器。

### 1. 先保留 A 的环境

1. 在 A 上按[升级步骤](operations.md#升级部署)升级 A 和 VPS，完成单机体检。在 B 上准备同一版本的干净仓库。旧版 VPS 固定回连 A，接入完成前不要从 B 启动项目。
2. A 和 B 都用各自的设备身份加入 VPS 所在的 tailnet。确认两个 Tailscale IPv4 不同。两台都要直接连 VPS 的 Tailscale IPv4，不能通过另一台 Mac 跳转。新版启动器和维护命令会禁用 SSH 跳板。若用过跳板，先核对并关闭旧的专用复用连接。Tailscale 自己使用中继不影响此要求。
3. B 按 [Mac 准备](setup-mac.md#1-私网与远程登录)配置远程登录和工具，准备[管理和日常 SSH](setup-mac.md#3-mac-到-vps-的管理入口)。使用 B 自己的密钥，VPS 只追加对应公钥，保留 A 的授权。建议给每台的日常公钥分别加 `from="该机的 Tailscale IPv4"` 限制。不要复制私钥、账号密码或 Claude 凭据。
4. B 已有启动器时，先核对[私有 JSON](setup-mac.md#4-准备启动器配置)和两个 SSH 别名。管理与日常入口都要指向这台 VPS，日常入口使用 `session_ssh_alias`。向导沿用已有 JSON，不会替你改掉指向旧服务器的配置。

### 2. 准备 VPS 到 B 的回连

保留 A 的 `Host mac-project` 和密钥。按 [VPS 回连步骤](setup-vps.md#4-vps-到-mac-的-ssh)为 B 单独准备以下内容。向导不创建 SSH 授权。

| 在哪里 | 需要做什么 |
| --- | --- |
| VPS 的 `claude` 用户 | 如果还没有专用密钥，在该用户下运行 `ssh-keygen -t ed25519 -f ~/.ssh/claude_mac_2_ed25519 -N '' -C claude-vps-to-mac-2`。已有文件先核验，不能覆盖。 |
| B 的项目账号 | 只把上一步的 `.pub` 公钥按[来源限制](setup-mac.md#2-授权-vps-公钥)追加给 B，允许 VPS 使用普通命令和 SFTP。 |
| VPS 的 `claude` 用户 | 将 [第二个 Host 块](../examples/vps-ssh-second.config)合并到 `~/.ssh/config`，填写 B 的地址和回连账号。核实 B 本机的主机公钥，在 `~/.ssh/claude_mac_2_known_hosts` 中按 `claude-mac-project-2 ssh-ed25519 <已核对的公钥内容>` 登记。配置、私钥和该文件权限设为 600。 |

用 `ssh -G mac-project-2` 核对生效的目标、账号和主机密钥别名。再用 `ssh -o BatchMode=yes mac-project-2 'uname -s && id -un'` 确认返回 Darwin 和 B 的预期账号。只检查 B，无需切换 A 的别名。

### 3. 从 B 运行接入向导

在 B 的仓库目录逐条运行。若回连使用独立开发账号，两条命令都加 `--mac-user dev`，把 `dev` 换成 B 的账号短名。

```bash
scripts/cvm setup --add-mac --dry-run
scripts/cvm setup --add-mac
```

预览会联网核对 B 的实际来源、回连账号、仓库访问、VPS 环境、版本和脚本。正式确认前先在 A 用 `/exit` 退出项目会话，停止后台任务。向导会检查 A 的活跃会话，备份 VPS 的 `~/claude-vps-mac/mac-connection.json`，将原登记保留为 `primary`、B 加为 `secondary`，再安装 B 的本机入口。它不重装 VPS 脚本或 CLI，不重写个人偏好和 Hook。[双机登记示例](../examples/mac-connection-dual.json)

若登记完成后 B 安装中断，先核对终端显示的备份和已完成步骤。相同登记可以重新预览并继续，已有 B 不会被第三台覆盖。最后在 **A、B 各自** 运行 `scripts/cvm doctor --deep` 和 `scripts/cvm status`，确认各自显示 Mac A 或 Mac B，再做[同路径并发验收](operations.md#双机验收与回退)。

## 后续维护

新装后或官方 CLI 自动更新时，在 Mac 仓库目录执行下面两条命令。向导已经做过基础体检，深度体检会另外创建临时项目，不发送模型对话。

```bash
scripts/cvm status
scripts/cvm doctor --deep
```

深检要求两端的安装清单完整、版本一致，文件内容、链接目标、属主和权限符合仓库要求，且没有未完成的操作。先核对日常登录、双向 SSH 和 `Bash|Monitor` 路由注册。深检会在临时项目验证等长改写后的读取、命令和搜索路由、并发连接与断连清理。深检还会检查 Git 快照开关，模拟三次 Bash 返回，核对用户名、提交头、路径脱敏和源码保真。1 月和 7 月的提交样例都应按目标时区换算。若失败，先核对 VPS 用户的 `env.TZ` 和时区数据库。对照[独立与三路并发计时](operations.md#hook-耗时排查)，耗时只反映模拟调用。另用全新的临时会话[检查实际注入内容](operations.md#自动注入的上下文)。完成后再运行 `scripts/cvm status`，查看本次深检的 UTC 时间。

更换回连账号、重装桥接、更新 CLI 或调整系统时区与语言后要重新深检。若 CLI 在检查中自动更新，等版本稳定后重跑。最后按[更新后复检](operations.md#cli-更新后复检)验证真实 Claude 工具和 SSH、Mosh 会话。多开终端前用 [`scripts/cvm sessions`](operations.md#多会话与容量) 查看使用中的项目和内存。

| 操作 | 预览命令 | 确认前核对 |
| --- | --- | --- |
| 升级 | `scripts/cvm upgrade --dry-run` | 当前仓库是要安装的提交，两端已备份，无手工修改 |
| 回退 | `scripts/cvm rollback VERSION --dry-run` | `VERSION` 为 `status` 列出的共同历史版本完整名称，目标脚本与当前设置兼容 |
| 卸载 | `scripts/cvm uninstall --dry-run` | 相关会话、后台任务和挂载已退出，已核对原生入口、Hook 与状态栏 |

核实预览后，去掉 `--dry-run` 再运行，按终端提示确认。交互确认期间若仓库提交、管理入口或两端待维护文件发生变化，命令会停止，需重新预览。命令使用当前仓库和安装记录，不自动拉取代码、升级官方 CLI、修改系统服务或撤销 SSH 授权。升级与回退只处理桥接脚本和链接。按[升级步骤](operations.md#升级部署)单独核对匹配目标版本的 Hook 与状态栏设置。卸载还会按模板移除匹配的路由 Hook、返回脱敏 Hook 和中文状态栏注册，其他偏好和登录保留。

中断后先看 `scripts/cvm status`，核对每个路径的进度。替换目标已到位但原文件备份缺失或变化时，先停下核实备份。按[中断恢复](operations.md#维护命令)使用原提交重新预览。旧版未记录原文件时须自行核对备份。完整撤除还需按[撤除步骤](operations.md#完整撤除桥接部署)处理密钥和连接配置。
