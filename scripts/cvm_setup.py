"""Interactive setup on the Mac. Keep admin SSH and Claude sign-in under the user's control."""
import argparse
import hashlib
import ipaddress
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import tempfile


def ask(label, default=False):
    while True:
        reply = input(label + (' [Y/n] ' if default else ' [y/N] ')).strip().lower()
        if reply in ('y', 'yes', 'n', 'no', ''):
            return reply in ('y', 'yes') if reply else default
        print('请回答 y 或 n。')


def ssh_target(alias, user):
    """Read effective alias settings locally. Do not accept a new host key."""
    if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]*', alias):
        raise ValueError('SSH 别名无效。')
    result = subprocess.run(['/usr/bin/ssh', '-G', '-T', '--', alias], stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, timeout=5)
    fields = {pair[0]: pair[1] for pair in (line.split(None, 1) for line in result.stdout.splitlines())
              if len(pair) == 2 and pair[0] in ('user', 'port', 'hostname', 'hostkeyalias', 'stricthostkeychecking')}
    if (result.returncode or fields.get('user') != user or not fields.get('hostname')
            or not fields.get('port') or fields.get('hostkeyalias', '').lower() in ('', 'none')
            or fields.get('stricthostkeychecking') not in ('yes', 'true')):
        raise ValueError('请为 %s 配置 User %s、HostName、HostKeyAlias 和 StrictHostKeyChecking yes。' % (alias, user))
    return fields['hostname'], fields['port'], fields['hostkeyalias']


def infer_launcher(admin, daily, interactive):
    target = ssh_target(admin, 'root')
    if ssh_target(daily, 'claude') != target:
        raise ValueError('管理与日常 SSH 的主机、端口或 HostKeyAlias 不一致，未连接。')
    address, _, host_key = target
    try:
        private = ipaddress.IPv4Address(address) in ipaddress.ip_network('100.64.0.0/10')
    except ValueError:
        private = False
    if not private:
        if not interactive:
            raise ValueError('SSH HostName 不是 Tailscale IPv4。请在终端运行向导，或先准备 launcher.json。')
        address = input('未识别到私网地址。请填写该 VPS 的 Tailscale IPv4  ').strip()
    # load_config validates both the inferred and manually supplied values before any connection.
    return {'ssh_alias': admin, 'session_ssh_alias': daily, 'tailscale_host': address, 'host_key_alias': host_key}


def local_check(launcher, interactive, auto=False):
    if sys.platform != 'darwin' or os.getuid() == 0:
        raise ValueError('请在持有项目的 Mac 上以日常登录账号运行。')
    result = subprocess.run(['/bin/zsh', '-lc', '/usr/bin/python3 --version && git --version && rg --version'],
                            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15)
    if result.returncode:
        raise ValueError('Mac 登录环境缺少 Python、Git 或 rg，请看 docs/setup-mac.md 第 1 节。')
    print('macOS 登录环境可运行 Python、Git 和 rg。')
    path = launcher.config_path()
    proposed = None
    if not os.path.lexists(path):
        if not interactive and not auto:
            raise ValueError('请先填写 %s 或在终端运行向导，见 docs/setup-mac.md 第 4 节。' % path)
        print('尚无 %s，先在内存中准备。SSH 别名和主机公钥须已配置。' % path)
        admin, daily = 'CLAUDE-VPS', 'CLAUDE-SESSION'
        if interactive:
            admin = input('管理 SSH 别名 [CLAUDE-VPS] ').strip() or admin
            daily = input('日常 SSH 别名 [CLAUDE-SESSION] ').strip() or daily
        if auto:
            proposed = infer_launcher(admin, daily, interactive)
        else:
            proposed = {'ssh_alias': admin, 'session_ssh_alias': daily,
                        'tailscale_host': input('VPS 的 Tailscale IPv4  ').strip(),
                        'host_key_alias': input('已核对的 HostKeyAlias  ').strip()}
    settings = launcher.load_config(proposed, include_mosh=True)
    config = settings[:3]
    if auto and proposed:
        print('使用已配置的 HostKeyAlias', config[2])
    level, route = launcher.route_status(config[1])
    print('%s  %s → %s  %s' % (level, config[0], config[1], route))
    level, detail = launcher.check_login(settings)
    if level == 'FAIL':
        raise ValueError(detail)
    print(level, detail)
    return settings, proposed


def save_launcher(path, proposed):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode='w') as handle:
        json.dump(proposed, handle, indent=2)
        handle.write('\n')
    try:
        os.link(handle.name, path)
    finally:
        os.unlink(handle.name)


def preferences(examples, interactive):
    template = json.loads((examples / 'claude-preferences.json').read_text())
    env = template['env']
    choices = {'env': {}}
    if not interactive or ask('启用 Python 中文状态栏？', True):
        choices.update(json.loads((examples / 'claude-statusline.json').read_text()))
    if not interactive or ask('按示例关闭可选遥测、错误报告和反馈？', True):
        choices['env'].update({k: v for k, v in env.items()
                               if k.startswith(('DISABLE_', 'OTEL_')) or k in
                               ('DO_NOT_TRACK', 'CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY')})
    if interactive:
        for key, label in [('CLAUDE_CODE_AUTO_COMPACT_WINDOW', '自动压缩窗口'),
                           ('CLAUDE_CODE_PROMPT_CACHE_TTL', '提示词缓存')]:
            if ask('采用示例%s %s？' % (label, env[key])):
                choices['env'][key] = env[key]
        if ask('额外在该 VPS 账号下默认跳过工具权限询问（bypassPermissions，风险高）？'):
            choices['permissions'] = json.loads((examples / 'claude-auto-approve.json').read_text())['permissions']
    return choices


def project_account(root, name):
    return runpy.run_path(str(root / 'scripts/mac/project_gate.py'))['preflight'](name), root


def setup_role(info):
    """Discovery is a hint. Before writing, the selected flow must prove the same registration."""
    role, count, alias = info['role'], info['registered'], info['alias']
    first = alias == 'mac-project'
    if (type(count) is not int or count < 0 or role not in ('new', 'join', 'primary', 'member')
            or not re.fullmatch(r'mac-project(?:-(?:[2-9]|[1-9][0-9]+))?', alias)
            or (role == 'new') != (count == 0) or first != (role in ('new', 'primary'))
            or not count and info['registration_hash'] is not None
            or count and not re.fullmatch('[0-9a-f]{64}', info['registration_hash'])):
        raise ValueError('无法确认本机登记状态，未写入。')
    action = {'new': '首次安装', 'join': '新增本机', 'primary': '核对已登记的首台 Mac',
              'member': '核对已登记的其他 Mac'}[role]
    print('VPS 已登记 %d 台 Mac，本次%s。请核对回连别名 %s。' % (count, action, alias))
    return role


def current_installation(status, plan):
    return (status['matches_repository'] is True and not status['pending']
            and bool(status.get('installed_at') and status.get('commit') and status['files'])
            and status['files'] == {item['path']: '正常' for item in plan['files']})


def wizard(root, launcher, vps, install, require_clean, doctor, deployment_snapshot, installation_plans,
           dry_run, mac_user, add_mac, auto=False):
    interactive = sys.stdin.isatty()
    if not interactive and not dry_run:
        raise ValueError('写入前需本人确认，请使用交互终端，自动检查可用 --dry-run。')
    print('[1/6] 检查 Mac 和管理入口')
    account, project = project_account(root, mac_user)
    print('回连使用本机启动账号，预检仅授权系统临时目录下新建的专用空目录。')
    settings, proposed = local_check(launcher, interactive, auto)
    if add_mac and not settings[4]:
        raise ValueError('新增 Mac 请先配置独立的 session_ssh_alias，见 docs/setup-mac.md。')
    config = settings[:3]
    revision = None if dry_run else require_clean(['scripts', 'examples'])
    request = {'address': config[1]}

    def recheck():
        if project_account(root, mac_user) != (account, project):
            raise ValueError('回连账号或项目目录已变化，请重新预检。')
        if require_clean(['scripts', 'examples']) != revision:
            raise ValueError('预览后仓库提交已变化，请核对已完成的步骤并重新预检。')
        if proposed is not None and os.path.lexists(launcher.config_path()):
            raise ValueError('预览后出现新的启动器配置，请重新预检。')
        if proposed is None and launcher.load_config(include_mosh=True) != settings:
            raise ValueError('启动器配置已变化，请重新预检。')

    def remote(action, **options):
        data = dict(request, action=action, **options)
        if action in ('inspect', 'prepare', 'add-mac'):
            data['launcher'] = (root / 'scripts/vps/claude-mac.py').read_text()
        response = vps(config, 'setup', data, capture=True)
        if response.returncode:
            if response.returncode == 255:
                reason = launcher.ssh_failure(response.returncode, response.stderr, config[1])
                raise ValueError(reason + '，请核对 docs/setup-mac.md 第 3、4 节。' + response.stderr.strip())
            raise ValueError(response.stderr.strip() or 'VPS 预检失败，请看 docs/setup-vps.md。')
        return json.loads(response.stdout)

    print('[2/6] 检查 VPS 与 Claude 出口环境')
    existing = False
    role = None
    if auto:
        discovery = remote('discovery')
        role = setup_role(discovery)
        add_mac = role == 'join'
        existing = role in ('primary', 'member')
        if not existing and not settings[4]:
            raise ValueError('新装或新增 Mac 须先配置独立的 session_ssh_alias。')
    facts = remote('inspect')
    if not isinstance(facts, dict) or not isinstance(facts.get('pidfd'), bool):
        raise ValueError('VPS 缺少退出监听检查结果，请重新预检。')
    print('普通账号打开 FUSE，SSHFS 支持链接保护，临时项目隔离读写通过。')
    if not facts['pidfd']:
        raise ValueError('VPS 无法打开 pidfd 或发送进程信号，无法回收窗口，未写入。')
    if auto and role != 'new' and not facts['installed']:
        raise ValueError('VPS 已有登记但未找到官方 CLI。请核对共享部署，未自动安装。')
    env = facts['env']
    print('Debian 12 %s，内存 %d MiB，/ 和 /home/claude 可用空间分别为 %d、%d MiB。' %
          (facts['arch'], facts['memory'], *facts['free']))
    # MemTotal excludes kernel reservations. Confirm the actual plan instead of guessing its size.
    if facts['memory'] < 4096:
        print('新装要求至少 4 GB。系统可见内存扣除了内核保留量，请核对服务商规格。')
        if not dry_run and not facts['installed'] and not ask('已确认 VPS 标称内存至少 4 GB？'):
            raise ValueError('请先核实内存规格，未写入。')
    print('时钟已同步，安装与会话环境', ' '.join(k + '=' + v for k, v in env.items()))
    if existing:
        print('本机已登记，沿用 VPS 出口设置。')
    elif dry_run:
        print('待人工核对 Anthropic 实际出口地区和磁盘余量，本次不会安装。')
    else:
        print('请根据 claude 账号访问 Anthropic 的实际路由核实出口 IP 和地区。未核实请直接回车退出。')
        if (input('该出口对应的 IANA 时区  ').strip() != env['TZ'] or
                input('对应的 UTF-8 locale  ').strip() != env['LANG']):
            raise ValueError('出口未确认或与系统环境不一致，未写入。请看 docs/setup-vps.md 第 1 节。')

    print('[3/6] 验证双向 SSH 和 Mac 账号')
    peer = {'transport': 'tailscale', 'user': account.pw_name, 'home': account.pw_dir,
            'tailscale_ip': facts['source_ip']}
    request.update(env=env, installed=facts['installed'], peer=peer,
                   bridge=(root / 'scripts/vps/mac-project.py').read_text())
    if add_mac:
        request['launcher_hash'] = hashlib.sha256((root / 'scripts/vps/claude-mac.py').read_bytes()).hexdigest()

    def verify_existing():
        if remote('environment') != env:
            raise ValueError('服务器环境已变化，请重新预检。')
        verified = remote('access', shared=False, expected_registration=discovery['registration_hash'])
        if not isinstance(verified, dict) or verified.get('ok') is not True:
            raise ValueError('无法确认登记或本机回连权限。请先核对 status。')

    if existing:
        verify_existing()
        print('已核对原有登记和 Mac 回连，不改 VPS。')
    else:
        request.update(remote('add-plan' if add_mac else 'peer'))
        if auto and (request['new_peer'] is not True or add_mac and
                     (request['alias'] != discovery['alias'] or
                      request['registration_hash'] != discovery['registration_hash'])):
            raise ValueError('本机登记或回连目标已变化，请重新预检。')
        change = '将备份并增加 ' + request.get('alias', 'Mac') + ' 到' if add_mac else '将创建'
        print('回连 Darwin 已核对 %s@%s %s，临时目录可读写，%s mac-connection.json。' %
              (peer['user'], peer['tailscale_ip'], peer['home'], change if request['new_peer'] else '沿用'))
    # Reuse the exact preview bytes. Installing the official CLI can take
    # minutes, during which even a clean checkout can change to another HEAD.
    plans = installation_plans()
    # Freeze both hosts before using status to choose what we intend to write.
    before = {} if dry_run else deployment_snapshot(config, plans)
    mac_ready = False
    if auto or add_mac:
        response = vps(config, 'status', plans['vps'], capture=True)
        if response.returncode:
            raise ValueError(response.stderr.strip() or '无法读取 VPS 安装记录。')
        status = json.loads(response.stdout)
        if role == 'new' and (status['commit'] or status['pending'] or status['files']):
            raise ValueError('VPS 已有桥接文件或安装记录但缺少登记。请先核对 status 和备份，未自动初始化。')
    if add_mac or existing:
        print('[4/6] 只预览本机安装，核对共享 VPS 版本')
        if not current_installation(status, plans['vps']):
            raise ValueError('请先核对 scripts/cvm status，在第一台 Mac 预览升级 scripts/cvm upgrade --dry-run。')
        if existing:
            manager = runpy.run_path(str(root / 'scripts/cvm_files.py'))
            local = manager['status'](plans['mac'])
            pending = local['pending']
            if ((pending and pending != 'install ' + plans['mac']['commit']) or
                    (local['commit'] and not local['matches_repository'])):
                raise ValueError('本机有未完成的操作或版本不同，请先核对 status 和 scripts/cvm upgrade --dry-run。')
            mac_ready = current_installation(local, plans['mac'])
            if mac_ready and proposed is None:
                print('本机已接入，两端脚本一致，无需重复安装。未写入，请用 scripts/cvm status 和 scripts/cvm doctor --deep 验收。')
                return 0
    else:
        print('[4/6] 预览官方 CLI 和两端桥接文件')
        plans['vps']['initial_registration'] = request['new_peer']
        print('沿用现有 CLI，正式执行时核对版本。' if facts['installed'] else
              '将用 claude 普通账号从 https://claude.ai/install.sh 安装官方 CLI。')
    print('桥接版本', plans['mac']['commit'])

    def install_bridge(target, preview):
        return install(target, dry_run=preview, adopt=False, config=config, snapshot=before.get(target),
                       prepared=plans[target], revision=revision)

    targets = ('mac',) if add_mac or existing else ('mac', 'vps')
    if mac_ready:
        targets = ()
    for target in targets:
        if install_bridge(target, True):
            raise ValueError('请先核对上面的文件冲突或连接问题。向导不接管已有文件，见 docs/deploy.md。')

    print('[5/6] 核对写入范围')
    print('Git、搜索加速随桥接启用。普通模式下改写的 Bash 命令需确认。未选的偏好保留现状。')
    customize = interactive and not (auto and dry_run)
    mosh_ready = bool(shutil.which('mosh')) and facts['mosh']
    if proposed is not None:
        proposed['mosh'] = mosh_ready and (not customize or ask('交互终端优先使用 Mosh？', True))
        print('将创建 %s，mosh=%s。' % (launcher.config_path(), proposed['mosh']))
    else:
        print('沿用已有 launcher.json。')
    if not mosh_ready:
        print('两端 Mosh 未配齐，请用 claude-ssh。')
    if existing:
        print('只补齐 Mac 端缺少的入口或连接配置，保留 VPS 上的登记、脚本和偏好。')
    elif add_mac:
        print('共用现有 Claude 登录、权限、偏好和额度。仅登记本机和安装本机入口。'
              '请先退出各台 Mac 的项目会话，所有设备要求 Tailscale 直连。')
    else:
        examples = root / 'examples'
        template = json.loads((examples / 'claude-settings.json').read_text())
        if auto and dry_run:
            print('首次预览采用示例默认选项。正式执行时可以逐项选择，写入前会重新显示完整计划。')
        choices = preferences(examples, customize)
        request.update(choices=choices, group=template['hooks']['PreToolUse'][0],
                       post=template['hooks']['PostToolUse'][0])
        plan = remote('plan')
        request['digest'] = plan['digest']
        print('VPS settings.json', '将按键合并并备份已有文件。' if plan['changed'] else '内容已符合。')
        print('保留 Mac 动态目录沙箱。VPS 原生文件工具沿用 Claude Code 权限，可能访问项目外的用户文件。')
        if plan.get('global_limits'):
            print('注意：VPS 用户设置仍启用工作目录外读写限制，可能影响维护 CLAUDE.md。请按 docs/setup-vps.md 第 5 节核对，向导不会删除。')
        print('项目会话关闭 Git 快照及内置提交和 PR 提示，保留实际提交身份。')
        print('合并时区语言、Bash|Monitor 路由和 Bash 返回脱敏 Hook。只迁移本项目的两条命令，改为直接执行 Python。所选偏好',
              json.dumps(choices, indent=2, ensure_ascii=False))
        if plan['bypass']:
            print('注意：合并后该账号默认启用 bypassPermissions，包括已有设置。')
    if dry_run:
        print('[6/6] 预览结束。未写入部署文件，未执行 CLI、登录或 doctor，实际验收待完成。')
        if auto:
            print('核对上述计划后，在终端运行 scripts/cvm setup --auto。')
        return 0
    print('请核实磁盘余量、退出已有会话。将执行上述计划及基础体检，不挂载 Mac 项目。')
    if input('输入 setup 确认执行，其他输入取消  ').strip() != 'setup':
        print('已取消，未写入。')
        return 1
    recheck()
    if deployment_snapshot(config, plans) != before:
        raise ValueError('确认期间部署文件或安装记录已变化，请重新预检。')
    print('开始执行。若中途停止，请先核对已完成步骤和备份，再重新预检。')
    recheck()
    if existing:
        verify_existing()
        configured = {'backup': None}
    elif add_mac:
        configured = remote('add-mac')
    else:
        prepared = remote('prepare')
        request['digest'] = prepared['digest']
        print('Claude Code', prepared['version'])
        if prepared['backup']:
            print('设置备份', prepared['backup'])
        recheck()
        if install_bridge('vps', False):
            raise ValueError('VPS 桥接安装未完成，请核对安装输出。')
        recheck()
        configured = remote('configure')
    if configured['backup']:
        print('登记备份' if add_mac else '设置备份', configured['backup'])
    recheck()
    if proposed is not None:
        save_launcher(launcher.config_path(), proposed)
        settings = launcher.load_config(proposed, include_mosh=True)
        proposed = None
        recheck()
    if 'mac' in targets and install_bridge('mac', False):
        raise ValueError('Mac 启动器安装未完成，请核对安装输出。')

    print('[6/6] 检查登录状态和运行环境')

    def logged_in():
        recheck()
        return remote('auth')['logged_in']

    if not logged_in():
        print('请另开 VPS 终端，以 claude 账号按 docs/setup-vps.md 第 2 节完成官方登录后退出。')
        if not ask('已完成登录，重新检查？') or not logged_in():
            raise ValueError('未确认 Claude 登录，部署文件已写入。登录后运行 scripts/cvm doctor。')
    recheck()
    if doctor():
        raise ValueError('体检未通过。请按 docs/operations.md 排查后重跑 scripts/cvm doctor。')
    print('基础体检通过。请核对 WARN，并按 docs/operations.md 在临时项目完成真实工具和出口验收。')
    return 0


def setup(argv, root, launcher_module, vps, install, require_clean, doctor, deployment_snapshot, installation_plans):
    parser = argparse.ArgumentParser(prog='scripts/cvm setup', description='从 Mac 引导安装 Claude 桥接，详见 docs/deploy.md。')
    parser.add_argument('--dry-run', action='store_true', help='检查双向 SSH，预览文件与设置，不安装或调用 Claude')
    parser.add_argument('--mac-user', help='核对当前 Mac 启动账号（默认自动识别）')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--auto', action='store_true', help='从 SSH 别名和 VPS 登记识别初装、接入或本机补装，写入仍需确认')
    modes.add_argument('--add-mac', action='store_true', help='接入另一台 Mac，保留共享 VPS 脚本与个人配置')
    args = parser.parse_args(argv)
    try:
        return wizard(root, launcher_module(), vps, install, require_clean, doctor, deployment_snapshot,
                      installation_plans, args.dry_run, args.mac_user, args.add_mac, args.auto)
    except (EOFError, KeyboardInterrupt):
        print('向导已中止。若已确认执行，请核对已完成步骤。', file=sys.stderr)
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
        print('setup 停止：%s' % error, file=sys.stderr)
    except subprocess.TimeoutExpired:
        print('setup 超时，请核对当前步骤和两端实际状态，再重新预检。', file=sys.stderr)
    return 1
