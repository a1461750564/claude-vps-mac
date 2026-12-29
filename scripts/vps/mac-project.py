#!/usr/bin/python3
# cvm: numbered-mac-registration-v1
# cvm: sparse-mac-registration-v2
"""Run project commands on the registered Mac through a pinned SSH connection."""
import hashlib
import ipaddress
import json
import os
import pathlib
import re
import shlex
import stat
import subprocess
import sys
from zoneinfo import ZoneInfo

STATE = pathlib.Path.home() / 'claude-vps-mac/mac-connection.json'
SETTINGS = pathlib.Path.home() / '.claude/settings.json'
SSH = ['/usr/bin/ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', '-o', 'ForwardAgent=no']
SSH_CONFIG = pathlib.Path.home() / '.ssh/config'
TAILNET = ipaddress.ip_network('100.64.0.0/10')
EXTRA = r'(?:[3-9]|[1-9][0-9]+)'


def tool_environment():
    """Use only the deployment's four locale settings, never arbitrary project or SSH variables."""
    try:
        env = json.loads(SETTINGS.read_bytes())['env']
        zone, lang, lc_all, language = (env[k] for k in ('TZ', 'LANG', 'LC_ALL', 'LANGUAGE'))
        ZoneInfo(zone)
        if (not re.fullmatch(r'[a-z]{2,3}_[A-Z]{2}\.UTF-8', lang) or lc_all != lang
                or language != lang.split('.')[0] + ':' + lang.split('_')[0]):
            raise ValueError('inconsistent locale')
    except (OSError, ValueError, TypeError, KeyError) as error:
        print('mac-project: 请核对 VPS 用户 settings.json 的 TZ、LANG、LC_ALL 和 LANGUAGE。', file=sys.stderr)
        raise SystemExit(2) from error
    return zone, lang, lc_all, language


def unique_keys(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError('登记含重复字段')
    return data


def peer_slot(identity):
    return identity.partition('-')[0] + '-' if '-' in identity else ''


def alias_for(slot):
    if not slot or slot == 'a-':
        return 'mac-project'
    return 'mac-project-' + ('2' if slot == 'b-' else slot[1:-1])


def devices_for(data):
    if not isinstance(data, dict):
        raise ValueError('无效的 Mac 登记')
    if 'slots' in data:
        # After a retirement keep the SSH alias, project path and binding of
        # each remaining device. Even a single remaining B is still B.
        slots = data['slots']
        if set(data) != {'slots'} or not isinstance(slots, dict) or not slots:
            raise ValueError('无效的 Mac 编号登记')
        devices = {}
        for number, device in slots.items():
            if not re.fullmatch('[1-9][0-9]*', number):
                raise ValueError('无效的 Mac 登记编号')
            devices[{'1': 'a-', '2': 'b-'}.get(number, 'm' + number + '-')] = device
        return devices
    if 'transport' in data:
        if any(k in ('primary', 'secondary') or k.startswith('mac-') for k in data):
            raise ValueError('不能混用单机和多机登记')
        return {'': data}
    devices = {'a-': data['primary'], 'b-': data['secondary']}
    for key in data.keys() - {'primary', 'secondary'}:
        if not re.fullmatch('mac-' + EXTRA, key):
            raise ValueError('无效的 Mac 登记编号')
        devices['m' + key[4:] + '-'] = data[key]
    return devices


def select_mac(data, peer):
    """Only sshd's original connection selects a new session. Tools inherit its binding."""
    devices = devices_for(data)
    sources = {}
    for slot, device in devices.items():
        user, home, address = device['user'], device['home'], device['tailscale_ip']
        if not (device['transport'] == 'tailscale' and isinstance(user, str) and user
                and isinstance(home, str) and home.startswith('/') and isinstance(address, str)
                and ipaddress.IPv4Address(address) in TAILNET):
            raise ValueError('需要 Tailscale 地址、用户名和绝对 home 路径')
        if address in sources:
            raise ValueError('Mac 的 Tailscale 地址不能重复')
        sources[address] = slot

    connection = os.environ.get('SSH_CONNECTION', '').split()
    if '' not in devices:
        if peer is None and any(os.environ.get(k) for k in ('MAC_PROJECT_DIR', 'MAC_PROJECT_MOUNT', 'CVM_SESSION_ID')):
            raise ValueError('项目会话缺少 Mac 身份')
        if peer is not None:
            project = os.environ.get('MAC_PROJECT_DIR', '')
            if not project.startswith('/') or not re.fullmatch('[0-9a-f]{64}', peer):
                raise ValueError('项目会话身份无效，请重开会话')
            # Only infer a candidate here. Verify the project binding against
            # its actual SSH target in registration() before executing anything.
            root = STATE.parent.resolve() / 'projects'
            mount = os.environ.get('MAC_PROJECT_MOUNT')
            # The CLI inherits only opaque digests. Derive a candidate without
            # running ssh -G per device, then revalidate the binding below.
            for slot in devices:
                key = project if slot == 'a-' else peer + '\0' + project
                if slot.startswith('m'):
                    key = slot + '\0' + key
                if mount == str(root / hashlib.sha256(key.encode()).hexdigest()):
                    break
            else:
                raise ValueError('Mac 身份与项目挂载不匹配，未执行命令')
    else:
        slot = ''
    if peer is None or connection:
        if (len(connection) != 4 or connection[0] not in sources
                or ipaddress.IPv4Address(connection[2]) not in TAILNET
                or not all(p.isdecimal() and 0 < int(p) <= 65535 for p in connection[1::2])):
            raise ValueError('来源尚未登记或不是 Tailscale 直连，请检查 SSH_CONNECTION')
        if peer is not None and sources[connection[0]] != slot:
            raise ValueError('SSH 来源与会话绑定的 Mac 不符')
        slot = sources[connection[0]]
    return slot, devices[slot]


def ssh_options(slot):
    # A system Include may have unmapped uid 0 in a user namespace. Use the
    # same account file for -G, commands and SFTP. With -F, OpenSSH delegates
    # the top-level file's ownership/mode check to us (not included files).
    try:
        info = SSH_CONFIG.stat()
    except OSError as error:
        raise SystemExit('无法读取回连用户的 SSH 配置：%s' % error)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise SystemExit('回连 SSH 配置须归当前用户所有，组和其他用户不可写。')
    options = [*SSH, '-F', str(SSH_CONFIG), '-o', 'ProxyCommand=none']
    # A shared ControlPath in Host * must never reuse the other Mac's master.
    return [*options, '-o', 'ControlPath=~/.ssh/cvm-' + slot + '%C'] if slot else options


def registration(data=None):
    """Validate the alias used by both the command bridge and SSHFS before connecting."""
    peer = os.environ.get('MAC_PROJECT_PEER')
    try:
        if data is None:
            data = json.loads(STATE.read_text(), object_pairs_hook=unique_keys)
        slot, data = select_mac(data, peer)
        user, home, address = data['user'], data['home'], data['tailscale_ip']
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise SystemExit('Mac 登记文件 mac-connection.json 无效：%s' % error)
    alias = alias_for(slot)
    try:
        config = subprocess.run([*ssh_options(slot), '-G', alias], stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise SystemExit('无法检查 mac-project SSH 配置：%s' % error)
    if config.returncode:
        raise SystemExit('mac-project SSH 配置错误：' + config.stderr.strip())
    fields = dict(pair for pair in (line.split(None, 1) for line in config.stdout.splitlines()) if len(pair) == 2)
    if fields.get('user') != user or fields.get('hostname') != address:
        raise SystemExit('Mac 登记与 ssh -G %s 的 user 或 hostname 不一致，未连接。' % alias)
    if (fields.get('stricthostkeychecking') not in ('yes', 'true')
            or not fields.get('hostkeyalias') or not fields.get('port')):
        raise SystemExit('请按配置模板固定 Mac 主机密钥并启用 StrictHostKeyChecking yes。')
    identity = [address, fields['port'], fields['hostkeyalias'], user, home]
    digest = slot + hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    if peer is not None:
        binding = digest
        if slot:
            binding = hashlib.sha256((digest + '\0' + os.environ['MAC_PROJECT_DIR']).encode()).hexdigest()
        if peer != binding:
            raise SystemExit('项目身份与挂载不匹配，未执行命令。请核对登记和 SSH 目标并重开会话。')
    return user, home, digest


# Only a Mac key with the restricted forced command can run this protocol.
VERIFY = r'''
import os, pwd, sys
account = pwd.getpwuid(os.getuid())
if (os.uname().sysname != 'Darwin' or account.pw_name != sys.argv[1]
        or account.pw_dir != sys.argv[2] or os.environ.get('HOME') == account.pw_dir
        or not os.environ.get('HOME') or not os.environ.get('CVM_PROJECT_SCOPE')):
    sys.exit('Mac 受限入口、实际账号或 home 未通过校验，未执行命令。')
del sys.argv[1:3]
'''

CHECK = r'''
import json, pathlib, shutil
if len(sys.argv) == 3:
    try:
        os.chdir(sys.argv[1])
    except OSError as error:
        sys.exit('Mac 项目目录不可访问：%s' % error.strerror)
    # Check locally instead of adding serial SSHFS reads to each launch.
    for name in ('.claude/settings.json', '.claude/settings.local.json'):
        path = pathlib.Path(name)
        if path.is_file():
            try:
                settings = json.loads(path.read_text())
                if settings.get('permissions', {}).get('additionalDirectories', []) != []:
                    sys.exit('%s 的 permissions.additionalDirectories 扩大了项目读写范围。' % name)
                env = settings.get('env', {})
                if any(k in env for k in ('MAC_PROJECT_PEER', 'MAC_PROJECT_MOUNT', 'MAC_PROJECT_DIR', 'SSH_CONNECTION', 'CVM_GRANT')):
                    sys.exit('%s 的 env 不能覆盖 Mac 路由变量。' % name)
                if env.get('CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS', '1') != '1':
                    sys.exit('%s 的 env 与关闭 Git 快照的设置冲突，请核对 CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS。' % name)
                if settings.get('disableAllHooks') or any(
                        str(env.get(key, '')).lower() in ('1', 'true', 'yes', 'on')
                        for key in ('CLAUDE_CODE_SIMPLE', 'CLAUDE_CODE_SAFE_MODE')):
                    sys.exit('%s 禁用了路由 Hook，未启动 Claude。' % name)
            except (OSError, ValueError, AttributeError) as error:
                sys.exit('无法核对项目设置 %s：%s' % (name, error))
    print(sys.argv[2])
else:
    print('peer:', sys.argv[1])
    print('host:', os.uname().nodename)
    print('user:', account.pw_name)
    print('system:', os.uname().sysname)
    print('home:', account.pw_dir)
    print('scope:', os.environ['CVM_PROJECT_SCOPE'])
    for tool in ('git', 'rg', 'node', 'python3'):
        print(tool + ':', shutil.which(tool) or '')
'''

# Runs in the Mac key's restricted environment, in a separate process group.
# If the SSH channel closes (Claude timeout, interrupt, task stop) the whole group
# is ended, and leftovers of a finished command are cleaned up as well.
GUARD = r'''
import os, select, signal, subprocess, sys, time
project, script = sys.argv[1], sys.argv[2]
root = os.getcwd()  # The Mac gate starts in the authorized root, before any subdirectory change.
try:
    os.chdir(project)
except OSError as error:
    target = 'project directory' if sys.argv[3:] else project
    sys.stderr.write('mac-project: cannot enter %s: %s\n' % (target, error.strerror))
    sys.exit(1)
env = None
if sys.argv[3:]:
    # macOS ships CPython. Use the built-in setlocale binding without loading
    # locale's formatting and regex modules for every short Git/rg command.
    import _locale
    zone, lang, lc_all, language = sys.argv[3:]
    try:
        if not os.path.isfile('/usr/share/zoneinfo/' + zone):
            raise ValueError('TZ=' + zone)
        _locale.setlocale(_locale.LC_ALL, lc_all)
    except (ValueError, _locale.Error) as error:
        print('mac-project: Mac 不支持 VPS 时区或语言 %s / %s：%s' % (zone, lang, error), file=sys.stderr)
        sys.exit(2)
    # The gate supplies the verified account and the allowed toolchain.
    if not os.environ.get('PATH'):
        sys.exit('mac-project: Mac 登录环境缺少 PATH，未执行命令。')
    env = dict(HOME=os.environ['HOME'], PATH=os.environ['PATH'], TMPDIR=os.environ['TMPDIR'],
               GIT_CONFIG_GLOBAL=os.environ['GIT_CONFIG_GLOBAL'], XDG_CACHE_HOME=os.environ['XDG_CACHE_HOME'],
               npm_config_cache=os.environ['npm_config_cache'], PIP_CACHE_DIR=os.environ['PIP_CACHE_DIR'],
               TZ=zone, LANG=lang, LC_ALL=lc_all, LANGUAGE=language)
    # The checkout belongs to the initiating user. Trust only the exact
    # root supplied by the Mac gate, never all repositories or a VPS path.
    if os.environ.get('CVM_PROJECT_SCOPE'):
        env.update(GIT_CONFIG_COUNT='2', GIT_CONFIG_KEY_0='safe.directory', GIT_CONFIG_VALUE_0=root,
                   GIT_CONFIG_KEY_1='user.useConfigOnly', GIT_CONFIG_VALUE_1='true')
shell = ['/bin/bash'] if env is None else ['/bin/bash', '--noprofile', '--norc']
child = None
# Only mac-run supplies this prelude. The native wrappers use exec env
# (Git) or exec rg. Their stdout is a byte protocol, including NULs.
routed = script.startswith('export MAC_PROJECT_DIR=')
diagnostics = script.startswith(('exec env ', 'exec rg '))
streams = {}

class DiagnosticPaths:
    """Bound one logical line. Never release a partial path across reads."""
    deadline = None
    def __init__(self):
        self.pending = bytearray()
        self.dropping = False
        self.roots = None

    def clean(self, line):
        if b'/' not in line:
            return line
        if self.roots is None:
            import re, unicodedata
            # Git may print a C-quoted path. Also recognize decomposed Mac names.
            self.roots = set()
            for form in ('NFC', 'NFD'):
                path = os.fsencode(unicodedata.normalize(form, root))
                self.roots.add(path)
                quoted = path.replace(b'\\', b'\\\\').replace(b'"', b'\\"').replace(b'\t', b'\\t')
                self.roots.add(quoted)
                self.roots.add(b''.join(b'\\%03o' % c if c >= 128 else bytes([c]) for c in quoted))
            self.roots = sorted(self.roots, key=len, reverse=True)
            self.local = re.compile(rb'/(?:Users|home)/[^/:\r\n]+|/Volumes/[^/:\r\n]+|/(?:private/)?var/folders/[^/\s]+/[^/\s:]+')
        for path in self.roots:
            line = line.replace(path, b'[project]')
        return self.local.sub(b'[local]', line)

    def feed(self, data, eof=False):
        out = bytearray()
        for part in data.splitlines(keepends=True):
            end = part.endswith((b'\n', b'\r'))
            if not self.dropping:
                self.pending.extend(part)
                if len(self.pending) > 65536:
                    out.extend(b'[diagnostic too long]\n')
                    self.pending.clear()
                    self.dropping = True
                elif end:
                    out.extend(self.clean(bytes(self.pending)))
                    self.pending.clear()
            if end:
                self.dropping = False
        if eof and self.pending:
            out.extend(self.clean(bytes(self.pending)))
            self.pending.clear()
        return out

if routed:
    try:
        policy = OutputFilter(script.partition('\n')[2], {
            'MAC_PROJECT_DIR': root, 'MAC_PROJECT_MOUNT': root, 'TZ': (env or os.environ).get('TZ'),
            'TOOLS_DIR': os.path.join(os.path.dirname(env['HOME']), 'tools') if env else ''
        })
        if hasattr(policy, 'display_command'):
            script = script.partition('\n')[0] + '\n' + policy.display_command()
    except Exception:
        sys.exit('mac-project: Mac 输出脱敏不可用，未执行命令。请核对两端版本。')

def send(dest, data):
    view = memoryview(data)
    while view:
        view = view[os.write(dest, view):]

def forward(fd, final=False):
    stream, dest, buffer = streams[fd]
    # Limit work per event for fairness. After reaping the process group
    # drain the pipe without waiting for a detached writer to close its fd.
    for _ in range(64 if final else 1):
        try:
            chunk = os.read(fd, 65536)
        except BlockingIOError:
            if not final:
                return
            chunk = b''
        try:
            data = buffer.feed(chunk, eof=not chunk)
        except Exception:
            try:
                print('mac-project: 输出脱敏失败，已停止回传。', file=sys.stderr)
            finally:
                finish(1)
        send(dest, data)
        if not chunk:
            stream.close()
            del streams[fd]
            break

def end_group():
    for sig, grace in ((signal.SIGTERM, 3.0), (signal.SIGKILL, 1.0)):
        deadline = time.monotonic() + grace
        sent = False
        permission_error = None
        while time.monotonic() < deadline:
            child.poll()
            try:
                os.killpg(child.pid, 0 if sent else sig)
            except ProcessLookupError:
                return
            except PermissionError as error:
                # macOS can report EPERM for a zombie-only group. Reap and
                # retry within this deadline; a persistent denial still fails.
                permission_error = error
            else:
                sent = True
                permission_error = None
            time.sleep(0.05)
        if permission_error is not None:
            raise permission_error
    child.poll()
    try:
        os.killpg(child.pid, 0)
    except ProcessLookupError:
        return
    sys.exit('mac-project: 进程组清理超时，仍有任务存在。')

def finish(code, flush=False):
    for number in signals:
        signal.signal(number, signal.SIG_IGN)
    if child is not None:
        end_group()
        if flush:
            for fd in list(streams):
                forward(fd, final=True)
    os._exit(code)

def interrupted(number, frame):
    # A signal during Popen must not exit before the PID is available.
    global pending
    pending = 128 + number
    if child is not None:
        finish(pending)

pending = None
signals = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM, signal.SIGPIPE)
for number in signals:
    signal.signal(number, interrupted)
try:
    queue = select.kqueue()
    queue.control([select.kevent(1, select.KQ_FILTER_WRITE, select.KQ_EV_ADD | select.KQ_EV_CLEAR)], 0)
    if pending:
        finish(pending)
    child = subprocess.Popen([*shell, '-c', script], env=env, start_new_session=True,
                             stdout=subprocess.PIPE if routed else None,
                             stderr=subprocess.PIPE if routed or diagnostics else None)
    if pending:
        finish(pending)
    for stream, dest in ((child.stdout, 1), (child.stderr, 2)):
        if stream is not None:
            fd = stream.fileno()
            streams[fd] = stream, dest, policy.stream(dest) if routed else DiagnosticPaths()
            os.set_blocking(fd, False)
            queue.control([select.kevent(fd, select.KQ_FILTER_READ, select.KQ_EV_ADD)], 0)
    try:
        queue.control([select.kevent(child.pid, select.KQ_FILTER_PROC, select.KQ_EV_ADD, select.KQ_NOTE_EXIT)], 0)
    except ProcessLookupError:
        if child.poll() is None:
            raise
    while child.poll() is None:
        timeout = 1.0
        for _, dest, buffer in streams.values():
            if buffer.deadline is not None:
                remaining = buffer.deadline - time.monotonic()
                if remaining <= 0:
                    send(dest, buffer.expire())
                else:
                    timeout = min(timeout, remaining)
        for event in queue.control(None, 4, timeout):
            if event.filter == select.KQ_FILTER_WRITE and event.flags & select.KQ_EV_EOF:
                finish(129)
            if event.filter == select.KQ_FILTER_READ:
                forward(event.ident)
except Exception as error:
    try:
        print('mac-project: 启动命令或断线监听失败：%s' % type(error).__name__, file=sys.stderr)
    finally:
        finish(1)
finish(child.returncode if child.returncode >= 0 else 128 - child.returncode, flush=True)
'''


def main(proposed=None):
    action = sys.argv[1] if len(sys.argv) > 1 else None
    args = sys.argv[2:]
    if action == 'watch':
        # Revalidate the original sshd source and the pinned device on every
        # reconnect. The digest can only observe one window, never run tools.
        user, home, identity = registration()
        if len(args) != 2 or args[0] != identity or not re.fullmatch('[0-9a-f]{64}', args[1]):
            raise SystemExit('无法确认窗口监听的 Mac 身份。')
        slot = peer_slot(identity)
        # Do not consume another tool slot on the shared MaxSessions budget.
        ssh = ssh_options('')
        remote = shlex.join(['cvm-watch-v1:' + args[1], user, home])
        os.execv(SSH[0], [ssh[0], '-o', 'ControlPath=none', '-o', 'ControlMaster=no', '-o', 'ControlPersist=no',
                          '-o', 'ServerAliveInterval=10', '-o', 'ServerAliveCountMax=2',
                          *ssh[1:], alias_for(slot), remote])
    token = os.environ.get('CVM_GRANT', '')
    if not re.fullmatch(r'[0-9a-f]{64}|(?:w-)?[0-9a-f]{64}\.[0-9a-f]{32}', token):
        raise SystemExit('缺少 Mac 目录授权，请从 Mac 项目目录重新启动。')
    if action == 'sftp':
        # sshfs invokes this transport again on reconnect. Ignore its SSH argv,
        # recheck the original binding and request the project's restricted SFTP transport.
        if '.' in token or not re.fullmatch('[0-9a-f]{64}', os.environ.get('MAC_PROJECT_PEER', '')):
            raise SystemExit('SSHFS 缺少项目会话身份。')
        project = os.environ.get('MAC_PROJECT_DIR', '')
        if not project.startswith('/'):
            raise SystemExit('SSHFS 缺少项目目录。')
        user, home, identity = registration()
        slot = peer_slot(identity)
        os.execv(SSH[0], [*ssh_options(slot), '-o', 'ServerAliveInterval=10', '-o', 'ServerAliveCountMax=2',
                          alias_for(slot), shlex.join(['cvm-sftp-v2:' + token, user, home, project])])
    if not (action == 'check' and len(args) <= 1 or action in ('exec', 'search') and len(args) == 2):
        raise SystemExit('Usage: mac-project check [PROJECT] | mac-project exec|search /absolute/project/path "command"')
    if args:
        project = args[0]
        if not project.startswith('/') or '\x00' in project or '\n' in project:
            raise SystemExit('Give the full absolute Mac project path; ~ is not expanded here.')
    user, home, identity = registration(proposed)
    in_session = any(os.environ.get(k) for k in ('MAC_PROJECT_DIR', 'MAC_PROJECT_MOUNT', 'MAC_PROJECT_PEER'))
    if action == 'check':
        # Keep the detailed host/account report in the management terminal.
        program = VERIFY + 'print("OK")' if in_session and not args else VERIFY + CHECK
        args.append('OK' if in_session else identity)
    else:
        program = VERIFY + GUARD
        if in_session:
            args.extend(tool_environment())
    protocol = 'cvm-search-v3' if action == 'search' else 'cvm-tool-v2'
    remote = shlex.join([protocol + ':' + token, user, home, project if len(args) > 1 else '', program, *args])
    slot = peer_slot(identity)
    # Reuse the host's master, but never start a shared persistent master
    # inside a window's disposable private mount namespace.
    options = ssh_options(slot)
    if os.environ.get('CVM_SESSION_ID'):
        options += ['-o', 'ControlMaster=no', '-o', 'ControlPersist=no']
    os.execv(SSH[0], [*options, alias_for(slot), remote])


if __name__ == '__main__':
    main()
