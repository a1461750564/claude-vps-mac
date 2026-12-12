#!/usr/bin/python3
"""Run project commands on the registered Mac through a pinned SSH connection."""
import hashlib
import ipaddress
import json
import os
import pathlib
import shlex
import subprocess
import sys

STATE = pathlib.Path.home() / 'claude-vps-mac/mac-connection.json'
SSH = ['/usr/bin/ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10']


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
        sys.exit('Mac 项目目录不可访问：%s' % error)
    # Check locally instead of adding serial SSHFS reads to each launch.
    for name in ('.claude/settings.json', '.claude/settings.local.json'):
        path = pathlib.Path(name)
        if path.is_file():
            try:
                settings = json.loads(path.read_text())
                env = settings.get('env', {})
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
    sys.stderr.write('mac-project: cannot enter %s: %s\n' % (project, error.strerror))
    sys.exit(1)
child = subprocess.Popen(['/bin/bash', '-c', script], start_new_session=True)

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
    if action == 'check':
        args.append(identity)
    program = VERIFY + (CHECK if action == 'check' else GUARD)
    command = 'exec ' + shlex.join(['/usr/bin/python3', '-c', program, user, home, *args])
    # Streams and exit status remain those of the Mac command.
    remote = 'exec /bin/zsh -lc ' + shlex.quote(command)
    os.execv(SSH[0], [*SSH, 'mac-project', remote])


if __name__ == '__main__':
    main()
