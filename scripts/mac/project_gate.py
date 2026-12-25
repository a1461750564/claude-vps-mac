"""Mac launcher leases and forced SSH command. No caller-selected sandbox root."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import shlex
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile

ENTRY = Path('/Library/ClaudeMac/project_gate.py')
HOME = Path(pwd.getpwuid(os.getuid()).pw_dir)
STATE = HOME / '.local/state/claude-mac/grants'


def approved_root(value, state=STATE):
    root = Path(value)
    if (not root.is_absolute() or root.resolve(strict=True) != root or not root.is_dir()
            or len(root.parts) < 4 or os.path.ismount(root) or '\n' in str(root)):
        raise ValueError('请在具体项目目录启动，不能授权整个用户目录或磁盘。')
    for protected in (state.resolve(), (state.parent / 'projects').resolve(),
                      HOME / '.ssh', HOME / '.local/bin', HOME / '.config/claude-mac',
                      ENTRY.parent):
        if protected.is_relative_to(root) or root.is_relative_to(protected):
            raise ValueError('项目不能包含 SSH、启动器或授权文件。')
    return root


def preflight(name=None):
    account = pwd.getpwuid(os.getuid())
    if name is not None and name != account.pw_name:
        raise ValueError('回连须使用启动 claude 的 Mac 账号。')
    for item in (ENTRY, *ENTRY.parents):
        info = item.lstat()
        if info.st_uid or info.st_mode & 0o022 or stat.S_ISLNK(info.st_mode):
            raise ValueError('回连入口及父目录应由 root 管理。')
    if ENTRY.read_bytes() != Path(__file__).read_bytes():
        raise ValueError('请核对 Mac 受限入口版本。')
    return account


def identity(root):
    info = root.stat()
    return [str(root), info.st_dev, info.st_ino]


def volume_uuid(path):
    """Read ATTR_VOL_UUID directly, without spawning diskutil on each callback."""
    import ctypes
    # Darwin sys/attr.h: struct attrlist, ATTR_VOL_INFO | ATTR_VOL_UUID.
    attrs = struct.pack('=HHIIIII', 5, 0, 0, 0x80040000, 0, 0, 0)
    result = ctypes.create_string_buffer(4 + 16)
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.getattrlist(os.fsencode(path), attrs, result, len(result), 0) != 0:
        number = ctypes.get_errno()
        raise OSError(number, '无法读取项目卷 UUID：' + os.strerror(number))
    length, value = struct.unpack('=I16s', result.raw)
    if length != len(result) or not any(value):
        raise ValueError('项目卷缺少可用的 UUID，不能确定项目运行目录。')
    return value.hex()


def workspace(key, state):
    # st_dev identifies a live mount, not the volume across remounts.
    path, _, inode = key
    name = hashlib.sha256(json.dumps([path, volume_uuid(path), inode]).encode()).hexdigest()
    return state.parent / 'projects' / ('v2-' + name)


def git_identity(root):
    # Query only the two global defaults, with the launcher's HOME, never the
    # remote command's environment or a repository-selected executable.
    env = {'HOME': str(Path.home()), 'PATH': '/usr/bin:/bin'}
    if 'XDG_CONFIG_HOME' in os.environ:
        env['XDG_CONFIG_HOME'] = os.environ['XDG_CONFIG_HOME']
    result = subprocess.run(['/usr/bin/git', 'config', '--global', '--includes', '--null',
                             '--get-regexp', r'^user\.(name|email)$'], cwd=root, env=env,
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
    if result.returncode not in (0, 1) or result.stderr:
        raise ValueError('无法读取 Mac 全局 Git 署名，请检查 git config --global。')
    fields = {}
    for item in result.stdout.split(b'\0'):
        if not item:
            continue
        key, value = item.decode().split('\n', 1)
        if key not in ('user.name', 'user.email') or any(ord(c) < 32 for c in value):
            raise ValueError('Mac Git 署名格式无效。')
        fields[key[5:]] = value.replace('\\', '\\\\').replace('"', '\\"')
    return '[user]\n' + ''.join('  %s = "%s"\n' % item for item in fields.items())


def private_directory(name, *, parent=None, create=True):
    try:
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        if not create:
            raise
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
        except FileExistsError:
            pass  # Another window raced us. Validate what exists now.
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise ValueError('项目运行目录必须归当前用户所有，不能使用符号链接。')
    if info.st_mode & 0o077:
        # Never chmod a pathname that a concurrent command could redirect.
        fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            current = os.fstat(fd)
            if current.st_uid != os.getuid() or not os.path.samestat(info, current):
                raise ValueError('项目运行目录已变更，未修改权限。')
            os.fchmod(fd, 0o700)
        finally:
            os.close(fd)


def check_workspace(path, *, create=False):
    # Only the launcher creates the parent and the per-project folder.
    if path.parent.resolve() != path.parent:
        raise ValueError('项目运行目录不能使用符号链接。')
    private_directory(path.parent, create=create)
    private_directory(path, create=create)
    for name in ('home', 'tmp', 'cache'):
        private_directory(path / name)
    # A running command can rename cache. Never follow a replacement symlink
    # when rebuilding its children from the unsandboxed gate.
    fd = os.open(path / 'cache', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for name in ('npm', 'pip'):
            private_directory(name, parent=fd)
    finally:
        os.close(fd)


def write_private(path, content):
    # Both files live outside the sandbox-writable subdirectories.
    handle = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with handle:
            handle.write(content.encode())
        os.replace(handle.name, path)
    finally:
        Path(handle.name).unlink(missing_ok=True)


def prepare_workspace(path, signature):
    check_workspace(path, create=True)
    if signature is not None:
        write_private(path / 'gitconfig', signature)


@contextmanager
def registry(state, *, create=False):
    if create:
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError('授权目录不是当前用户的私有目录。')
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def live_records(state, *, prune=True):
    # Only launchers hold these non-inheritable locks. A stale file or a reused
    # PID cannot authorize anything, even after SIGKILL or a host restart.
    for path in state.glob('*.lease'):
        with path.open('rb') as record:
            try:
                fcntl.flock(record, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield json.load(record)
            else:
                if not prune:
                    continue
                path.unlink()


def project_status(project, path, state):
    try:
        key = identity(project)
    except (FileNotFoundError, NotADirectoryError):
        if (project.parts[:2] == ('/', 'Volumes') and len(project.parts) > 2
                and not os.path.ismount(Path(*project.parts[:3]))):
            return '卷未挂载，待核对'
        return '原项目已不存在'
    except OSError:
        return '无法核实'
    try:
        return '存在' if workspace(key, state) == path else '原项目已被替换'
    except (OSError, ValueError):
        return '无法核实'


def workspace_record(path):
    fd = os.open(path / 'project', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        meta = os.fstat(fd)
        if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_size > 4096:
            raise ValueError('无效的项目记录')
        value = os.read(fd, 4097).decode()
        if not value.startswith('/') or '\0' in value:
            raise ValueError('无效的项目路径')
        return value, meta.st_mtime
    finally:
        os.close(fd)


def old_workspaces(state=STATE):
    """Inventory only. Never repair permissions, remove leases or update timestamps here."""
    projects = state.parent / 'projects'
    if not os.path.lexists(projects):
        return []
    info = projects.lstat()
    if (projects.resolve() != projects or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ValueError('项目运行目录不安全，停止列出。')
    active = set()
    if state.exists():
        with registry(state):
            active = {entry.get('workspace') for entry in live_records(state, prune=False)}
    # Never hold the launcher lock during a potentially long disk scan.
    rows = []
    for path in sorted(projects.glob('v2-*')):
        if not re.fullmatch('v2-[0-9a-f]{64}', path.name):
            continue
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            continue
        project, used = None, None
        try:
            project, used = workspace_record(path)
        except FileNotFoundError:
            status = '未记录'  # Earlier v2 folders have no record.
        except (OSError, ValueError):
            status = '无法核实'
        else:
            status = project_status(Path(project), path, state)
        if path.name in active:
            status = '使用中' if status == '存在' else '使用中，' + status
        size = subprocess.run(['/usr/bin/du', '-skx', str(path)], capture_output=True)
        kib = int(size.stdout.split()[0]) if not size.returncode else None
        rows.append((path, project, used, kib, status))
    return rows


@contextmanager
def grant(project, state=STATE, *, temporary=False):
    root = approved_root(project, state)
    key = identity(root)
    work = workspace(key, state)
    probe(root, work)
    signature = None if temporary else git_identity(root)
    with registry(state, create=True):
        token = secrets.token_hex(32)
        for entry in live_records(state):
            if entry['root'] == key:
                token = entry['token']
            elif Path(entry['root'][0]) in root.parents or root in Path(entry['root'][0]).parents:
                raise ValueError('已有父目录或子目录会话，授权范围不能重叠。')
        if identity(root) != key:
            raise ValueError('项目目录在启动期间已变化。')
        # A probe never overwrites a real project's identity and never removes
        # an existing workspace. Only dispose of a workspace this probe created.
        disposable = temporary and not os.path.lexists(work)
        prepare_workspace(work, '[user]\n' if disposable else signature)
        if not temporary:
            write_private(work / 'project', str(root))
        path = state / (secrets.token_hex(16) + '.lease')
        handle = os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'wb')
        try:
            fcntl.flock(handle, fcntl.LOCK_EX)
            handle.write(json.dumps(dict(root=key, token=token, workspace=work.name)).encode())
            handle.flush()
        except BaseException:
            handle.close()
            raise
    try:
        yield token
    finally:
        with registry(state):
            handle.close()
            path.unlink(missing_ok=True)
            if not temporary:
                os.utime(work / 'project', follow_symlinks=False)
            if disposable and not any(record['root'] == key for record in live_records(state)):
                shutil.rmtree(work)


def authorized(token, state=STATE):
    if re.fullmatch('[0-9a-f]{64}', token):
        with registry(state):
            for entry in live_records(state):
                if secrets.compare_digest(entry['token'], token):
                    root = Path(entry['root'][0])
                    if entry['root'] == identity(root) and root.resolve(strict=True) == root:
                        return root
    raise ValueError('当前目录没有有效的启动器授权。')


# Only this SSH key's child processes enter the profile. No global sandbox or
# filesystem changes. Use a parameter, never interpolate a path into SBPL.
PROFILE = r"""
(version 1)
(deny default)
(allow process-exec)
(allow file-read-metadata (path-ancestors (param "PROJECT")) (literal "/"))
(allow file-read* file-write* (subpath (param "PROJECT")))
(allow file-read* file-map-executable
    (subpath "/System/Library") (subpath "/usr/lib") (subpath "/usr/share")
    (subpath "/private/var/db/timezone")
    (literal "/dev/random") (literal "/dev/urandom"))
(allow file-read* file-write-data (literal "/dev/null") (literal "/dev/zero"))
"""
TOOLS = r"""
(import "system.sb")
(system-network)
(deny user-preference-read (preference-domain ".GlobalPreferences"))
(deny mach-lookup (global-name "com.apple.locationd.registration"))
(allow file-read-metadata (path-ancestors (param "WORK")) (literal (param "WORK")))
(allow file-read* (literal (param "GITCONFIG")))
(allow file-read* file-write* file-map-executable
    (subpath (param "HOME")) (subpath (param "CACHE")) (subpath (param "TEMP")))
(allow network-outbound (remote ip))
(allow network-inbound network-bind (local ip))
(deny network-outbound (subpath "/")
    (remote tcp "localhost:2375") (remote tcp "localhost:2376"))
(allow network-outbound (literal "/private/var/run/mDNSResponder"))
(deny appleevent-send)
(deny mach-lookup (global-name "com.apple.coreservices.launchservicesd"
                               "com.apple.appleevents" "com.apple.security.agent"))
(deny process-exec (literal "/usr/bin/open") (literal "/usr/bin/osascript"))
(deny file-read* file-map-executable (subpath "/System/Volumes/Data"))
(allow process-fork)
(allow signal (target same-sandbox))
(allow file-read-metadata (path-ancestors "/Library/Developer/CommandLineTools")
     (path-ancestors "/Applications/Xcode.app/Contents/Developer")
     (path-ancestors "/opt/homebrew/Cellar") (path-ancestors "/usr/local/Cellar"))
(allow file-map-executable (subpath (param "PROJECT")))
(allow file-read*
    (regex #"^/(opt/homebrew|usr/local)/etc/openssl(@[0-9]+)?/(openssl\.cnf|cert\.pem)$")
    (literal "/opt/homebrew/etc/ca-certificates/cert.pem")
    (literal "/usr/local/etc/ca-certificates/cert.pem")
    (literal "/private/etc/ssl/cert.pem") (literal "/private/etc/ssl/openssl.cnf")
    (literal "/private/etc/hosts") (literal "/private/etc/resolv.conf")
    (literal "/private/var/run/resolv.conf"))
(allow file-read* file-map-executable
    (subpath "/bin") (subpath "/usr/bin") (subpath "/usr/libexec")
    (subpath "/Library/Developer/CommandLineTools")
    (subpath "/Applications/Xcode.app/Contents/Developer")
    (subpath "/opt/homebrew/bin") (subpath "/opt/homebrew/Cellar") (subpath "/opt/homebrew/opt")
    (subpath "/usr/local/bin") (subpath "/usr/local/Cellar") (subpath "/usr/local/opt")
    (subpath "/opt/homebrew/lib") (subpath "/usr/local/lib")
    (literal "/var/db/xcode_select_link") (literal "/private/var/db/xcode_select_link")
    (literal "/private/etc/paths") (literal "/dev/fd") (subpath "/dev/fd"))
"""
SFTP = r"""
(import "dyld-support.sb")
(allow sysctl-read)
(allow mach-lookup (global-name "com.apple.system.DirectoryService.libinfo_v1"
    "com.apple.system.opendirectoryd.libinfo" "com.apple.system.opendirectoryd.membership"))
(allow file-read* file-map-executable (literal "/usr/libexec/sftp-server"))
"""
FILES = r"""
; Keep credentials out of the file projection. Programs in TOOLS can still
; consume their own project configuration. Public templates remain available.
(deny file-read-data file-write*
    (regex #"/([.]env([.]local|[.](development|production|test|staging)([.]local)?)?|[.]npmrc|[.]pypirc|id_rsa|id_ed25519|id_ecdsa|id_dsa)$"))
"""

# system.sb grants metadata access to the localtime link. Keep the shared
# zoneinfo database readable for TZ and deny the host's choice in both profiles.
PRIVATE = r"""
(deny file-read* file-test-existence (literal "/private/etc/localtime"))
"""


def sandbox(root, work, command, *, sftp=False, search=False):
    argv = ['/usr/bin/sandbox-exec', '-D', 'PROJECT=' + str(root)]
    if not sftp:
        for key, path in (('WORK', work), ('HOME', work / 'home'), ('CACHE', work / 'cache'),
                          ('TEMP', work / 'tmp'), ('GITCONFIG', work / 'gitconfig')):
            argv.extend(['-D', key + '=' + str(path)])
    policy = PROFILE + (SFTP if sftp else TOOLS) + PRIVATE
    if sftp or search:
        policy += FILES
    if search:
        policy += '(deny file-read-data (literal (param "GITCONFIG")))\n'
    return [*argv, '-p', policy, *command]


def plan(args, account, root, work):
    if len(args) < 4 or args[1:3] != [account.pw_name, account.pw_dir]:
        raise ValueError('需要项目专用命令及匹配的账号。')
    action, project = args[0], args[3]
    if project:
        path = Path(project)
        if (not path.is_absolute() or '..' in path.parts or not path.is_relative_to(root)
                or not path.resolve().is_relative_to(root) or not path.is_dir()):
            raise ValueError('目录不在 Mac 已授权的项目内。')
    if action == 'cvm-sftp-v2' and len(args) == 4 and project:
        return sandbox(root, work, ['/usr/libexec/sftp-server', '-e', '-P', 'hardlink'], sftp=True)
    if (action not in ('cvm-tool-v2', 'cvm-search-v3') or len(args) < 6 or (not project and len(args) != 6)
            or project and args[5] != project):
        raise ValueError('不支持的回连请求。')
    return sandbox(root, work, [sys.executable, '-I', '-B', '-c', args[4], *args[1:3], *args[5:]],
                   search=action == 'cvm-search-v3')


def environment(root, work):
    return dict(HOME=str(work / 'home'), PATH=str(Path(sys.executable).parent) + ':/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin',
                TMPDIR=str(work / 'tmp'), XDG_CACHE_HOME=str(work / 'cache'),
                npm_config_cache=str(work / 'cache/npm'), PIP_CACHE_DIR=str(work / 'cache/pip'),
                GIT_CONFIG_GLOBAL=str(work / 'gitconfig'),
                CVM_PROJECT_SCOPE=hashlib.sha256(os.fsencode(root)).hexdigest())


def probe(root, work):
    # Exercise the deny rule and both profiles before creating any grant.
    test = ('import os,sys\ntry: os.listdir("..")\nexcept PermissionError: sys.exit(0)\n'
            'sys.exit("项目外目录未被隔离")')
    for command, sftp in (([sys.executable, '-I', '-B', '-c', test], False),
                          (['/usr/libexec/sftp-server', '-Q', 'requests'], True)):
        result = subprocess.run(sandbox(root, work, command, sftp=sftp), env=environment(root, work), cwd=root,
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
        if result.returncode:
            raise ValueError('Mac 沙箱自检失败，拒绝启动。' + result.stderr.decode(errors='replace').strip())


def serve(original, state=STATE):
    args = shlex.split(original)
    if not args or ':' not in args[0]:
        raise ValueError('需要动态目录授权。')
    args[0], token = args[0].split(':', 1)
    root = authorized(token, state)
    work = workspace(identity(root), state)
    if args[0] in ('cvm-tool-v2', 'cvm-search-v3'):
        check_workspace(work)
    argv = plan(args, pwd.getpwuid(os.getuid()), root, work)
    child = subprocess.Popen(argv, cwd=root, env=environment(root, work), start_new_session=True)
    try:
        while True:
            try:
                return child.wait(timeout=0.2)
            except subprocess.TimeoutExpired:
                authorized(token, state)
    finally:
        # A direct protocol client can fork without using the normal guard.
        # Clean its group even after the direct child has already exited.
        for sig, timeout in ((signal.SIGTERM, 5), (signal.SIGKILL, 1)):
            try:
                os.killpg(child.pid, sig)
            except ProcessLookupError:
                break
            try:
                child.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                if sig == signal.SIGKILL:
                    raise
        child.wait(timeout=1)


if __name__ == '__main__':
    def stop(number, frame):
        raise SystemExit(128 + number)

    for number in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(number, stop)
    try:
        sys.exit(serve(os.environ.get('SSH_ORIGINAL_COMMAND', '')))
    except (OSError, KeyError, ValueError, TypeError) as error:
        sys.exit('mac-project: Mac 项目访问限制未通过。' + str(error))
