#!/usr/bin/python3
"""Run project commands on the registered Mac through a pinned SSH connection."""
import hashlib
import ipaddress
import json
import os
import pathlib
import re
import shlex
import subprocess
import sys
from zoneinfo import ZoneInfo

STATE = pathlib.Path.home() / 'claude-vps-mac/mac-connection.json'
SETTINGS = pathlib.Path.home() / '.claude/settings.json'
SSH = ['/usr/bin/ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', '-o', 'ForwardAgent=no']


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


def registration(data=None):
    """Validate the alias used by both the command bridge and SSHFS before connecting."""
    try:
        if data is None:
            data = json.loads(STATE.read_text())
        user, home, address = data['user'], data['home'], data['tailscale_ip']
        if not (data['transport'] == 'tailscale' and isinstance(user, str) and user
                and isinstance(home, str) and home.startswith('/') and isinstance(address, str)
                and ipaddress.IPv4Address(address) in ipaddress.ip_network('100.64.0.0/10')):
            raise ValueError('需要 Tailscale 地址、用户名和绝对 home 路径')
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise SystemExit('Mac 登记文件 mac-connection.json 无效：%s' % error)
    try:
        config = subprocess.run([*SSH, '-G', 'mac-project'], stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise SystemExit('无法检查 mac-project SSH 配置：%s' % error)
    if config.returncode:
        raise SystemExit('mac-project SSH 配置错误：' + config.stderr.strip())
    fields = dict(pair for pair in (line.split(None, 1) for line in config.stdout.splitlines()) if len(pair) == 2)
    if fields.get('user') != user or fields.get('hostname') != address:
        raise SystemExit('Mac 登记与 ssh -G mac-project 的 user 或 hostname 不一致，未连接。')
    if (fields.get('stricthostkeychecking') not in ('yes', 'true')
            or not fields.get('hostkeyalias') or not fields.get('port')):
        raise SystemExit('请按配置模板固定 Mac 主机密钥并启用 StrictHostKeyChecking yes。')
    identity = [address, fields['port'], fields['hostkeyalias'], user, home]
    digest = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    if os.environ.get('MAC_PROJECT_PEER', digest) != digest:
        raise SystemExit('Mac 登记或 SSH 目标在会话中变更，未执行命令。请核对配置并重开会话。')
    return user, home, digest


# Same SSH channel as the command. Never start Bash if the peer account is unexpected.
VERIFY = r'''
import os, pwd, sys
account = pwd.getpwuid(os.getuid())
if (os.uname().sysname != 'Darwin' or account.pw_name != sys.argv[1]
        or account.pw_dir != sys.argv[2] or os.environ.get('HOME') != sys.argv[2]):
    sys.exit('Mac 回连系统、实际账号或 home 与登记不一致，未执行命令。')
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
                env = settings.get('env', {})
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
    for tool in ('git', 'rg', 'node', 'python3'):
        print(tool + ':', shutil.which(tool) or '')
'''

# Runs on the Mac (system /usr/bin/python3). The login zsh only supplies the
# environment; the command itself runs in /bin/bash inside its own process group.
# If the SSH channel closes (Claude timeout, interrupt, task stop) the whole group
# is ended, and leftovers of a finished command are cleaned up as well.
GUARD = r'''
import os, select, signal, subprocess, sys, time
project, script = sys.argv[1], sys.argv[2]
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
    # VERIFY checked HOME against the login account. Git and build caches use it.
    # Keep PATH for version managers, but never copy the rest of the login env.
    if not os.environ.get('PATH'):
        sys.exit('mac-project: Mac 登录环境缺少 PATH，未执行命令。')
    env = dict(HOME=os.environ['HOME'], PATH=os.environ['PATH'],
               TZ=zone, LANG=lang, LC_ALL=lc_all, LANGUAGE=language)
shell = ['/bin/bash'] if env is None else ['/bin/bash', '--noprofile', '--norc']
child = subprocess.Popen([*shell, '-c', script], env=env, start_new_session=True)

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

def finish(code):
    end_group()
    os._exit(code)

for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM, signal.SIGPIPE):
    signal.signal(number, lambda n, frame: finish(128 + n))
queue = select.kqueue()
for event in (select.kevent(child.pid, select.KQ_FILTER_PROC, select.KQ_EV_ADD, select.KQ_NOTE_EXIT),
              select.kevent(1, select.KQ_FILTER_WRITE, select.KQ_EV_ADD | select.KQ_EV_CLEAR)):
    try:
        queue.control([event], 0)
    except OSError:
        pass
while child.poll() is None:
    for event in queue.control(None, 4, 1.0):
        if event.filter == select.KQ_FILTER_WRITE and event.flags & select.KQ_EV_EOF:
            finish(129)
code = child.returncode
finish(code if code >= 0 else 128 - code)
'''


def main(proposed=None):
    action = sys.argv[1] if len(sys.argv) > 1 else None
    args = sys.argv[2:]
    if not (action == 'check' and len(args) <= 1 or action == 'exec' and len(args) == 2):
        raise SystemExit('Usage: mac-project check [PROJECT] | mac-project exec /absolute/project/path "command"')
    if args:
        project = args[0]
        if not project.startswith('/') or '\x00' in project or '\n' in project:
            raise SystemExit('Give the full absolute Mac project path; ~ is not expanded here.')
    user, home, identity = registration(proposed)
    in_session = any(os.environ.get(k) for k in ('MAC_PROJECT_DIR', 'MAC_PROJECT_MOUNT', 'MAC_PROJECT_PEER'))
    if action == 'check':
        # Keep the detailed host/account report in the management terminal.
        program = VERIFY + 'print("system: Darwin")' if in_session and not args else VERIFY + CHECK
        args.append(identity)
    else:
        program = VERIFY + GUARD
        if in_session:
            args.extend(tool_environment())
    # Don't import project modules (e.g. locale.py) after chdir. Tool Python is unaffected.
    command = 'exec ' + shlex.join(['/usr/bin/python3', '-I', '-c', program, user, home, *args])
    # Streams and exit status remain those of the Mac command.
    remote = 'exec /bin/zsh -lc ' + shlex.quote(command)
    os.execv(SSH[0], [*SSH, 'mac-project', remote])


if __name__ == '__main__':
    main()
