# 配置 Mac

[文档导航](README.md) · [远程登录](#1-私网与远程登录) · [授权回连](#2-授权-vps-公钥) · [管理入口](#3-mac-到-vps-的管理入口) · [日常 SSH](#日常-ssh-入口) · [入口共存](#与本机原生-cli-共存)

从 [部署顺序](deploy.md) 开始，本页提供 Mac 侧操作细节。本机需要 Tailscale、远程登录、系统 Python、SSH、Git 和 ripgrep。Mosh 为可选项，未安装时启动器使用 SSH。

## 1. 私网与远程登录

安装 [Tailscale macOS 客户端](https://tailscale.com/docs/install/mac)，完成系统权限和登录，加入与 VPS 相同的 tailnet。关闭 DNS 接管、接受子网路由和出口节点。记录 Mac 的 Tailscale IPv4，保持设备在线和唤醒。

系统设置 → 通用 → 共享 → 远程登录，允许实际项目账号。无需另启 Tailscale SSH，本链路使用 macOS 的 OpenSSH。[Apple 远程登录说明](https://support.apple.com/guide/mac-help/allow-a-remote-computer-to-access-your-mac-mchlp1066/mac)

登录账号必须对项目及外置盘有真实读写权限。系统隐私权限可能限制远程进程访问特定目录；不能由 Unix mode 或提示词推断已获得 macOS 授权。

在 Mac 上先确认 `/usr/bin/python3 --version` 能运行，且已安装 Git 和 ripgrep。启动器与回连守护使用系统 Python 的绝对路径。项目命令从非交互登录 Zsh 的环境进入 Bash；工具路径按这台 Mac 的实际安装位置配置，再用 [首次验收](operations.md#首次验收) 的回连命令核对。

项目会话会给回连命令单独设置时区和语言。用实际 VPS 的 `TZ` 和 `LC_ALL` 替换下面的示例，在 Mac 验证时区文件和语言可用。结果应包含对应的时区偏移和 `UTF-8`。无需修改系统设置、`.zprofile` 或普通终端的环境。

```bash
test -f /usr/share/zoneinfo/America/Los_Angeles && TZ=America/Los_Angeles /bin/date '+%Z %z'
LC_ALL=en_US.UTF-8 /usr/bin/python3 -c 'import locale; print(locale.setlocale(locale.LC_ALL, ""), locale.nl_langinfo(locale.CODESET))'
```

先运行 `/bin/zsh -lc 'command -v git; command -v rg; /usr/bin/python3 --version'` 检查登录环境。只写在 `.zshrc` 中的交互配置不一定会加载；按已有环境管理器的方式让非交互登录 shell 找到项目工具。Apple Silicon 与 Intel 的工具安装路径可能不同，不直接复制其他电脑的 PATH。`/usr/bin/python3` 不可用时，先完成 Apple Command Line Tools 的安装与授权，再继续部署。

### 独立开发账号

日常账号继续持有启动器和管理 SSH 密钥。为 VPS 回连单独准备一个账号，以下用 `dev` 举例。

1. 在 Mac 的[用户与群组](https://support.apple.com/zh-cn/guide/mac-help/mtusr001/mac)中创建或选用标准用户，使用独立主目录。允许该账号远程登录。不要给它管理员权限，也不要复制日常账号的密钥、钥匙串或登录脚本。
2. 只给开发账号所选项目的读写权限和父目录必要的通行权限。部署仓库也需能进入并读取 README。不要开放整块磁盘。外置卷若忽略文件所有权，先核实实际权限。用同卷的临时项目确认双方能修改彼此新建的文件，并验证开发账号读不到另一个仅日常账号可读的空白测试文件。
3. 在开发账号的非交互登录环境中准备 Git、rg 和项目工具。项目命令只继承这个账号的 `HOME`、`PATH`。Git 用户设置、缓存和工具链需在该账号下可用。只信任核实过的仓库，避免把所有路径加入 Git 安全目录。需要代理或专用变量的工具应单独核对，勿在启动脚本里打印个人信息。
4. 下节的回连公钥只授权给开发账号。VPS 的 `mac-project` 别名和登记文件也使用该账号。回到日常账号，预览和安装都加 `--mac-user dev`。省略时默认共用当前账号。向导不创建用户、不修改现有目录权限。

**已有部署切换账号**　先备份相关 SSH 配置和回连登记，退出项目会话，核对并正常卸载旧项目挂载，关闭旧的专用 SSH 复用连接。配置新账号的回连授权，在 VPS 单独更新 [SSH 别名和登记中的用户名、主目录](setup-vps.md#4-vps-到-mac-的-ssh)。确认新账号和项目可用后，按公钥指纹仅撤销日常账号上的旧项目授权，确认旧连接已结束，再运行 [深度体检](operations.md#隐私隔离检查)。仅更换登记不会撤销原账号的 SSH 授权。切换失败时恢复备份的对应条目，核对原账号授权后再重连。

## 2. 授权 VPS 公钥

先用 `mkdir -p ~/.ssh` 和 `chmod 700 ~/.ssh` 准备目录，再把 VPS 普通 claude 用户生成的 **公钥**追加到本项目账号 `~/.ssh/authorized_keys`（首次使用则创建此文件）。保留现有密钥，一行示例：

```text
restrict,from="__VPS_TAILSCALE_IPV4__" ssh-ed25519 __VPS_TO_MAC_PUBLIC_KEY__ claude-vps-to-mac
```

```bash
chmod 700 ~/.ssh
chmod 600 ~/.ssh/authorized_keys
cat /etc/ssh/ssh_host_ed25519_key.pub
```

最后一项是 Mac 的公开主机密钥，提供给 VPS 固定校验。不能用关闭 StrictHostKeyChecking 解决连接问题。

restrict 禁止转发和 PTY，但仍允许普通命令和 SFTP。来源地址限制只允许这一台 VPS，经它登录后继承 Mac 账号正常权限，**不是只读写所选项目的系统隔离**。

## 3. Mac 到 VPS 的管理入口

沿用现有已验证的管理入口。根据 `examples/mac-ssh.config` 合并 `~/.ssh/config`，填写固定公网主机名/IP、SSH端口及认证方式。

若使用服务商原密码，去掉模板的 `IdentityFile`，设置 `PubkeyAuthentication no` 和 `PreferredAuthentications password`；保留 `ControlMaster auto`、`ControlPersist` 和 `ControlPath`。先按第 4 节交互登录管理入口建立复用连接，密码不写入启动器配置。`cvm setup`、`cvm install vps` 和 `cvm doctor` 不主动询问密码，需要先通过同一别名、Tailscale地址和HostKeyAlias建立已认证连接。VPS自动回连Mac仍使用前文登记的专用公钥，与管理登录分开。

若使用管理密钥，沿用已有密钥；新环境才生成独立密钥并通过供应商控制台等可信路径安装公钥。

在可信 VPS 控制台核对 SSH 主机公钥，将其追加到 Mac 的 `~/.ssh/known_hosts`。以下以 Ed25519 为例，公钥类型和值按实机填写：

```text
__VPS_PUBLIC_HOSTNAME_OR_IP__ ssh-ed25519 __VERIFIED_VPS_PUBLIC_HOST_KEY__
```

第一列是 `HostKeyAlias`，须与启动器 JSON 中一致。此处的 root SSH 入口负责安装和维护。缺少日常别名的旧配置仍通过此入口调用 `runuser`。

### 日常 SSH 入口

新装另配 [CLAUDE-SESSION](../examples/mac-session-ssh.config)，与管理别名使用同一台 VPS、端口和已核实的主机密钥。使用独立密钥，合并模板到 Mac 的 `~/.ssh/config`，保留其他 Host 块。新密钥只在目标文件不存在时生成，例如在 Mac 执行下列命令，妥善保管私钥。若有口令，先在自己的 SSH 代理中解锁。

```bash
ssh-keygen -t ed25519 -f ~/.ssh/claude_vps_session_ed25519 -C claude-mac-session
cat ~/.ssh/claude_vps_session_ed25519.pub
```

把**公钥**通过已验证的管理通道追加到 VPS 普通账号 `/home/claude/.ssh/authorized_keys`，保留旧授权。目录和文件归 `claude` 所有，权限分别为 700 和 600。保留交互终端所需的 PTY，建议对这行授权禁用端口、代理和 X11 转发。例如：

```text
no-port-forwarding,no-agent-forwarding,no-X11-forwarding ssh-ed25519 __MAC_SESSION_PUBLIC_KEY__ claude-mac-session
```

日常入口固定使用 `User=claude`、批处理认证和独立复用路径，SSH、Mosh、私网预检及公网回退共用这一选择。只允许私网来源的公钥在公网回退时会被拒绝，启动器不会转用管理账号。管理密钥和 VPS 回连 Mac 的密钥都应与这把密钥分开。

## 4. 准备启动器配置

[两台 Mac 共用 VPS](deploy.md#接入第二台-mac)时，两份 `tailscale_host` 都填 VPS 的私网 IPv4。各自的日常 SSH 使用本机密钥。VPS 按 SSH 来源自动回连，启动器无需填写 Mac 地址或设备编号。双机模式下即使启动器尝试了公网 SSH，服务端也会拒绝从公网发起项目会话。

首次使用[部署向导](deploy.md#使用向导)可跳过手动建文件，仍需用下方 SSH 命令验证管理入口。向导仅在文件缺失且确认安装时创建它。

手动配置时，在本仓库目录中执行。已有 `launcher.json` 时先核对并按键更新，不整份覆盖。

```bash
mkdir -p ~/.config/claude-mac ~/.local/bin
chmod 700 ~/.config/claude-mac
cp examples/launcher.json ~/.config/claude-mac/launcher.json
chmod 600 ~/.config/claude-mac/launcher.json
```

按表填写 `launcher.json`。

| 字段 | 内容 |
| --- | --- |
| ssh_alias | 对应 ~/.ssh/config 的管理别名，默认 CLAUDE-VPS |
| session_ssh_alias | 新装使用独立别名 `CLAUDE-SESSION`。旧配置缺少此键时沿用管理别名和 root 分发器，体检提示升级 |
| tailscale_host | VPS 的 Tailscale IPv4，不是公网 IP |
| host_key_alias | 与已验证 VPS 主机密钥条目一致的主机名/IP |
| mosh（可选） | 布尔值。设为 `false` 时 `claude` 交互会话也走 SSH，未填时保留原来的 Mosh 优先行为 |

在 Mac 终端用与 `cvm` 相同的连接参数验证。下列地址、主机密钥别名和 SSH 别名按实际配置替换：

```bash
ssh -o HostName=__VPS_TAILSCALE_IPV4__ -o HostKeyAlias=__VPS_PUBLIC_HOSTNAME_OR_IP__ CLAUDE-VPS true
ssh -o BatchMode=yes -o HostName=__VPS_TAILSCALE_IPV4__ -o HostKeyAlias=__VPS_PUBLIC_HOSTNAME_OR_IP__ CLAUDE-VPS id -u
ssh -o BatchMode=yes -o HostName=__VPS_TAILSCALE_IPV4__ -o HostKeyAlias=__VPS_PUBLIC_HOSTNAME_OR_IP__ CLAUDE-SESSION id -un
```

第一条可交互认证；第二条应无需再次输入密码并输出 `0`，确认非交互连接使用 root。第三条独立输出 `claude`，不应提示输入服务器密码。密码方式依赖 `ControlMaster` 复用；只登录过公网地址不能代替这项检查。`HostKeyAlias` 用于查找已固定的主机公钥，实际连接地址由 `HostName` 决定。

启动器在私网和公网入口都使用同一 `HostKeyAlias` 并强制严格校验。仅在预检明确报告目标私网地址连接超时或网络不可达时，才会尝试一次同一日常别名的公网 SSH。认证失败、主机密钥异常、连接被拒绝、错误原因不明都会停止。请确保两个入口指向同一台 VPS。

预检失败时启动器会读取 `/sbin/route -n get <VPS 的 Tailscale IPv4>`。若显示 `en0`、`en1` 等物理接口，请检查 Tailscale 是否在线，其他 TUN 是否将 `100.64.0.0/10` 送往本地网关。`utun` 只能说明选中了隧道接口，仍需验证实际 SSH。启动器和体检都不会改动本机网络配置。

可用 `CLAUDE_MAC_CONFIG` 指向另一份私有 JSON。字段缺失或仍是占位符时，启动器先报错，不发起连接。

## 5. 安装本地启动器

按 [部署顺序](deploy.md) 安装 VPS 脚本后，用 cvm 安装启动器和 `claude-ssh`、`claude-mosh` 两个链接。替换的文件备份到 `~/.local/state/claude-vps-mac/backups/`：

先运行 `type -a claude` 查看终端实际入口。下面第一条可提前离线执行，不依赖 `launcher.json`，只检查本机的安装目标和记录。若 `~/.local/bin/claude` 已是本机原生 CLI，先看下方的共存步骤。第二条正式安装要求已配置好 `launcher.json`。

```bash
scripts/cvm install mac --dry-run
scripts/cvm install mac
```

已有旧的远端启动器显示为 unmanaged 时，核对后再加 `--adopt`；已有原生 CLI 按下方步骤处理。确保 `~/.local/bin` 在本机 PATH 中；需要时把 `export PATH="$HOME/.local/bin:$PATH"` 合并到现有 shell 配置，不整份覆盖。

在日常使用的终端分别运行 `type -a claude` 和 `type -a claude-ssh`。用于本项目的入口应优先解析到 `~/.local/bin/claude` 与 `~/.local/bin/claude-ssh`。`doctor` 的 PATH 检查只识别可执行文件；同名别名、函数以当前终端的 `type -a` 为准。

### 与本机原生 CLI 共存

只有确认 `~/.local/bin/claude` 是要保留的官方原生入口时，才使用下面的流程。先查看 `ls -l ~/.local/bin/claude` 并运行 `~/.local/bin/claude --version`，记录原始路径、链接目标和版本。复制到同一目录中的 `claude-local`，保留符号链接而不复制版本目录：

```bash
test ! -e ~/.local/bin/claude-local && test ! -L ~/.local/bin/claude-local &&
    cp -a ~/.local/bin/claude ~/.local/bin/claude-local &&
    ~/.local/bin/claude-local --version
```

如果 `claude-local` 已存在，第一条退出非零，先核对现有入口，不覆盖。确认两个入口的目标和版本一致，按[分步安装](deploy.md#分步安装)准备好 `launcher.json` 和 VPS 端脚本后，再在仓库中执行下面的命令。

```bash
scripts/cvm install mac --dry-run --adopt
scripts/cvm install mac --adopt
```

核对 dry run 的全部路径，不能用 `--adopt` 顺带接管未知文件。此后 `claude`、`claude-ssh` 用于 VPS，`claude-local` 用于 Mac；两端登录与设置分别保留。原生 CLI 若安装在 `/opt/homebrew/bin`、`/usr/local/bin` 等其他位置，保留该入口，可用其绝对路径启动，本项目只要求远端启动器在日常终端优先解析。

复制的原生链接固定到当时的版本，不承诺随原生自动更新切换；不要把它改成指向 `~/.local/bin/claude`，否则会绕回远端启动器。更新本机原生 CLI 后，核对官方安装位置与版本，再调整 `claude-local`，并重新检查 `type -a claude`。卸载本桥接时按 [完整撤除桥接部署](operations.md#完整撤除桥接部署) 恢复原入口，保留原生版本目录与账号数据。

## 6. 可选 Mosh

原部署使用 Homebrew Mosh 1.4.0，启动器从 PATH 查找 mosh。按 [Mosh 安装说明](https://mosh.org/#getting) 安装本机客户端；遵循自己的运行环境管理约定，不额外安装业务 Node/Python 或容器。

Mosh 本身也要求两端有可用的 UTF-8 locale。若在 CLI 启动前就提示 locale 不可用，先核对两端 `locale` 和 `locale -a`；可只给这一次启动指定两端均支持的 locale，例如 `LANG=en_US.UTF-8 LC_ALL=en_US.UTF-8 LANGUAGE=en_US:en claude`，不用改变整台 Mac 的语言。CLI 启动后仍须按 VPS 用户设置与实际出口检查环境。[Mosh locale 说明](https://mosh.org/#faq)

交互终端按 `launcher.json` 的 `mosh` 选项决定是否优先使用 Mosh。`claude-ssh` 强制 SSH，`claude-mosh` 可临时尝试 Mosh。非终端、help/version/print 和子命令走 SSH。

私网 SSH 可用时，启动器在同一次预检里查看 VPS 是否有 `mosh-server`，用 `ss` 检查 UDP 60001–60004。服务端缺失、无法确认占用或端口池已满时，会说明原因并沿用同一账号走私网 SSH。预检不保证 UDP 能连通。若启动 Mosh 后才卡住，先用 `scripts/cvm sessions` 核对会话，再决定是否手动用 `claude-ssh` 进入。启动器不会自动再开一个会话。

## 7. 首次使用

进入具体项目目录运行 `claude --version`、`claude`，执行 [真实验收](operations.md)。不要从家目录或整盘根目录启动；启动器会拒绝这些路径。

项目依赖和测试使用 Mac 上已有的项目环境。验收时用实际项目命令确认远程登录环境能找到它们。
