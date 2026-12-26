# 配置 Mac

[文档导航](README.md) · [远程登录](#1-私网与远程登录) · [授权回连](#2-授权-vps-公钥) · [管理入口](#3-mac-到-vps-的管理入口) · [日常 SSH](#日常-ssh-入口) · [入口共存](#与本机原生-cli-共存)

从 [部署顺序](deploy.md) 开始，本页提供 Mac 侧操作细节。本机需要 Tailscale、远程登录、系统 Python、SSH、Git 和 ripgrep。Mosh 为可选项，未安装时启动器使用 SSH。

## 1. 私网与远程登录

安装 [Tailscale macOS 客户端](https://tailscale.com/docs/install/mac)，完成系统权限和登录，加入与 VPS 相同的 tailnet。关闭 DNS 接管、接受子网路由和出口节点。记录 Mac 的 Tailscale IPv4，保持设备在线和唤醒。

系统设置 → 通用 → 共享 → 远程登录，允许启动 claude 的当前账号。无需另启 Tailscale SSH，本链路使用 macOS 的 OpenSSH。[Apple 远程登录说明](https://support.apple.com/guide/mac-help/allow-a-remote-computer-to-access-your-mac-mchlp1066/mac)

登录账号必须对项目及外置盘有真实读写权限。系统隐私权限可能限制远程进程访问特定目录；不能由 Unix mode 或提示词推断已获得 macOS 授权。

在 Mac 上先确认 `/usr/bin/python3 --version` 能运行，且已安装 Git 和 ripgrep。启动器与回连守护使用系统 Python 的绝对路径。项目命令由受限入口启动 Bash，优先使用系统与 Homebrew 的工具。通过 [首次验收](operations.md#首次验收) 的回连命令核对。

项目会话会给回连命令单独设置时区和语言。用实际 VPS 的 `TZ` 和 `LC_ALL` 替换下面的示例，在 Mac 验证时区文件和语言可用。结果应包含对应的时区偏移和 `UTF-8`。无需修改系统设置、`.zprofile` 或普通终端的环境。

```bash
test -f /usr/share/zoneinfo/America/Los_Angeles && TZ=America/Los_Angeles /bin/date '+%Z %z'
LC_ALL=en_US.UTF-8 /usr/bin/python3 -c 'import locale; print(locale.setlocale(locale.LC_ALL, ""), locale.nl_langinfo(locale.CODESET))'
```

先运行 `/bin/zsh -lc 'command -v git; command -v rg; /usr/bin/python3 --version'` 检查登录环境。这一步只查日常用户。受限入口会重建 PATH，不继承 `.zshrc` 的个人路径。Apple Silicon 与 Intel 的工具安装路径可能不同，不直接复制其他电脑的 PATH。`/usr/bin/python3` 不可用时，先完成 Apple Command Line Tools 的安装与授权，再继续部署。

### 动态目录沙箱

沿用运行 `claude` 的 Mac 账号。无需创建用户、改项目权限或登记目录。**首次切换前先获得机主同意**，按[迁移与回退](operations.md#升级部署)备份、核对旧授权并关闭旧连接。

1. 本机管理员将同一版本、已审查的 [project_gate.py](../scripts/mac/project_gate.py) 单独安装在 `/Library/ClaudeMac/project_gate.py`。目录由 `root:wheel` 持有，权限 755，文件 644，不使用符号链接。若已存在，先备份并核对差异。不要从可被项目改写的路径运行强制命令。
   - **v1.5.0 开发版** 还需将同一提交的 [output_filter.py](../scripts/mac/output_filter.py) 安装在 `/Library/ClaudeMac/output_filter.py`，同样为 `root:wheel`、权限 644。先安装过滤文件，再更新入口。两者均由管理员维护，`cvm install mac` 只更新用户侧文件。旧稳定版不需额外文件。即使两次更新都标为 v1.5.0，也要核对这两个文件的实际内容，再运行[新版深检](operations.md#隐私隔离检查)。
   - 安装后对两个文件分别运行 `cmp scripts/mac/project_gate.py /Library/ClaudeMac/project_gate.py` 和 `cmp scripts/mac/output_filter.py /Library/ClaudeMac/output_filter.py`，退出码都应为 0。详见[升级与回退](operations.md#v150-mac-回传脱敏)。
2. 为当前账号配置下节的项目专用公钥。保证同一把密钥没有其他普通授权，VPS 也不保留旧的宽权限回连。检查登录脚本不从项目目录加载代码。安装器不会替你改 SSH 或系统权限。
3. 从具体目录启动。Mac 按真实路径、卷和目录身份绑定授权。同目录窗口共享一轮授权，不同项目各自隔离。父子目录不能同时授权，也不允许授权整盘、主目录、SSH 配置或启动器所在目录。不要把密钥、外部文件的硬链接或其他卷的挂载点放在项目里，`.gitignore` 不控制访问。

Mac 把临时记录放在当前用户私有的 `~/.local/state/claude-mac/grants/`，只有仍由启动器持锁的记录才有效。关掉最后一个窗口后，新请求立即被拒绝，已连接的命令和 SFTP 通道按约 0.2 秒间隔检查并退出。强制结束或重启留下的记录无法重新授权。

命令可读系统和开发工具，能在项目内构建、测试、读写及使用 IP 网络。Homebrew 的 `lib` 和 `etc/ca-certificates/cert.pem` 只读，支持 `/opt/homebrew` 和 `/usr/local` 两种前缀。Unix 套接字出站仅放行系统 DNS 的 `/private/var/run/mDNSResponder`，Docker、ssh-agent 等套接字仍禁止。禁止 Apple Events、`open` 和 `osascript`，同时限制 Docker 常用本机 TCP 端口。不要在其他可达 TCP 端口暴露无认证的本机管理服务。

启动器按项目实际路径、[卷 UUID](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/man/man2/getattrlist.2) 和目录 inode，在 `~/.local/state/claude-mac/projects/v2-<摘要>/` 自动创建专用目录，权限为 `0700`。卷 UUID 不可用时停止启动。上述三项不变时，即使重新挂载后设备号变化也能复用目录。授权仍核对当前设备号，重新挂载后请重新启动会话。同目录多窗口共用，退出后授权失效，文件保留供下次使用。SFTP 不开放这里，日常终端的环境保持原样。

| 位置 | 沙箱内的用途 |
| --- | --- |
| `home/` | `HOME`，不指向个人主目录 |
| `cache/` | `XDG_CACHE_HOME`，npm 和 pip 分别使用 `npm/` 和 `pip/` 子目录 |
| `tmp/` | `TMPDIR`，临时文件不放在项目根目录 |
| `tools/` | v1.4 系列开发版给普通命令提供的只读入口，不加入 SFTP 和搜索通道 |
| `gitconfig` | 仅启动器写入，权限为 `0600`，项目命令只读 |
| `project` | Mac 启动器记录项目绝对路径，权限为 `0600`。仅供本机清单使用，项目命令和 SFTP 都不能读取 |

误删 `home/`、`tmp/`、`cache/` 或 npm、pip 缓存子目录后，下次执行项目命令时补建空目录，不恢复文件内容。若用普通 `mkdir` 重建为 `0755`，下一次命令或重新启动时会核对属主和目录身份，自动收紧到 `0700`，保留目录里的文件。只处理专用运行目录，不改项目源目录或个人主目录。符号链接、普通文件、属主不符的目录仍会让命令停止。详见[核对项目运行目录](operations.md#核对项目运行目录)。

每次正常启动仅从 Mac [全局 Git 配置](https://git-scm.com/docs/git-config)提取 `user.name` 和 `user.email`。项目自己的配置优先，缺少有效署名时 Git 会要求补齐。项目命令能读到署名，真实提交也会包含它。不会复制个人凭据、签名密钥、全局钩子或其他 Git 选项。依赖这些设置的流程需单独核对。

回连沙箱限制读取本机 `/etc/localtime` 及其 `/private` 路径、全局偏好和定位服务的注册入口。保留时区数据库供 `TZ` 换算。Mac 日常终端、系统设置和网络路由不变。用系统偏好读取应用语言的项目要在临时目录核对实际行为。

### 本机开发工具

从 v1.4.0 开发版起，每个项目的第一个窗口启动时识别本机工具，不运行这些工具。普通命令的 PATH 先查原有系统和 Homebrew 目录，再查项目专用的 `tools/`。同项目多窗口共用这份结果。安装、升级或切换版本后，退出该项目的所有窗口再打开。两台 Mac 各自识别。

| 安装方式 | 识别范围 |
| --- | --- |
| 独立程序，如 Moli | `~/.local/bin`、`~/.npm-global/bin`、`~/.bun/bin`、`~/.cargo/bin`、`~/go/bin` 内的 macOS 二进制程序及指向同目录程序的链接 |
| npm 全局命令 | 前缀为 `~/.local`、`~/.npm-global` 或终端 PATH 中选中的常规 nvm、fnm 版本。支持链接到该前缀下 `lib/node_modules` 的包，包括 `@scope`。原有 Node 优先 |
| EnvKit 的 Node | 仅当以上位置和固定路径都没有 Node、npm、npx 时，按本机 EnvKit 选择的 `services/nodejs/版本号` 识别这三条命令。只增加 Node 的文件信息和 npm 包的只读权限。不会把 EnvKit 配置或整个服务目录交给项目 |
| pipx、uv 工具 | 常见的 `~/.local/bin` 入口链接。pipx 使用 `~/Library/Application Support/pipx/venvs`、`~/.local/pipx/venvs` 或 `~/.local/share/pipx/venvs`，uv 使用 `~/.local/share/uv/tools` |

独立程序只增加查看文件基本信息的权限。脚本需要读取自身及依赖，命令沙箱按安装布局开放对应 npm 包，或 Python 入口、虚拟环境配置、库和所需的 uv 解释器目录。它们只读，[指定凭据文件](#凭据文件)仍受保护。项目命令能读取这些已开放的包文件，只用可信工具，不把私人配置写进安装包。工具沿用项目沙箱和网络权限。工具可用不代表它能访问个人浏览器资料或登录状态。

不会导入完整 PATH、个人 shell 配置或真实 HOME。启动器自身、散放的私人脚本、断链、未知目标、硬链接和权限过宽的入口会跳过。工具入口清单只影响命令查找和新增读取权限，不限制所有按绝对路径执行的程序。

**排查找不到命令**　在日常终端和项目会话各执行一次 `command -v moli && moli --version`。会话中看到的 `[tools]/moli` 是脱敏显示，继续用 `moli` 调用。没找到时先核对安装位置、链接目标、权限和项目是否重开。会话中的 `~` 指向隔离 HOME，不能据此断定本机没安装。Git 和 rg 仍需安装在原有固定路径，供搜索和基础检查使用。

### 凭据文件

v1.3.0 的 SFTP 和搜索沙箱按文件名限制数据读取和写入，覆盖项目内各级目录。包含 `.env`、`.env.local`、`.env.development`、`.env.production`、`.env.test`、`.env.staging` 及后四项的 `.local` 后缀、`.npmrc`、`.pypirc`、`id_rsa`、`id_ed25519`、`id_ecdsa`、`id_dsa`。文件名仍可能出现在目录列表和 Git 状态中。`.env.example`、`.env.template` 和 `.pub` 文件照常可读。

**从 v1.4.1 起的 开发版**　Mac 沙箱对回连命令、子进程、搜索和 SFTP 统一限制读写。即使 Claude 处于免确认模式，构建脚本也不能读取这些文件。日常 Mac 终端和编辑器不受影响。稳定版 v1.3.1 和 v1.4.0 开发版中的普通项目脚本仍可读取这些文件。

**启动、构建与测试**

- 配置可选时，普通项目程序打开受保护文件会收到 `ENOENT`，可以使用默认值。文件的基本信息仍可见，先判断存在、再强制打开的程序可能报错。文件工具和搜索通道仍返回权限错误。
- 配置必填时，用项目支持的参数或无密钥的环境变量。比如测试项目支持 `APP_MODE` 时可以运行 `APP_MODE=development npm start`、`APP_MODE=development npm run build`、`APP_MODE=test npm test`。模板不会自动加载。不要把真实值放进命令、模板、脚本或日志。
- 私有包下载、真实服务联调等必须使用凭据的步骤，请在普通 Mac 终端完成。已跟踪的受保护文件可能导致 Git 无法比较内容或加入暂存区。先用普通终端核对，避免把凭据提交到仓库。

保护按文件名和实际访问路径生效。指向受保护文件的普通符号链接也读不到数据。别名副本、已有硬链接、Git 对象和历史记录中的内容不受这份名单保护。项目代码仍能联网，只运行可信项目。

macOS 系统手册已标记 `sandbox-exec` 弃用。程序缺失、策略加载失败或目录隔离自检失败时拒绝启动。不要通过取消强制命令解决兼容问题。

## 2. 授权 VPS 公钥

先用 `mkdir -p ~/.ssh` 和 `chmod 700 ~/.ssh` 准备目录，再把 VPS 普通 claude 用户生成的 **公钥**追加到当前启动账号 `~/.ssh/authorized_keys`（首次使用则创建此文件）。保留现有密钥，一行示例：

```text
restrict,from="__VPS_TAILSCALE_IPV4__",command="/usr/bin/python3 -I -B /Library/ClaudeMac/project_gate.py" ssh-ed25519 __VPS_TO_MAC_PUBLIC_KEY__ claude-vps-to-mac
```

```bash
chmod 700 ~/.ssh
chmod 600 ~/.ssh/authorized_keys
cat /etc/ssh/ssh_host_ed25519_key.pub
```

最后一项是 Mac 的公开主机密钥，提供给 VPS 固定校验。不能用关闭 StrictHostKeyChecking 解决连接问题。

按 [OpenSSH 公钥选项](https://man.openbsd.org/sshd.8#AUTHORIZED_KEYS_FILE_FORMAT)同时配置来源、`restrict` 和 `command=`。只允许项目命令与受限 SFTP 协议，直接用这把密钥执行普通 SSH 命令或默认 SFTP 应失败。核对同一密钥没有其他普通授权，远程登录账号不应加载项目可修改的启动脚本。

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

日常入口固定使用 `User=claude`、批处理认证和独立复用路径，SSH、Mosh 和私网预检均使用这一入口。预检失败直接停止。管理密钥和 VPS 回连 Mac 的密钥都应与这把密钥分开。

## 4. 准备启动器配置

[两台 Mac 共用 VPS](deploy.md#接入第二台-mac)时，两份 `tailscale_host` 都填 VPS 的私网 IPv4。各自的日常 SSH 使用本机密钥。VPS 按 SSH 来源自动回连，启动器无需填写 Mac 地址或设备编号。单机和双机都只接受已登记的私网来源。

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

启动器只连接配置的 Tailscale IPv4，沿用 `HostKeyAlias` 核验主机公钥。任何 SSH 预检错误都停止，不重试公网地址。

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

验收时从空的临时项目启动，确认工具、构建依赖和权限。日常终端能运行的工具在受限进程中可能不可用。
