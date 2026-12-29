"""VPS half of cvm setup. Run in memory over management SSH; never return user settings."""
import copy
import fcntl
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import platform
import pwd
import re
import runpy
import shlex
import signal
import shutil
import stat
import subprocess
import sys
import tempfile

HOME = Path('/home/claude')
MOUNTINFO = Path('/proc/self/mountinfo')
SETTINGS = HOME / '.claude/settings.json'
REGISTRATION = HOME / 'claude-vps-mac/mac-connection.json'
CLI = HOME / '.local/bin/claude'
BRIDGE = Path('/usr/local/bin/mac-project')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def as_claude(address):
    require(os.geteuid() == 0, '需要已认证的 root 管理 SSH，见 docs/setup-mac.md 第 3、4 节。')
    peer = os.environ.get('SSH_CONNECTION', '').split()
    require(len(peer) == 4 and peer[2] == address and
            ipaddress.IPv4Address(peer[0]) in ipaddress.ip_network('100.64.0.0/10'),
            '需要 Mac 直接通过 Tailscale 连接 VPS，请核对管理 SSH 入口和复用连接。')
    try:
        account = pwd.getpwnam('claude')
    except KeyError:
        raise ValueError('请先按 docs/setup-vps.md 第 2 节创建普通账号 claude。') from None
    require(account.pw_uid != 0 and account.pw_dir == str(HOME), 'claude 必须为普通账号，主目录为 /home/claude。')
    os.initgroups(account.pw_name, account.pw_gid)
    os.setgid(account.pw_gid)
    os.setuid(account.pw_uid)
    os.chdir(HOME)
    for key in ('CLAUDE_CONFIG_DIR', 'SSH_AUTH_SOCK', 'SUDO_USER', 'SUDO_UID', 'SUDO_GID'):
        os.environ.pop(key, None)
    os.environ.update(HOME=str(HOME), USER='claude', LOGNAME='claude',
                      PATH=str(HOME / '.local/bin') + ':/usr/local/bin:/usr/bin:/bin')
    return peer[0]


def environment(clock, defaults):
    zone = clock.get('Timezone', '')
    require(clock.get('NTPSynchronized') == 'yes', 'VPS 时钟尚未同步，请检查 timedatectl。')
    require(zone and (Path('/usr/share/zoneinfo') / zone).is_file(), '无法核对 VPS 时区。')
    lang = defaults.get('LANG', '')
    require(re.fullmatch(r'[a-z]{2,3}_[A-Z]{2}\.UTF-8', lang), '请按出口地区配置系统 LANG，例如 en_US.UTF-8。')
    language = lang.split('.')[0] + ':' + lang.split('_')[0]
    for key, value in defaults.items():
        if key.startswith('LC_') and value and value != lang:
            raise ValueError('系统 %s 与 LANG 冲突。' % key)
    require(defaults.get('LANGUAGE', language) == language, '系统 LANGUAGE 应与 LANG 一致，预期 ' + language)
    return {'TZ': zone, 'LANG': lang, 'LC_ALL': lang, 'LANGUAGE': language}


def system_environment():
    clock = subprocess.check_output(['/usr/bin/timedatectl', 'show', '-p', 'Timezone', '-p', 'NTPSynchronized'],
                                    timeout=6, text=True)
    defaults = shlex.split(Path('/etc/default/locale').read_text(), comments=True)
    env = environment(dict(line.split('=', 1) for line in clock.splitlines()),
                      dict(pair.split('=', 1) for pair in defaults if '=' in pair))
    locale = subprocess.run(['/usr/bin/locale', 'charmap'], env=dict(os.environ, **env),
                            text=True, capture_output=True, timeout=5)
    require(not locale.returncode and not locale.stderr and locale.stdout.strip() == 'UTF-8',
            'claude 用户无法使用所选 UTF-8 locale，请检查 locale-gen。')
    return env


def check_environment():
    """Read as claude. Never return the user's settings or apply missing defaults."""
    expected = system_environment()
    raw = read_file(SETTINGS)
    require(raw is not None, '缺少 claude 用户的 settings.json。')
    settings = json.loads(raw, object_pairs_hook=unique_keys)
    require(isinstance(settings, dict) and isinstance(settings.get('env'), dict),
            '请核对 claude 用户 settings.json 的 env 对象。')
    conflicts = [key for key, value in expected.items() if settings['env'].get(key) != value]
    require(not conflicts, 'settings.json 中以下环境变量缺失或与系统不符：' + '、'.join(conflicts))
    return expected


def check_sshfs():
    help_text = subprocess.run(['/usr/bin/sshfs', '-h'], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, timeout=6)
    require(help_text.returncode == 0 and re.search(r'(?m)^\s*-o\s+contain_symlinks\b', help_text.stdout),
            '请按 docs/setup-vps.md 第 1 节安装支持 contain_symlinks 的 SSHFS。')


def check_namespace(launcher):
    """Exercise the checkout's actual isolation code in a disposable child."""
    require(isinstance(launcher, str) and launcher, '缺少待验证的 VPS 启动器。')
    probe = """
import os, sys
from pathlib import Path
scope = {'__name__': 'cvm_preflight'}
exec(compile(sys.stdin.buffer.read(), '<launcher>', 'exec'), scope)
project = Path.cwd()
identity = os.geteuid(), os.getegid()
scope['private_projects'](project)
if (identity != (os.geteuid(), os.getegid()) or not os.path.samefile('.', project)
        or list(project.parent.iterdir()) != [project] or (project / 'source').read_bytes() != b'input'):
    sys.exit(1)
(project / 'result').write_bytes(b'visible')
"""
    with tempfile.TemporaryDirectory(prefix='.cvm-check-', dir=HOME) as temp:
        projects = Path(temp).resolve() / 'projects'
        project = projects / 'one'
        project.mkdir(parents=True)
        sibling = projects / 'two'
        sibling.mkdir()
        (project / 'source').write_bytes(b'input')
        try:
            result = subprocess.run(['/usr/bin/python3', '-I', '-B', '-S', '-c', probe],
                                    cwd=project, env={'PATH': '/usr/bin:/bin'}, input=launcher.encode('utf-8'),
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8)
        except subprocess.TimeoutExpired:
            raise ValueError('项目隔离预检超时，请检查 VPS 用户和挂载命名空间。') from None
        receipt = project / 'result'
        require(result.returncode == 0 and sibling.is_dir() and receipt.is_file()
                and receipt.read_bytes() == b'visible',
                'claude 账号未能隔离项目并读写临时文件，请检查 VPS 用户和挂载命名空间。')


def check_runtime(launcher):
    require(os.geteuid() != 0, '项目隔离预检必须以普通账号运行。')
    try:
        fd = os.open('/dev/fuse', os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            require(stat.S_ISCHR(os.fstat(fd).st_mode), '/dev/fuse 不是字符设备。')
        finally:
            os.close(fd)
    except OSError:
        raise ValueError('claude 账号无法打开 /dev/fuse，请核对 VPS 对 FUSE 的支持和设备权限。') from None
    check_namespace(launcher)
    try:
        fd = os.pidfd_open(os.getpid())
        try:
            signal.pidfd_send_signal(fd, 0)
        finally:
            os.close(fd)
    except (AttributeError, OSError):
        return False
    return True


def system_check():
    require(sys.version_info >= (3, 10), '需要 Debian 12 的系统 Python 3。')
    distro = platform.freedesktop_os_release()
    require((distro.get('ID'), distro.get('VERSION_ID')) == ('debian', '12') and
            platform.machine() in ('x86_64', 'aarch64'), '当前支持 Debian 12 x86_64 或 ARM64。')
    tools = ['ssh', 'git', 'rg', 'sshfs', 'fusermount3', 'ss', 'timedatectl', 'locale']
    installed = os.path.lexists(CLI)
    if not installed:
        tools += ['curl', 'bash']
    missing = [name for name in tools if not os.access('/usr/bin/' + name, os.X_OK)]
    require(not missing, '请按 docs/setup-vps.md 第 1 节补齐 ' + ', '.join(missing))
    check_sshfs()
    require(Path('/dev/net/tun').is_char_device(), '缺少 /dev/net/tun。')
    require(Path('/dev/fuse').is_char_device() and os.access('/dev/fuse', os.R_OK | os.W_OK),
            '请确认 claude 用户有权使用 /dev/fuse。')
    for name in ('ssh', 'tailscaled'):
        require(subprocess.run(['/usr/bin/systemctl', 'is-active', '--quiet', name], timeout=6).returncode == 0,
                name + ' 服务未运行。')
    env = system_environment()
    os.environ.update(env)
    memory = int(next(line for line in Path('/proc/meminfo').read_text().splitlines()
                      if line.startswith('MemTotal:')).split()[1]) // 1024
    if installed:
        require(CLI.is_file() and os.access(CLI, os.X_OK), '已有 CLI 入口不可执行，请先核对，未替换。')
    return {'env': env, 'installed': installed, 'mosh': bool(shutil.which('mosh-server')),
            'memory': memory, 'arch': platform.machine(),
            'free': [shutil.disk_usage(path).free // 1048576 for path in ('/', HOME)]}


def read_file(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid(), '请核对文件类型与属主 ' + str(path))
    return path.read_bytes()


def unique_keys(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), 'JSON 含重复键，请先核对，未自动合并。')
    return result


def save(path, original, value):
    """Create without clobbering, or back up the exact bytes before atomic replacement."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        handle.write((json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode())
    try:
        if original is None:
            os.link(temporary, path)
        else:
            with tempfile.NamedTemporaryFile(prefix=path.name + '.cvm-backup-', dir=path.parent,
                                             delete=False) as backup:
                backup.write(original)
            require(read_file(path) == original, '设置已变化，停止替换，请重新预检。')
            os.replace(temporary, path)
            return backup.name
    finally:
        temporary.unlink(missing_ok=True)


def verify_peer(source, proposed, project):
    existing = read_file(REGISTRATION)
    if existing is not None:
        actual = json.loads(existing, object_pairs_hook=unique_keys)
        require(isinstance(actual, dict) and not {'primary', 'secondary', 'slots'}.intersection(actual),
                '已有多台 Mac 登记，勿重复初始化。维护请用 upgrade，接入请用 setup --add-mac。')
        require(all(actual.get(k) == v for k, v in proposed.items()),
                '已有 mac-connection.json 与本次 Mac 不符，未替换。接入其他 Mac 请用 setup --add-mac。')
    check_access(source, proposed, proposed, project)
    return existing is None


def check_access(source, registration, proposed, project):
    # Run the repository's check with a proposed registration before writing it to disk.
    check = "__name__ = 'mac_project'\n" + source + '\nmain(json.load(sys.stdin))'
    argv = ['/usr/bin/python3', '-I', '-c', check]
    data = json.dumps(registration)
    result = subprocess.run([*argv, 'check'], input=data,
                            text=True, capture_output=True, timeout=30)
    require(not result.returncode, '回连失败，请按 docs/setup-vps.md 第 4 节核对 mac-project。' +
            result.stderr.strip())
    fields = dict(line.split(': ', 1) for line in result.stdout.splitlines() if ': ' in line)
    require(fields.get('scope') == hashlib.sha256(os.fsencode(project)).hexdigest(),
            'Mac 受限入口未启用或项目范围不符，请检查强制命令和授权目录。')
    require(fields.get('system') == 'Darwin' and fields.get('user') == proposed['user'] and
            fields.get('home') == proposed['home'] and fields.get('git') and fields.get('rg'),
            '请核对 Mac 远程登录账号、主目录和 Git/rg 的 PATH。')
    # Mode bits alone can look correct when macOS denies remote access to a volume.
    access = subprocess.run([*argv, 'exec', project, 'test -r . && test -w . && test -x .'],
                            input=data, text=True, capture_output=True, timeout=30)
    require(not access.returncode, 'Mac 回连账号无法访问授权项目，请核对路径、远程登录和磁盘访问权限。')
    return fields.get('peer')


def device_map(raw):
    if raw is None:
        return {}
    data = json.loads(raw, object_pairs_hook=unique_keys)
    require(isinstance(data, dict) and data, '请核对已有 mac-connection.json。')
    if 'transport' in data:
        require(not any(key in ('primary', 'secondary', 'slots') or key.startswith('mac-') for key in data),
                '请核对单机登记。')
        devices = {1: data}
    elif 'slots' in data:
        slots = data['slots']
        require(set(data) == {'slots'} and isinstance(slots, dict) and slots and
                all(re.fullmatch('[1-9][0-9]*', k) for k in slots), '请核对已有编号。')
        devices = {int(k): v for k, v in slots.items()}
    else:
        require({'primary', 'secondary'} <= data.keys(), '请核对已有多机登记。')
        devices = {1: data.pop('primary'), 2: data.pop('secondary')}
        for key, device in data.items():
            require(re.fullmatch('mac-(?:[3-9]|[1-9][0-9]+)', key), '请核对已有多机编号。')
            devices[int(key[4:])] = device
    addresses = set()
    for device in devices.values():
        require(isinstance(device, dict) and device.get('transport') == 'tailscale'
                and isinstance(device.get('user'), str) and device['user']
                and isinstance(device.get('home'), str) and device['home'].startswith('/')
                and isinstance(device.get('tailscale_ip'), str)
                and ipaddress.IPv4Address(device['tailscale_ip']) in ipaddress.ip_network('100.64.0.0/10')
                and device['tailscale_ip'] not in addresses, '请核对登记账号或重复的私网地址。')
        addresses.add(device['tailscale_ip'])
    return devices


def registration_for(devices):
    require(devices, '不能移除最后一台 Mac。')
    if set(devices) == {1}:
        return devices[1]
    if {1, 2} <= devices.keys():
        return {{1: 'primary', 2: 'secondary'}.get(i, 'mac-%d' % i): d for i, d in devices.items()}
    return {'slots': {str(i): d for i, d in devices.items()}}


def alias_for(index):
    return 'mac-project' if index == 1 else 'mac-project-%d' % index


def device_index(devices, ip):
    return next((n for n, item in devices.items() if item['tailscale_ip'] == ip), None)


def discovery(source):
    raw = read_file(REGISTRATION)
    devices = device_map(raw)
    index = device_index(devices, source)
    role = ('new' if not devices else 'join' if index is None else 'primary' if index == 1 else 'member')
    return dict(role=role, registered=len(devices), alias=alias_for(index or max(devices, default=0) + 1),
                registration_hash=fingerprint(raw))


def manage_devices(request, source):
    raw = read_file(REGISTRATION)
    devices = device_map(raw)
    current = device_index(devices, source)
    require(current, '本机尚未登记。请先用 setup --auto --dry-run 核对。')
    control = REGISTRATION.parent.resolve()
    entry = HOME / '.local/bin/claude-mac'
    require(fingerprint(read_file(entry)) == request['launcher_hash'] and request['launcher_hash'],
            'VPS 启动器与仓库不同，请先核对 status。')
    groups = runpy.run_path(str(entry))['registered_processes'](control)
    counts = dict.fromkeys(devices, 0)
    for folder, processes in groups.items():
        slot = folder.name.partition('-')[0]
        index = 1 if folder == control else 2 if slot == 'b' else int(slot[1:]) if slot.startswith('m') else None
        require(index in devices, '出现未匹配到设备的窗口，请先核对 sessions。')
        counts[index] += len(processes)
    if request['action'] == 'devices':
        return dict(registration_hash=fingerprint(raw), devices=[
            dict(number=i, alias=alias_for(i), current=i == current, sessions=counts[i],
                 label=fingerprint(json.dumps(devices[i], sort_keys=True).encode())[:12])
            for i in sorted(devices)])
    index = request['number']
    require(type(index) is int and index in devices and index != current, '只能移除其他已登记的 Mac。')
    require(request['registration_hash'] == fingerprint(raw), '登记已变化，请重新预览。')
    require(request.get('bridge_hash'), '请核对回连版本。')
    del devices[index]
    return write_registration(raw, registration_for(devices), request['launcher_hash'],
                              preview=request['action'] == 'remove-plan', bridge_hash=request['bridge_hash'])


def add_mac(request):
    """Only expand an existing registration. No shared CLI, settings or script writes."""
    raw = read_file(REGISTRATION)
    require(raw is not None, '请先从第一台 Mac 完成单机部署。')
    devices = device_map(raw)
    peer = request['peer']
    existing = device_index(devices, peer['tailscale_ip'])
    if existing == 1 and len(devices) == 1:
        raise ValueError('请在另一台 Mac 运行 --add-mac。')
    if existing:
        require(existing != 1 and devices[existing] == peer, '当前地址已登记其他账号，未替换。')
    new = existing is None
    index = existing or max(devices) + 1
    devices[index] = peer
    registration = registration_for(devices)
    slot = 'b-' if index == 2 else 'm%d-' % index
    alias = alias_for(index)
    try:
        identity = check_access(request['bridge'], registration, peer, request['project'])
    except ValueError as error:
        raise ValueError('请先核对 VPS 回连别名 %s。%s' % (alias, error)) from error
    require(identity and re.fullmatch(slot + '[0-9a-f]{64}', identity),
            '未确认新 Mac 的回连身份，未替换。请核对 ' + alias)
    plan = {'new_peer': new, 'registration_hash': fingerprint(raw), 'identity': identity, 'alias': alias}
    if request['action'] == 'add-plan':
        return plan
    require(all(request.get(k) == v for k, v in plan.items()), '回连登记或 SSH 目标已变化，请重新预检。')
    if not new:
        return {'backup': None}
    return write_registration(raw, registration, request['launcher_hash'],
                              bridge_hash=fingerprint(request['bridge'].encode()))


def write_registration(raw, registration, launcher_hash, *, preview=False, bridge_hash=None):
    require(launcher_hash, '缺少启动器版本。')
    launcher = HOME / '.local/bin/claude-mac'
    require(fingerprint(read_file(launcher)) == launcher_hash, 'VPS 启动器已变化，请重新预检。')
    control = REGISTRATION.parent.resolve()
    directory = os.open(control, os.O_RDONLY)
    try:
        try:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError('项目会话正在启动，未切换登记。请先退出会话。') from error
        require(read_file(REGISTRATION) == raw and
                fingerprint(read_file(launcher)) == launcher_hash, '登记或启动器已变化，请重新预检。')
        require(not runpy.run_path(str(launcher))['registered_processes'](control),
                '仍有活跃项目会话，未切换登记。请在对应的 Mac 用 /exit 退出后重试。')
        require_unmounted(control)
        if bridge_hash is not None:
            require(bridge_hash and not BRIDGE.is_symlink() and fingerprint(BRIDGE.read_bytes()) == bridge_hash,
                    'VPS 回连入口与仓库不同，未更改登记。')
        return {'backup': None if preview else save(REGISTRATION, raw, registration)}
    finally:
        os.close(directory)


def project_hook(item):
    return any('route-bash-to-mac.py' in str(item.get(k, '')) for k in ('command', 'args'))


def legacy_hook(template, *, post=False):
    old = dict(template)
    path = old.pop('args')[-1]
    old['command'] += (' -I -S ' if post else ' ') + path
    return old


def result_hook(hooks, template, *, detach=False):
    """Only own the exact Bash result hook. Never change a personal hook's scope."""
    groups = hooks.get('PostToolUse', [])
    require(isinstance(groups, list), 'PostToolUse 应为数组。')
    found = None
    expected = template['hooks'][0]
    for group in groups:
        require(isinstance(group, dict) and isinstance(group.get('hooks'), list), 'PostToolUse 格式错误。')
        for item in group['hooks']:
            require(isinstance(item, dict), 'PostToolUse Hook 格式错误。')
            if not project_hook(item):
                continue
            require(found is None and group.get('matcher') == template['matcher']
                    and item in (expected, legacy_hook(expected, post=True)),
                    'Bash 返回脱敏 Hook 重复或配置冲突，请核对 PostToolUse。')
            found = group, item
    if found is None:
        if not detach:
            hooks.setdefault('PostToolUse', []).append(copy.deepcopy(template))
        return False
    entry, item = found
    if detach:
        entry['hooks'].remove(item)
        if not entry['hooks']:
            groups.remove(entry)
        if not groups:
            del hooks['PostToolUse']
    else:
        item.update(copy.deepcopy(expected))
    return True


FILE_LIMITS = ('blockReadsOutsideWorkingDirectories', 'blockWritesOutsideWorkingDirectories')


def merged_settings(current, env, choices, group, post):
    require(isinstance(current, dict), 'settings.json 顶层必须是对象。')
    result = copy.deepcopy(current)
    require(not (result.get('disableAllHooks') or result.get('allowManagedHooksOnly')), '用户设置限制了 Hook。')
    values = result.setdefault('env', {})
    require(isinstance(values, dict), 'env 格式错误。')
    require(values.get('CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS', '1') == '1',
            'env.CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS 与项目会话设置冲突，未修改。')
    require(isinstance(result.get('permissions', {}), dict), 'permissions 格式错误。')
    require(result.get('permissions', {}).get('additionalDirectories', []) == [],
            'permissions.additionalDirectories 扩大了工作目录范围，请先核对。')
    for key in FILE_LIMITS:
        require(type(result.get('permissions', {}).get(key, False)) is bool, 'permissions.' + key + ' 必须为布尔值。')
        require(key not in choices.get('permissions', {}), '请更新向导，桥接不再设置 VPS 文件读写限制。')
    for name in ('CLAUDE_CODE_SIMPLE', 'CLAUDE_CODE_SAFE_MODE'):
        require(str(values.get(name, '')).lower() not in ('1', 'true', 'on', 'yes'), name + ' 会禁用 Hook。')
    for section, items in [('env', env), ('env', choices['env']), ('permissions', choices.get('permissions', {}))]:
        if items:
            target = result.setdefault(section, {})
            require(isinstance(target, dict), section + ' 格式错误。')
            for key, value in items.items():
                existing = target.setdefault(key, value)
                require(type(existing) is type(value) and existing == value,
                        section + '.' + key + ' 已有不同值，请先核对。')
    if 'statusLine' in choices:
        require(result.setdefault('statusLine', choices['statusLine']) == choices['statusLine'],
                '已有不同的 statusLine，请取消该选项或先手动合并。')
    hooks = result.setdefault('hooks', {})
    require(isinstance(hooks, dict), 'hooks 格式错误。')
    result_hook(hooks, post)
    groups = hooks.setdefault('PreToolUse', [])
    require(isinstance(groups, list), 'PreToolUse 应为数组。')
    expected = group['hooks'][0]
    found = None
    for index, entry in enumerate(groups):
        require(isinstance(entry, dict) and isinstance(entry.get('hooks'), list), 'PreToolUse 格式错误。')
        for hook in entry['hooks']:
            require(isinstance(hook, dict), 'PreToolUse Hook 格式错误。')
            if not project_hook(hook):
                continue
            command = {k: hook[k] for k in ('command', 'args') if k in hook}
            require(found is None and entry.get('matcher') in ('Bash', 'Bash|Monitor')
                    and command in ({'command': expected['command'], 'args': expected['args']},
                                    {'command': legacy_hook(expected)['command']})
                    and hook.get('type') == 'command'
                    and not hook.get('async') and not hook.get('asyncRewake') and 'if' not in hook
                    and 'shell' not in hook and hook.setdefault('onFailure', 'block') == 'block'
                    and type(hook.get('timeout', 10)) in (int, float) and 0 < hook.get('timeout', 10) < float('inf'),
                    '已有 Bash 路由 Hook 重复或配置冲突，请按 docs/setup-vps.md 第 5 节核对。')
            found = index, entry, hook
    if found is None:
        groups.append(group)
    else:
        index, entry, hook = found
        hook.update(command=expected['command'], args=list(expected['args']))
        if entry['matcher'] == 'Bash':
            if len(entry['hooks']) == 1:
                entry['matcher'] = group['matcher']
            else:
                # Do not subscribe unrelated Bash hooks to Monitor.
                entry['hooks'].remove(hook)
                groups.insert(index + 1, dict(entry, matcher=group['matcher'], hooks=[hook]))
    return result


def version():
    result = subprocess.run([str(CLI), '--version'], text=True, capture_output=True, timeout=10)
    match = re.match(r'^(\d+)\.(\d+)\.(\d+)\b', result.stdout.strip())
    require(not result.returncode and match and tuple(map(int, match.groups())) >= (2, 1, 314),
            '当前桥接要求 Claude Code 2.1.314 或更新版本。')
    return match[0]


def install_cli():
    installer = subprocess.run(['/usr/bin/curl', '-fsSL', 'https://claude.ai/install.sh'],
                               capture_output=True, timeout=25)
    require(not installer.returncode and installer.stdout, '官方安装脚本下载失败，请检查 VPS 出口。')
    require(not os.path.lexists(CLI), '安装过程中出现新的 CLI 入口，停止安装，请重新核对。')
    result = subprocess.run(['/bin/bash'], input=installer.stdout, capture_output=True, timeout=150)
    require(not result.returncode, '官方安装失败，请按 docs/setup-vps.md 第 2 节手动核查。')


def fingerprint(raw):
    return hashlib.sha256(raw).hexdigest() if raw is not None else None


def settings_step(action, request, facts):
    original = read_file(SETTINGS)
    current = {} if original is None else json.loads(original, object_pairs_hook=unique_keys)
    env = facts['env']
    updated = merged_settings(current, env, request['choices'], request['group'], request['post'])
    if action in ('plan', 'prepare'):
        require(facts['installed'] == request['installed'], 'CLI 安装状态已变化，请重新预检。')
    if action == 'plan':
        return {'digest': fingerprint(original), 'changed': current != updated,
                'global_limits': any(updated.get('permissions', {}).get(key) for key in FILE_LIMITS),
                'bypass': updated.get('permissions', {}).get('defaultMode') == 'bypassPermissions'}
    require(fingerprint(original) == request['digest'], '预检后 settings.json 已变化，请重新预检。')
    if action == 'prepare':
        backup = None
        if not facts['installed']:
            initial = dict(current, env=updated['env'])
            if current != initial:
                backup = save(SETTINGS, original, initial)
                original = read_file(SETTINGS)
            install_cli()
        return {'digest': fingerprint(original), 'version': version(), 'backup': backup}
    require(action == 'configure' and facts['installed'], '请确认安装步骤和 CLI 入口。')
    version()
    backup = save(SETTINGS, original, updated) if current != updated else None
    if request['new_peer']:
        save(REGISTRATION, None, request['peer'])
    return {'backup': backup}


def require_unmounted(control):
    rows = MOUNTINFO.read_text().splitlines()
    require(rows, '无法核实 VPS 挂载表，停止维护。')
    for line in rows:
        left, separator, right = line.partition(' - ')
        require(separator and len(left.split()) >= 6 and left.split()[4].startswith('/') and len(right.split()) >= 3,
                '无法核实 VPS 挂载表，停止维护。')
        point = Path(re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), line.split()[4]))
        require(not any(point.is_relative_to(control / name) for name in ('projects', 'devices')),
                '仍有项目挂载，请按 docs/operations.md 退出会话并正常卸载 ' + str(point))


def detach(request):
    """Remove only matching bridge registrations. Keep preferences, SSH and session files."""
    require_unmounted((HOME / 'claude-vps-mac').resolve())
    raw = read_file(SETTINGS)
    current = {} if raw is None else json.loads(raw, object_pairs_hook=unique_keys)
    require(isinstance(current, dict), '请先核对 settings.json。')
    hooks = current.get('hooks', {})
    require(isinstance(hooks, dict) and isinstance(hooks.get('PreToolUse', []), list), '请先核对现有 Hook。')
    remove = []
    template = request['group']['hooks'][0]
    groups = hooks.get('PreToolUse', [])
    for group in list(groups):
        require(isinstance(group, dict) and isinstance(group.get('hooks'), list), '请先核对 PreToolUse。')
        for hook in list(group['hooks']):
            require(isinstance(hook, dict), '请先核对 PreToolUse。')
            if not project_hook(hook):
                continue
            require(group.get('matcher') in ('Bash', 'Bash|Monitor')
                    and hook in (template, legacy_hook(template)) and 'Bash Hook' not in remove,
                    '存在改动过或重复的路由 Hook，请手动核对后再卸载。')
            group['hooks'].remove(hook)
            if not group['hooks']:
                groups.remove(group)
            remove.append('Bash Hook')
    if 'Bash Hook' in remove and not groups:
        del hooks['PreToolUse']
    if result_hook(hooks, request['post'], detach=True):
        remove.append('Bash 返回脱敏 Hook')
    if remove and not hooks:
        del current['hooks']
    if 'statusline-zh.py' in str(current.get('statusLine', '')):
        require(current['statusLine'] == request['status'], '中文状态栏设置有变化，请核对后再卸载。')
        del current['statusLine']
        remove.append('statusLine')
    if request['dry_run']:
        return {'digest': fingerprint(raw), 'remove': remove}
    require(fingerprint(raw) == request['digest'], '预览后用户设置已变化，请重新预览。')
    return {'backup': save(SETTINGS, raw, current) if remove else None}


def auth_status():
    status = subprocess.run([str(CLI), 'auth', 'status'], stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=15)
    return {'logged_in': status.returncode == 0}


def remote(request):
    source_ip = as_claude(request['address'])
    token = request.pop('_grant', '')
    os.environ.pop('CVM_GRANT', None)
    action = request['action']
    if action == 'detach':
        require(request.get('dry_run') is True or globals().get('GUARDED_DETACH') is True,
                '撤销设置需要与卸载共用维护锁。')
        return detach(request)
    if action == 'target-login':
        return auth_status()
    if action == 'discovery':
        return discovery(source_ip)
    if action in ('devices', 'remove-plan', 'remove-mac'):
        return manage_devices(request, source_ip)
    if action == 'environment':
        return check_environment()
    if action == 'runtime':
        env = check_environment()
        check_sshfs()
        return dict(env, pidfd=check_runtime(request.get('launcher')))
    if action == 'access':
        os.environ['CVM_GRANT'] = token
        raw = read_file(REGISTRATION)
        if 'expected_registration' in request:
            require(raw and request['expected_registration'] == fingerprint(raw)
                    and request['peer']['tailscale_ip'] == source_ip, '来源或登记已变化，请重新预检。')
        request['peer']['tailscale_ip'] = source_ip
        actual = json.loads(raw or '{}', object_pairs_hook=unique_keys)
        selected = device_map(raw).values()
        require(any(item == request['peer'] for item in selected),
                '登记与本机启动账号不一致，请核对回连入口。')
        check_access(request['bridge'], actual, request['peer'], request['project'])
        if request['shared']:
            check_sshfs()
            require_unmounted(REGISTRATION.parent.resolve())
            return {'ok': True, 'pidfd': check_runtime(request.get('launcher'))}
        return {'ok': True}
    facts = system_check()
    if action == 'inspect':
        return dict(facts, source_ip=source_ip, pidfd=check_runtime(request.get('launcher')))
    require(facts['env'] == request['env'] and source_ip == request['peer']['tailscale_ip'],
            'VPS 环境或 Mac 来源已变化，请重新核对出口和连接。')
    if action in ('prepare', 'add-mac'):
        require(check_runtime(request.get('launcher')), 'VPS 不支持 pidfd 窗口回收，未写入。')
    if action in ('add-plan', 'add-mac'):
        require(facts['installed'], '请先从第一台 Mac 完成 VPS 部署。')
        check_environment()
        os.environ['CVM_GRANT'] = token
        return add_mac(request)
    if action == 'auth':
        return auth_status()
    if action in ('peer', 'prepare', 'configure'):
        os.environ['CVM_GRANT'] = token
        new_peer = verify_peer(request['bridge'], request['peer'], request['project'])
        os.environ.pop('CVM_GRANT', None)
        if action == 'peer':
            return {'new_peer': new_peer}
        require(new_peer == request['new_peer'], '回连登记已变化，请重新预检。')
        if action == 'prepare':
            require_unmounted(REGISTRATION.parent.resolve())
    return settings_step(action, request, facts)


if __name__ == '__main__':
    try:
        print(json.dumps(remote(json.load(sys.stdin))))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(str(error) if not isinstance(error, subprocess.SubprocessError) else
                 'VPS 子命令失败或超时，请核对当前步骤。')
