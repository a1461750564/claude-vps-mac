# 从准备到首次验收

[文档导航](README.md) · [部署前确认](#部署前确认) · [向导开始前](#向导开始前) · [使用向导](#使用向导) · [分步安装](#分步安装) · [接入更多 Mac](#接入更多-mac) · [已有部署升级](operations.md#升级部署)

完成后，在 Mac 项目目录输入 `claude`，对话和模型请求由 VPS 上的官方 Claude Code 处理。文件、依赖、构建与测试仍使用 Mac 上原有的项目目录。

## 部署前确认

| 对象 | 准备与检查 |
| --- | --- |
| Mac | Tailscale、系统 Python 3、`sandbox-exec`、Git 和 ripgrep。回连使用启动账号和受限 SSH 入口，按当前目录自动授权。 |
| VPS | Debian 12，x86_64/ARM64、至少 4 GB 内存，磁盘给 CLI、日志和备份留余量；可用的 root SSH 入口、Tailscale 所需的 TUN，以及普通用户可用的 FUSE、用户和挂载命名空间。只有普通账号加 `sudo` 时，当前入口不能直接使用。[资源检查](setup-vps.md#1-系统与网络前提) |
| Claude 出口 | **CLI 安装前的必做项：** 核实实际出口 IP 及地区，配置匹配的服务器时区和语言（UTF-8），确认时钟同步，再固定 CLI 会话环境。未核实就不继续安装或登录。[配置步骤](setup-vps.md#配置-claude-出口的时区与语言) |
| 连接与登录 | 两台机器加入同一 tailnet，准备双向 SSH 授权和已核对的主机公钥。Claude 由使用者在 VPS 上登录自己的账号。先准备 SSH，Mosh 可选。 |

先部署一台 Mac 和一台 VPS。需要时再接入同一个人的其他 Mac。每台 Mac 的用户名、SSH 端口、项目路径和工具安装位置按各自环境填写。

**项目提示**　启动器默认只追加一句「当前项目命令运行于 macOS，使用 Bash 3.2 和 BSD 命令行工具。」路由无需写入 `CLAUDE.md`。旧版个人规则和历史会话可能保留环境说明，升级会原样保留。双机用户升级前请看[工作目录变化](operations.md#升级部署)。

**项目环境**　Mac 项目命令优先查找系统和 Homebrew 工具，使用[项目专用的 HOME、缓存、临时目录](setup-mac.md#动态目录沙箱)，只继承 Mac 全局 Git 姓名和邮箱，另按 [VPS 用户设置](setup-vps.md#固定-claude-会话环境)指定时区和语言。先确认 [Mac 支持对应设置](setup-mac.md#1-私网与远程登录)，在沙箱内核对 Git、rg、构建与测试依赖。项目启动器自动关闭 [Git 快照及内置提交和 PR 提示](operations.md#自动注入的上下文)，不用修改 Git 姓名、邮箱或全局环境。向导还会注册 [Bash 返回脱敏](operations.md#bash-返回脱敏)。Git 日期回显使用 UTC，和命令运行时的 `env.TZ` 分开。无需改 Git 配置或系统时区。若两项 Hook 已按当前模板注册，无需重复注册。旧部署升级时保留已匹配的四项设置，部署两端同一版本后按[隐私隔离检查](operations.md#隐私隔离检查)和[运行环境验收](operations.md#运行环境验收)复验。

**v1.5.0 凭据保护**　启动、构建和测试需要能使用默认值或[不含密钥的开发配置](setup-mac.md#凭据文件)。即使开启免确认模式，项目命令和子进程也无法读取受保护的凭据文件。需要真实凭据的操作请在普通 Mac 终端完成。

**续接会话**　v1.1.1 恢复 Claude Code 默认的[系统提示快照](operations.md#续接旧会话)。它与 Git 快照相互独立，无需修改用户设置。

当前部署要求官方 Claude Code 2.1.314 或更新版本。该版本起，旧的 `Bash` 匹配方式无法改写 Monitor 命令，须迁移本项目的 [Hook](setup-vps.md#5-cli-设置与全局规则)。已有部署先按[升级步骤](operations.md#升级部署)检查回连登记、Hook、旧版权限和旧挂载。

首次安装和升级前，按 [VPS 准备](setup-vps.md#检查-sshfs-链接保护)确认 SSHFS 支持 `-o contain_symlinks`。向导、`install vps` 和 `upgrade` 会预检选项是否可用，实际挂载后的链接行为由 `scripts/cvm doctor --deep` 核对。

## 安装与验收

**v2.0.0 本地候选版**　尚未发布，下面的克隆命令仍指向稳定版。切换前看[候选版升级与回退](operations.md#v200-升级与回退)。本轮沿用原 Mac 受限入口、开发工具设置、SSH 授权和 Claude 权限模式。

首次安装请用 Git 获取 [v1.8.1](https://github.com/a1461750564/claude-vps-mac/releases/tag/v1.8.1)，保留 `.git` 供安装器校验。共用 VPS 的各台 Mac 选用同一标签。

**已有部署**　按[升级步骤](../README.md#升级到-v181)逐台核对 Mac 的 `output_filter.py` 并更新 `project_gate.py`，再更新共享 VPS。[v1.8.1 的窗口凭据](operations.md#v181-升级与回退)与旧版不兼容。旧版 SSH 授权和账号级限制请先看[迁移与回退](operations.md#v150-mac-回传脱敏)。

```bash
git clone --branch v1.8.1 https://github.com/a1461750564/claude-vps-mac.git
cd claude-vps-mac
```

下文的 `scripts/cvm` 命令都在这个仓库目录运行。[配置模板](../examples/README.md)中的 `__...__` 换成自己的值；填写后的配置、SSH 私钥和登录凭据留在各自的机器上。

### 向导开始前

新装有两种走法。用向导时先完成下面三项，**不必提前安装 CLI、手填两份连接 JSON 或安装桥接脚本**。需要自己控制每一步时可直接看[分步安装](#分步安装)。

1. **准备 Mac。** 可在仓库中先运行 `scripts/cvm install mac --dry-run` 离线检查本机入口，无需连接配置。先准备[动态目录沙箱](setup-mac.md#动态目录沙箱)，开启[远程登录](setup-mac.md#1-私网与远程登录)，确认登录环境能找到 Git 和 rg。若 `~/.local/bin/claude` 已是本机 CLI，先按[共存步骤](setup-mac.md#与本机原生-cli-共存)保存原入口。若出现 `unmanaged`，向导会停止。可按分步安装流程保留本机入口，在完成私有 `launcher.json` 配置后单独核对接管。
2. **准备 VPS。** 按 [VPS 第 1 节](setup-vps.md#1-系统与网络前提)补齐依赖和 Tailscale，按 Anthropic 实际出口设置系统时区、UTF-8 语言和时钟同步。按[第 2 节](setup-vps.md#2-普通账号与官方订阅登录)准备 `claude` 账号，确认该用户的实际出口路径，暂不安装或登录 CLI。代理仅在交互 shell 生效时，先按分步流程确认安装和日常运行使用的出口。
3. **准备密钥和 SSH。** 分别配置 [Mac → VPS 管理 SSH](setup-mac.md#3-mac-到-vps-的管理入口) 和[日常 SSH](setup-mac.md#日常-ssh-入口)，用[私网地址验证非交互认证](setup-mac.md#4-准备启动器配置)。按 [VPS 第 4 节](setup-vps.md#4-vps-到-mac-的-ssh)生成或复用专用回连密钥，完成[授权公钥](setup-mac.md#2-授权-vps-公钥)、`mac-project` 别名、固定主机公钥和 SSH 文件权限。先不用执行依赖登记文件和桥接脚本的命令。向导只支持通过 Tailscale IPv4 直接管理 VPS，既不生成私钥，也不替你信任主机或修改 SSH、系统语言、网络和防火墙。

### 自动识别安装方式

适用于 v2.0.0 候选代码。先完成上面三项准备。启动器已有配置时沿用原文件。缺少配置时，向导通过 `ssh -G` 查看 `CLAUDE-VPS` 和 `CLAUDE-SESSION` 的实际配置。交互终端可以填写其他别名。两者应指向同一 Tailscale IPv4、端口与已核实的 `HostKeyAlias`，分别使用管理账号和日常账号。旧模板填了公网地址时，在终端确认私网地址或先准备启动器配置。

```bash
scripts/cvm setup --auto --dry-run
```

| 预览结果 | 确认后会做什么 |
| --- | --- |
| 首次安装 | 核实出口和系统环境，按需安装官方 CLI，安装桥接，合并用户选择的设置。 |
| 新增本机 | 显示应使用的回连别名。按[多机接入](#接入更多-mac)准备对应的独立密钥，退出所有设备的项目会话后追加登记、安装本机入口。沿用共享 CLI 和偏好。 |
| 本机已登记 | 复查来源、账号、受限回连和共享版本。只补齐本机入口或缺少的启动器配置。两端完整时直接结束。 |
| 记录缺失、版本不符或已有文件冲突 | 停止，先用原版本核对 `status`、安装记录和备份。已有部署换版本用[升级流程](operations.md#v200-升级与回退)。 |

预览会连接两端、检查临时目录和实际权限，不安装文件。首次预览显示示例默认偏好。正式执行时运行 `scripts/cvm setup --auto`，逐项选择，核对计划并输入 `setup` 确认。向导不会替你接受主机密钥、登录 Claude 或自动打开免确认模式。中途断线先核对已完成的步骤，避免重复安装。

完成后运行 `scripts/cvm doctor --deep` 和 `scripts/cvm status`，再按[首次验收](operations.md#首次验收)检查实际项目盘。旧版及需要手工指定步骤的部署继续用下面的向导。

### 使用向导

安装好[受限回连入口](setup-mac.md#动态目录沙箱)后，在 Mac 日常账号的仓库根目录运行。先看预览，再确认安装。

```bash
scripts/cvm setup --dry-run
scripts/cvm setup
```

向导自动识别启动账号。入口版本不同或沙箱不可用时停止。回连检查会在 Mac 私有目录生成短时授权记录，检查结束即释放。已有部署先按[迁移步骤](operations.md#升级部署)核对。

| 步骤 | 做什么 |
| --- | --- |
| 1. Mac | 检查登录环境、路由接口，读取已有 `launcher.json`。首次使用提示输入管理别名、日常别名、VPS 私网地址和已核对的 HostKeyAlias。单独验证日常登录为 `claude` 且主目录正确。 |
| 2. VPS | 检查 Debian 12、架构、工具、内存、磁盘余量、服务、TUN/FUSE、时钟同步、系统时区和 locale，验证普通账号能使用 UTF-8。v1.8.0 还会[实测项目隔离](setup-vps.md#检查项目隔离和退出监听)。正式安装要求输入根据实际出口核实的时区和 locale，与系统逐项比对。 |
| 3. 回连 | 从管理 SSH 来源地址和本机启动账号推导登记，核对 `ssh -G`，实际回连验证 Darwin、用户名、主目录、Git/rg、授权目录摘要和目录访问权限。预检仅授权新建的临时空目录。 |
| 4. 安装预览 | 显示是否需要安装官方 CLI、桥接版本和两端文件清单。预览和执行共用同一份桥接文件内容。出现 `modified` 或 `unmanaged` 就停止，向导不使用 `--adopt`。 |
| 5. 偏好与执行 | Mac 保留动态目录沙箱。VPS 原生工具沿用账号和 CLI 权限，可接触项目外的用户文件。选偏好，核对设置冲突和磁盘余量。退出相关会话，输入 `setup` 确认。正式安装要求 `scripts/` 和 `examples/` 没有未提交的改动。确认后会复查仓库提交、启动器配置、两端待安装的文件、链接和安装记录。确认期间发生变化会在安装 CLI 前停止。执行中也会在安装桥接、合并设置和创建本地入口前复查仓库与启动器配置。发现变化时停止后续写入，保留已完成步骤和备份。VPS 管理账号检查目标和安装记录时，若父目录含符号链接，先核实实际路径。 |
| 6. 登录和验收 | 使用 [`claude auth status`](https://code.claude.com/docs/en/cli-reference) 的退出状态检查登录。需要登录时，另开 VPS 终端切到 `claude` 账号，由本人完成[官方登录](setup-vps.md#安装和登录)，退出后回到向导复查。复查登录和运行体检前会再次核对仓库提交及启动器配置。通过后运行 `doctor`，再按[首次验收](operations.md#首次验收)验证实际项目工具。 |

**`setup --dry-run` 会联网检查双向 SSH**，不写部署文件，不下载或调用 CLI，不运行 `doctor`，也不检查真实出口归属。非交互预览要求已有 `launcher.json`，按默认选项检查。预览不会保存选择。VPS 显示的是扣除内核保留量后的可见内存。低于 4096 MiB 且需要新装 CLI 时，须另行确认标称规格至少 4 GB。剩余磁盘空间会列出供人工核对。

v1.8.0 在向导确认后、写入 VPS 设置或登记第二台 Mac 前重新检查 FUSE 和目录隔离。`install vps` 和 `upgrade` 也在预览和执行时检查。遇到权限错误先核对 VPS 环境。安装后仍需运行 `scripts/cvm doctor --deep` 验证真实 SSHFS 挂载。

**偏好范围**　Git 和搜索路由随桥接启用。新建启动器时，两端装有 Mosh 才会询问是否优先使用它，未配齐时新配置默认使用 SSH。中文状态栏和关闭可选遥测默认选中。示例的 `272000` 压缩窗口、`1h` 缓存、`bypassPermissions` 默认不选，不改模型、全局规则和已有未选偏好。普通模式下路由 Hook 请求确认改写后的命令。自动批准单独选择，会影响该账号的其他项目。已有自动批准设置不会被取消。[权限和遥测说明](setup-vps.md#5-cli-设置与全局规则)

**确认后的顺序**　若缺少 `~/.local/bin/claude`，先为 VPS 普通账号写入时区、语言和已选环境变量，再以该账号运行[官方安装脚本](https://code.claude.com/docs/en/setup)。已有 CLI 只核对版本，不重装。然后安装 VPS 桥接脚本、合并路由 Hook 与所选偏好、补建缺失的回连登记与 Mac 启动器配置，最后安装 Mac 启动器。已有连接 JSON 保留原样。向导将本项目的 `PreToolUse` 从 `Bash` 迁移到 `Bash|Monitor`，补齐缺少的 `onFailure`。向导还会合并仅匹配 `Bash` 的 `PostToolUse`，其他 Hook 保持原匹配范围。发现值冲突、重复键或预览后设置变化时停止。

安装按阶段进行，失败时前面已完成的步骤会保留。先看输出、安装清单和[备份](operations.md#定点回退)，排除问题后重新预览。只有登录尚未完成时，可在登录后自行核对 `claude auth status`，再从 Mac 运行 `scripts/cvm doctor`。体检不发送模型对话。v1.5.0 的基础体检会建立临时挂载，也可能回收空闲挂载。v1.8.0 的基础体检检查入口、回连和 VPS 目录隔离，验证真实 SSHFS 挂载需要运行深检。

### 分步安装

1. **先准备 VPS 环境，再安装官方 CLI。** 补齐依赖并加入 Tailscale，核实实际公网出口 IP 及地区，配置匹配的系统时区、语言和时钟同步。切换到普通用户 `claude`，核对安装 shell 的环境，并在用户 settings 中固定同一组时区和语言；通过后才安装并登录官方 CLI。Mac 开启远程登录，确认非交互环境能找到工具、能读写项目。Mosh 可稍后配置。[VPS 准备](setup-vps.md#1-系统与网络前提) · [CLI 准备与安装](setup-vps.md#2-普通账号与官方订阅登录) · [Mac 准备](setup-mac.md#1-私网与远程登录) · [连接要求](setup-vps.md#6-本项目所需的端口)
2. **准备 Mac 到 VPS 的入口。** 按 [管理 SSH](setup-mac.md#3-mac-到-vps-的管理入口) 和[日常 SSH](setup-mac.md#日常-ssh-入口) 配置两个别名与已核对的主机密钥，再填写 [启动器配置](setup-mac.md#4-准备启动器配置)。用相同 Tailscale 地址和主机密钥别名验证非交互 SSH。使用原密码时，先建立可复用的已认证连接。
3. **先登记受限回连，再装两端脚本。** 在 Mac 准备[动态目录沙箱与强制命令](setup-mac.md#动态目录沙箱)。在 VPS 按[第 4 节](setup-vps.md#4-vps-到-mac-的-ssh)先完成专用密钥、别名、主机公钥和手动登记，暂缓执行尚未安装的 `mac-project`。正常卸载旧挂载。逐条执行下列命令，保存预览输出和已有安装清单。出现 `modified` 或 `unmanaged`，先核对归属，确认接管后才使用 `--adopt`。

   ```bash
   scripts/cvm install vps --dry-run
   scripts/cvm install vps
   scripts/cvm install mac --dry-run
   scripts/cvm install mac
   ```

4. **核对受限入口。** 在 VPS 普通终端运行 `mac-project check` 应提示缺少授权。实际回连由 Mac 的向导、`status` 和 `doctor` 在检查期间发起。[回连配置](setup-vps.md#4-vps-到-mac-的-ssh)
5. **合并 CLI 配置。** 按 [CLI 设置](setup-vps.md#5-cli-设置与全局规则) 注册 `Bash|Monitor` 路由 Hook，确保 `PreToolUse` 命令上有 `"onFailure": "block"`。同时合并仅匹配 `Bash` 的 `PostToolUse`。按同版模板把两条命令改为 `command` 和 `args` 直接执行，替换旧项，保留个人 Hook 和 `permissions.defaultMode`。新装无需配置工作目录外读写限制。升级时只移除确认来自旧版的开关，重开会话。再用 VPS 普通用户运行 `~/.local/bin/claude-mac --check-routing`。保留第 1 步固定的时区和语言。可按需合并 `examples/claude-preferences.json` 的模型、压缩窗口、缓存和隐私偏好，也可 [启用中文状态栏](setup-vps.md#7-可选中文状态栏)。已有的用户配置按键保留。
6. **在临时项目完成验收。** 按 [首次验收](operations.md#首次验收) 核对实际终端入口、Mac 回连读写和 `cvm doctor`。先用 `claude-ssh` 验证挂载、实际运行环境和真实工具调用；配置 Mosh 后，再用 `claude` 复验。`doctor` 会复查 VPS 时钟同步、系统时区和语言与 Claude 用户配置的一致性，实际出口和会话内的环境仍须人工验证。

分步流程中的 `cvm install` 管理桥接脚本、启动器、链接和安装记录。官方 CLI 的安装与登录、SSH 授权、连接放行和用户设置由上面的步骤完成。已有部署先核对现状，保留原文件；替换时按安装清单与备份逐项回退。

## 接入更多 Mac

首次增加设备，按下方[接入第二台 Mac](#接入第二台-mac)操作。**从第三台开始需要 v1.8.3 或支持这套登记的更新版本**。先[更新共享 VPS](operations.md#v200-升级与回退)，不要在旧版上手改登记。

1. 在已接入的 Mac 上用 `scripts/cvm sessions` 看[全服余量](operations.md#多会话与容量)。可以先登记，之后轮流用。增加并发前每次只多开一个窗口。
2. 每次接入一台。沿用下方 B 的准备步骤，新 Mac 使用自己的 Tailscale 地址、双向 SSH 授权和受限入口。各台启动器填同一个 VPS 私网地址。不要复制私钥。
3. 保留已有 Host 块。新编号取当前最大编号加一，A 和 B 算 1 和 2。第三台照[第二台模板](../examples/vps-ssh-second.config)新增 `Host mac-project-3`，填新机的地址和用户名。分别使用 `~/.ssh/claude_mac_3_ed25519`、`HostKeyAlias claude-mac-project-3`、`~/.ssh/claude_mac_3_known_hosts` 和 `ControlPath ~/.ssh/cvm-m3-%C`。先在新 Mac 上核对主机公钥。后续设备逐项换成自己的编号。
4. 新 Mac 运行 `scripts/cvm setup --add-mac --dry-run`，核对选中的别名。所有设备退出项目、释放挂载后，再在新 Mac 运行 `scripts/cvm setup --add-mac`。向导备份登记，再追加 `mac-3` 等条目。遇到同地址不同账号、登记变化或其他窗口仍运行时停止。安装中断后可用相同身份重新预览。
5. 分别运行 `scripts/cvm doctor --deep`、`scripts/cvm status`，核对设备标识，再做[多机验收](operations.md#多机验收与回退)。新增设备不重装共享 CLI，不改个人偏好。各台共用 VPS 账号、登录、权限和额度，只接入自己信任的设备。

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
| B 的启动账号 | 单独准备[受限入口](setup-mac.md#动态目录沙箱)，按[强制命令要求](setup-mac.md#2-授权-vps-公钥)给 B 的启动账号添加专用公钥。 |
| VPS 的 `claude` 用户 | 将 [第二个 Host 块](../examples/vps-ssh-second.config)合并到 `~/.ssh/config`，填写 B 的地址和回连账号。核实 B 本机的主机公钥，在 `~/.ssh/claude_mac_2_known_hosts` 中按 `claude-mac-project-2 ssh-ed25519 <已核对的公钥内容>` 登记。配置、私钥和该文件权限设为 600。 |

用 `ssh -F ~/.ssh/config -G mac-project-2` 核对目标、启动账号和主机密钥别名。向导会经项目协议验证 B 的实际回连。直接 SSH 执行 `uname` 会被受限入口拒绝。

### 3. 从 B 运行接入向导

在 B 的仓库目录逐条运行。

```bash
scripts/cvm setup --add-mac --dry-run
scripts/cvm setup --add-mac
```

预览会联网核对 B 的实际来源、启动账号、临时目录授权、VPS 环境、版本和脚本。正式确认前先在 A 用 `/exit` 退出项目会话，停止后台任务并正常卸载旧挂载。向导会检查 A 的活跃会话，备份 VPS 的 `~/claude-vps-mac/mac-connection.json`，将原登记保留为 `primary`、B 加为 `secondary`，再安装 B 的本机入口。它不重装 VPS 脚本或 CLI，不重写个人偏好和 Hook。[双机登记示例](../examples/mac-connection-dual.json)

若登记完成后 B 安装中断，先核对终端显示的备份和已完成步骤。相同登记可以重新预览并继续，已有 B 不会被第三台覆盖。最后在 **A、B 各自** 运行 `scripts/cvm doctor --deep` 和 `scripts/cvm status`，确认各自显示 Mac A 或 Mac B，再做[同路径并发验收](operations.md#双机验收与回退)。

## 后续维护

新装后或官方 CLI 自动更新时，在 Mac 仓库目录执行下面两条命令。向导已经做过基础体检，深度体检会另外创建临时项目，不发送模型对话。

```bash
scripts/cvm status
scripts/cvm doctor --deep
```

深检要求两端的安装清单完整，文件内容、链接目标、属主和权限符合仓库要求，且没有未完成的操作。先核对日常登录、双向 SSH 和 `Bash|Monitor` 路由注册。深检会在 VPS 私有挂载命名空间内实际回连，报告 `/etc/ssh/ssh_config.d/*.conf` 是否存在，再在临时项目验证等长改写后的读取、命令和搜索路由、并发连接与断连清理。

**v1.8.1 窗口检查**　新项目会话挂载前，VPS 必须能监听进程退出、定向发送信号，并从发起会话的 Mac 收到窗口存活确认。检查失败时先核对两端版本、[VPS 预检](setup-vps.md#检查项目隔离和退出监听)和双向 SSH。

**v2.0.0 深检**　使用临时文件检查 Mac 等长改写和原子替换后，VPS 重新打开时是否读到最新内容。确认退出监听已释放临时挂载，再重挂同一临时项目，核对写入结果后卸载。另用虚构登记检查移除设备后保留原编号。断线恢复时按[文件核对步骤](operations.md#断线后继续工作)检查实际结果。

**v1.8.3 深检**　向导和体检在系统临时目录下创建专用项目，不与已打开的仓库争用授权。深检用测试进程验证 SSHFS 的启动方式会脱离首个终端，并模拟多台设备使用相同路径和不同资源压力下的容量建议。真实并发仍需在工作时用 `sessions` 查看。

**v1.8.2 深检**　`scripts/cvm doctor --deep` 自动建立两个临时窗口授权。VPS 的两个测试进程在各自的挂载视图中打开同一文件，确认都已就绪后 Mac 才释放其中一个窗口。VPS 必须只结束对应的进程。另一个进程用原来打开的文件继续写，Mac 独立读回并核对结果。最后检查子进程退出、卸载回执和挂载表。无需手动开两个终端，此项不模拟 Mosh 断网。[退出后核对挂载](operations.md#退出后核对挂载)

深检还会在独立临时仓库用虚构署名提交两段说明，读回核对每段中的路径。然后让 Git 和 rg 访问不存在的测试路径，检查错误原因对应的退出码和路径替换。另在 Mac 临时目录模拟旧窗口、同路径重开和清理重试，不锁定真实部署。

深检还会检查 Git 快照开关。从 v1.5.0 起，深检通过 `mac-run` 直接核对 Mac 发给 VPS 的内容。以下检查都在临时项目内使用虚构数据。无需让模型查询真实设备信息，也不要提供真实密钥。

[升级到 v1.8.0](operations.md#v180-升级与回退) 后，深检还会核对中英文密码重置、令牌签发和刷新提示。日志中的凭据要隐藏，普通文件里的同一行要保留。`filterKey: price`、`activeKey: tab-2`、`menuKey=settings` 和 `configKey: app.timeout` 应原样显示，放入业务字段的虚构令牌应隐藏。回退预检使用 Mac 临时目录模拟空闲和有挂载两种状态，既不执行回退，也不代表 VPS 此时空闲。

- 检查标准输出、标准错误和退出码 0、17。检查 `PGPASSWORD`、`adminPass`、行首 `-token`、中文登录字段、转义 JSON、CSV 和 TSV 令牌列。SQL 指定的口令、PHP 和 Rust 对象里的凭据以及“初始密码为…”中的值应隐藏。YAML 的 `value` 在 `name` 前面、密码另起一行时也要隐藏。同时检查下划线、驼峰、命令行参数和 JSON 中的密钥字段。测试通过数、测试文件名、语法错误、HTTP 状态、耗时、订单号和版本号应保留。
- 对照业务字段和凭据。`hotkey: ctrl+k`、`sortKey: createdAt` 和 `cacheKey=user:12` 应原样返回，同一行的用户名和 `APP_KEY` 值应隐藏。JSON 里的 `routing_key` 应保留消息路由，`hmacKey` 和填入 `queryKey` 的虚构凭据应隐藏。
- 对照同一段文字在日志和文件里的结果。连读文件或循环显示行号时，函数参数和字符串常量应保留原文。紧接着打印同样的密码赋值，只有日志中的值应被替换。`diff` 正文和 `tee` 写盘应保留原文。缺文件报错应隐藏路径、保留错误原因。残缺记录和未闭合的私钥头之后，命令退出前应能收到 `READY`。
- 核对[工具路径、文件清单和 Git 署名](operations.md#隐私隔离检查)。深检回放虚构的配置、`shortlog`、普通提交、图形历史和 `commit --amend`。在临时 Git 仓库用虚构身份创建一次提交，检查带 `$(...)` 的混合命令、`git log | head`、作者计数和分支自定义格式。即使输出到标准错误、退出码为 17，也应隐藏署名，保留标题。1 月和 7 月的 Git 时间都按 UTC 显示。深检不读取个人提交，结束后清理临时项目。

升级到稳定版时，核对两端脚本都来自目标标签。验证候选版时，两端使用同一个提交。升级后重新运行 `scripts/cvm doctor --deep`。`status` 中的上次结果只代表当时安装的脚本。命令环境时区不匹配时核对 VPS 用户的 `env.TZ` 和时区数据库。仅 Git 回显不匹配时核对 Mac 过滤器与 VPS 检查脚本的版本。对照[独立与三路并发计时](operations.md#hook-耗时排查)，耗时只反映模拟调用。另用全新的临时会话[检查实际注入内容](operations.md#自动注入的上下文)。完成后再运行 `scripts/cvm status`，查看本次深检的 UTC 时间。

深检还会比较 Mac 项目与 VPS 直登两条入口生成的 CLI 参数，并在检查前后核对 VPS 用户设置中两项旧限制均未启用。使用临时文件[验收 Harness 维护](operations.md#首次验收)，不要直接改动真实规则。更换回连账号、重装桥接、更新 CLI 或调整权限、时区与语言后要重新深检。若 CLI 在检查中自动更新，等版本稳定后重跑。最后按[更新后复检](operations.md#cli-更新后复检)验证真实 Claude 工具和 SSH、Mosh 会话。多开终端前用 [`scripts/cvm sessions`](operations.md#多会话与容量) 查看使用中的项目和内存。

| 操作 | 预览命令 | 确认前核对 |
| --- | --- | --- |
| 升级 | `scripts/cvm upgrade --dry-run` | 当前仓库是要安装的提交，两端已备份，无手工修改 |
| 回退 | `scripts/cvm rollback VERSION --dry-run` | 所有 Mac 的项目会话已退出，VPS 项目挂载已释放。用 `status` 列出的完整版本名替换 `VERSION`，核对目标脚本与当前设置兼容 |
| 卸载 | `scripts/cvm uninstall --dry-run` | 相关会话、后台任务和挂载已退出，已核对原生入口、Hook 与状态栏 |

**v1.8.0**　先在原仓库运行 `scripts/cvm status`，记录[共同回退候选](operations.md#先查看状态)。出现“历史备份不可用”时，先核实该端备份，或改选其他完整版本。确认回退后，程序会在写入前重新校验两端目标。期间如果有变化，先检查原因，再重新预览。

升级、重装 VPS 桥接脚本和回退前，先在所有接入的 Mac 上退出项目会话。即使共享挂载数为零，VPS 仍会核对登记的项目进程。深检用临时文件模拟其他 Mac 仍有会话、单端备份损坏两种情况，实际维护时会重新检查。

核实预览后，去掉 `--dry-run` 再运行，按终端提示确认。交互确认期间若仓库提交、管理入口或两端待维护文件发生变化，命令会停止，需重新预览。命令使用当前仓库和安装记录，不自动拉取代码、升级官方 CLI、修改系统服务或撤销 SSH 授权。升级与回退只处理桥接脚本和链接。按[升级步骤](operations.md#升级部署)单独核对匹配目标版本的 Hook 与状态栏设置。卸载还会按模板移除匹配的路由 Hook、返回脱敏 Hook 和中文状态栏注册，其他偏好和登录保留。

中断后先看 `scripts/cvm status`，核对每个路径的进度。替换目标已到位但原文件备份缺失或变化时，先停下核实备份。按[中断恢复](operations.md#维护命令)使用原提交重新预览。旧版未记录原文件时须自行核对备份。完整撤除还需按[撤除步骤](operations.md#完整撤除桥接部署)处理密钥和连接配置。
