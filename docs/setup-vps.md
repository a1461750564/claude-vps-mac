# 配置 VPS

[文档导航](README.md) · [时区与语言](#配置-claude-出口的时区与语言) · [普通账号](#2-普通账号与官方订阅登录) · [回连 Mac](#4-vps-到-mac-的-ssh) · [权限与遥测](#5-cli-设置与全局规则) · [中文状态栏](#7-可选中文状态栏)

从 [部署顺序](deploy.md) 开始，本页提供 VPS 侧操作细节。适用 Debian 12、固定账号 `claude` 和 `/home/claude`。先固定服务器主机密钥并验证管理 SSH 登录。可以使用原密码或已有管理密钥；已有 Claude Code 和订阅登录时可复用。

使用[部署向导](deploy.md#使用向导)时，先做第 1 节、第 2 节的账号和出口准备、第 4 节的 SSH 授权。CLI 安装、桥接脚本、回连登记、Hook 和所选偏好交给向导，账号登录由本人完成。手动安装按下文逐项进行。

## 1. 系统与网络前提

需要可用的 root SSH 入口、TUN 设备、FUSE 和 Claude Code 所需的出站连接。`cvm` 和远端分发器不会从普通 SSH 用户自动提权。加入与 Mac 相同的 tailnet，记录两端 Tailscale IPv4。安装参照 [Tailscale Linux 文档](https://tailscale.com/docs/install/linux)。

新建 VPS 使用 x86_64 或 ARM64、至少 4 GB 内存；先检查根分区及 `/home/claude` 所在分区的剩余空间，给 CLI 版本文件、会话日志和安装备份留余量。项目源码和构建依赖留在 Mac，但 VPS 仍会增长这些运行数据。历史 2 GiB 环境只代表轻负载样本。[官方系统要求](https://code.claude.com/docs/en/setup#system-requirements)

```bash
uname -m
free -h
df -h / /home
test -c /dev/net/tun && test -c /dev/fuse
```

选 VPS 时确认普通账号能使用 [Linux 用户与挂载命名空间](https://man7.org/linux/man-pages/man7/mount_namespaces.7.html) 和 FUSE。启动器在私有命名空间里只映射本轮项目，UID/GID 保持不变。系统或服务商禁止创建命名空间时启动会停止，不要为此放宽整机安全策略。`test -c /dev/fuse` 应退出 0；装了 `sshfs` 和 `fuse3` 并不代表设备可用。设备存在后，还需用 `claude` 用户实际挂载临时项目，见 [首次验收](operations.md#首次验收)。

新加入 tailnet 的 VPS 可按下面的设置启用连接：

```bash
tailscale up --accept-dns=false --accept-routes=false
tailscale status
tailscale ip -4
```

本链路不需要出口节点或子网路由。已有 Tailscale 连接时，先核对是否能满足 [本项目的端口要求](#6-本项目所需的端口)，不改动其他连接。

安装本链路需要的程序，不做全系统升级：

```bash
apt-get update
apt-get install --no-install-recommends python3 openssh-client git ripgrep curl ca-certificates locales iproute2 sshfs fuse3 mosh
```

### 检查项目隔离和退出监听

先准备好双向 SSH，再从 Mac 仓库运行 `scripts/cvm setup --dry-run`。已有部署准备升级时用 `scripts/cvm upgrade --dry-run`。检查由 VPS 普通账号 `claude` 执行。

| 检查 | 如何判断 | 不通过时 |
| --- | --- | --- |
| FUSE | 用读写方式打开并关闭 `/dev/fuse`，核对设备类型 | 检查 VPS 是否提供设备，普通账号是否有使用权限。无法打开会停止安装。 |
| 目录隔离 | 在账号主目录新建两个临时项目。子进程调用待安装启动器的隔离代码，只能在项目列表里看到自己的目录，并且能读写样本。父进程核对写入结果和另一目录，随后删除样本。 | 检查服务商是否允许普通账号使用用户和挂载命名空间，以及主目录能否写入。隔离失败会停止安装。 |
| 退出监听 | 以普通用户调用 `os.pidfd_open` 并用 `signal.pidfd_send_signal(fd, 0)` 检查权限，随后关闭句柄 | v1.8.1 在安装或升级 VPS 前停止，基础体检报错。核对发行版 Python、内核及宿主限制。 |

预检只在子进程中临时挂载测试目录，不挂载 Mac 项目，不更改系统策略。v1.8.1 的窗口监听通过现有 Tailscale 和 SSH 回连，不需要开放新端口。每个项目窗口额外保持一条非复用 SSH 连接。深检再用临时进程实测发信号、私有挂载视图内的子进程清理和 SSHFS 自动卸载。

### 检查 SSHFS 链接保护

在 VPS 运行以下命令。最后一条应输出 `-o contain_symlinks` 选项。

```bash
dpkg-query -W sshfs
/usr/bin/sshfs -h 2>&1 | grep -E '^[[:space:]]*-o[[:space:]]+contain_symlinks([[:space:]]|$)'
```

Debian 12 的 [`3.7.3-1.2~deb12u1`](https://security-tracker.debian.org/tracker/CVE-2026-47187) 已包含此修复。只看 `sshfs --version` 中的 `3.7.3` 无法区分软件包修订版。若缺少该选项，先从 Debian 更新源更新 `sshfs` 并重新核对。向导预检会停止，启动器也不会去掉选项重试。

挂载使用 `-o contain_symlinks`。VPS 上的 `readlink` 应拒绝绝对目标和包含独立 `..` 路径段的目标，返回 `EPERM`。依赖目录中如有这两类链接，优先在 Mac 沙箱内运行项目命令，或让生成工具使用不含 `..` 的相对目标。升级后用 [深检](operations.md#隐私隔离检查) 验证实际挂载。

### 配置 Claude 出口的时区与语言

**这是本项目的部署前置要求：环境检查通过后，才能安装和登录 Claude Code。** 先确认访问 Anthropic 时实际使用的公网出口 IP 及所在地区，确定对应的 IANA 时区和当地语言的 UTF-8 locale，再配置服务器。不能只按服务器购买地区或 Mac 所在地区填写。服务可用地区以官方列表为准。[Claude 支持地区](https://support.claude.com/en/articles/8461763-where-can-i-access-claude)

有出站代理或按域名分流时，通过实际代理配置和路由日志核对 Anthropic 域名的出口；单独访问 IP 查询站不一定经过同一路由。IPv4、IPv6 都可能承载请求时分别核对。出口地区不明确或两条路径不一致时，先处理网络条件，再继续。出口信息只记在自己的部署记录中，不提交到仓库。

以**已核实的美国洛杉矶出口**为例，时区用 `America/Los_Angeles`，locale 用 `en_US.UTF-8`。其他地区替换为自己的值，不直接照抄。时间要求是时区正确且时钟同步，不是手动拨快或拨慢系统时钟。

以 root 先备份 `/etc/localtime`、`/etc/timezone`、`/etc/default/locale` 和 `/etc/locale.gen` 中实际存在的文件，保留符号链接。然后在 `/etc/locale.gen` 启用 `en_US.UTF-8 UTF-8`，执行：

```bash
timedatectl set-timezone America/Los_Angeles
locale-gen
update-locale --reset LANG=en_US.UTF-8 LANGUAGE=en_US:en
timedatectl status
timedatectl show -p Timezone -p NTPSynchronized
locale -a
```

`--reset` 清除系统 locale 文件里旧的分类覆盖值，避免只改 `LANG` 后仍有其他语言生效；使用前须已备份并确认这台服务器的语言调整范围。[Debian update-locale](https://manpages.debian.org/bookworm/locales/update-locale.8.en.html)

本例应看到 `Timezone=America/Los_Angeles`、`NTPSynchronized=yes`，且 `locale -a` 包含 `en_US.utf8`。若时钟未同步，先检查已有的 timesyncd、chrony 等同步服务；使用 systemd 管理的时间同步服务时可运行 `timedatectl set-ntp true` 后再检查。全新 Debian 没有同步服务时，可安装并启用 `systemd-timesyncd`；已有其他同步服务时修复现有服务，不同时安装替代服务。没有同步成功就不继续安装 CLI。

完成后重新连接 VPS。SSH/Mosh 可以传递 Mac 的语言变量，不能只凭系统默认值判断 Claude 实际环境；下一节要在 `claude` 账号中再检查，并为 CLI 固定会话环境。

## 2. 普通账号与官方订阅登录

**全新服务器、账号尚不存在时**，以 root 执行：

```bash
useradd --create-home --user-group --shell /bin/bash claude
chmod 700 /home/claude
```

新装时给 `claude` 单独配置[日常 SSH 公钥](setup-mac.md#日常-ssh-入口)，确认可以通过 Tailscale 直接登录。管理 SSH 仍用于安装与维护。

以 root 切到实际运行 CLI 的账号；以下准备操作在该账号的 shell 中进行，仍未安装 CLI：

```bash
runuser -l claude
```

沿用上面的洛杉矶示例，在安装 shell 中明确设置并验证；其他地区同时替换这组值：

```bash
export TZ=America/Los_Angeles
export LANG=en_US.UTF-8
export LC_ALL=en_US.UTF-8
export LANGUAGE=en_US:en
date '+%F %T %Z %z'
locale
locale charmap
```

要求时间和时区偏移符合出口地区（夏令时按实际日期判断）、`LANG` 与各 `LC_*` 分类采用所选 locale、字符集为 `UTF-8`，且没有 locale 警告。在这个普通用户环境下再次核对实际出口。代理若只写在 root 或交互 shell 配置中，不会自动成为远端分发器的环境；所需代理设置按 [官方网络配置](https://code.claude.com/docs/en/network-config) 为安装 shell 和 CLI 分别落实，保留现有网络方案。

### 固定 Claude 会话环境

在安装和首次登录前，为当前 VPS 的 `claude` 用户准备 `~/.claude/settings.json`。先运行 `install -d -m 700 ~/.claude`；文件已有时先校验 JSON 并备份，然后只合并以下 `env` 键，保留模型、权限、Hook 和其他环境变量。文件不存在时才创建以下 JSON：

```json
{
  "env": {
    "TZ": "America/Los_Angeles",
    "LANG": "en_US.UTF-8",
    "LC_ALL": "en_US.UTF-8",
    "LANGUAGE": "en_US:en"
  }
}
```

这组值必须与前面已核实的服务器环境一致，属于部署配置，不是可选的模型偏好。CLI 的用户 `env` 设置会覆盖终端传入的同名变量；`LC_ALL` 统一 locale 分类，`LANGUAGE` 避免保留客户端的翻译语言。这样 SSH、Mosh 可以继续使用 Mac 自己的语言，而 CLI 按 VPS 的部署环境运行。[官方 env 设置及优先级](https://code.claude.com/docs/en/settings-reference#env)

部署后，`scripts/cvm status` 和 `scripts/cvm doctor` 会复查 `timedatectl`、`/etc/default/locale` 和 `locale charmap`，再逐项核对 `claude` 用户设置中的 `TZ`、`LANG`、`LC_ALL`、`LANGUAGE`。检查只返回核对过的环境字段，不会自动修改设置。项目或管理策略仍可能影响会话，请按[运行环境验收](operations.md#运行环境验收)核对生效值。

```bash
chmod 600 ~/.claude/settings.json
/usr/bin/python3 -m json.tool ~/.claude/settings.json >/dev/null
```

还需核对项目、项目本地、受管设置和 `--settings` 是否覆盖了这四个环境变量；存在冲突时按真实生效来源修正，不能只验证用户文件。出口变化后，应同时重新核对系统设置和 CLI 的这四个值，再新开会话验收。

`mac-project exec` 在 Claude 项目会话里每次从上述用户文件读取这四项，忽略 SSH 传入及项目设置里的同名值。不要在项目中再定义一套环境。字段缺失、格式不符或 Mac 不支持对应的时区或语言时，相关命令会停止。运行 `scripts/cvm doctor --deep` 核对实际回连结果，详见[运行环境验收](operations.md#运行环境验收)。

### 安装和登录

**只有实际出口、服务器时区、语言、时钟同步，以及当前安装 shell 和 CLI 环境设置全部确认后，才执行：**

```bash
curl -fsSL https://claude.ai/install.sh | bash
~/.local/bin/claude --version
~/.local/bin/claude
```

按 CLI 提示完成官方登录。用 `/exit` 退出 CLI，再用 `~/.local/bin/claude auth status` 确认登录。用 `~/.local/bin/claude --version` 检查版本，当前桥接要求至少 2.1.314。随后退出该用户 shell 返回 root。无需 root 先登录，也不需要 npm、第三方 SDK 或 API 中转。[官方安装与认证说明](https://code.claude.com/docs/en/setup)

**已有环境**：复用 claude 用户及其原生 CLI、订阅登录。不要执行 useradd，不调用 logout，不把凭据复制到 Mac 或仓库。不使用原部署的 root→普通用户迁移脚本作为新安装器；需要迁移时另行核对会话、路径和凭据归属。

已有 CLI 的机器同样需要完成上面的环境检查与按键合并，再新开会话；不为满足准备顺序重装 CLI。后续通过 SSH 和 Mosh 分别完成 [运行环境验收](operations.md#运行环境验收)。

## 3. 安装部署源

推荐在 Mac 的本仓库目录用 `scripts/cvm` 安装。它经 `launcher.json` 指定的管理入口以 root 写入桥接脚本，替换前备份到 VPS 的 `/var/lib/claude-vps-mac/backups/`，并在同目录的 `manifest.json` 记录所装的提交。需要先完成 [Mac 管理入口](setup-mac.md#3-mac-到-vps-的管理入口) 和 [启动器配置](setup-mac.md#4-准备启动器配置)，暂不需要安装本地启动器。

分步安装请先完成[第 4 节的受限密钥与手动登记](#4-vps-到-mac-的-ssh)，再执行本节的安装。已有状态目录使用其他名称时，先按[状态目录升级步骤](operations.md#已有部署的状态目录)建立链接，再安装 VPS 脚本，以保留现有登记和会话路径。

```bash
scripts/cvm install vps --dry-run
scripts/cvm install vps
```

dry run 逐个列出状态：new、same、update，以及 modified（cvm 安装后被改过）和 unmanaged（不是 cvm 装的，例如已有部署）。后两种核对后加 `--adopt` 才会替换。源文件有未提交的修改时 cvm 拒绝安装，线上因此总能对应到一个提交。

不使用 cvm 时，把本仓库放在 VPS 的 `/opt/claude-vps-mac` 手动安装。先为目标文件留备份；已有部署不要直接覆盖未经核对的文件。分步安装请先完成[第 4 节的受限密钥与手动登记](#4-vps-到-mac-的-ssh)，再执行本节的安装。已有状态目录使用其他名称时，先按[状态目录升级步骤](operations.md#已有部署的状态目录)建立链接，再执行安装。

```bash
cd /opt/claude-vps-mac
install -d -m 700 /root/.local/bin
install -d -o claude -g claude -m 700 /home/claude/.local/bin /home/claude/.claude/hooks /home/claude/claude-vps-mac \
    /home/claude/.local/libexec /home/claude/.local/libexec/claude-mac
install -m 755 scripts/vps/claude-mac-root.sh /root/.local/bin/claude-mac
install -m 755 scripts/vps/mac-project.py /usr/local/bin/mac-project
install -o claude -g claude -m 700 scripts/vps/claude-mac.py /home/claude/.local/bin/claude-mac
install -o claude -g claude -m 700 scripts/vps/mac-run.py /home/claude/.local/bin/mac-run
install -o claude -g claude -m 700 scripts/vps/route-bash-hook.py /home/claude/.claude/hooks/route-bash-to-mac.py
install -o claude -g claude -m 700 scripts/vps/claude-statusline-zh.py /home/claude/.claude/statusline-zh.py
install -o claude -g claude -m 700 scripts/vps/mac-git.py /home/claude/.local/libexec/claude-mac/git
install -o claude -g claude -m 700 scripts/vps/mac-rg.py /home/claude/.local/libexec/claude-mac/rg
```

claude-mac 只在 Mac 项目会话把 `~/.local/libexec/claude-mac` 放到 PATH 最前，CLI 自身的 git 调用随之在 Mac 执行。缺少该文件时 CLI 回到 VPS git，经挂载执行，查询大型仓库会变慢。项目启动器关闭自动 Git 快照，仍保留内部 Git 路由。

同一目录的 rg 包装负责 Glob/Grep，启动器仅在 Mac 项目会话设置 `USE_BUILTIN_RIPGREP=0`。Mac 的受限工具路径需已有 rg，VPS 的 `/usr/bin/rg` 负责本机配置、插件等目录的搜索；保留两端正常配置和真实权限。

不覆盖 `/home/claude/.local/bin/claude`：它必须继续指向官方 CLI。

## 4. VPS 到 Mac 的 SSH

本节先配置第一台 Mac。已有 `mac-project` 时，按[接入第二台 Mac](deploy.md#接入第二台-mac)新增 `mac-project-2`，保留原配置。第三台起按[多机接入](deploy.md#接入更多-mac)准备独立的别名、密钥和主机公钥记录。请从对应 Mac 经 Tailscale 登录 VPS 的 `claude` 账号执行 `mac-project check`。不带原始 SSH 来源的本地控制台或登录式 `runuser -l` 无法自动选择设备。

以 `claude` 用户生成独立访问密钥，私钥只留 VPS。若已存在本项目的密钥，直接读取其公钥，不重新生成：

```bash
runuser -l claude
mkdir -p ~/.ssh
chmod 700 ~/.ssh
ssh-keygen -t ed25519 -f ~/.ssh/claude_mac_ed25519 -N '' -C claude-vps-to-mac
cat ~/.ssh/claude_mac_ed25519.pub
```

只把公钥加入 Mac，见 [授权 VPS 公钥](setup-mac.md#2-授权-vps-公钥)。

1. 依据 `examples/vps-ssh.config` 合并当前用户 `~/.ssh/config`，替换 Mac 用户名和 Tailscale IP，保留其他 Host 块。必须填写[启动 claude 的 Mac 账号](setup-mac.md#动态目录沙箱)，核对 `ssh -F ~/.ssh/config -G mac-project` 的 `forwardagent` 为 `no`，包括 SSHFS 使用的连接。
2. 在 **Mac 本机**读取 `/etc/ssh/ssh_host_ed25519_key.pub`，通过已验证管理路径核对后，在 VPS `~/.ssh/claude_mac_known_hosts` 写入一行：

   ```text
   claude-mac-project ssh-ed25519 __VERIFIED_MAC_PUBLIC_HOST_KEY__
   ```

3. **向导安装** 到这里先设置 SSH 文件权限，运行 `ssh -F ~/.ssh/config -G mac-project` 核对目标，然后返回 Mac 运行向导。它会验证实际回连，并在确认后为首次部署创建登记文件。以下手动登记和安装后的检查可跳过。

   ```bash
   chmod 600 ~/.ssh/config ~/.ssh/claude_mac_known_hosts ~/.ssh/claude_mac_ed25519
   ssh -F ~/.ssh/config -G mac-project | grep -E '^(hostname|user|port|hostkeyalias|stricthostkeychecking) '
   ```

   **手动安装** 全新部署先在当前 `claude` 用户 shell 创建登记目录，再依据 `examples/mac-connection.json` 创建其中的 JSON；模板从 Mac 仓库读取，不假设 VPS 已克隆仓库。已有状态目录先按 [状态目录升级步骤](operations.md#已有部署的状态目录) 核对，不覆盖已有登记。

   ```bash
   mkdir -p ~/claude-vps-mac
   chmod 700 ~/claude-vps-mac
   ```

   把模板中的 Mac 用户名、用户 home 和 Tailscale IP 换成实际值后保存为 `~/claude-vps-mac/mac-connection.json`。实际 SSH 目标由前面的 `~/.ssh/config` 决定，登记内容应与之保持一致。
4. config、known_hosts、登记 JSON 和私钥均设为 600，所属用户 claude；登记 JSON 不包含密钥。

   ```bash
   chmod 600 ~/.ssh/config ~/.ssh/claude_mac_known_hosts ~/.ssh/claude_mac_ed25519 \
       ~/claude-vps-mac/mac-connection.json
   /usr/bin/python3 -m json.tool ~/claude-vps-mac/mac-connection.json >/dev/null
   ```

安装好 VPS 脚本后，在 VPS 普通账号核对 SSH 参数。

```bash
ssh -F ~/.ssh/config -G mac-project | grep -E '^(hostname|user|port|hostkeyalias|stricthostkeychecking) '
```

VPS 上的项目回连统一使用 [`ssh -F ~/.ssh/config`](https://man.openbsd.org/ssh.1#F)，包括配置核对、项目命令和 SSHFS。这个文件应属于回连发起用户，建议权限 `0600`。程序拒绝组或其他用户可写的文件。回连不再自动读取系统 `/etc/ssh/ssh_config`，若依赖其中的站点设置，切换前核对项目 Host 块。

在[用户命名空间](https://man7.org/linux/man-pages/man7/user_namespaces.7.html)里，系统文件的 root 属主可能显示为 nobody，触发 [OpenSSH 对 Include 文件的属主检查](https://github.com/openssh/openssh-portable/blob/V_9_2_P1/readconf.c#L2152-L2160)。用户配置里显式写的 `Include` 仍会生效。如遇 `Bad owner or permissions`，核对被引用的文件和所属账号，保留权限检查。用 [深检](deploy.md#后续维护)验证隔离后的回连，不要修改系统 SSH 文件来制造测试条件。

登记 JSON 的 `transport` 填 `tailscale`，`tailscale_ip` 和 `user` 与 SSH 生效配置的 `hostname`、`user` 一致，`home` 填该账号的实际主目录。需要显式的 `HostKeyAlias` 和 `StrictHostKeyChecking yes`。在 Mac 运行 `scripts/cvm doctor` 验证 Darwin、启动账号及临时授权。换机或变更登记前退出相关会话并核实主机公钥，旧挂载不应继续使用。

会话外的 VPS 终端没有启动器授权，直接运行 `mac-project check`、`mac-project exec` 或普通 SFTP 应被拒绝。`cvm` 在回连检查期间临时授权，核对项目摘要 `scope` 和设备身份 `peer`。在 Claude 项目会话里 `mac-project check` 成功时只打印 `OK`。不要复制或手填授权值。

## 5. CLI 设置与全局规则

以 VPS 的 `claude` 用户备份 `~/.claude/settings.json`，按键合并 [`examples/claude-settings.json`](../examples/claude-settings.json) 中的两项 Hook。文件由 `claude` 用户持有，权限设为 600。保留环境变量、已有 Hook 和其他个人设置，避免重复注册。[官方 hooks 格式](https://code.claude.com/docs/en/hooks)

**在 Mac 会话中维护 VPS 的 Harness**　Claude Code 运行在 VPS。要修改账号级规则，请明确指定 VPS 上的 `/home/claude/.claude/CLAUDE.md`。项目内的 `CLAUDE.md` 属于 Mac 项目，作用范围不同。多台 Mac 共用 VPS 账号时，修改用户级规则会影响所有设备后续的会话。

启动器不再注入 `permissions.blockReadsOutsideWorkingDirectories` 和 `permissions.blockWritesOutsideWorkingDirectories`。向导也不会将它们写进 `~/.claude/settings.json`。原生文件工具遵循 Claude Code 权限模式、项目规则、受管策略及系统权限。修改 `~/.claude/` 下的文件仍可能需要确认。[官方文件权限说明](https://code.claude.com/docs/en/permissions#block-file-tool-reads-and-writes-outside-the-working-directories) · [受保护路径](https://code.claude.com/docs/en/permission-modes#protected-paths)

**确认访问范围**　撤销这两个限制后，VPS 原生工具也可能接触同一账号可读的其他文件，包括 SSH 凭据、历史记录和其他项目的配置。免确认模式下风险更高。仅在可信项目中使用，验收不要读取真实凭据。Mac 端仍按启动目录授权，SSHFS 链接保护、命令沙箱和不同项目的挂载隔离保持不变。

已有的一个 [`--settings`](https://code.claude.com/docs/en/cli-reference) 参数会在路由检查后原样传入。普通文件最大 2 MiB，请勿在命令行写入秘密。Mac 项目入口仍拒绝多个 `--settings`、`--add-dir` 和非空的 `permissions.additionalDirectories`。维护 VPS 规则无需把 `~/.claude` 添加为工作目录。

**旧版迁移**　共享 VPS 只需核对一次。`setup` 会提醒已有用户级开关，`install` 和 `upgrade` 不会自动删除或覆盖个人设置。

1. 退出旧会话，备份 VPS 普通用户的 `~/.claude/settings.json`，与旧版安装前的备份比较。按[升级步骤](operations.md#升级部署)更新两端组件。
2. 只移除确认由旧版加入的上述两个键，原先已有的按原值恢复。保留 `permissions.defaultMode`、`allow`、`deny` 和其他个人设置。若这些限制是个人或管理员要求的，保留原策略。用户设置中任一键仍为 `true` 时，深检会报告具体键并判失败。
3. 在 Mac 运行 `scripts/cvm doctor --deep`，再重开会话，按[首次验收](operations.md#首次验收)用临时规则文件验证。若仍受限，用 `/permissions` 查看规则，核对项目设置、受管策略和手动传入的参数。不要用额外的 `false` 覆盖管理策略。[官方配置参考](https://code.claude.com/docs/en/settings-reference#permissions-blockwritesoutsideworkingdirectories)

**回退**　退出会话，按备份恢复这两个键的原值，原来缺失的键保持缺失。恢复匹配版本的桥接后重新启动 CLI。

从 v1.3.0 起，项目**内部**的[指定凭据文件](setup-mac.md#凭据文件)另由 Mac 入口限制访问。已有的 `PreToolUse` 和 `PostToolUse` 注册保持不变。从更早版本升级，先逐台更新 Mac 入口，再一起更新 VPS 的 `mac-project`、`mac-run`、`rg` 包装和路由脚本。不要为新版搜索报错而回退到不受限的命令通道。

**升级到 v1.5.0**　先[逐台更新 Mac 的受限入口和输出过滤文件](operations.md#v150-mac-回传脱敏)，再更新共享 VPS 的 `mac-project` 和路由脚本。保留现有 Hook 注册、启动提示和权限模式。新版 `mac-project` 要求 Mac 侧过滤器可用，缺失时停止项目命令。Mac 在 SSH 回传前处理两路输出，VPS 的返回 Hook 只处理 SSH 提示中的路径和会话授权值。升级后通过 `scripts/cvm doctor --deep` 核对合并报错、图形 Git 提交头、彩色和多行日志、`diff` 正文，以及残缺日志后的完整记录。原生 Read 仍通过挂载读取原文，勿用真实凭据验收。不要把 Mac 的 PATH、项目密钥或 `.env` 复制到 VPS。

**v1.1.x 的两项 Hook**　先安装同版脚本。`PreToolUse` 匹配 `Bash|Monitor` 并设置 `"onFailure": "block"`。`PostToolUse` 只匹配 `Bash`，超时 10 秒，不加 `onFailure`。两项均保持同步、无条件执行，按[官方直接执行格式](https://code.claude.com/docs/en/hooks#exec-form-and-shell-form)使用以下两个字段，完整配置见上方模板。旧版 v1.0.0 不支持这套注册。

```json
{
  "command": "/usr/bin/python3",
  "args": ["-I", "-S", "/home/claude/.claude/hooks/route-bash-to-mac.py"]
}
```

**提交时间**　[这里配置的 `env.TZ`](#固定-claude-会话环境)影响命令环境和新提交的默认时间。v1.5.0 的 Mac 过滤器将可识别的 Git 日期统一换算到 UTC 显示，不读取设备时区，不改提交记录。保留现有设置即可，升级后按[隐私隔离检查](operations.md#隐私隔离检查)复验。

**Git 快照**　`claude-mac` 只给 Mac 项目会话设置 `CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS=1`。它优先于 `includeGitInstructions`，同时关闭自动 Git 快照和内置提交、PR 工作流提示。[官方说明](https://code.claude.com/docs/en/env-vars) · [其余自动上下文](operations.md#自动注入的上下文)

无需写入全局设置或修改 Git 身份。用户、项目、受管设置或 `--settings` 的 `env` 若显式把该变量设为其他值，项目入口会提示冲突并停止。核对报错指向的配置来源，保留其他个人设置。

**旧版升级**　先退出会话并备份设置。从 v1.1.0 起，`scripts/cvm setup` 可迁移旧的单行命令，发现重复或冲突会停止。手工迁移时只替换本项目原有的命令，缺少返回 Hook 时补齐。每个事件只保留一条本项目注册。旧的 `Bash` 路由需单独移到 `Bash|Monitor` 组，其他个人 Hook 仍匹配原范围。只更新脚本可以继续识别原有单行命令，仍经 shell 启动。回退时先恢复与目标版本匹配的注册。

Claude Code 2.1.314 起，单独匹配 `Bash` 时，Monitor 的后台命令不会采用 Hook 的改写。Mac 项目启动要求 CLI 至少为 2.1.314，且已注册 `Bash|Monitor`。Monitor 使用 `ws` 的 WebSocket 监听由 CLI 原样处理。[官方 Monitor 匹配规则](https://code.claude.com/docs/en/hooks#match-monitor-commands) · [WebSocket 输入](https://code.claude.com/docs/en/tools-reference#websocket-source)

以 VPS 的 `claude` 用户运行下列命令检查注册。

```bash
~/.local/bin/claude-mac --check-routing
```

输出应同时包含 `Bash|Monitor`、`onFailure=block` 和 `Bash PostToolUse 已注册`。普通项目启动时未确认返回 Hook 会显示警告，`--check-routing` 和 `doctor` 会报错。自检会模拟 Bash 和 Monitor 分别向 Hook 输入 `uname -s`，只检查改写结果，不执行改写出的命令。根据[官方故障处理说明](https://code.claude.com/docs/en/hooks#block-the-action-when-a-hook-fails)，已加载的 Hook 无法启动、异常退出或超时时，CLI 会阻止工具调用。该保护只针对调用前的路由，无法保证返回脱敏。若 Hook 被禁用或未加载，该字段不能提供保护。项目入口不支持 [`--bare`、`--safe-mode`、排除 `user` 的 `--setting-sources`](https://code.claude.com/docs/en/cli-reference) 或禁用 Hook 的设置。检查项目和受管策略，按[首次验收](operations.md#首次验收)验证真实 Bash 运行位置。

**普通确认**　路由 Hook 按 Claude Code 传来的 `permission_mode` 决定是否请求确认。普通模式下改写命令后返回 `ask`，检查提示里的 `mac-run` 和实际参数再决定是否执行。缺少模式或模式未知也请求确认。在无人应答的非交互调用中，命令可能被拒绝。`#vps` 等无需改写的调用仍由 CLI 处理。参见[官方 PreToolUse 决策说明](https://code.claude.com/docs/en/hooks#pretooluse-decision-control)。

**自动批准（可选，风险高）**　仅当当前模式是 `bypassPermissions`，Hook 才对成功改写的命令返回 `allow`。无法正确路由时仍拒绝。此设置已从通用偏好移到[独立模板](../examples/claude-auto-approve.json)，默认不选。若用户设置里已有 `permissions.defaultMode`，升级和不勾选都不会重置它。需要恢复普通确认时核对并单独调整该键，也可在 Mac 用 `claude-ssh --permission-mode default` 试用。生效范围还受 CLI 参数和管理策略影响，验收时核对当前模式。

[`examples/claude-preferences.json`](../examples/claude-preferences.json) 是可选偏好示例。手动合并时只选需要的键，保留已有 `env`、模型、权限和插件设置。

- **模型与推理等级**　`model` 使用 `opus` 别名，具体版本取决于账号及 CLI。`modelSettings` 按版本举例，Opus 5.6 为 `medium`，Opus 5.5 和 Sonnet 5.5 为 `xhigh`。使用 Opus 5.6 需要 Claude Code 2.1.354 或更高版本。向导不写入这两项，升级桥接也无需切换模型。[官方模型配置](https://code.claude.com/docs/en/model-config)
- **压缩窗口与缓存**　示例使用 `272000` 自动压缩窗口、主会话 `1h` 缓存设置。为了兼容较早版本，示例使用完整 token 数。Claude Code 2.1.304 起可以写 `272k` 或 `1M`。压缩窗口的下限为 100,000，最高不超过模型上下文。用 `/autocompact` 核对会话实际设置。[官方窗口规则](https://code.claude.com/docs/en/model-config#set-the-auto-compact-window) · [环境变量](https://code.claude.com/docs/en/env-vars)

遥测字段为原部署选择；不使用 `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` 总开关。遥测关闭可能影响部分远程功能开关，应按实际版本验证。

无需写入全局规则即可使用项目路由。[项目约定示例](../examples/CLAUDE.md)可按需选用。已有 `~/.claude/CLAUDE.md` 可能包含旧的设备和网络说明，升级不会替你删改。技能按需要单独安装到 `~/.claude/skills`，本仓库不打包第三方技能。项目 AGENTS.md/CLAUDE.md 的加载行为取决于 CLI 配置。

## 6. 本项目所需的端口

| 用途 | 方向 | 端口 |
| --- | --- | --- |
| 管理与 SSH 对话 | Mac → VPS，经 Tailscale | TCP 22，或 VPS 实际 SSH 端口 |
| 项目文件和命令 | VPS → Mac，经 Tailscale | TCP 22 |
| Mosh 对话（可选） | Mac → VPS，经 Tailscale | UDP 60001–60004 |
| Tailscale 直连（按需要） | 到 VPS 的公网 UDP | UDP 41641 |

在自己管理的主机防火墙和 tailnet 访问规则中，按表放行所需方向。Mosh 端口仅向 Mac 的 Tailscale 地址开放。项目对话不回退公网 SSH。已有的管理入口和防火墙由机主维护。

## 7. 可选中文状态栏

`scripts/cvm install vps` 管理状态栏脚本的安装、更新和备份。脚本由 VPS 的 `claude` 用户运行，仅使用系统 Python 3 标准库。Mac 通过原有终端入口显示双行状态栏和三条进度条。建议使用支持 24 位真彩色的深色终端。已按示例启用的用户升级脚本即可，无需重写设置。

需要启用时，以 `claude` 用户先验证并备份现有 `~/.claude/settings.json`。将 [状态栏示例](../examples/claude-statusline.json) 中的 `statusLine` 合并到顶层，保留其他键、文件属主和权限。已有 `statusLine` 时，先保存原值，确认要替换再更新该键。

保存后用 `/usr/bin/python3 -m json.tool ~/.claude/settings.json >/dev/null` 校验 JSON，再按 [状态栏验收与回退](operations.md#中文状态栏) 检查。示例设置空闲时每 10 秒刷新。上下文、缓存和额度以当前会话数据和实际设置为准。[Claude Code 状态栏文档](https://code.claude.com/docs/en/statusline)
