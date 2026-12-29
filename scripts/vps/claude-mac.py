#!/usr/bin/python3
# cvm: numbered-mac-registration-v1
# cvm: sparse-mac-registration-v2
"""Run native VPS Claude against a live SSHFS projection of the Mac project."""
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import select
import shlex
import signal
import socket
import subprocess
import sys
import time


REQUIRED_MOUNT_OPTIONS = (
    'contain_symlinks', 'reconnect',
    'dir_cache=yes', 'dcache_timeout=2', 'direct_io', 'sshfs_sync',
    'attr_timeout=2', 'entry_timeout=10', 'negative_timeout=2',
    'ssh_command=/usr/local/bin/mac-project sftp',
)
PEER_PATTERN = r'(?:(?:[ab]|m(?:[3-9]|[1-9][0-9]+))-)?[0-9a-f]{64}'
TICKET = r'[0-9a-f]{64}\.[0-9a-f]{32}'
PROJECT_HINT = '当前项目命令运行于 macOS，使用 Bash 3.2 和 BSD 命令行工具。'
SETTINGS_LIMIT = 2 * 1024 * 1024


def check_settings(settings, source):
    if not isinstance(settings, dict):
        raise RuntimeError('%s 应为 JSON 对象' % source)
    if settings.get('disableAllHooks') or settings.get('allowManagedHooksOnly'):
        raise RuntimeError('%s 限制用户 Hook，无法保证项目命令路由。' % source)
    permissions = settings.get('permissions', {})
    if not isinstance(permissions, dict):
        raise RuntimeError('%s 的 permissions 必须为 JSON 对象。' % source)
    if permissions.get('additionalDirectories', []) != []:
        raise RuntimeError('%s 的 permissions.additionalDirectories 扩大了项目读写范围。' % source)
    env = settings.get('env', {})
    if not isinstance(env, dict):
        raise RuntimeError('%s 的 env 必须为 JSON 对象。' % source)
    if any(k in env for k in ('MAC_PROJECT_PEER', 'MAC_PROJECT_MOUNT', 'MAC_PROJECT_DIR', 'SSH_CONNECTION', 'CVM_GRANT')):
        raise RuntimeError('%s 不能覆盖 Mac 路由变量。' % source)
    if env.get('CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS', '1') != '1':
        raise RuntimeError('%s 的 env 与项目会话关闭 Git 快照的设置冲突，请核对 CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS。' % source)
    for name in ('CLAUDE_CODE_SIMPLE', 'CLAUDE_CODE_SAFE_MODE'):
        if str(env.get(name, '')).lower() in ('1', 'true', 'yes', 'on'):
            raise RuntimeError('%s 的 %s 会禁用路由 Hook。' % (source, name))


def check_overrides(args):
    # Called in the actual working directory, including relative --settings paths.
    seen_settings = False
    for index, arg in enumerate(args):
        if arg == '--':
            break
        flag, equal, value = arg.partition('=')
        if flag in ('--bare', '--safe-mode'):
            raise RuntimeError('%s 会禁用路由 Hook。' % flag)
        if flag == '--add-dir':
            raise RuntimeError('Mac 项目会话不允许 --add-dir 扩大读写范围。')
        if flag not in ('--settings', '--setting-sources'):
            continue
        if not equal:
            if index + 1 == len(args):
                raise RuntimeError('%s 缺少参数。' % flag)
            value = args[index + 1]
        if flag == '--setting-sources':
            if 'user' not in value.split(','):
                raise RuntimeError('--setting-sources 必须包含 user 才能加载路由 Hook。')
        else:
            if seen_settings:
                raise RuntimeError('Mac 项目会话只接受一个 --settings。')
            seen_settings = True
            if not value.lstrip().startswith('{'):
                path = Path(value)
                if not path.is_file() or path.stat().st_size > SETTINGS_LIMIT:
                    raise RuntimeError('--settings 需要不超过 2 MiB 的普通文件。')
                value = path.read_text()
            check_settings(json.loads(value), '--settings')


def hook_argv(script, direct, post=False):
    """Use only the two known launch forms, never execute arbitrary settings text."""
    if direct:
        return ['/usr/bin/python3', '-I', '-S', str(script)]
    return ['/bin/sh', '-c', ('/usr/bin/python3 -I -S ' if post else '/usr/bin/python3 ') + shlex.quote(str(script))]


def check_hook_script(script, timeout, direct=True):
    """Run the hook without executing its rewritten command. Reject silent success."""
    if type(timeout) not in (int, float) or not 0 < timeout < float('inf'):
        raise RuntimeError('Bash 路由 Hook 的 timeout 必须为正数。')
    for tool in ('Bash', 'Monitor'):
        event = {'tool_name': tool, 'permission_mode': 'default', 'tool_input': {'command': 'uname -s'}}
        probe = subprocess.run(
            hook_argv(script, direct), input=json.dumps(event),
            env=dict(os.environ, MAC_PROJECT_DIR='/doctor/project', MAC_PROJECT_MOUNT='/doctor/mount'),
            capture_output=True, text=True, timeout=min(timeout, 10),
        )
        try:
            output = json.loads(probe.stdout)['hookSpecificOutput']
            command = output['updatedInput']['command']
            if (not probe.returncode and output['hookEventName'] == 'PreToolUse' and output['permissionDecision'] == 'ask'
                    and isinstance(command, str)
                    and shlex.split(command) == [str(Path.home() / '.local/bin/mac-run'), 'uname -s']):
                continue
        except (ValueError, KeyError, TypeError):
            pass
        raise RuntimeError('%s 路由脚本自检失败，请核对脚本版本和输出。' % tool)


def hook_entries(settings, event, script):
    return [(group.get('matcher'), item) for group in settings.get('hooks', {}).get(event, [])
            for item in group['hooks']
            if script.name in str(item.get('command', '')) or script.name in str(item.get('args', ''))]


def command_matches(item, script, post=False):
    argv = hook_argv(script, True)
    if 'args' in item:
        return item.get('command') == argv[0] and item['args'] == argv[1:]
    # The original template stored a literal command, without shell quoting.
    return item.get('command') == ' '.join(argv if post else [argv[0], argv[-1]])


def result_hook_ready(settings, script):
    try:
        [(matcher, item)] = hook_entries(settings, 'PostToolUse', script)
    except (AttributeError, TypeError, KeyError, ValueError):
        return False
    return (matcher == 'Bash' and command_matches(item, script, post=True)
            and {k: v for k, v in item.items() if k not in ('command', 'args')} == {'type': 'command', 'timeout': 10})


def check_routing(cli, *, diagnostic=False):
    """Check the supported user hook before opening a Mac project. Never edit settings."""
    directory = Path.home() / '.claude'
    script = directory / 'hooks/route-bash-to-mac.py'
    if not script.is_file() or not os.access(script, os.R_OK):
        raise RuntimeError('Bash 路由脚本缺失或不可读，请核对 cvm install vps。')
    settings = json.loads((directory / 'settings.json').read_text())
    check_settings(settings, '用户设置')
    if not result_hook_ready(settings, script):
        detail = '未确认 Bash 返回脱敏，请按 docs/setup-vps.md 第 5 节核对 PostToolUse 注册。'
        if diagnostic:
            raise RuntimeError(detail)
        print('WARN  ' + detail, file=sys.stderr)
    try:
        entries = hook_entries(settings, 'PreToolUse', script)
    except (AttributeError, TypeError, KeyError) as error:
        raise RuntimeError('PreToolUse 配置格式错误') from error
    if len(entries) != 1 or entries[0][0] not in ('Bash', 'Bash|Monitor'):
        raise RuntimeError('请按 examples/claude-settings.json 注册唯一的 Bash|Monitor 路由 Hook。')
    matcher, hook = entries[0]
    if (not command_matches(hook, script) or hook.get('type') != 'command'
            or hook.get('onFailure') != 'block' or hook.get('async') or hook.get('asyncRewake')
            or 'if' in hook or 'shell' in hook):
        raise RuntimeError('Bash 路由 Hook 必须同步、无条件，并设置 onFailure 为 block。')
    # session_env overrides the inherited Git flag before exec. Settings
    # files, unlike the parent shell, can reintroduce a conflicting value.
    inherited = dict(os.environ, CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS='1')
    inherited.pop('CVM_GRANT', None)
    inherited.pop('SSH_CONNECTION', None)  # supplied by sshd, never by settings
    check_settings({'env': inherited}, '启动环境')
    managed = Path('/etc/claude-code')
    for path in [managed / 'managed-settings.json', *(managed / 'managed-settings.d').glob('*.json')]:
        if path.is_file():
            check_settings(json.loads(path.read_text()), path)
    # The probes share no input. Complete both before opening a mount, and
    # join the worker before the launcher forks its exit watcher.
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(1) as pool:
        version_check = pool.submit(subprocess.run, [cli, '--version'], stdin=subprocess.DEVNULL,
                                    text=True, capture_output=True, timeout=10)
        check_hook_script(script, hook.get('timeout', 10), 'args' in hook)
        version = version_check.result()
    match = re.match(r'^(\d+)\.(\d+)\.(\d+)\b', version.stdout.strip())
    if version.returncode or not match or tuple(map(int, match.groups())) < (2, 1, 314):
        raise RuntimeError('当前桥接要求 Claude Code 2.1.314 或更新版本，请核对 CLI 版本。')
    if matcher == 'Bash':
        raise RuntimeError('旧 Bash Hook 不能保证 Monitor 命令在 Mac 执行，请按 docs/setup-vps.md 第 5 节改为 Bash|Monitor。')
    return matcher


def mount_options_outdated(options):
    """Reject implicit defaults as well as conflicting cache or link options."""
    conflicts = {b'no_reconnect', b'auto_cache', b'no_contain_symlinks', b'follow_symlinks', b'transform_symlinks'}
    return not conflicts.isdisjoint(options) or any(o.encode() not in options for o in REQUIRED_MOUNT_OPTIONS)


def needs_mount_upgrade(session, source):
    """Only reuse a mount with a verifiable option list from our SSHFS process."""
    for process in Path('/proc').iterdir():
        if not process.name.isdigit():
            continue
        try:
            if process.stat().st_uid != os.geteuid():
                continue
            args = (process / 'cmdline').read_bytes().split(b'\0')
            if len(args) < 5 or args[0] != b'/usr/bin/sshfs' or args[2:4] != [os.fsencode(session), b'-o']:
                continue
            options = args[4].split(b',')
            # A detached generation may still have a process for this same path.
            if b'fsname=' + os.fsencode(source) not in options:
                continue
            return len(args) != 6 or args[-1] != b'' or mount_options_outdated(options)
        except OSError:
            continue
    return True


def too_broad(project):
    """/, /Users, a home folder, /Volumes or a whole disk is not a project."""
    parts = PurePosixPath(project).parts
    return len(parts) <= 2 or (parts[1] in ('Users', 'Volumes') and len(parts) <= 3)


def mounts():
    entries = {}
    for line in Path('/proc/self/mountinfo').read_text().splitlines():
        left, _, right = line.partition(' - ')
        fields, fs = left.split(), right.split()
        if len(fields) < 6 or not fields[4].startswith('/') or len(fs) < 3:
            raise OSError('无法核实 VPS 挂载表。')
        name = re.sub(r'\\([0-7]{3})', lambda match: chr(int(match[1], 8)), fields[4])
        entries[Path(name)] = tuple(fs[:2])
    if not entries:
        raise OSError('VPS 挂载表为空。')
    return entries


def owned(point, mount):
    key = point.name
    return (re.fullmatch('[0-9a-f]{64}', key) is not None and mount[0] == 'fuse.sshfs'
            and re.fullmatch('mac-project-' + key + '(?:-' + PEER_PATTERN + ')?(?:-g[0-9a-f]{64})?', mount[1]) is not None)


def device_control(control, peer):
    """Keep session PID records and the startup lock private to the selected device."""
    if not re.fullmatch(PEER_PATTERN, peer):
        raise ValueError('无效的 Mac 回连身份')
    return control / 'devices' / peer if peer.startswith(('b-', 'm')) else control


def project_binding(project, peer):
    """Only the bridge needs the device label. Scope the CLI's binding to one project."""
    if '-' in peer:
        return hashlib.sha256(peer.encode() + b'\0' + project).hexdigest()
    return peer


def project_mount(control, project, peer):
    """All devices use projects/<hash>. A keeps its original path for --continue."""
    if peer.startswith(('b-', 'm')):
        project = project_binding(project, peer).encode() + b'\0' + project
        if peer.startswith('m'):
            project = peer.partition('-')[0].encode() + b'-\0' + project
    return control / 'projects' / hashlib.sha256(project).hexdigest()


def device_source(key, peer):
    # Keep the existing single-Mac source. Do not put A/B labels in mount tables.
    return 'mac-project-' + key + '-' + project_binding(key.encode(), peer)


def mount_source(key, peer):
    token = os.environ.get('CVM_GRANT', '')
    if not re.fullmatch('[0-9a-f]{64}', token) and not re.fullmatch(TICKET, token):
        raise RuntimeError('SSHFS 缺少有效的 Mac 目录授权。')
    return grant_source(key, peer, token.encode())


def grant_source(key, peer, token):
    shared = token.partition(b'.')[0]
    generation = shared[2:].decode() if shared.startswith(b'w-') else hashlib.sha256(shared).hexdigest()
    return device_source(key, peer) + '-g' + generation


def tool_ticket(ticket):
    """The CLI can identify the mount generation but cannot request its SFTP transport."""
    shared, _, window = ticket.partition('.')
    return 'w-' + hashlib.sha256(shared.encode()).hexdigest() + '.' + window


def belongs_to(control, point, mount, peer):
    return (point.parent == control / 'projects' and owned(point, mount)
            and mount[1].split('-g')[0] == device_source(point.name, peer))


def release_idle_mount(control, point, mount, peer, *, on_exit=False):
    """Return None only for a transient busy unmount. Never force or detach."""
    if not belongs_to(control, point, mount, peer):
        return False
    try:
        with (control / 'mounts' / (point.name + '.lock')).open('a') as lock:
            # Concurrent exits must take turns. The first may still have
            # observed the second CLI alive. Cleanup of other projects skips
            # held locks so two simultaneous starts cannot deadlock.
            fcntl.flock(lock, fcntl.LOCK_EX if on_exit else fcntl.LOCK_EX | fcntl.LOCK_NB)
            if project_busy(control, point, peer, mount[1]) or mounts().get(point) != mount:
                return False
            result = subprocess.run(['/usr/bin/fusermount3', '-u', str(point)],
                                    stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
                                    env=dict(os.environ, LC_ALL='C'))
            if on_exit and result.returncode and b'busy' in (result.stderr or b'').lower():
                return None
            return result.returncode == 0 and point not in mounts()
    except (OSError, subprocess.TimeoutExpired):
        return False


def release_idle_mounts(control, current, peer):
    for point, mount in mounts().items():
        if point != current:
            release_idle_mount(control, point, mount, peer)


def exited(fd, timeout=None):
    events = select.poll()
    events.register(fd, select.POLLIN)
    return any(event & (select.POLLIN | select.POLLHUP) for _, event in events.poll(timeout))


def window_event(fd, peer, key, connection, ready=None):
    """Only accept an exact closure receipt from the originating Mac.

    EOF, loss of Tailscale, a stale SSH registration and timeouts are all
    inconclusive. Monitor the pidfd even during connection setup and backoff.
    """
    command = ['/usr/local/bin/mac-project', 'watch', peer, key]
    env = dict(PATH='/usr/bin:/bin', SSH_CONNECTION=connection)
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env=env) as job:
        try:
            stream = job.stdout.fileno()
            events = select.poll()
            events.register(fd, select.POLLIN)
            events.register(stream, select.POLLIN)
            data = b''
            live = ('live ' + key + '\n').encode()
            closed = ('closed ' + key + '\n').encode()
            deadline = time.monotonic() + 25
            while True:
                delay = max(0, int(1000 * (deadline - time.monotonic())))
                readable = events.poll(delay)
                if not readable or any(n == fd for n, _ in readable):
                    return False
                chunk = os.read(stream, 256)
                if not chunk:
                    return data == closed and job.wait(timeout=2) == 0
                data += chunk
                while data.startswith(live):
                    data = data[len(live):]
                    if ready:
                        ready()
                        ready = None
                    deadline = time.monotonic() + 45
                if not (live.startswith(data) or closed.startswith(data)):
                    return False
        finally:
            if job.poll() is None:
                job.kill()


def follow_window(fd, peer, key, connection, startup=None, *, on_live=None):
    delay = 1000
    registration = startup

    def confirm():
        nonlocal startup, on_live, delay
        delay = 1000
        if startup:
            startup.sendall(b'1')
            startup = None
        if on_live:
            on_live()
            on_live = None

    while not exited(fd, 0):
        try:
            closed = window_event(fd, peer, key, connection, confirm)
        except (OSError, subprocess.TimeoutExpired):
            closed = False
        if startup is not None:
            # Never start a project with an unconfirmed monitor. The parent
            # aborts before mounting and its pidfd still drives final cleanup.
            try:
                startup.sendall(b'0')
            except OSError:
                pass
            return
        if closed:
            if registration is not None:
                # Do not interrupt sshfs while the launcher holds the mount
                # lock. The private view is sent just before exec. EOF also
                # wakes this poll if startup fails without registering a view.
                barrier = select.poll()
                barrier.register(registration, select.POLLIN)
                barrier.register(fd, select.POLLIN)
                if any(n == fd for n, _ in barrier.poll()):
                    return
            # This descriptor was opened by the launcher itself before exec.
            # Never signal a process group, session list or numeric PID.
            try:
                signal.pidfd_send_signal(fd, signal.SIGTERM)
                if not exited(fd, 2000):
                    signal.pidfd_send_signal(fd, signal.SIGKILL)
            except ProcessLookupError:
                return
            except OSError:
                pass  # Still wait for exit or retry via this same pidfd.
            else:
                return
        if exited(fd, delay):
            return
        delay = min(15000, 2 * delay)


def stop_remaining(namespace, proc=Path('/proc')):
    """Reap only the CLI's private mount view. Never signal the host or another window."""
    target = os.fstat(namespace)
    if os.path.samestat(target, (proc / 'self/ns/mnt').stat()):
        return
    # Pin the mount namespace until the final pass to prevent inode reuse.
    # Recheck after pidfd_open so PID recycling cannot select a different job.
    for sig in (signal.SIGTERM, signal.SIGKILL):
        found = False
        for process in proc.iterdir():
            if not process.name.isdecimal() or int(process.name) <= 1:
                continue
            path = process / 'ns/mnt'
            try:
                if process.stat().st_uid != os.geteuid() or not os.path.samestat(target, path.stat()):
                    continue
                child = os.pidfd_open(int(process.name))
                try:
                    if os.path.samestat(target, path.stat()):
                        signal.pidfd_send_signal(child, sig)
                        found = True
                finally:
                    os.close(child)
            except OSError:
                continue
        if not found:
            return
        if sig == signal.SIGTERM:
            time.sleep(0.3)


def wait_for_exit(fd, control, session, source, peer, window=None, startup=None):
    """Wait on the exact process (including exec), never the terminal or a reused PID."""
    if window:
        follow_window(fd, peer, *window, startup=startup)
    if not exited(fd):
        return False
    # Only this detached helper has a timeout, and only after CLI exit.
    signal.alarm(45)
    if startup is not None:
        # A failed launch may have exited before entering the namespace.
        try:
            _, handles, _, _ = socket.recv_fds(startup, 1, 1)
            for handle in handles:
                try:
                    stop_remaining(handle)
                finally:
                    os.close(handle)
        except OSError:
            pass
        finally:
            startup.close()
    return retry_release(control, lambda: release_idle_mount(control, session, source, peer, on_exit=True))


def retry_release(control, attempt):
    # Retry only in this detached waiter, never on the launch or tool path.
    # Sleep outside both locks. A new window may have opened in the meantime.
    for delay in (0, .1, .2, .4, .8, 1.6):
        if delay:
            time.sleep(delay)
        try:
            directory = lock_startup(control)
        except BlockingIOError:
            continue
        try:
            released = attempt()
            if released is not None:
                return released
        finally:
            os.close(directory)
    return False


def watch_exit(control, session, peer, *, report=False):
    """Arm before unshare. Keep the CLI's PID, TTY, exit status and signals intact."""
    # Load the same launcher before acknowledging startup. The detached child
    # receives the pidfd, never SSH handles, startup locks or the raw grant.
    program = """
import json, os, runpy, socket, sys
from pathlib import Path
wait = runpy.run_path(sys.argv[1])['wait_for_exit']
point, source, peer, report, window = json.load(sys.stdin)
if os.fork():
    os._exit(0)
channel = socket.socket(fileno=int(sys.argv[3])) if window else None
released = wait(int(sys.argv[2]), Path.cwd(), Path(point), ('fuse.sshfs', source), peer, window, channel)
if released and report:
    os.write(1, b'released')
"""
    source = mount_source(session.name, peer)
    ticket = os.environ['CVM_GRANT']
    window = None
    if re.fullmatch(TICKET, ticket):
        window = [hashlib.sha256(ticket.encode()).hexdigest(), os.environ.get('SSH_CONNECTION', '')]
    parent = child = None
    try:
        fd = os.pidfd_open(os.getpid())
        try:
            if window:
                signal.pidfd_send_signal(fd, 0)
                parent, child = socket.socketpair()
            fds = (fd, child.fileno()) if window else (fd,)
            result = subprocess.run(
                [sys.executable, '-I', '-S', '-c', program, os.path.abspath(__file__), *map(str, fds)],
                cwd=control, env={'PATH': '/usr/bin:/bin'}, pass_fds=fds, start_new_session=True,
                input=json.dumps([str(session), source, peer, report, window]).encode(),
                stdout=None if report else subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
            if result.returncode == 0:
                if not window:
                    return True
                child.close()
                parent.settimeout(27)
                if parent.recv(1) == b'1':
                    channel, parent = parent, None
                    return channel
        finally:
            os.close(fd)
            if child is not None:
                child.close()
            if parent is not None:
                parent.close()
    except (AttributeError, OSError, subprocess.TimeoutExpired):
        pass
    print('WARN  无法监听会话退出，请在退出后用 scripts/cvm sessions 核对挂载。', file=sys.stderr)
    return False


def project_busy(control, point, peer, source):
    # A private mount view need not keep the host mount busy.
    return any(project_mount(control, os.fsencode(row['project']), peer) == point
               for row in active_sessions(control, peer=peer, source=source))


def probe_mount(session):
    # A fresh negative lookup reaches SFTP even when the mount root's stat is cached.
    try:
        result = subprocess.run(
            ['/usr/bin/python3', '-c',
             'import os, sys\nos.chdir(sys.argv[1])\ntry: os.stat(sys.argv[2])\nexcept FileNotFoundError: pass',
             str(session), '.cvm-probe-' + os.urandom(12).hex()],
            stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=12,
        )
    except subprocess.TimeoutExpired:
        return 'SSHFS 探测超时'
    if result.returncode:
        return result.stderr.strip().splitlines()[-1] if result.stderr.strip() else 'SSHFS 探测失败'
    return None


def run_mount(argv, env):
    # sshfs starts its SFTP connection before daemonizing. Keep both outside
    # the first window's terminal session so other windows retain open handles.
    return subprocess.run(argv, stdin=subprocess.DEVNULL, text=True, capture_output=True,
                          timeout=35, env=env, start_new_session=True)


def mount_project(project, session, peer):
    """Keep cwd/history stable. Only the mount source changes when the peer changes."""
    key = session.name
    source = mount_source(key, peer)
    expected = ('fuse.sshfs', source)
    locks = session.parent.parent / 'mounts'
    locks.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (locks / (key + '.lock')).open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        mount = mounts().get(session)
        if mount is not None:
            if not owned(session, mount):
                raise RuntimeError('项目挂载点被其他文件系统占用，未卸载。')
            if mount != expected:
                reason = '挂载属于旧版本或其他 Mac'
            elif needs_mount_upgrade(session, source):
                reason = '无法确认旧挂载的 contain_symlinks、reconnect 或缓存参数'
            else:
                reason = probe_mount(session)
            if reason:
                if mounts().get(session) != mount:
                    raise RuntimeError('检查期间挂载已变更，请核对后重新启动。')
                # Only a verified replacement generation of this exact device
                # and directory can detach an old mount held by an orphan cwd.
                expired = mount != expected and mount[1].startswith(device_source(key, peer) + '-g')
                if mount == expected and project_busy(session.parent.parent, session, peer, source):
                    raise RuntimeError('%s，同一轮授权仍有会话，保留现有挂载。' % reason)
                if expired:
                    # A delayed, already revoked start must not detach a newer mount.
                    checked = subprocess.run(['/usr/local/bin/mac-project', 'check', project],
                                             stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=25)
                    if checked.returncode or checked.stdout.strip() != peer or mounts().get(session) != mount:
                        raise RuntimeError('更换旧挂载前授权或挂载发生变化。')
                released = subprocess.run(
                    ['/usr/bin/fusermount3', '-uz' if expired else '-u', str(session)],
                    stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=10,
                )
                if released.returncode or session in mounts():
                    raise RuntimeError('%s，无法正常卸载。保留正在使用的会话，请退出该项目后重试。%s'
                                       % (reason, released.stderr.strip()))
                mount = None
        if mount is None:
            if session.is_symlink():
                raise RuntimeError('项目挂载点不能是符号链接。')
            session.mkdir(mode=0o700, parents=True, exist_ok=True)
            if any(session.iterdir()):
                raise RuntimeError('项目挂载目录非空，请先核对，未覆盖文件。')
            options = [
                'fsname=' + source, 'idmap=user',
                'BatchMode=yes', 'ConnectTimeout=10',
                'ServerAliveInterval=10', 'ServerAliveCountMax=2',
                *REQUIRED_MOUNT_OPTIONS, 'nodev', 'nosuid',
            ]
            env = dict(os.environ, MAC_PROJECT_PEER=project_binding(project.encode(), peer),
                       MAC_PROJECT_DIR=project, MAC_PROJECT_MOUNT=str(session))
            env['CVM_GRANT'] = env['CVM_GRANT'].partition('.')[0]
            alias = 'mac-project-2' if peer.startswith('b-') else 'mac-project'
            if peer.startswith('m'):
                alias += '-' + peer[1:].partition('-')[0]
            mounted = run_mount(['/usr/bin/sshfs', alias + ':' + project, str(session),
                                 '-o', ','.join(options)], env)
            if mounted.returncode:
                if 'contain_symlinks' in mounted.stderr:
                    raise RuntimeError('无法启用 contain_symlinks，请按 docs/setup-vps.md 核对 SSHFS。'
                                       + mounted.stderr.strip())
                raise RuntimeError('SSHFS 挂载失败：' + mounted.stderr.strip())
            failure = probe_mount(session)
            if failure:
                raise RuntimeError('新挂载不可用：' + failure)
        # Enter while locked and re-check after chdir, including a lost mount during stat.
        os.chdir(session)
        if mounts().get(session) != expected:
            raise RuntimeError('项目挂载已消失或来源不一致，拒绝使用 VPS 本地目录。')


def private_projects(session):
    """Give native file tools a private view of this exact SSHFS instance.

    Keep uid/gid and the stable CLI path. No host mounts or host privileges
    change. An old process cannot see a replacement mounted at the same name.
    """
    import ctypes
    if sys.platform != 'linux' or not os.geteuid() or not os.path.samefile('.', session):
        raise RuntimeError('项目挂载上下文无效。')
    libc = ctypes.CDLL(None, use_errno=True)

    def checked(value):
        if value == -1:
            number = ctypes.get_errno()
            raise OSError(number, os.strerror(number))

    uid, gid = os.geteuid(), os.getegid()
    # CLONE_NEWUSER | CLONE_NEWNS. Map just the calling user. exec of the
    # ordinary CLI drops the temporary capabilities in the new user namespace.
    checked(libc.unshare(0x10000000 | 0x00020000))
    Path('/proc/self/setgroups').write_text('deny')
    Path('/proc/self/uid_map').write_text('%d %d 1\n' % (uid, uid))
    Path('/proc/self/gid_map').write_text('%d %d 1\n' % (gid, gid))
    checked(libc.mount(None, b'/', None, 0x40000 | 0x4000, None))  # MS_PRIVATE | MS_REC
    # MS_NOSUID | MS_NODEV | MS_NOEXEC. The staging directory must be writable.
    checked(libc.mount(b'tmpfs', os.fsencode(session.parent), b'tmpfs', 14, b'mode=0700,size=64k'))
    session.mkdir(mode=0o700)
    # cwd pins the original mount even after tmpfs hides its parent.
    checked(libc.mount(b'.', os.fsencode(session), None, 0x1000, None))  # MS_BIND
    if not os.path.samefile('.', session) or list(session.parent.iterdir()) != [session]:
        raise RuntimeError('未能隔离其他项目挂载。')
    os.chdir(session)
    checked(libc.prctl(38, 1, 0, 0, 0))  # PR_SET_NO_NEW_PRIVS


def cli_command(cli, args, *, project):
    """Keep the caller's file permissions and settings intact on both entry paths."""
    if not project:
        return [cli, *args]
    check_overrides(args)
    for arg in args:
        if arg == '--':
            break
        if arg.partition('=')[0] in ('--system-prompt', '--system-prompt-file',
                                     '--append-system-prompt', '--append-system-prompt-file'):
            return [cli, *args]
    return [cli, '--append-system-prompt', PROJECT_HINT, *args]


def session_env(environ, wrappers, project=None, mount=None):
    """Project variables and tool wrappers exist only in Mac project sessions."""
    env = dict(environ)
    env.pop('CVM_SESSION_ID', None)
    env.pop('CVM_REQUIRE_MAC_ROUTE', None)
    path = [entry for entry in env.get('PATH', '').split(':') if entry and entry != wrappers]
    if project is None:
        env.pop('CVM_GRANT', None)
        env.pop('MAC_PROJECT_PEER', None)
        env.pop('MAC_PROJECT_DIR', None)
        env.pop('MAC_PROJECT_MOUNT', None)
        env.pop('USE_BUILTIN_RIPGREP', None)
    else:
        # The CLI and its local tools do not need the terminal client's addresses.
        for key in ('SSH_CLIENT', 'SSH_CONNECTION', 'SSH_TTY', 'SSH_AUTH_SOCK'):
            env.pop(key, None)
        env['MAC_PROJECT_DIR'] = project
        env['MAC_PROJECT_MOUNT'] = mount
        env['USE_BUILTIN_RIPGREP'] = '0'
        # Suppress the CLI's automatic gitStatus context, including Git user.
        # Never change Git's own config, author or committer environment.
        env['CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS'] = '1'
        # Native git and Glob/Grep calls resolve the Mac wrappers through PATH.
        path.insert(0, wrappers)
    env['PATH'] = ':'.join(path)
    return env


def registered_processes(control, proc=Path('/proc')):
    """Return only verified process paths grouped by device. No other Mac's project data."""
    folders = [control]
    devices = control / 'devices'
    if devices.is_symlink():
        raise OSError('设备记录目录异常。')
    try:
        folders.extend(path for path in devices.iterdir() if re.fullmatch(PEER_PATTERN, path.name))
    except FileNotFoundError:
        pass
    by_device = {}
    for folder in folders:
        records = folder / 'session-pids'
        if folder.is_symlink() or records.is_symlink():
            raise OSError('会话记录目录异常。')
        try:
            entries = list(records.iterdir())
        except FileNotFoundError:
            continue
        for entry in entries:
            match = re.fullmatch(r'([1-9][0-9]*)-[0-9a-f]{32}', entry.name)
            if not match:
                continue
            process = proc / match[1]
            try:
                if process.stat().st_uid != os.geteuid():
                    continue
                fields = (process / 'environ').read_bytes().split(b'\0')
            except (FileNotFoundError, ProcessLookupError):
                if process.exists():
                    raise OSError('无法核实登记进程。')
                continue
            if b'CVM_SESSION_ID=' + entry.name.encode() in fields:
                by_device.setdefault(folder, []).append(process)
    return by_device


def active_sessions(control, proc=Path('/proc'), *, prune=False, peer='', source=None, observed=None):
    """Look up only PIDs registered by our launcher. A random ID handles PID reuse."""
    sessions = []
    directory = (device_control(control, peer) if peer else control) / 'session-pids'
    try:
        records = list(directory.iterdir())
    except FileNotFoundError:
        return []
    for record in records:
        match = re.fullmatch(r'([1-9][0-9]*)-[a-f0-9]{32}', record.name)
        if not match:
            continue
        process = proc / match[1]
        try:
            fields = ((process / 'environ').read_bytes().split(b'\0')
                      if process.stat().st_uid == os.geteuid() else [])
        except (FileNotFoundError, ProcessLookupError, PermissionError) as error:
            if source or observed is not None or isinstance(error, PermissionError):
                # pidfd can fire before waitpid. Linux may deny environ for
                # the zombie even to the launcher. Never infer exit from EACCES.
                try:
                    state = (process / 'stat').read_bytes().rpartition(b') ')[2].split()[:1]
                except (FileNotFoundError, ProcessLookupError):
                    try:
                        process.stat()
                    except (FileNotFoundError, ProcessLookupError):
                        pass
                    else:
                        raise OSError('无法核实登记进程的会话信息，保留挂载。')
                else:
                    if state not in ([b'Z'], [b'X']):
                        raise OSError('无法核实登记进程的会话信息，保留挂载。')
            fields = []
        if b'CVM_SESSION_ID=' + record.name.encode() not in fields:
            if prune:
                record.unlink(missing_ok=True)
            continue
        project = next((f.split(b'=', 1)[1] for f in fields if f.startswith(b'MAC_PROJECT_DIR=/')), None)
        if not project:
            if source or observed is not None:
                raise OSError('会话缺少项目路径，保留挂载。')
            continue
        mount = project_mount(control, project, peer)
        if b'MAC_PROJECT_MOUNT=' + os.fsencode(mount) in fields:
            # An old Mosh process may still see a private copy of the previous
            # generation. Missing or ambiguous grants still count as busy.
            row = {'pid': int(process.name), 'project': os.fsdecode(project)}
            if observed is not None or source and '-g' in source:
                grants = [f.partition(b'=')[2] for f in fields if f.startswith(b'CVM_GRANT=')]
                grant = grants[0] if len(grants) == 1 else b''
                valid = re.fullmatch(rb'[a-f0-9]{64}|(?:w-)?[a-f0-9]{64}\.[a-f0-9]{32}', grant)
                actual = grant_source(mount.name, peer, grant) if valid else None
                if source and actual and actual != source:
                    continue
                if observed is not None:
                    current = observed.get(mount)
                    row['state'] = 'unknown'
                    if current is None:
                        row['state'] = 'missing'
                    elif actual and '-g' in current[1]:
                        if actual != current[1]:
                            row['state'] = 'previous'
                        elif grant.startswith(b'w-'):
                            # Compare to a local lease only in the Mac status UI.
                            # This fingerprint cannot authorize a command or watch.
                            row['window'] = hashlib.sha256(b'status\0' + grant).hexdigest()
                            row['state'] = 'current'
            sessions.append(row)
        elif source or observed is not None:
            raise OSError('会话挂载与项目路径不匹配，保留挂载。')
    return sorted(sessions, key=lambda item: (item['project'], item['pid']))


def enter_project(session):
    try:
        private_projects(session)
    except (OSError, RuntimeError) as error:
        raise SystemExit('VPS 无法隔离项目挂载，未启动 Claude。%s' % error)


def register_view(monitor):
    # Send from the launcher only, before exec closes the socket. Holding the
    # namespace fd prevents its ID from being recycled during cleanup.
    namespace = os.open('/proc/self/ns/mnt', os.O_RDONLY)
    try:
        socket.send_fds(monitor, [b'M'], [namespace])
    finally:
        os.close(namespace)


def launch_session(control, argv, env, *, peer='', monitor=None):
    # Serialize the final check through exec. Python closes the lock on exec,
    # so neither the CLI nor its children keep a lock during the conversation.
    records = device_control(control, peer) if peer else control
    records.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (records / 'sessions.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        directory = records / 'session-pids'
        directory.mkdir(mode=0o700, exist_ok=True)
        try:
            grant = env.get('CVM_GRANT', '')
            source = (grant_source(Path(env['MAC_PROJECT_MOUNT']).name, peer, grant.encode())
                      if peer and re.fullmatch('w-' + TICKET, grant) else None)
            active = active_sessions(control, prune=True, peer=peer, source=source)
        except OSError as error:
            # The conflict check is advisory. Never present missing visibility as an idle project.
            print('提醒：无法确认其他会话，请自行核对并发写入。%s' % error, file=sys.stderr)
            active = []
        others = [str(row['pid']) for row in active if row['project'] == env['MAC_PROJECT_DIR']]
        if others:
            print('提醒：同一项目已有会话（PID %s）。并发写入可能覆盖修改，请指定一个写入者或使用独立工作树。'
                  % ', '.join(others), file=sys.stderr)
        # Only the parent user namespace can inspect sibling CLI environments.
        # Keep sessions.lock across unshare and exec to serialize simultaneous starts.
        enter_project(Path(env['MAC_PROJECT_MOUNT']))
        if monitor is not None:
            register_view(monitor)
        record = directory / ('%d-%s' % (os.getpid(), os.urandom(16).hex()))
        env['CVM_SESSION_ID'] = record.name
        record.touch(mode=0o600, exist_ok=False)
        try:
            os.execve(argv[0], argv, env)
        finally:
            record.unlink(missing_ok=True)  # Only reached when exec fails.


def lock_startup(control):
    """Do not queue a loaded launcher behind a version change."""
    directory = os.open(control, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BaseException:
        os.close(directory)
        raise
    return directory  # close-on-exec


def main():
    if os.geteuid() == 0:
        raise SystemExit('Use the root dispatcher to start Claude as the ordinary claude user.')
    args = sys.argv[1:]
    project = None
    if args[:1] == ['--mac-project']:
        if (len(args) < 5 or args[2] != '--grant' or args[4] != '--'
                or not re.fullmatch(TICKET, args[3])):
            raise SystemExit('缺少有效的 Mac 目录授权，请更新 Mac 启动器。')
        project, grant, args = args[1], args[3], args[5:]
        if not project.startswith('/') or '\x00' in project or '\n' in project:
            raise SystemExit('Invalid absolute Mac project path.')
        if too_broad(project):
            raise SystemExit('请在具体项目目录中运行 claude；不挂载 /、整个用户目录或整块磁盘：' + project)

    # An existing deployment can alias this name to its original state directory.
    # Use the real path for mounts and tool routing to preserve cwd/session identity.
    control = (Path.home() / 'claude-vps-mac').resolve()
    wrappers = str(Path.home() / '.local/libexec/claude-mac')
    base = dict(os.environ)
    base.pop('CLAUDE_CONFIG_DIR', None)
    base.pop('CVM_GRANT', None)
    base['PATH'] = str(Path.home() / '.local/bin') + ':/usr/local/bin:/usr/bin:/bin'
    env = session_env(base, wrappers)
    # No tool allowlist: retain the native harness, including file tools and agents.
    cli = str(Path.home() / '.local/bin/claude')
    # The ordinary user's Claude settings choose the default permission mode.
    # Explicit flags supplied by the caller retain the native CLI's precedence.
    if project is None and args != ['--check-routing']:
        os.chdir(control)
        os.execve(cli, cli_command(cli, args, project=False), env)
    # Serialize against maintenance/enrollment before checking version-specific hooks.
    try:
        directory = lock_startup(control)
    except BlockingIOError:
        raise SystemExit('VPS 正在维护，未启动 Claude。请在维护完成后重新打开项目。')
    except OSError as error:
        raise SystemExit('VPS 回连 Mac 失败，无法访问登记目录。%s' % error)
    try:
        try:
            matcher = check_routing(cli, diagnostic=project is None)
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
            raise SystemExit('Bash 路由预检失败，未启动 Claude。%s' % error)
        if project is None:
            print('%s 路由 Hook 已注册，onFailure=block，Bash PostToolUse 已注册，CLI 版本符合要求' % matcher)
            return
        os.environ['CVM_GRANT'] = grant
        base['CVM_GRANT'] = tool_ticket(grant)
        try:
            checked = subprocess.run(
                ['/usr/local/bin/mac-project', 'check', project],
                stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=25,
            )
        except OSError as error:
            raise SystemExit('无法运行 mac-project，未启动 Claude。%s' % error)
        except subprocess.TimeoutExpired:
            raise SystemExit('VPS 回连 Mac 超时，请检查 Mac 是否在线、SSH 和 Tailscale 是否可用。')
        peer = checked.stdout.strip()
        if checked.returncode or not re.fullmatch(PEER_PATTERN, peer):
            raise SystemExit('VPS 回连 Mac 失败，未启动 Claude。' + (checked.stderr.strip() or '身份核验未通过'))
        if args in (['--version'], ['-v']):
            # The basic doctor checks the real entry and Mac grant. Only deep
            # diagnostics need a fresh SSHFS projection.
            os.chdir(control)
            for key in ('SSH_CLIENT', 'SSH_CONNECTION', 'SSH_TTY', 'SSH_AUTH_SOCK'):
                env.pop(key, None)
            os.execve(cli, [cli, *args], env)
        session = project_mount(control, project.encode(), peer)
        # Register before mounting so a failed probe or private namespace
        # setup also gets a cleanup attempt, in the original namespace.
        monitor = watch_exit(control, session, peer)
        if not monitor:
            raise SystemExit('无法监听窗口和会话退出，未挂载项目。请核对 Mac 受限入口、回连和 VPS pidfd 支持。')
        try:
            return start_project(control, project, session, peer, monitor, cli, args, base, wrappers)
        finally:
            monitor.close()
    finally:
        os.close(directory)


def start_project(control, project, session, peer, monitor, cli, args, base, wrappers):
    try:
        mount_project(project, session, peer)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        raise SystemExit('Mac 项目挂载检查失败，未启动 Claude。%s' % error)
    try:
        command = cli_command(cli, args, project=True)
    except (OSError, RuntimeError, ValueError) as error:
        raise SystemExit('CLI 参数与路由配置不兼容，未启动 Claude。%s' % error)
    release_idle_mounts(control, session, peer)
    # The cwd pins the host mount until unshare. Keep the per-project lock
    # from that point through PID registration and exec (close-on-exec).
    locks = control / 'mounts'
    locks.mkdir(mode=0o700, exist_ok=True)
    with (locks / (session.name + '.lock')).open('a') as starting:
        fcntl.flock(starting, fcntl.LOCK_SH)
        env = session_env(base, wrappers, project, str(session))
        env['MAC_PROJECT_PEER'] = project_binding(project.encode(), peer)
        return launch_session(control, command, env, peer=peer, monitor=monitor)


if __name__ == '__main__':
    main()
