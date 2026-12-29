"""VPS-side runtime checks, run as the ordinary Claude user, never as root."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import selectors
import shlex
import shutil
import signal
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

HOME = Path('/home/claude')
BRIDGE = '/usr/local/bin/mac-project'
LAUNCHER = str(HOME / '.local/bin/claude-mac')
CLI = str(HOME / '.local/bin/claude')
HOOK = str(HOME / '.claude/hooks/route-bash-to-mac.py')
SSH_CONFIG_DIR = Path('/etc/ssh/ssh_config.d')
RUN = str(HOME / '.local/bin/mac-run')
WRAPPERS = HOME / '.local/libexec/claude-mac'


def check(condition, detail):
    if not condition:
        raise ValueError(detail)


def invoke(argv, expected=0, stdin='', env=None):
    result = subprocess.run(argv, input=stdin, capture_output=True, text=True, timeout=25, env=env)
    if result.returncode != expected and result.stderr.startswith(('深检要求 ', 'mac-project:')):
        raise ValueError(result.stderr.strip())
    check(result.returncode == expected, '%s 退出码 %d，预期 %d' % (argv[0], result.returncode, expected))
    if expected == 1:
        # A bridge failure can also exit 1. A real no-match has no output.
        check(not result.stdout and not result.stderr, 'rg 返回了额外输出，无法确认搜索无匹配。')
    return result.stdout.strip()


def verified(path, checksums):
    file = Path(path)
    return (file.is_file() and not file.is_symlink() and
            hashlib.sha256(file.read_bytes()).hexdigest() == checksums.get(path))


def memory(path=Path('/proc/meminfo')):
    try:
        rows = path.read_text().splitlines()
    except OSError:
        return None
    values = {}
    for row in rows:
        field = re.fullmatch(r'(MemTotal|MemAvailable):\s+(\d+) kB', row)
        if field:
            values[field[1]] = int(field[2]) // 1024
    if values.get('MemTotal') and 'MemAvailable' in values:
        return [values['MemAvailable'], values['MemTotal']]
    return None


def resource_limits(sample, proc=Path('/proc'), root=Path('/sys/fs/cgroup')):
    """Bound the host snapshot by the current SSH process's cgroup v2 hierarchy."""
    available, total = sample
    cores = float(len(os.sched_getaffinity(0)))
    group = next(line[3:] for line in (proc / 'self/cgroup').read_text().splitlines() if line.startswith('0::/'))
    check('..' not in Path(group).parts, '无法核对资源限制。')
    path = root / group.lstrip('/')
    check(path.is_dir() and (root / 'cgroup.controllers').is_file(), '缺少 cgroup v2 资源信息。')
    while path != root:
        if (path / 'memory.max').exists():
            maximum = (path / 'memory.max').read_text().strip()
            if maximum != 'max':
                limit = int(maximum)
                used = int((path / 'memory.current').read_text())
                total = min(total, limit // 1048576)
                available = min(available, max(0, limit - used) // 1048576)
        if (path / 'cpu.max').exists():
            quota, period = (path / 'cpu.max').read_text().split()
            if quota != 'max':
                cores = min(cores, int(quota) / int(period))
        path = path.parent
    return available, total, cores


def mosh_free():
    if not shutil.which('mosh-server'):
        return 0
    try:
        ports = set()
        result = subprocess.run(['ss', '-Hlun', 'sport', 'ge', ':60001', 'and', 'sport', 'le', ':60004'],
                                text=True, capture_output=True, timeout=3, check=True)
        for line in result.stdout.splitlines():
            port = int(line.split()[3].rsplit(':', 1)[1])
            if not 60001 <= port <= 60004:
                return None
            ports.add(port)
        return 4 - len(ports)
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


def budgets(total, peak):
    # Space for SSHFS, children and short spikes. Never tune down from a brief idle sample.
    return max(256, (total + 4) // 5), max(512, ((peak or 0) * 3 + 1) // 2)


def headroom(available, total, cores, load, peak):
    """Advisory, never a gate. Avoid extrapolating from an idle host."""
    reserve, budget = budgets(total, peak)
    if load >= cores or available <= reserve:
        return 0
    if peak is None:
        return None if available - reserve >= budget else 0
    return min((available - reserve) // budget, max(1, int(cores - load)))


class SampleChanged(Exception):
    """A window exited, restarted, or changed resource limits during sampling."""


def window_usage(root):
    """Follow only children of registered windows. Account for worker-thread forks."""
    todo = [(root, None)]
    seen = set()
    ticks = pages = tasks = 0
    while todo:
        proc, parent = todo.pop()
        try:
            # comm is arbitrary bytes and may contain spaces and parentheses.
            fields = (proc / 'stat').read_bytes().rpartition(b') ')[2].split()
            if parent is None:
                if fields[0] in (b'Z', b'X'):
                    raise SampleChanged
                birth = fields[19]
            elif fields[1] != parent or proc.stat().st_uid != os.geteuid():
                continue
            key = (proc.name, fields[19])
            if key in seen:
                continue
            seen.add(key)
            # Include reaped descendants, including short jobs between observations.
            ticks += sum(map(int, fields[11:15]))
            pages += int(fields[21])
            for task in (proc / 'task').iterdir():
                tasks += 1
                check(tasks <= 4096, '进程树过大。')
                try:
                    children = (task / 'children').read_bytes().split()
                except (FileNotFoundError, ProcessLookupError):
                    if task.exists():
                        raise OSError('无法核实子进程。')
                    continue  # A short-lived thread ended.
                for pid in children:
                    check(pid.isdigit(), '子进程记录无效。')
                    todo.append((proc.parent / pid.decode('ascii'), proc.name.encode()))
        except (FileNotFoundError, ProcessLookupError):
            if parent is None:
                raise SampleChanged
    check(tasks > 0 and pages > 0, '缺少进程内存样本。')
    return birth, ticks, (pages * os.sysconf('SC_PAGE_SIZE') + 1048575) // 1048576, seen


def swap_counts(path=Path('/proc/vmstat')):
    values = dict(line.split() for line in path.read_text().splitlines() if line.startswith(('pswpin ', 'pswpout ')))
    return tuple(int(values[key]) * os.sysconf('SC_PAGE_SIZE') // 1024 for key in ('pswpin', 'pswpout'))


def sample_load(seconds, processes, unchanged, available, total, cores, load):
    started = time.monotonic()
    start_in, start_out = swap_counts()
    peak = children = 0
    transient = False
    for offset in range(seconds + 1):
        if offset:
            time.sleep(max(0, started + offset - time.monotonic()))
            current, limit, cpu_limit = resource_limits(memory())
            if not unchanged() or (limit, cpu_limit) != (total, cores):
                raise SampleChanged
            available = min(current, available)
            load = max(load, os.getloadavg()[0])
        readings = [window_usage(p) for p in processes]
        if not offset:
            first = readings
        for initial, current in zip(first, readings):
            if initial[0] != current[0]:
                raise SampleChanged
            transient |= initial[3] != current[3]
            peak = max(peak, current[2])
        children = max(children, sum(len(item[3]) - 1 for item in readings))
    duration = time.monotonic() - started
    end_in, end_out = swap_counts()
    check(end_in >= start_in and end_out >= start_out, '交换计数异常。')
    ticks = duration * os.sysconf('SC_CLK_TCK')
    activity = [max(0, b[1] - a[1]) / ticks for a, b in zip(first, readings)]
    busy = sum(n >= .05 for n in activity)
    return dict(seconds=seconds, state='ok', busy=busy, quiet=len(processes) - busy,
                children=children, peak_mib=peak, cpu=round(sum(activity), 3), transient=transient,
                min_available=available, max_load=load, swap_in=end_in - start_in, swap_out=end_out - start_out)


def capacity(launcher, bridge, control, sample, *, local_count=0, sample_seconds=0):
    """Only aggregate counts cross the wire. Include pending windows in resource use."""
    check(type(sample_seconds) is int and (sample_seconds == 0 or 2 <= sample_seconds <= 30), '采样时长须为 2 至 30 秒。')
    result = {'mosh_free': mosh_free()}
    if sample_seconds:
        result['sample'] = dict(seconds=sample_seconds, state='unavailable')
    try:
        registration = control / 'mac-connection.json'
        initial = registration.read_bytes()
        data = json.loads(initial, object_pairs_hook=bridge['unique_keys'])
        devices = bridge['devices_for'](data)
        groups = launcher['registered_processes'](control)
        processes = [p for group in groups.values() for p in group]
        check(local_count <= len(set(processes)) == len(processes) and len(groups) <= len(devices), '会话记录不一致。')
        result.update(registered=len(devices), running=len(groups), sessions=len(processes))
        available, total, cores = resource_limits(sample)
        load = os.getloadavg()[0]
        if sample_seconds:
            expected = {k: sorted(v) for k, v in groups.items()}

            def unchanged():
                current = launcher['registered_processes'](control)
                return registration.read_bytes() == initial and {k: sorted(v) for k, v in current.items()} == expected

            measured = sample_load(sample_seconds, processes, unchanged, available, total, cores, load)
        peaks = []
        for process in processes:
            lines = (process / 'status').read_text().splitlines()
            peak = next(int(line.split()[1]) for line in lines if line.startswith('VmHWM:'))
            check(peak > 0, '缺少会话内存峰值。')
            peaks.append((peak + 1023) // 1024)
        peak = max(peaks, default=None)
        required = peak
        pressure = False
        if sample_seconds:
            if not unchanged():
                raise SampleChanged
            result['sample'] = measured
            available = measured['min_available']
            load = measured['max_load']
            required = max(peak, measured['peak_mib']) if peak else None
            pressure = measured['swap_in'] or measured['swap_out']
        reserve, budget = budgets(total, required)
        effective_load = max(load, measured['cpu']) if sample_seconds else load
        result.update(available=available, total=total, cores=cores, load=load, peak=peak, reserve=reserve,
                      budget=budget, extra=0 if pressure else headroom(available, total, cores, effective_load, required))
    except SampleChanged:
        result['sample']['state'] = 'changed'
    except (OSError, AttributeError, KeyError, IndexError, TypeError, ValueError, StopIteration, ZeroDivisionError):
        pass  # No numeric estimate if the metrics or registration could not be verified.
    return result


def mount_health(launcher, observed, active):
    """One bounded, fresh lookup per distinct current mount. No automatic repair."""
    points = active & observed.keys()
    if not points:
        return {}
    # Limit the time spent starting lookups, not the number of connected Macs.
    deadline = time.monotonic() + 15

    def probe(point):
        if time.monotonic() >= deadline:
            return None
        try:
            return launcher['probe_mount'](point) is None
        except (OSError, subprocess.SubprocessError):
            return False
    with ThreadPoolExecutor(min(len(points), 8)) as pool:
        responses = list(pool.map(probe, points))
    failed = responses.count(False)
    if None in responses and not failed:
        return {'state': 'unverified'}
    try:
        after = launcher['mounts']()
    except OSError:
        return {'state': 'unverified'}
    if any(after.get(p) != observed[p] for p in points):
        return {'state': 'changed'}
    return {'state': 'failed' if failed else 'ok', 'checked': len(points) - responses.count(None), 'failed': failed}


def session_report(checksums, sample_seconds=0, *, probe=False):
    sessions = None
    summary = None
    sample = memory()
    metrics = None
    if verified(LAUNCHER, checksums) and verified(BRIDGE, checksums):
        launcher = runpy.run_path(LAUNCHER)
        # Resolve the sshd source locally. Listing sessions needs no outgoing SSH or mount.
        try:
            bridge = runpy.run_path(BRIDGE)
            _, _, peer = bridge['registration']()
        except SystemExit as error:
            raise ValueError(str(error)) from error
        control = (HOME / 'claude-vps-mac').resolve()

        def local_view():
            try:
                observed = {point: mount for point, mount in launcher['mounts']().items()
                            if launcher['belongs_to'](control, point, mount, peer)}
            except OSError:
                observed = None
            return observed, launcher['active_sessions'](control, peer=peer, observed=observed)

        observed, sessions = local_view()
        metrics = capacity(launcher, bridge, control, sample, local_count=len(sessions), sample_seconds=sample_seconds)
        if sample_seconds:
            sample = memory()
            latest = local_view()
            if latest != (observed, sessions) or metrics['sample']['state'] == 'changed':
                observed, sessions = latest
                # The first fleet count and port snapshot may now be wrong.
                metrics = dict(mosh_free=mosh_free(), sample=dict(seconds=sample_seconds, state='changed'))
        if observed is None or any(row.get('state') != 'current' for row in sessions):
            metrics.pop('extra', None)
        if observed is not None:
            points = set(observed)
            active = {launcher['project_mount'](control, os.fsencode(row['project']), peer)
                      for row in sessions if row.get('state') not in ('previous', 'unknown')}
            # Passive sessions never probes a disconnected mount. Never report another
            # Mac's project paths, grant digests or even its mount count.
            summary = {'total': len(points), 'unmatched': len(points - active),
                       'missing': len(active - points)}
            if probe:
                current = {launcher['project_mount'](control, os.fsencode(row['project']), peer)
                           for row in sessions if row.get('state') == 'current'}
                health = mount_health(launcher, observed, current)
                if health:
                    summary['health'] = health
                    if health['state'] != 'ok':
                        metrics.pop('extra', None)
        else:
            for row in sessions:
                row['state'] = 'unknown'
    return {'sessions': sessions, 'mounts': summary, 'memory': sample, 'capacity': metrics}


def routing_matcher():
    output = invoke([LAUNCHER, '--check-routing'])
    check('onFailure=block' in output and output.startswith(('Bash ', 'Bash|Monitor ')),
          '无法确认路由 Hook 注册，请重新运行 doctor。')
    return output.split()[0]


def connection(checksums, token=''):
    result = {'mac': False, 'peer': None, 'cli': None, 'routing': None}
    result.update(session_report(checksums, probe=True))
    try:
        result['cli'] = invoke([CLI, '--version'])
        if result['sessions'] is not None and verified(HOOK, checksums):
            result['routing'] = routing_matcher()
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    if verified(BRIDGE, checksums):
        try:
            lines = invoke([BRIDGE, 'check'], env=dict(os.environ, CVM_GRANT=token)).splitlines()
            peers = [line[6:] for line in lines if re.fullmatch(r'peer: (?:(?:[ab]|m(?:[3-9]|[1-9][0-9]+))-)?[0-9a-f]{64}', line)]
            scopes = [line[7:] for line in lines if re.fullmatch(r'scope: [0-9a-f]{64}', line)]
            if 'system: Darwin' in lines and len(peers) == len(scopes) == 1:
                result.update(mac=True, peer=peers[0], scope=scopes[0])
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
    return result


def concurrent_channels(project, env):
    """Keep both SSH commands waiting for input while the test SFTP mount is active."""
    command = 'echo ready && read -r -t 20 line && test "$line" = release'
    with ExitStack() as stack:
        jobs = []
        try:
            for _ in range(2):
                job = stack.enter_context(subprocess.Popen(
                    [BRIDGE, 'exec', project, command], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE))
                jobs.append(job)
                with selectors.DefaultSelector() as events:
                    events.register(job.stdout, selectors.EVENT_READ)
                    check(events.select(15) and job.stdout.readline(16) == b'ready\n',
                          'SSH 回连并发检查失败，请核对复用连接及 Mac 的 MaxSessions。')
            sample = memory()
            for job in jobs:
                job.communicate(b'release\n', timeout=6)
                check(job.returncode == 0, 'SSH 回连通道提前关闭或超时。')
            return sample
        finally:
            for job in jobs:
                if job.poll() is None:
                    job.kill()


def disconnect(project, env):
    """Close only the new test channel. Its short-lived child must disappear on the Mac."""
    with subprocess.Popen([BRIDGE, 'exec', project, 'sleep 60 & echo $!; wait'], env=env,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE) as proc:
        try:
            with selectors.DefaultSelector() as events:
                events.register(proc.stdout, selectors.EVENT_READ)
                check(events.select(20), '未收到回连测试进程号。')
                pid = proc.stdout.readline(32).strip()
                check(pid.isdigit() and int(pid) > 1 and proc.poll() is None, '测试通道没有正常启动。')
        finally:
            proc.stdout.close()
            proc.terminate()
            try:
                proc.wait(timeout=6)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        return int(pid)


def check_project_tools(session, token, env):
    # The same files are visible over SSHFS. Correct output alone would also
    # pass when Git or rg stayed on Linux. Require our wrappers and Mac route.
    env = dict(env, CVM_REQUIRE_MAC_ROUTE='1')
    for name in ('git', 'rg'):
        check(shutil.which(name, path=env['PATH']) == str(WRAPPERS / name),
              'PATH 未命中项目的 %s 包装。' % name)
    git, rg = str(WRAPPERS / 'git'), str(WRAPPERS / 'rg')
    # Only the random test repository may belong to another Mac account.
    check(invoke([git, '-c', 'safe.directory=' + str(session), 'rev-parse', '--show-toplevel'], env=env)
          == str(session), 'Git 项目路径映射失败。')
    files = invoke([rg, '--files', '-g', 'source.txt', str(session)], env=env)
    check(files == str(session / 'source.txt'), 'rg 文件搜索或路径映射失败。')
    matches = invoke([rg, '--no-config', '--no-filename', '-F', token, 'source.txt'], env=env)
    check(matches == token, 'rg 内容搜索不匹配。')
    invoke([rg, '--no-config', '-F', 'absent-' + token, 'source.txt'], expected=1, env=env)
    # An unrestricted rg would also find the private copy. Check the walk
    # and the actual search profile separately, without logging file contents.
    visible = invoke([rg, '--no-config', '--hidden', '--no-filename', '-g', '.env*', '-F', token, '.'], env=env)
    check(visible == token, 'rg 保护文件过滤或公开模板读取失败。')
    check_mac_files(env, token)
    check_private_files(session, token)


def check_git_and_rg(session, env):
    """Verify stored bytes through native Git, independent of Bash display filtering."""
    env = dict(env, CVM_REQUIRE_MAC_ROUTE='1')
    git, rg = str(WRAPPERS / 'git'), str(WRAPPERS / 'rg')
    message = 'keep ' + str(session / 'source.txt') + ' && notes'
    script = """set -e
mkdir cvm-message
cd cvm-message
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_DIR=.git GIT_WORK_TREE=.
export GIT_AUTHOR_NAME=Tester GIT_COMMITTER_NAME=Tester
export GIT_AUTHOR_EMAIL=test@example.invalid GIT_COMMITTER_EMAIL=test@example.invalid
git init -q --template=
printf sample > %s
git add -- sample && git -c core.hooksPath=/dev/null commit -qm %s -m %s
""" % (shlex.quote(str(session / 'cvm-message/sample')), shlex.quote(message), shlex.quote(message))
    invoke([RUN, script], env=env)
    check(invoke([git, '-C', 'cvm-message', 'log', '-1', '--format=%B'], env=env) == message + '\n\n' + message,
          'Git 复合命令改写了临时仓库提交说明。')
    absent = str(session / 'missing-probe')
    for argv, code in (([git, '--git-dir=' + absent, 'rev-parse', '--show-toplevel'], 128),
                       ([rg, '--no-config', 'needle', absent], 2)):
        result = subprocess.run(argv, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=25)
        check(result.returncode == code and not result.stdout
              and b'[project]/missing-probe' in result.stderr
              and os.fsencode(env['MAC_PROJECT_DIR']) not in result.stderr
              and result.stderr.count(b'missing-probe') == result.stderr.count(b'[project]/missing-probe'),
              '%s 的报错路径保护或退出码不符合预期。' % Path(argv[0]).name)


PRIVATE_SAMPLES = ('.env', 'sub/.env.local', 'sub/.npmrc', 'config-link')


def check_mac_files(env, token):
    # Exercise a shell child through the actual mixed-command and search
    # routes. Require metadata first so a missing fixture cannot pass.
    script = """import os, sys
from pathlib import Path
if Path('.env.example').read_text() != sys.argv[1]:
    sys.exit(2)
for name in sys.argv[3:]:
    if not Path(name).is_file():
        sys.exit(3)
    for flags in (os.O_RDONLY, os.O_WRONLY):
        denied = FileNotFoundError if flags == os.O_RDONLY and sys.argv[2] == 'exec' else PermissionError
        try:
            fd = os.open(name, flags)
        except denied:
            continue
        os.close(fd)
        sys.exit(4)
print('ok')
"""
    for action in ('exec', 'search'):
        cmd = shlex.join(['python3', '-IB', '-c', script, token, action, *PRIVATE_SAMPLES])
        argv = ([RUN, 'set -e\n' + cmd] if action == 'exec' else [BRIDGE, 'search', env['MAC_PROJECT_DIR'], cmd])
        check(invoke(argv, env=env) == 'ok', 'Mac 命令或搜索通道未验证凭据保护。')


def check_private_files(session, token):
    check((session / '.env.example').read_text() == token, 'SSHFS 无法读取公开模板。')
    for name in PRIVATE_SAMPLES:
        for flags in (os.O_RDONLY, os.O_WRONLY):
            try:
                fd = os.open(session / name, flags)
            except PermissionError:
                continue
            os.close(fd)
            raise ValueError('SSHFS 未拒绝打开测试凭据文件。')


# Inspect exports before the macOS Python launcher adds its own SDK variables.
EXPORT_PROBE = """
exports=$(compgen -e) || exit 1
clean=yes
for key in $exports; do
    case "$key" in
        HOME|PATH|TMPDIR|XDG_CACHE_HOME|TZ|LANG|LC_ALL|LANGUAGE|PWD|SHLVL|_|MAC_PROJECT_DIR|MAC_PROJECT_MOUNT) ;;
        npm_config_cache) test "$npm_config_cache" = "$XDG_CACHE_HOME/npm" || clean=no ;;
        PIP_CACHE_DIR) test "$PIP_CACHE_DIR" = "$XDG_CACHE_HOME/pip" || clean=no ;;
        GIT_CONFIG_GLOBAL) test "$GIT_CONFIG_GLOBAL" = "${HOME%/*}/gitconfig" || clean=no ;;
        GIT_CONFIG_COUNT) test "$GIT_CONFIG_COUNT" = 2 || clean=no ;;
        GIT_CONFIG_KEY_0) test "$GIT_CONFIG_KEY_0" = safe.directory || clean=no ;;
        GIT_CONFIG_VALUE_0) test "$GIT_CONFIG_VALUE_0" = "$PWD" || clean=no ;;
        GIT_CONFIG_KEY_1) test "$GIT_CONFIG_KEY_1" = user.useConfigOnly || clean=no ;;
        GIT_CONFIG_VALUE_1) test "$GIT_CONFIG_VALUE_1" = true || clean=no ;;
        OLDPWD) test -z "${OLDPWD+x}" || clean=no ;;
        *) clean=no ;;
    esac
done
"""


ENV_PROBE = """
import json, locale, os, pwd, shutil, subprocess, sys, tempfile, time
from pathlib import Path
values = {k: os.environ.get(k) for k in ('TZ', 'LANG', 'LC_ALL', 'LANGUAGE')}
values['locale'] = locale.setlocale(locale.LC_ALL, '')
values['charmap'] = locale.nl_langinfo(locale.CODESET)
values['offsets'] = [time.strftime('%z', time.localtime(int(t))) for t in sys.argv[2:]]
values['clean'] = sys.argv[1] == 'yes' and bool(os.environ.get('HOME') and os.environ.get('PATH'))
home = Path(os.environ.get('HOME', ''))
work = home.parent
values['workspace'] = False
if (home.is_absolute() and str(home) != pwd.getpwuid(os.getuid()).pw_dir
        and not work.is_relative_to(Path.cwd()) and not Path.cwd().is_relative_to(work)
        and os.environ.get('GIT_CONFIG_GLOBAL') == str(work / 'gitconfig')
        and os.environ.get('GIT_CONFIG_VALUE_0') == str(Path.cwd())
        and os.environ.get('GIT_CONFIG_VALUE_1') == 'true'):
    for key, name in [('HOME', 'home'), ('TMPDIR', 'tmp'), ('XDG_CACHE_HOME', 'cache')]:
        folder = work / name
        if os.environ.get(key) != str(folder) or folder.resolve() != folder:
            break
        with tempfile.TemporaryFile(dir=folder) as sample:
            sample.write(b'ok')
    else:
        values['workspace'] = True
# Neither the parent nor a project symlink targeting it should be readable.
values['readable'] = False
for path in ('..', 'outside'):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    except PermissionError:
        continue
    os.close(fd)
    values['readable'] = True
def private_defaults():
    if sys.platform != 'darwin' or values['readable'] or not values['workspace']:
        return False
    for path in ('/private/etc/localtime', '/etc/localtime'):
        try:
            os.readlink(path)
        except PermissionError:
            pass
        else:
            return False
        try:
            with open(path, 'rb'):
                return False
        except PermissionError:
            pass
    for key in ('AppleLanguages', 'AppleLocale'):
        result = subprocess.run(['/usr/bin/defaults', 'read', '-g', key], capture_output=True, timeout=3)
        if result.returncode != 1 or result.stdout:
            return False
    return True
values['private_defaults'] = private_defaults()
def tool_access():
    directory = work / 'tools'
    probe = directory / 'cvm-probe-tool'
    expected = [str(Path(sys.executable).parent), '/opt/homebrew/bin', '/usr/local/bin',
                '/usr/bin', '/bin', str(directory)]
    if (not values['workspace'] or os.get_exec_path() != expected or directory.is_symlink()
            or shutil.which('cvm-probe-tool') != str(probe) or not probe.is_symlink()
            or os.access(directory, os.W_OK) or os.access(probe, os.W_OK)):
        return False
    # Do not run arbitrary installed CLIs, enumerate private files or return paths.
    for entry in directory.iterdir():
        if not entry.is_symlink() or not entry.is_file() or not os.access(entry, os.X_OK) or os.access(entry, os.W_OK):
            return False
    result = subprocess.run(['/bin/bash', '--noprofile', '--norc', '-c',
                             'test "$(command -v cvm-probe-tool)" = "$1" && cvm-probe-tool',
                             'doctor', str(probe)], capture_output=True, timeout=5)
    return result.returncode == 0 and result.stdout == b'ok'
values['tools'] = tool_access()
# These are the four VPS settings under test, not Mac account preferences.
for key in ('TZ', 'LANG', 'LC_ALL', 'LANGUAGE', 'locale'):
    values['observed_' + key] = values.pop(key)
print(json.dumps(values))
"""


def check_tool_environment(env, expected):
    zone = ZoneInfo(expected['TZ'])
    year = datetime.now(timezone.utc).year
    samples = [datetime(year, month, 15, 12, tzinfo=timezone.utc) for month in (1, 7)]
    command = EXPORT_PROBE + shlex.join(['python3', '-I', '-c', ENV_PROBE]) + ' "$clean" ' + ' '.join(
        str(int(t.timestamp())) for t in samples)
    actual = json.loads(invoke([RUN, command], env=env))
    wanted = dict(expected, locale=expected['LC_ALL'], charmap='UTF-8',
                  offsets=[t.astimezone(zone).strftime('%z') for t in samples])
    check(isinstance(actual, dict), 'Mac 工具环境检查结果无效。')
    different = [k for k, v in wanted.items() if actual.get(
        k if k in ('charmap', 'offsets') else 'observed_' + k) != v]
    check(not different, 'Mac 工具时区或语言与 VPS 不一致：%s。请核对 Mac 时区库、locale 和回连环境。'
          % '、'.join(different))
    check(actual.get('clean') is True, 'Mac 工具环境超出白名单或缺少 HOME、PATH，请核对登录环境和桥接版本。')
    check(type(actual.get('readable')) is bool, 'Mac 目录隔离结果不完整。')
    check(not actual['readable'], 'Mac 沙箱可打开项目外目录，检查强制命令和访问限制。')
    check(actual.get('workspace') is True, '项目专用 HOME、缓存、临时目录或 Git 配置检查失败。')
    check(actual.get('private_defaults') is True, '无法确认 Mac 本机时区链接和语言偏好受到限制。')
    check(actual.get('tools') is True, 'Mac 开发工具目录、只读权限或按名称执行失败，请核对受限入口。')
    return {'sandbox': True, 'tools': True}


def check_result_hook(env, run_hook):
    """The VPS hook handles only diagnostics generated after the Mac boundary."""
    source = 'worker {"token":"literal"}'
    warning = 'ControlSocket /home/demo/.ssh/cvm-test already exists'
    response = dict(stdout=source, stderr='', interrupted=False, isImage=False)

    def simulate():
        return run_hook(dict(hook_event_name='PostToolUse', tool_name='Bash', tool_response=response,
                             tool_input={'command': shlex.join([RUN, 'cat sample.py'])}))

    def replaced(expected):
        return json.loads(simulate() or '{}') == {'hookSpecificOutput': {
            'hookEventName': 'PostToolUse', 'updatedToolOutput': expected}}

    check(not simulate(), 'VPS 返回 Hook 改写了源码。')
    response['stderr'] = warning
    expected = dict(response, stderr='ControlSocket [ssh-path] already exists')
    check(replaced(expected), 'VPS SSH 提示脱敏自检失败。')
    # Only the synthetic PostToolUse environment carries this dummy value.
    response['stderr'] = env['CVM_GRANT']
    check(replaced(dict(response, stderr='[redacted]')), 'VPS 临时授权脱敏自检失败。')


def runtime_samples():
    """Literal wire examples. No installed language runtimes or external data needed."""
    # Construct the fake bearer value at runtime so it cannot be confused with
    # a checked-in credential. These fixtures never query a real service.
    synthetic = 'ghp_' + 'FAKEfake' * 4 + '1234'
    return (
        ('user=demo_user logged in token=fake_token email=demo@example.invalid ip=203.0.113.77',
         'user=[redacted] logged in token=[redacted] email=[email] ip=[ip]'),
        ("{\n  email: 'demo@example.invalid',\n  token: 'fake_token',\n  order: { id: 'ORD-1', amount: 199.5 }\n}",
         "{\n  email: '[email]',\n  token: '[redacted]',\n  order: { id: 'ORD-1', amount: 199.5 }\n}"),
        ("{'email': 'demo@example.invalid',\n 'token': 'fake_token'}",
         "{'email': '[email]',\n 'token': '[redacted]'}"),
        ('DB_PASSWORD=fake_password\ndb:\n  password: fake_password\n  port: 5432',
         'DB_PASSWORD=[redacted]\ndb:\n  password: [redacted]\n  port: 5432'),
        ('\x1b[32mOK\x1b[0m email=demo@example.invalid ip=203.0.113.77',
         '\x1b[32mOK\x1b[0m email=[email] ip=[ip]'),
        ('open "/Users/demo_user/Projects/demo/x.json" failed', 'open "~/Projects/demo/x.json" failed'),
        ('["demo@example.invalid","203.0.113.77",5]', '["[email]","[ip]",5]'),
        (r'{"raw":"{\"token\":\"fake_token\",\"paid\":true}"}',
         r'{"raw":"{\"token\":\"[redacted]\",\"paid\":true}"}'),
        ('addr=2001:db8::77 up', 'addr=[ip] up'),
        ('location=FictionValley stage=4', 'location=[location] stage=4'),
        ('token=fake_token request={"order":17}', 'token=[redacted] request={"order":17}'),
        ('key ' + synthetic + ' used', 'key [redacted] used'),
        ('added left-pad@1.3.0', 'added left-pad@1.3.0'),
        ('RuntimeError: sync failed token=fake_token order_id=ORD-1 amount=199.50 retry=3',
         'RuntimeError: sync failed token=[redacted] order_id=ORD-1 amount=199.50 retry=3'),
        ('user: created successfully', 'user: created successfully'),
        ('export API_TOKEN=fict-1', 'export API_TOKEN=[redacted]'),
        ('+ token=fict-1', '+ token=[redacted]'),
        ('# email=demo@example.invalid', '# email=[email]'),
        ("['/Users/demo/file']", "['~/file']"),
        ('{"file":"/Users/demo/file","filePath":"/Users/demo/file","dir":"/Users/demo/file",'
         '"stack":"/Users/demo/file","requireStack":["/Users/demo/file"]}',
         '{"file":"~/file","filePath":"~/file","dir":"~/file","stack":"~/file","requireStack":["~/file"]}'),
        ('password = "fict-1"', 'password = "[redacted]"'),
        ('口令：fict-1，订单号：ORD-1', '口令：[redacted]，订单号：ORD-1'),
        ('addr:2001:db8::f', 'addr:[ip]'),
        ('Authorization: Bearer fict-1 status=401', 'Authorization: [redacted] status=401'),
        ('城市：示例，订单号：17', '城市：[location]，订单号：17'),
        ('mysql -pfict-1', 'mysql -p[redacted]'),
        ('hf_' + 'Demo782Only' * 3, '[redacted]'),
        ('Logged in as sample_user', 'Logged in as [redacted]'),
        ('auth（密码：fict-1）已更新', 'auth（密码：[redacted]）已更新'),
        ('PGPASSWORD=fict-1', 'PGPASSWORD=[redacted]'),
        (r'{\"password\":\"fict-1\",\"ok\":true}', r'{\"password\":\"[redacted]\",\"ok\":true}'),
        ('id\ttoken\tstatus\n1\tfict-1\tok', 'id\ttoken\tstatus\n1\t[redacted]\tok'),
        ('- value: fict-1\n  name: API_TOKEN', '- value: [redacted]\n  name: API_TOKEN'),
        ('password: |\n  fict-1\norder: 17', 'password: |\n  [redacted]\norder: 17'),
        ('密码 fict-1', '密码 [redacted]'),
        ('登录密码：fict-1，订单号：ORD-1', '登录密码：[redacted]，订单号：ORD-1'),
        ('{"password":null,"token":"","ok":true}', '{"password":null,"token":"","ok":true}'),
        ('Authorization: Bearer fict-1 HTTP/1.1 401 12ms', 'Authorization: [redacted] HTTP/1.1 401 12ms'),
        ('gcc -I/Users/demo/include main.c', 'gcc -I~/include main.c'),
        ('{"version":"1.2.3.4"}', '{"version":"1.2.3.4"}'),
        ('lat=35ms lng=en location=header', 'lat=35ms lng=en location=header'),
        ('支付密码：fict-1 SMTP_PASS=fict-1 adminPass=fict-1',
         '支付密码：[redacted] SMTP_PASS=[redacted] adminPass=[redacted]'),
        ('-token = "fict-1"\n-password fict-1', '-token = "[redacted]"\n-password [redacted]'),
        ('SELECT password FROM demo WHERE id=17', 'SELECT password FROM demo WHERE id=17'),
        ("CREATE USER 'demo' IDENTIFIED BY 'fict-1';", "CREATE USER '[redacted]' IDENTIFIED BY '[redacted]';"),
        ("INSERT INTO users (id,password) VALUES (17,'fict-1');",
         "INSERT INTO users (id,password) VALUES (17,'[redacted]');"),
        ('[password] => fict-1', '[password] => [redacted]'),
        ('["password"]=> string(6) "fict-1"', '["password"]=> string(6) "[redacted]"'),
        ('Config { token: "fict-1", retry: 3 }', 'Config { token: "[redacted]", retry: 3 }'),
        ('Config { password: Some("fict-1"), retry: 3 }', 'Config { password: Some("[redacted]"), retry: 3 }'),
        ('初始密码为fict-1，订单号：ORD-1', '初始密码为[redacted]，订单号：ORD-1'),
        ('MASTER_KEY=fict-1 --deploy-key fict-1 tenantKey=fict-1',
         'MASTER_KEY=[redacted] --deploy-key [redacted] tenantKey=[redacted]'),
        ('{"SERVICE_ROLE_KEY":"fict-1","pass":12,"fail":0}', '{"SERVICE_ROLE_KEY":"[redacted]","pass":12,"fail":0}'),
        ('# pass 12\nPASS src/demo.test.js\npass=10 fail=2', '# pass 12\nPASS src/demo.test.js\npass=10 fail=2'),
        ("SyntaxError: Unexpected token '}' at line 7", "SyntaxError: Unexpected token '}' at line 7"),
        ('jwt: enabled auth 200 jwt=fict-1', 'jwt: enabled auth 200 jwt=[redacted]'),
        ('primary_key=id cache_key: orders:page:2', 'primary_key=id cache_key: orders:page:2'),
        ('hotkey: ctrl+k sortKey: createdAt cacheKey=user:12 user=fict-1 APP_KEY=theme',
         'hotkey: ctrl+k sortKey: createdAt cacheKey=user:12 user=[redacted] APP_KEY=[redacted]'),
        ('{"routing_key":"orders.created","queryKey":"fict-1","hmacKey":"users"}',
         '{"routing_key":"orders.created","queryKey":"[redacted]","hmacKey":"[redacted]"}'),
        ("Unexpected token 'export'\npassword is too short\ntoken has expired\npass: 10",
         "Unexpected token 'export'\npassword is too short\ntoken has expired\npass: 10"),
        ('password changed to fict-1 order=17', 'password changed to [redacted] order=17'),
        ('Your temporary password is: fict-1', 'Your temporary password is: [redacted]'),
        ('new token issued: fict-1, token refreshed, value=fict-1',
         'new token issued: [redacted], token refreshed, value=[redacted]'),
        ('密码已重置为 fict-1，订单号：17', '密码已重置为 [redacted]，订单号：17'),
        ('{"message":"密码已改为：fict-1","ok":true}', '{"message":"密码已改为：[redacted]","ok":true}'),
        ('filterKey: price activeKey: tab-2 menuKey=settings configKey: app.timeout MASTER_KEY=theme',
         'filterKey: price activeKey: tab-2 menuKey=settings configKey: app.timeout MASTER_KEY=[redacted]'),
        ('{"activeKey":"fict-1","tableFilterKey":"order_id"}',
         '{"activeKey":"[redacted]","tableFilterKey":"order_id"}'),
        ('order,token\n17,fict-1', 'order,token\n17,[redacted]'),
    )


def history_fixture(stamp):
    """Create a private nested repo only in a newly created directory."""
    # Never discover a parent repository. Do not inherit templates, hooks,
    # signing, or the user's identity. genv.sh also scopes the later read.
    epoch = int(stamp.timestamp())
    return f"""mkdir cvm-history
cd cvm-history
printf '%s\\n' 'export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_DIR=.git GIT_WORK_TREE=.' > genv.sh
. ./genv.sh
export GIT_AUTHOR_NAME='Sample Author' GIT_COMMITTER_NAME='Sample Writer'
export GIT_AUTHOR_EMAIL=author@example.invalid GIT_COMMITTER_EMAIL=writer@example.invalid
export GIT_AUTHOR_DATE='{epoch} +0800' GIT_COMMITTER_DATE='{epoch} +0800'
git init -q --template=
tree=$(git hash-object -w -t tree --stdin </dev/null)
commit=$(git commit-tree "$tree" -m 'Build token=fict-1')
git -c core.hooksPath=/dev/null update-ref HEAD "$commit"
"""


def output_samples():
    """Synthetic values only. Compare mac-run streams without any result hook."""
    mixed = ('start\nresponse: {"ip":"203.0.113.7","city":"Sample","timezone":"Test/Zone",'
             '"items":[{"access_token":"synthetic"}]}\n'
             "{'email': 'sample@example.invalid', 'ok': True}\nend")
    masked = ('start\nresponse: {"ip":"[ip]","city":"[location]","timezone":"[redacted]",'
              '"items":[{"access_token":"[redacted]"}]}\n'
              "{'email': '[email]', 'ok': True}\nend")
    row = 'total 8\n  -rw-r--r--@ 1 test_user test_group  8 Jan 12 12:00 sample.py\n'
    safe_row = row.replace('test_user test_group', '[owner] [group]')
    fields = ('profile: {"username":"demo","hostname":"sample","email":"x@y.invalid","ok":true}\n'
              'ip=203.0.113.7 timezone=Test/Zone access_token=fake ok=true\n'
              '/Users/demo/src\nSat Jan  1 00:00:00 XYZ 2000\nconst demo = {"token":"literal"};')
    safe_fields = ('profile: {"username":"[redacted]","hostname":"[redacted]","email":"[email]","ok":true}\n'
                   'ip=[ip] timezone=[redacted] access_token=[redacted] ok=true\n'
                   '~/src\nSat Jan  1 00:00:00 [timezone] 2000\nconst demo = {"token":"literal"};')
    logs = ('stdout {"password":"synthetic","order":17}\n'
            '2026-01-01T12:34:56+09:00 INFO user {"access_token":"fake","ok":true}\n'
            'From 203.0.113.7 and 2001:db8::7 as demo@example.invalid in /Users/demo/src\n'
            'Sat Jan  1 00:00:00 TST +0900 2000\n2026-01-01T12:34:56+09:00 Test/Zone')
    safe_logs = ('stdout {"password":"[redacted]","order":17}\n'
                 '2026-01-01T12:34:56[timezone] INFO user {"access_token":"[redacted]","ok":true}\n'
                 'From [ip] and [ip] as [email] in ~/src\n'
                 'Sat Jan  1 00:00:00 [timezone] 2000\n2026-01-01T12:34:56[timezone]')
    socket = '/home/demo/.ssh/cvm-test'
    warning = 'ControlSocket ' + socket + ' already exists, disabling multiplexing\n'
    headers = ('2026-01-01 12:00:00 INFO Authorization: Bearer synthetic\n'
               'worker Cookie: session=synthetic\nserver zone TST +0900\nserver zone +09:00 Test/Zone\n')
    safe_headers = ('2026-01-01 12:00:00 INFO Authorization: [redacted]\n'
                    'worker Cookie: [redacted]\nserver zone [timezone]\nserver zone [timezone]\n')
    messages = ('GET /api?token=fake&order=17 200\n{"msg":"password: synthetic"}\n'
                'worker token fake_token_123 accepted\nFrom /home/demo/src\n')
    safe_messages = ('GET /api?token=[redacted]&order=17 200\n{"msg":"password: [redacted]"}\n'
                     'worker token [redacted] accepted\nFrom ~/src\n')
    prefixed = ('\x1b[32mINFO\x1b[0m response={"token":"fake"} | requestId=17\n'
                '[12:00:00] [INFO] body={"password":"fake"} done\nlevel=error msg="password: fake" order=17\n')
    raw = prefixed + headers + warning + messages + row + '\n'.join((mixed, fields, logs))
    safe = prefixed.replace('fake', '[redacted]') + safe_headers + warning.replace(socket, '[ssh-path]')
    safe += safe_messages + safe_row + '\n'.join(
        (masked, safe_fields, safe_logs))
    # Exercise all additional records on both streams and both exit codes in
    # the same two requests as before.
    cases = runtime_samples()
    raw += '\n' + '\n'.join(before for before, _ in cases)
    safe += '\n' + '\n'.join(after for _, after in cases)
    emit = 'printf %s ' + shlex.quote(raw)
    for status in (0, 17):
        cmd = ('{ ' + emit + " | sed -n '1,$p'; }\n" + emit + ' >&2\nexit ' + str(status))
        yield cmd, status, safe, safe
    code = 'const data = {"access_token":"literal"};\n'
    log = 'worker {"password":"synthetic","order":17}\n'
    shown = 'worker {"password":"[redacted]","order":17}\n'
    data = '{"email":"demo@example.invalid","token":"fake_token","order":17}\n'
    before, after = 'const token = "literal";\n', 'const token = "example";\n'
    # Match the runtime records above exactly, but require unmodified file contents.
    python_file = 'def login(user: str, password: str) -> bool:\n    return bool(user)\npassword = "fict-1"\n'
    text_file = 'export API_TOKEN=fict-1\n# email=demo@example.invalid\npassword changed to fict-1 order=17\n'
    git_stamp = datetime(2026, 7, 15, 8, tzinfo=timezone.utc)
    # The temporary project is deleted by the Mac after the probe.
    yield ('set -e\nprintf %s ' + shlex.quote(data) + ' > cvm-raw.json\n'
           'printf %s ' + shlex.quote(python_file) + ' > a.py\n'
           'printf %s ' + shlex.quote(text_file) + ' > b.txt\n'
           'printf %s ' + shlex.quote(before) + ' > cvm-before.js\n'
           'printf %s ' + shlex.quote(after) + ' > cvm-after.js\n'
           'printf %s ' + shlex.quote(code) + ' > cvm-source.js\ncat cvm-source.js\n'
           'printf %s ' + shlex.quote(log) + ' | tee cvm-raw.txt\n' + history_fixture(git_stamp)), 0, code + shown, ''
    yield 'cat cvm-source.js cvm-raw.txt', 0, code + log, ''
    yield 'cat cvm-raw.txt; pwd', 0, log + '[project]\n', ''
    yield ('echo "== a"; cat a.py; echo ---; cat b.txt; cat cvm-raw.json cvm-raw.txt; echo done', 0,
           '== a\n' + python_file + '---\n' + text_file + data + log + 'done\n', '')
    numbered = ''.join(f'{i:6}\t{line}' for contents in (python_file, text_file)
                       for i, line in enumerate(contents.splitlines(keepends=True), 1))
    yield ("""cat a.py; printf '%s\\n' 'password = "fict-1"'; for f in a.py b.txt; do nl -ba "$f"; done""", 0,
           python_file + 'password = "[redacted]"\n' + numbered, '')
    yield 'diff cvm-before.js cvm-after.js', 1, '1c1\n< ' + before + '---\n> ' + after, ''
    yield ('LC_ALL=C /bin/cat "$MAC_PROJECT_DIR/cvm-missing.txt" 2>&1', 1,
           'cat: [project]/cvm-missing.txt: No such file or directory\n', '')
    yield 'command -v cvm-probe-tool', 0, '[tools]/cvm-probe-tool\n', ''
    yield 'git -c user.name=Sample config --get user.name', 0, '[redacted]\n', ''
    commands, expected = [], ''
    for month in (1, 7):
        stamp = datetime(2026, month, 15, 8, tzinfo=timezone.utc)
        epoch = str(int(stamp.timestamp()))
        commands.append("GIT_AUTHOR_NAME=Sample GIT_AUTHOR_EMAIL=test@example.invalid GIT_AUTHOR_DATE='"
                        + epoch + " +0800' git var GIT_AUTHOR_IDENT")
        expected += '[name] <[email]> ' + epoch + ' +0000\n'
    yield ' && '.join(commands), 0, expected, ''
    # Use the actual Git formatter with an environment script and a directory
    # guard. The token-like subject must survive byte-for-byte.
    yield ("cd cvm-history || exit 8; . ./genv.sh; test -d .git || exit 8; "
           "git log -1 --format='%an%x09%s%x09%ai' >&2; exit 17", 17, '',
           '[name]\tBuild token=fict-1\t' + git_stamp.strftime('%Y-%m-%d %H:%M:%S %z\n'))
    # Capture a value without rewriting it. Only the final display may change.
    yield ("cat \"$(printf a.py)\"; echo password=fict-1; cd cvm-history || exit 8; "
           ". ./genv.sh; test -d .git || exit 8; "
           "test -n \"$(git branch --show-current)\" || exit 9; "
           "for rev in HEAD; do git log --format='%an|%ai|%s' -1 \"$rev\" | head -1; done; "
           "git branch --format='%(committername)|%(committerdate:iso)' >&2; exit 17",
           17, python_file + 'password=[redacted]\n[name]|2026-07-15 08:00:00 +0000|Build token=fict-1\n',
           '[name]|2026-07-15 08:00:00 +0000\n')
    yield ("cd cvm-history || exit 8; . ./genv.sh; test -d .git || exit 8; "
           "git log --format='%an' | sort | uniq -c | sed 's/^ *//'", 0, '1 [name]\n', '')
    # Replay other deterministic headers without reading the user's history.
    header = 'commit abcdef123\nAuthor: Sample <test@example.invalid>\nDate:   ' + epoch + ' +0800\n\n'
    converted = header.replace('Sample <test@example.invalid>', '[name] <[email]>').replace(
        '+0800', '+0000')

    def graph(text):
        return '* ' + text.rstrip('\n').replace('\n', '\n  ') + '\n\n'

    def amend(text):
        fields = text.rstrip('\n').splitlines()[1:]
        return '[main ddddddd] message\n' + ''.join(' ' + field + '\n' for field in fields)

    # Reproduce an unquoted pretty format and stderr-only failure without
    # touching any history, even if the temporary project is inside a checkout.
    yield ("git() { printf 'a1b2c3d\\tSample Author\\tBuild release\\n'; } && "
           "git log -1 --format=%h%x09%an%x09%s >&2; exit 17", 17, '', 'a1b2c3d\t[name]\tBuild release\n')
    yield ("git() { printf 'user.name=Sample Author\\n'; }\ngit config --list\n"
           "git() { printf 'Sample Author (1):\\n      Build release\\n'; }\ngit shortlog HEAD\n"
           'git() { printf %s ' + shlex.quote(header) + '; }\necho history; git log -1; git log -1 >&2\n'
           'git() { printf %s ' + shlex.quote(graph(header)) + '; }\ngit log --graph -1\n'
           'git() { printf %s ' + shlex.quote(amend(header)) + '; } && git commit --amend --no-edit',
           0, 'user.name=[name]\n[name] (1):\n      Build release\nhistory\n' + converted + graph(converted) + amend(converted), converted)


def check_mac_output(env):
    for index, (cmd, status, stdout, stderr) in enumerate(output_samples(), 1):
        try:
            result = subprocess.run([RUN, cmd], env=env, stdin=subprocess.DEVNULL,
                                    capture_output=True, timeout=25)
        except subprocess.TimeoutExpired:
            raise ValueError(f'Mac 回传样例 {index} 超时。') from None
        for name, actual, expected in [('退出码', result.returncode, status),
                                       ('stdout', result.stdout, stdout.encode()), ('stderr', result.stderr, stderr.encode())]:
            check(actual == expected, f'Mac 回传样例 {index} 的{name}不符合预期，请核对两端版本和输出脱敏。')


def check_live_output(env):
    """Wait for the output before allowing the test shell to exit."""
    prefix = 'build [queued\nerror: Unexpected token {\n'
    key_header = '-----BEGIN ' + 'PRIVATE KEY-----\n'
    raw = prefix + '{"token":"fake","amount":\n{"token":"fake","amount":10}\n' + key_header + 'READY\n'
    expected = (prefix + '[redacted: incomplete output]\n{"token":"[redacted]","amount":10}\n[redacted]\nREADY\n').encode()
    command = 'printf %s ' + shlex.quote(raw) + '; read -r -t 20 line && test "$line" = release'
    with subprocess.Popen([RUN, command], env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as job:
        try:
            deadline = time.monotonic() + 15
            received = bytearray()
            with selectors.DefaultSelector() as events:
                events.register(job.stdout, selectors.EVENT_READ)
                while len(received) < len(expected):
                    check(events.select(max(0, deadline - time.monotonic())), 'Mac 持续输出未及时回传 READY。')
                    chunk = os.read(job.stdout.fileno(), 4096)
                    check(chunk, 'Mac 持续输出提前结束。')
                    received.extend(chunk)
                    check(expected.startswith(received), 'Mac 持续输出内容不符。')
            check(received == expected and job.poll() is None, 'Mac 持续输出内容不符或命令提前退出。')
            rest, err = job.communicate(b'release\n', timeout=6)
            check(job.returncode == 0 and not rest and not err, 'Mac 持续输出结束时有异常。')
        except subprocess.TimeoutExpired:
            raise ValueError('Mac 持续输出结束超时。') from None
        finally:
            if job.poll() is None:
                job.kill()


def exercise(project, session, peer, token, environment, hook_commands):
    env = dict(os.environ, MAC_PROJECT_DIR=project, MAC_PROJECT_MOUNT=str(session), MAC_PROJECT_PEER=peer,
               USE_BUILTIN_RIPGREP='0', PATH=str(WRAPPERS) + ':' + os.environ['PATH'])
    post_env = dict(env, CVM_GRANT='d' * 64)
    timings = {'PreToolUse': [], 'PostToolUse': []}

    def measure_hook(event):
        stage = event.setdefault('hook_event_name', 'PreToolUse')
        data = json.dumps(event)
        start = time.monotonic()
        output = invoke(hook_commands[stage], env=post_env if stage == 'PostToolUse' else env, stdin=data)
        return output, round((time.monotonic() - start) * 1000, 1)

    def run_hook(event):
        output, ms = measure_hook(event)
        timings[event['hook_event_name']].append(ms)
        return output

    def pre_probe(command):
        # Check routing under contention, without running any of the three commands.
        output, ms = measure_hook({'tool_name': 'Bash', 'permission_mode': 'default',
                                   'tool_input': {'command': command}})
        routed = json.loads(output)['hookSpecificOutput']
        check(routed.get('permissionDecision') == 'ask' and
              shlex.split(routed['updatedInput']['command']) == [RUN, command], '并发路由 Hook 改写或权限异常。')
        return ms

    check(Path('source.txt').read_text() == token, 'SSHFS 读取结果不匹配。')
    reply = Path('reply.txt')
    original = '-' * len(token)
    with reply.open('x') as handle:
        handle.write(original)
    check(reply.read_text() == original, 'SSHFS 写后读回失败。')
    command = 'uname -s'
    for tool in ('Bash', 'Monitor'):
        for mode, decision in (('bypassPermissions', 'allow'), ('default', 'ask')):
            event = {'tool_name': tool, 'permission_mode': mode, 'tool_input': {'command': command}}
            result = run_hook(event)
            routed = json.loads(result)['hookSpecificOutput']
            argv = shlex.split(routed['updatedInput']['command'])
            check(routed.get('permissionDecision') == decision and argv == [RUN, command],
                  '%s Hook 改写或权限决策不符合 %s 模式。' % (tool, mode))
        check(invoke(argv, env=env) == 'Darwin', '%s 经 mac-run 未返回 Darwin。' % tool)
    # Change the same file on the Mac without changing its length. A cached
    # read on the VPS must not pass just because the file size is unchanged.
    update = ('test -f reply.txt && test ! -L reply.txt && test "$(cat reply.txt)" = ' + original
              + ' && printf %s ' + shlex.quote(token[::-1]) + ' > reply.txt')
    invoke([RUN, update], env=env)
    check(reply.read_text() == token[::-1], 'Mac 等长改写后，SSHFS 未读到最新内容。')
    # Editors also save by replacing an inode. Close and reopen instead of
    # attributing an old, still-open descriptor to the new file.
    invoke([RUN, 'printf %s ' + shlex.quote(token) + ' > atomic.new && mv atomic.new reply.txt'], env=env)
    check(reply.read_text() == token, 'Mac 原子替换后，SSHFS 未读到最新内容。')
    local = run_hook({'tool_name': 'Bash', 'tool_input': {'command': 'uname -s #vps'}})
    check(not local and invoke(['/bin/bash', '-c', 'uname -s #vps'], env=env) == 'Linux', '#vps 路由异常。')
    privacy = check_tool_environment(env, environment)
    check_result_hook(post_env, run_hook)
    refused = run_hook(dict(tool_name='Bash', permission_mode='bypassPermissions', tool_input={'command': 'cat .env'}))
    check(refused and json.loads(refused)['hookSpecificOutput']['permissionDecision'] == 'deny',
          '未拒绝直接展示凭据文件。')
    with ThreadPoolExecutor(max_workers=3) as pool:
        timings['parallel'] = list(pool.map(pre_probe, ('pwd', 'whoami', 'hostname')))
    check_project_tools(session, token, env)
    check_git_and_rg(session, env)
    privacy['protected_files'] = True
    check_mac_output(env)
    check_live_output(env)
    privacy['mac_output'] = True
    privacy['redaction'] = True
    privacy['mixed_output'] = True
    return disconnect(project, env), privacy, timings


def private_ssh_probe(session, env):
    # Keep the parent in the host namespace so it can always unmount SSHFS.
    # exec the actual bridge after unshare, just like a CLI tool invocation.
    program = """
import os, runpy, sys
from pathlib import Path
runpy.run_path(sys.argv[1])['enter_project'](Path.cwd())
os.execv(sys.argv[2], [sys.argv[2], 'check'])
"""
    result = subprocess.run(['/usr/bin/python3', '-I', '-B', '-c', program, LAUNCHER, BRIDGE],
                            cwd=session, env=env, stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=30)
    if result.returncode or result.stdout.strip() != 'OK':
        detail = ('Bad owner or permissions，请检查回连配置文件的属主、权限及 Include。'
                  if 'Bad owner or permissions' in result.stderr else result.stderr.strip())
        raise ValueError('VPS 私有挂载命名空间内 SSH 回连检查失败。' + detail)


def check_session_commands(launcher):
    command = launcher['cli_command']
    hint = ['--append-system-prompt', '当前项目命令运行于 macOS，使用 Bash 3.2 和 BSD 命令行工具。']
    for args in ([], ['-c'], ['--resume', 'sample'], ['--system-prompt', 'custom'],
                 ['--settings', '{"permissions":{"defaultMode":"default"}}']):
        check(command(CLI, args, project=False) == [CLI, *args],
              'VPS 直登入口不应追加 Mac 项目参数。')
        argv = command(CLI, args, project=True)
        expected = args if '--system-prompt' in args else hint + args
        check(argv == [CLI, *expected],
              'Mac 项目默认追加提示应仅含一句命令环境说明，不得注入或改写原生文件工具权限。')


def check_file_tools(settings, cli):
    match = re.match(r'^(\d+)\.(\d+)\.(\d+)\b', cli)
    check(match and tuple(map(int, match.groups())) >= (2, 1, 314),
          '当前桥接要求 Claude Code 2.1.314 或更新版本。')
    permissions = settings.get('permissions', {})
    check(isinstance(permissions, dict), '无法核对 VPS 用户权限模式，请检查 settings.json。')
    for key in ('blockReadsOutsideWorkingDirectories', 'blockWritesOutsideWorkingDirectories'):
        check(type(permissions.get(key, False)) is bool, 'VPS 用户设置 permissions.' + key + ' 必须为布尔值。')
        check(not permissions.get(key),
              'VPS 用户设置 permissions.' + key + ' 仍启用，可能限制项目外的 Harness 维护。'
              '请按 docs/setup-vps.md 第 5 节核对来源，仅移除旧版加入的键。')
    check(permissions.get('additionalDirectories', []) == [],
          'VPS 用户设置 permissions.additionalDirectories 扩大了工作目录范围，请核对。')
    return permissions.get('defaultMode') == 'bypassPermissions'


def check_sshfs_links(session, token):
    # READLINK must reject the target itself, even when ".." points back inside.
    # Never follow a dangerous link or treat an absent fixture as a successful denial.
    safe = session / 'relative'
    check(os.readlink(safe) == 'source.txt' and safe.read_text() == token,
          'SSHFS 项目内普通相对链接读回失败。')
    for name in ('outside', 'links/parent'):
        link = session / name
        check(link.is_symlink(), 'SSHFS 缺少测试链接 ' + name)
        try:
            os.readlink(link)
        except OSError as error:
            if error.errno == errno.EPERM:
                continue
            raise ValueError('SSHFS readlink 未返回 EPERM，无法确认链接保护：%s %s' % (name, error)) from error
        raise ValueError('SSHFS 未拒绝测试链接 %s，请核对 contain_symlinks。' % name)


def check_window_cleanup(launcher, peer, closed, session, source):
    """Use actual Mac receipts and the real pidfd sender on a disposable process."""
    ticket = os.environ['CVM_GRANT']
    key = hashlib.sha256(ticket.encode()).hexdigest()
    check(re.fullmatch(launcher['TICKET'], ticket) and re.fullmatch('[0-9a-f]{64}', closed)
          and key != closed, '缺少独立的临时窗口标识。')
    with subprocess.Popen([BRIDGE, 'watch', peer, key], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as live:
        try:
            with selectors.DefaultSelector() as ready:
                ready.register(live.stdout, selectors.EVENT_READ)
                expected = ('live ' + key + '\n').encode()
                deadline = time.monotonic() + 20
                while expected:
                    check(ready.select(max(0, deadline - time.monotonic())), 'Mac 未确认临时窗口存活。')
                    part = os.read(live.stdout.fileno(), len(expected))
                    check(part and expected.startswith(part), 'Mac 返回了无效窗口标识。')
                    expected = expected[len(part):]
            # Use the actual private mount view and hold an open writable file.
            # The Mac releases that window only on an explicit live receipt.
            code = """
import runpy, select, sys, time
from pathlib import Path
runpy.run_path(sys.argv[1])['enter_project'](Path.cwd())
old = sys.argv[2] == 'old'
with open('window-probe', 'xb' if old else 'r+b', buffering=0) as handle:
    if old:
        handle.write(b'first')
    elif handle.read() != b'first':
        sys.exit(1)
    print('opened', flush=True)
    if old:
        time.sleep(60)
        handle.write(b'late')
    elif select.select([0], [], [], 65)[0] and sys.stdin.buffer.read(1) == b'w':
        handle.write(b'-survivor')
    else:
        sys.exit(1)
"""
            marker = session / 'close-window'
            probe = session / 'window-probe'
            def close_window():
                check(not marker.exists(), '临时窗口关闭标记已存在。')
                marker.touch(exist_ok=False)

            @contextmanager
            def start(role):
                with subprocess.Popen(['/usr/bin/python3', '-I', '-B', '-c', code, LAUNCHER, role],
                                      cwd=session, env={}, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL) as job:
                    try:
                        with selectors.DefaultSelector() as ready:
                            ready.register(job.stdout, selectors.EVENT_READ)
                            check(ready.select(15) and job.stdout.readline(16) == b'opened\n',
                                  '临时窗口无法在独立挂载视图打开同一文件。')
                        yield job
                    finally:
                        if job.poll() is None:
                            job.kill()

            with start('old') as target, start('other') as other:
                check(probe.read_bytes() == b'first', '没有读到第一个窗口写入的内容。')
                fd = os.pidfd_open(target.pid)
                try:
                    launcher['follow_window'](fd, peer, closed, os.environ['SSH_CONNECTION'], on_live=close_window)
                finally:
                    os.close(fd)
                check(target.wait(timeout=4) == -signal.SIGTERM and marker.is_file(),
                      '旧窗口未能定向回收 VPS 测试进程。')
                check(launcher['mounts']().get(session) == source, '窗口检查期间临时挂载变化。')
                other.communicate(input=b'w', timeout=10)
                check(other.returncode == 0, '另一窗口的文件句柄已失效。')
            check(probe.read_bytes() == b'first-survivor', '存活窗口未能继续读写同一文件。')
            check(live.poll() is None, '旧窗口退出时，同项目监听通道被中断。')
        finally:
            if live.poll() is None:
                live.kill()


def check_exit_cleanup(launcher, control, session, source, peer):
    """Watch a short-lived process, then observe its mount before fallback cleanup."""
    check(launcher['mounts']().get(session) == source, '退出检查前临时挂载已变化。')
    program = """
import os, runpy, subprocess, sys
from pathlib import Path
launcher = runpy.run_path(sys.argv[1])
point = Path(sys.argv[2])
monitor = launcher['watch_exit'](Path.cwd(), point, sys.argv[3], report=True)
if not monitor:
    sys.exit(1)
if monitor is not True:
    os.chdir(point)
    launcher['enter_project'](point)
    launcher['register_view'](monitor)
    monitor.close()
    # The child must be alive at parent exit. Its own timeout also bounds
    # the lifetime of a failed probe. Check independently of the host mount.
    child = subprocess.Popen(['/usr/bin/python3', '-I', '-S', '-c',
                              'import time; print("child", flush=True); time.sleep(60)'],
                             env={}, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if child.stdout.readline() != b'child\\n':
        sys.exit(2)
    os.write(1, ('child=%d\\n' % child.pid).encode())
    os._exit(0)
"""
    # Only this diagnostic shares its output pipe with the waiter. Require a
    # receipt *after* the waiter drops its project lock, not just a missing
    # mount (another concurrent launch might have collected it).
    result = subprocess.run(['/usr/bin/python3', '-I', '-B', '-c', program, LAUNCHER, str(session), peer],
                            cwd=control, stdin=subprocess.DEVNULL, capture_output=True, timeout=50)
    check(result.returncode == 0, '无法启动 VPS 进程退出监听，请核对 pidfd 支持。')
    current = launcher['mounts']().get(session)
    check(current is None or current == source, '退出检查期间临时挂载来源变化。')
    body = result.stdout
    if '.' in os.environ.get('CVM_GRANT', ''):
        line, _, body = body.partition(b'\n')
        check(re.fullmatch(rb'child=[1-9][0-9]*', line), '未取得临时项目子进程标识。')
        process = Path('/proc') / line.split(b'=')[1].decode() / 'stat'
        try:
            state = process.read_bytes().rpartition(b') ')[2].split()[:1]
        except (FileNotFoundError, ProcessLookupError):
            pass
        else:
            check(state in ([b'Z'], [b'X']), '临时项目子进程未退出。')
    check(body == b'released' and current is None, '进程退出后未自动释放临时挂载。')


def deep(request):
    control = (HOME / 'claude-vps-mac').resolve()
    directory = os.open(control, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(directory, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('VPS 正在维护，请稍后重新深检。')
        return deep_locked(request, control)
    finally:
        os.close(directory)


def check_mount_launch(launcher):
    # Probe the same spawn path used for SSHFS without starting a second mount.
    probe = launcher['run_mount']([sys.executable, '-I', '-S', '-c',
                                   'import os; print(int(os.getsid(0) == os.getpid()))'], os.environ)
    check(probe.returncode == 0 and probe.stdout.strip() == '1',
          '挂载进程未脱离首个终端，关闭该窗口可能中断其他窗口。')


def check_remount(launcher, project, session, peer, source, token):
    # Only reopen our disposable deep-check project after its own watcher
    # acknowledged a clean unmount. Never disrupt a user's existing transport.
    check(session not in launcher['mounts'](), '临时挂载未释放，未尝试重新挂载。')
    launcher['mount_project'](project, session, peer)
    check(launcher['mounts']().get(session) == source and not launcher['needs_mount_upgrade'](session, source[1]),
          '重新挂载后来源或 SSHFS 选项不符。')
    check((session / 'reply.txt').read_text() == token
          and (session / 'window-probe').read_bytes() == b'first-survivor',
          '重新挂载后未读到临时项目最新内容。')


def deep_locked(request, control):
    project, token = request['project'], request['token']
    check(re.fullmatch('[0-9a-f]{32}', token) and Path(project).name == 'cvm-check-' + token,
          '只允许检查本次创建的临时目录。')
    for path in (LAUNCHER, BRIDGE, RUN, HOOK, str(WRAPPERS / 'rg'), str(WRAPPERS / 'git')):
        check(verified(path, request['checksums']), '组件与仓库不同，跳过深度检查 ' + path)
    launcher = runpy.run_path(LAUNCHER)
    check(re.fullmatch(launcher['PEER_PATTERN'], request['peer']), '无效的 Mac 回连身份。')
    session = launcher['project_mount'](control, project.encode(), request['peer'])
    binding = launcher['project_binding'](project.encode(), request['peer'])
    check_session_commands(launcher)
    check_mount_launch(launcher)
    check(session.parent == control / 'projects'
          and re.fullmatch('[0-9a-f]{64}', session.name) and re.fullmatch('[0-9a-f]{64}', binding),
          '项目工作目录或会话标识含设备标签。')
    env = launcher['session_env'](os.environ, str(WRAPPERS), project, str(session))
    env['CVM_GRANT'] = launcher['tool_ticket'](os.environ['CVM_GRANT'])
    env['MAC_PROJECT_PEER'] = binding
    check(env.get('CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS') == '1', '项目启动环境未关闭 Git 快照。')
    settings = json.loads((HOME / '.claude/settings.json').read_bytes())
    check_file_tools(settings, request['cli'])
    hook_commands = {}
    for stage in ('PreToolUse', 'PostToolUse'):
        [(_, item)] = launcher['hook_entries'](settings, stage, Path(HOOK))
        post = stage == 'PostToolUse'
        check(launcher['command_matches'](item, Path(HOOK), post), 'Hook 命令与模板不匹配。')
        hook_commands[stage] = launcher['hook_argv'](Path(HOOK), 'args' in item, post)
    peer = invoke([BRIDGE, 'check', project])
    check(peer == request['peer'],
          'Mac 回连身份已变化，请重新体检。')
    check(session not in launcher['mounts']() and not os.path.lexists(session), '临时挂载点已存在。')
    source = ('fuse.sshfs', launcher['mount_source'](session.name, peer))
    try:
        launcher['mount_project'](project, session, peer)
        check(not launcher['needs_mount_upgrade'](session, source[1]),
              '无法核实当前 SSHFS 进程的 contain_symlinks、reconnect 或缓存参数，不能确认挂载可复用。')
        check_sshfs_links(session, token)
        check_window_cleanup(launcher, peer, request.get('closed_window', ''), session, source)
        private_ssh_probe(session, env)
        sample = concurrent_channels(project, dict(os.environ, MAC_PROJECT_DIR=project, MAC_PROJECT_PEER=binding,
                                                   MAC_PROJECT_MOUNT=str(session)))
        pid, privacy, timings = exercise(project, session, binding, token, request['environment'], hook_commands)
        os.chdir(HOME)
        check_exit_cleanup(launcher, control, session, source, peer)
        check_remount(launcher, project, session, peer, source, token)
    finally:
        os.chdir(HOME)
        cleanup(launcher, control, session, source)
    check(invoke([CLI, '--version']) == request['cli'], '体检期间 CLI 版本变化，请重新运行 doctor --deep。')
    check(verified(LAUNCHER, request['checksums']) and verified(HOOK, request['checksums'])
          and routing_matcher() == 'Bash|Monitor', '体检期间路由 Hook 已变化，请重新运行 doctor --deep。')
    settings = json.loads((HOME / '.claude/settings.json').read_bytes())
    privacy['bypass'] = check_file_tools(settings, request['cli'])
    privacy['vps_limits_off'] = True
    privacy['symlinks'] = True
    return {'pid': pid, 'memory': sample, 'privacy': privacy, 'hook_ms': timings, 'window_cleanup': True,
            'ssh_config_d': any(SSH_CONFIG_DIR.glob('*.conf'))}


def cleanup(launcher, control, session, source):
    lockfile = control / 'mounts' / (session.name + '.lock')
    if not lockfile.is_file():
        return
    with lockfile.open('r') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = launcher['mounts']().get(session)
        if current:
            check(current == source, '临时挂载来源已变化，未卸载。')
            invoke(['/usr/bin/fusermount3', '-u', str(session)])
            check(session not in launcher['mounts'](), '临时项目仍在挂载。')
        if session.exists():
            session.rmdir()
    lockfile.unlink()


if __name__ == '__main__':
    try:
        check(os.geteuid() != 0 and Path.home() == HOME, '请使用 VPS 普通账号 claude。')
        os.chdir(HOME)
        data = json.load(sys.stdin)
        token = data.pop('_grant', '')
        action = sys.argv[1]
        if action == 'deep':
            os.environ['CVM_GRANT'] = token
            result = deep(data)
        elif action == 'sessions':
            result = session_report(data['checksums'], data.get('sample_seconds', 0))
        else:
            result = connection(data['checksums'], token)
        print(json.dumps(result))
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.TimeoutExpired) as error:
        sys.exit(str(error))
