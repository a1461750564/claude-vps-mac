"""One host's bridge files. Sent over SSH as source, with the fixed destination list on stdin."""
import base64
from contextlib import contextmanager, nullcontext
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tempfile


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read(path):
    try:
        record = json.loads(path.read_bytes())
    except FileNotFoundError:
        return None
    ensure(isinstance(record, dict) and record, '记录不是有效对象 ' + str(path))
    return record


def ensure(condition, detail):
    if not condition:
        raise ValueError(detail)


def stamp():
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')


def metadata(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode):
        value = 'link:' + os.readlink(path)
    elif stat.S_ISREG(info.st_mode):
        value = digest(path.read_bytes())
    else:
        raise ValueError('不是普通文件或链接，保留 ' + str(path))
    return dict(value=value, uid=info.st_uid, gid=info.st_gid, mode=stat.S_IMODE(info.st_mode))


def desired(entry):
    if entry.get('owner'):
        account = pwd.getpwnam(entry['owner'])
        uid, gid = account.pw_uid, account.pw_gid
    else:
        uid, gid = os.geteuid(), os.getegid()
    if 'link' in entry:
        return dict(value='link:' + entry['link'], uid=uid, gid=gid, mode=0o777)
    return dict(value=digest(base64.b64decode(entry['data'])), uid=uid, gid=gid, mode=entry['mode'])


def matches(have, want):
    if not have or not want:
        return have == want
    return (have['value'] == want['value'] and have['uid'] == want['uid']
            and (want['value'].startswith('link:') or have['mode'] == want['mode']))


def parents(directory, uid, gid):
    if os.path.lexists(directory):
        return
    parents(directory.parent, uid, gid)
    directory.mkdir(0o700)
    if os.geteuid() == 0:
        os.chown(directory, uid, gid)


def safe_parent(path):
    # A root install must not follow a redirected ~/.local or ~/.claude tree.
    if os.geteuid() == 0:
        ensure(path.parent.resolve() == path.parent, '父目录含链接，请人工核对 ' + str(path))


def replace(path, info, data):
    parents(path.parent, info['uid'], info['gid'])
    with tempfile.TemporaryDirectory(dir=path.parent, prefix='.cvm-') as folder:
        new = Path(folder) / 'new'
        if info['value'].startswith('link:'):
            new.symlink_to(info['value'][5:])
        else:
            ensure(digest(data) == info['value'], '恢复内容校验失败 ' + str(path))
            new.write_bytes(data)
            new.chmod(info['mode'])
        if os.geteuid() == 0:
            os.lchown(new, info['uid'], info['gid'])
        os.replace(new, path)


def save(path, value):
    data = (json.dumps(value, indent=1) + '\n').encode()
    replace(path, dict(value=digest(data), uid=os.geteuid(), gid=os.getegid(), mode=0o600), data)


def backup(state, when, path, before):
    target = state / 'backups' / when / str(path).lstrip('/')
    if not os.path.lexists(target):
        target.parent.mkdir(0o700, parents=True, exist_ok=True)
        shutil.copy2(path, target, follow_symlinks=False)
        if os.geteuid() == 0:
            os.lchown(target, before['uid'], before['gid'])
    ensure(matches(metadata(target), before), '备份内容不匹配 ' + str(target))


def compatible(version, recorded, targets):
    """Only the released v0.3.0 VPS layout predates the status line."""
    if set(recorded) == set(targets):
        return True
    missing = set(targets) - set(recorded)
    return (version == 'v0.3.0' and len(recorded) == 7 and set(recorded) < set(targets) and len(missing) == 1
            and next(iter(missing)).endswith('/home/claude/.claude/statusline-zh.py'))


def validate_manifest(manifest, targets):
    ensure(isinstance(manifest, dict) and all(isinstance(manifest.get(k), str) and manifest[k].strip()
                                             for k in ('commit', 'installed_at')), '安装记录缺少版本或安装时间。')
    known = manifest.get('files')
    ensure(isinstance(known, dict) and known and compatible(manifest['commit'], known, targets),
           '安装清单不完整或含未知路径，请核对 manifest.json 和备份。')
    if 'origins' in manifest:
        ensure(isinstance(manifest['origins'], dict) and set(manifest['origins']) == set(known),
               '安装前记录不完整，请核对 manifest.json 和备份。')
    for name, value in known.items():
        target = targets[name]
        valid = value == target if target.startswith('link:') else (
            isinstance(value, str) and re.fullmatch('[a-f0-9]{64}', value))
        ensure(valid, '安装清单的链接或文件摘要异常 ' + name)


def installed_manifest(state, expected):
    manifest = read(state / 'manifest.json')
    if manifest is None:
        return {}
    validate_manifest(manifest, expected)
    # Older installers wrote no journal. When a matching completion record
    # exists it also tells us whether a missing origin was really unknown.
    when = manifest['installed_at']
    if re.fullmatch(r'[0-9]+T[0-9]+Z', when):
        record = read(state / 'records' / (when + '.json'))
        if record is not None:
            ensure(record.get('result') == manifest, '安装清单与完成记录不符，请核对 manifest.json 和 records。')
    return manifest


def archive(state, manifest, current):
    """Keep only verified, complete installed scripts in the rollback store."""
    if not manifest:
        return
    if any(not current[p] or current[p]['value'] != value for p, value in manifest['files'].items()):
        return
    record = {'commit': manifest['commit'], 'files': manifest['files']}
    # Older installs may have reused one label for several different sets of files.
    key = digest(json.dumps(record, sort_keys=True).encode())
    path = state / 'versions' / (key + '.json')
    for name, value in manifest['files'].items():
        if not value.startswith('link:'):
            obj = state / 'objects' / value
            if not obj.exists():
                data = Path(name).read_bytes()
                replace(obj, dict(value=value, uid=os.geteuid(), gid=os.getegid(), mode=0o600), data)
            ensure(metadata(obj)['value'] == value, '历史脚本损坏，停止更新 ' + name)
    save(path, record)


def versions(state):
    history = []
    for path in sorted((state / 'versions').glob('*.json')):
        ensure(stat.S_ISREG(path.lstat().st_mode), '历史清单不是普通文件 ' + str(path))
        item = read(path)
        ensure(item and isinstance(item.get('commit'), str) and item['commit'].strip()
               and isinstance(item.get('files'), dict)
               and digest(json.dumps(item, sort_keys=True).encode()) == path.stem,
               '历史清单校验失败 ' + str(path))
        history.append(item)
    return history


NUMBERED_COMPONENTS = ('/usr/local/bin/mac-project', '/home/claude/.local/bin/claude-mac')


def registration_marker():
    # Never follow a user-controlled registration symlink or block on a FIFO
    # in the privileged file manager. Only read top-level registration keys.
    try:
        parent = os.open(CONTROL.resolve(strict=True), os.O_NOFOLLOW | os.O_DIRECTORY | os.O_RDONLY)
        try:
            uid = pwd.getpwnam('claude').pw_uid
            ensure(os.fstat(parent).st_uid == uid, 'VPS 登记目录属主异常，停止回退。')
            fd = os.open('mac-connection.json', os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDONLY, dir_fd=parent)
        finally:
            os.close(parent)
    except FileNotFoundError:
        return False
    with os.fdopen(fd, 'rb') as handle:
        info = os.fstat(fd)
        ensure(stat.S_ISREG(info.st_mode) and info.st_uid == uid and info.st_size <= 2 * 1024 * 1024,
               '无法核对 Mac 登记文件，停止回退。')
        data = json.loads(handle.read(2 * 1024 * 1024))
    ensure(isinstance(data, dict) and data, 'Mac 登记格式异常，停止回退。')
    if 'slots' in data:
        return b'# cvm: sparse-mac-registration-v2'
    if any(name.startswith('mac-') for name in data):
        return b'# cvm: numbered-mac-registration-v1'
    return None


def checked_version(state, item, targets, manifest, verified):
    """Status and rollback verify the same files. Cache only within one read."""
    recorded = item['files']
    ensure(compatible(item['commit'], recorded, targets), '目标版本的文件清单不同，请按文档逐项回退。')
    for path, old in recorded.items():
        info = targets[path]
        if info['value'].startswith('link:'):
            ensure(old == info['value'], '历史链接目标异常 ' + path)
        else:
            ensure(isinstance(old, str) and re.fullmatch('[a-f0-9]{64}', old), '历史文件摘要异常 ' + path)
            if old not in verified:
                obj = state / 'objects' / old
                safe_parent(obj)
                data = metadata(obj)
                verified[old] = bool(data and data['value'] == old)
            ensure(verified[old], '历史文件缺失或校验失败 ' + path)
    if set(NUMBERED_COMPONENTS) <= recorded.keys():
        if 'numbered' not in verified:
            verified['numbered'] = registration_marker()
        if verified['numbered']:
            for path in NUMBERED_COMPONENTS:
                old = recorded[path]
                if ('supports', old) not in verified:
                    verified['supports', old] = (verified['numbered'] in
                                                 (state / 'objects' / old).read_bytes().splitlines()[:4])
                ensure(verified['supports', old], '目标脚本不支持移除设备后的编号，请核对登记再回退。'
                       if b'sparse' in verified['numbered'] else '目标脚本不支持第三台及后续 Mac，请先按文档恢复原登记。')
    # The only compatible change in layout is the status line added after v0.3.0.
    known = manifest.get('files', {})
    for name in known.keys() - recorded.keys():
        rollback_original(state, name, manifest.get('origins', {}).get(name, 'legacy'))
    return recorded


def restore_version(state, version, targets, manifest):
    if version == manifest.get('commit'):
        return manifest['files']
    selected = [item for item in versions(state) if item['commit'] == version]
    ensure(len(selected) == 1, '没有唯一匹配的本机安装记录，请用 cvm status 查看可回退版本。')
    return checked_version(state, selected[0], targets, manifest, {})


def original(state, path, origin):
    if origin is None or origin == 'legacy':
        return None, None
    ensure(re.fullmatch(r'[0-9]+T[0-9]+Z', origin['backup']), '备份编号无效')
    source = state / 'backups' / origin['backup'] / path.lstrip('/')
    ensure(matches(metadata(source), origin['info']), '原文件备份已变化或丢失 ' + path)
    return origin['info'], source


def rollback_original(state, name, origin):
    ensure(origin != 'legacy', '缺少状态栏安装前记录，无法自动回退 ' + name)
    return original(state, name, origin)[0]


def rollback_history(state, manifest, targets, current):
    by_version = {}
    for item in versions(state):
        by_version.setdefault(item['commit'], []).append(item)
    available, unavailable, verified = [], {}, {}
    known = manifest.get('files', {})
    for version, records in sorted(by_version.items()):
        try:
            ensure(len(records) == 1, '同名版本有多份清单')
            recorded = checked_version(state, records[0], targets, manifest, verified)
            for name in recorded.keys() - known.keys():
                if known and current[name]:
                    ensure(current[name]['value'] == recorded[name], '未接管的文件有冲突 ' + name)
        except (OSError, ValueError, KeyError, TypeError) as error:
            unavailable[version] = str(error)
        else:
            available.append(version)
    return available, unavailable


def progress(state, journal, name, current):
    step = journal['steps'][name]
    if matches(current, step['before']):
        return '待处理'
    if not matches(current, step['after']):
        return '冲突'
    # A matching destination alone cannot prove that our replacement ran.
    # Every replacement or removal must have its verified pre-change backup.
    if step['before']:
        ensure(re.fullmatch(r'[0-9]+T[0-9]+Z', journal['when']), '操作编号无效。')
        saved = state / 'backups' / journal['when'] / name.lstrip('/')
        if not matches(metadata(saved), step['before']):
            return '备份缺失或已变化'
    return '已完成'


def status(payload):
    state = Path(payload['state'])
    pending = read(state / 'pending.json')
    targets = {entry['path']: desired(entry) for entry in payload['files']}
    manifest = installed_manifest(state, {name: info['value'] for name, info in targets.items()})
    expected = manifest.get('files', {})
    files, observed = {}, {}
    for name, want in targets.items():
        safe_parent(Path(name))
        current = observed[name] = metadata(Path(name))
        if pending and name in pending['steps']:
            files[name] = progress(state, pending, name, current)
        elif name in expected:
            files[name] = '正常' if matches(current, dict(want, value=expected[name])) else '偏离清单'
        elif current and not expected:
            files[name] = '未接管'
    changes = [name for name, info in targets.items() if expected.get(name) != info['value']]
    available, unavailable = rollback_history(state, manifest, targets, observed)
    return {'commit': manifest.get('commit'), 'installed_at': manifest.get('installed_at'),
            'matches_repository': not changes, 'repository_changes': changes if manifest else [],
            'manifest_digest': digest(json.dumps(manifest, sort_keys=True).encode()) if manifest else None,
            'files': files, 'versions': available, 'unavailable_versions': unavailable,
            'pending': pending and pending['operation']}


def snapshot(payload, rollback_files=None):
    """Bind setup and maintenance to the files and records the user saw."""
    state = Path(payload['state'])
    paths = [Path(entry['path']) for entry in payload['files']]
    paths.extend(state / name for name in ('manifest.json', 'pending.json'))
    observed = []
    for path in paths:
        safe_parent(path)
        observed.append(metadata(path))
    # Both hosts are rechecked before either writes. A label alone cannot
    # identify the rollback bytes that were shown at confirmation time.
    if payload.get('action') == 'rollback':
        if rollback_files is None:
            targets = {entry['path']: desired(entry) for entry in payload['files']}
            manifest = installed_manifest(state, {name: info['value'] for name, info in targets.items()})
            if manifest:
                rollback_files = restore_version(state, payload['commit'], targets, manifest)
        observed.append(rollback_files)
    return digest(json.dumps(observed, sort_keys=True).encode())


def plan(payload):
    state = Path(payload['state'])
    action = payload.get('action', 'install')
    ensure(action in ('install', 'upgrade', 'rollback', 'uninstall'), '未知维护操作')
    ensure(action == 'install' or not payload['adopt'], '只有 install 支持 --adopt。')
    targets = {entry['path']: desired(entry) for entry in payload['files']}
    for name in targets:
        safe_parent(Path(name))
    if 'snapshot' in payload and action != 'rollback':
        ensure(payload['snapshot'] == snapshot(payload), '预览后文件或安装记录已变化，请重新预览。')
    requested = {name: info['value'] for name, info in targets.items()}
    manifest = installed_manifest(state, requested)
    known = manifest.get('files', {})
    current = {name: metadata(Path(name)) for name in targets}
    version = payload['commit']
    if action == 'upgrade' and known and manifest.get('commit') == version:
        ensure(known == requested, '同一安装版本对应的文件内容不同，未改动文件。')
    if action == 'upgrade':
        for item in versions(state):
            if item['commit'] == version:
                ensure(item['files'] == requested, '目标版本已有不同的历史清单，停止升级。')
    operation = action if action == 'uninstall' else action + ' ' + version
    pending = read(state / 'pending.json')
    if action == 'rollback':
        ensure(known, '缺少安装记录，请先使用 cvm setup。')
        requested = restore_version(state, version, targets, manifest)
        if 'snapshot' in payload:
            ensure(payload['snapshot'] == snapshot(payload, requested), '预览后文件、安装记录或回退目标已变化，请重新预览。')
        for name, value in requested.items():
            targets[name]['value'] = value
    if pending:
        paths = set(pending['steps']) | set(pending['unchanged'])
        ensure(pending['operation'] == operation and paths == set(targets),
               '有未完成的操作 ' + pending['operation'] + '，请先运行 cvm status。')
        ensure(not pending.get('adopt') or payload['adopt'], '上次为接管安装，请重新核对 --adopt。')
        if action == 'rollback':
            ensure(pending['result']['files'] == requested, '中断后回退目标已变化，保留现状。')
        if action in ('install', 'upgrade'):
            ensure(pending['result']['files'] == requested, '中断后安装内容已变化，请用原版本继续。')
            for name, info in targets.items():
                target = pending['steps'][name]['after'] if name in pending['steps'] else pending['unchanged'][name]
                ensure(matches(target, info), '中断后目标权限或属主已变化 ' + name)
        for name in pending['steps']:
            result = progress(state, pending, name, current[name])
            ensure(result in ('已完成', '待处理'), '中断后' + result + '，保留 ' + name)
        for name, info in pending['unchanged'].items():
            ensure(current[name] == info, '中断后文件已变更，保留 ' + name)
        return pending, current, manifest
    if action == 'uninstall' and not known:
        records = sorted((state / 'records').glob('*.json'))
        last = read(records[-1]) if records else None
        ensure(last and last['operation'] == 'uninstall' and
               all(matches(current[name], step['after']) for name, step in last['steps'].items()),
               '缺少安装记录或卸载后入口有变化，请人工核对。')
        print('已卸载，不再改动文件。')
        return None, current, manifest
    ensure(action != 'upgrade' or known, '缺少安装记录，请先使用 cvm setup。')
    if known and len(known) < len(targets) and action in ('upgrade', 'install'):
        print('v0.3.0 旧清单不含中文状态栏，回退时将恢复该路径的安装前状态。')
    when = stamp()
    steps, origins, blocked = {}, dict(manifest.get('origins', {})), []
    for name, want in targets.items():
        have = current[name]
        recorded = known.get(name)
        if recorded and name not in origins:
            origins[name] = 'legacy'
        retiring = action == 'uninstall' or name not in requested
        if retiring and not recorded:
            continue
        if action != 'install' and recorded and not matches(have, dict(want, value=recorded)):
            blocked.append('modified   ' + name)
            continue
        if retiring:
            origin = origins.pop(name)
            if action == 'rollback':
                want = rollback_original(state, name, origin)
                print('回退不修改用户设置，请先核对 statusLine 注册。')
            else:
                if origin == 'legacy':
                    print('旧清单缺少安装前记录，将备份并移出桥接文件，原生入口须人工核对 ' + name)
                want, _ = original(state, name, origin)
            kind = 'restore' if want else 'remove'
        else:
            kind = 'new' if have is None else 'update'
            if have and have['value'] not in (want['value'], recorded) and not payload['adopt']:
                blocked.append(('modified   ' if recorded else 'unmanaged  ') + name)
                continue
            if name not in origins:
                origins[name] = {'backup': when, 'info': have} if have else None
        if matches(have, want):
            print('%-10s %s' % ('same', name))
        else:
            steps[name] = dict(before=have, after=want, kind=kind)
    if blocked:
        raise ValueError('\n'.join(blocked) + '\n未改动任何文件，请核对 modified/unmanaged。仅 install 支持 --adopt。')
    if not steps and action != 'uninstall' and manifest.get('commit') == version and manifest.get('origins') == origins:
        return None, current, manifest
    result = None if action == 'uninstall' else {
        'commit': version, 'installed_at': when, 'files': requested, 'origins': origins}
    return dict(operation=operation, when=when, steps=steps, adopt=payload['adopt'], result=result,
                unchanged={k: v for k, v in current.items() if k not in steps}), current, manifest


def detach_settings(request):
    ensure(request.get('action') == 'detach' and request.get('dry_run') is False, '卸载设置请求无效。')
    try:
        # Trusted code bundled by cvm, never source from the request. It drops
        # privileges before opening settings. Keep the parent lock until it exits.
        result = subprocess.run(['/usr/bin/python3', '-I', '-c', globals()['DETACH_PROGRAM']], input=json.dumps(request),
                                text=True, capture_output=True, timeout=30)
    except subprocess.TimeoutExpired:
        raise ValueError('撤销设置超时，请核对用户设置后重新预览。') from None
    ensure(not result.returncode, result.stderr.strip() or '未能撤销桥接设置。')
    backup = json.loads(result.stdout)['backup']
    if backup:
        print('已撤销桥接设置，备份', backup)


def apply_plan(payload, prepared=None):
    state = Path(payload['state'])
    journal, current, previous = prepared or plan(payload)
    if not journal:
        return 0
    when = journal['when']
    ensure(re.fullmatch(r'[0-9]+T[0-9]+Z', when), '操作编号无效。')
    entries = {e['path']: e for e in payload['files']}
    sources = {}
    for name, step in journal['steps'].items():
        after = step['after']
        print('%-10s %s' % (step['kind'], name))
        if after and not matches(current[name], after):
            if step['kind'] == 'restore':
                _, source = original(state, name, previous['origins'][name])
                data = None if source.is_symlink() else source.read_bytes()
            elif after['value'].startswith('link:'):
                data = None
            elif payload.get('action') == 'rollback':
                data = (state / 'objects' / after['value']).read_bytes()
            else:
                data = base64.b64decode(entries[name]['data'])
            ensure(data is None or digest(data) == after['value'], '目标内容已变化 ' + name)
            sources[name] = data
    if payload['dry_run']:
        print('dry run：未改动任何文件。')
        return 0
    if payload.get('detach') is not None:
        detach_settings(payload['detach'])
    pending = state / 'pending.json'
    if not pending.exists():
        archive(state, previous, current)
        save(pending, journal)
    # Back up even a pre-existing identical file: uninstall must not delete it.
    for name, origin in (journal['result'] or {}).get('origins', {}).items():
        if origin and origin != 'legacy' and origin['backup'] == when and name not in journal['steps']:
            backup(state, when, Path(name), current[name])
    for name, step in journal['steps'].items():
        path = Path(name)
        safe_parent(path)
        before, after = step['before'], step['after']
        actual = metadata(path)
        ensure(actual == current[name], '文件已变化，停止 ' + name)
        if matches(actual, after):
            continue
        if before:
            backup(state, when, path, before)
        ensure(metadata(path) == before, '备份期间文件变化，停止 ' + name)
        if after:
            replace(path, after, sources[name])
        else:
            path.unlink()
        ensure(matches(metadata(path), after), '写后校验失败 ' + name)
        print('完成 ' + name, flush=True)
    for name, unchanged in journal['unchanged'].items():
        ensure(metadata(Path(name)) == unchanged, '安装期间文件变化，停止 ' + name)
    manifest = state / 'manifest.json'
    for name, step in journal['steps'].items():
        ensure(matches(metadata(Path(name)), step['after']), '更新期间文件变化，停止 ' + name)
    if journal['result'] is None:
        manifest.unlink(missing_ok=True)
    else:
        save(manifest, journal['result'])
    save(state / 'records' / (when + '.json'), journal)
    pending.unlink()
    print('已完成 %s，记录 %s' % (journal['operation'], when))
    return 0


CONTROL = Path('/home/claude/claude-vps-mac')
PROC = Path('/proc')


class MountedProject(ValueError):
    """Even an idle SSHFS can be reused by an incompatible launcher."""


class ActiveProject(ValueError):
    """A running project may only be mounted in its own namespace."""


def check_mounts(control, mountinfo):
    # Linux escapes spaces, tabs, newlines and backslashes in mountinfo. Never
    # traverse the mount itself: even an unreachable SSHFS must block maintenance.
    rows = mountinfo.read_bytes().splitlines()
    invalid = '无法核实 VPS 挂载表，停止维护。'
    ensure(rows, invalid)
    for row in rows:
        left, sep, right = row.partition(b' - ')
        fields = left.split()
        ensure(sep and len(fields) >= 6 and fields[4].startswith(b'/') and len(right.split()) >= 3, invalid)
        point = Path(os.fsdecode(re.sub(rb'\\([0-3][0-7]{2})', lambda m: bytes([int(m[1], 8)]), fields[4])))
        if any(point.is_relative_to(control / d) for d in ('projects', 'devices')):
            raise MountedProject('仍有项目挂载，停止维护。请退出所有 Mac 的项目会话，按 docs/operations.md 释放空闲挂载。')


def check_sessions(directory, proc, uid):
    # A session may retain a private mount after the host mount disappears.
    # Inspect only launcher registrations, never execute a user-owned launcher as root.
    @contextmanager
    def child(parent, name):
        try:
            fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        except FileNotFoundError:
            yield None
            return
        try:
            ensure(os.fstat(fd).st_uid == uid, '会话记录目录属主异常，停止维护。')
            yield fd
        finally:
            os.close(fd)

    def check_peer(parent):
        with child(parent, 'session-pids') as records:
            names = os.listdir(records) if records is not None else ()
        for record in names:
            match = re.fullmatch(r'([1-9][0-9]*)-[a-f0-9]{32}', record)
            if not match:
                continue
            process = proc / match[1]
            try:
                if process.stat().st_uid != uid:
                    continue
                fields = (process / 'environ').read_bytes().split(b'\0')
            except (FileNotFoundError, ProcessLookupError):
                ensure(not process.exists(), '无法核实已登记的项目进程，停止维护。')
                continue  # exited; never prune another session's records
            if b'CVM_SESSION_ID=' + record.encode() in fields:
                raise ActiveProject('仍有活跃项目会话，停止维护。请在对应窗口用 /exit 退出。')

    check_peer(directory)
    with child(directory, 'devices') as devices:
        if devices is not None:
            for peer in os.listdir(devices):
                if re.fullmatch('(?:b|m[1-9][0-9]*)-[a-f0-9]{64}', peer):
                    with child(devices, peer) as device:
                        if device is not None:
                            check_peer(device)


@contextmanager
def maintenance_guard(control, proc, uid):
    # Resolve the documented legacy state link. The launcher holds LOCK_SH on
    # this directory until exec. Keep our lock through the full VPS file plan.
    control = control.resolve(strict=True)
    fd = os.open(control, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        ensure(os.fstat(fd).st_uid == uid, 'VPS 登记目录属主异常，停止维护。')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError('项目会话正在启动或登记正在切换，停止维护。') from error
        check_mounts(control, proc / 'self/mountinfo')
        check_sessions(fd, proc, uid)
        yield
    finally:
        os.close(fd)


def needs_maintenance_guard(payload):
    action = payload.get('action', 'install')
    # The first setup writes the bridge before it creates the registration.
    # Only that flow can have no control directory. A dangling link is an error.
    if action == 'install' and payload.get('initial_registration') is True:
        try:
            CONTROL.lstat()
        except FileNotFoundError:
            return False
    return action in ('install', 'upgrade', 'rollback', 'uninstall')


def apply(payload, *, remote=False):
    try:
        guard = nullcontext()
        uninstall = remote and payload.get('action') == 'uninstall' and not payload['dry_run']
        if uninstall or 'detach' in payload:
            ensure(uninstall and isinstance(payload.get('detach'), dict) and 'DETACH_PROGRAM' in globals(),
                   '请在同一次维护中撤销设置并卸载 VPS 文件。')
        if remote and needs_maintenance_guard(payload):
            guard = maintenance_guard(CONTROL, PROC, pwd.getpwnam('claude').pw_uid)
        with guard:
            return apply_files(payload)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
        print(error)
        return 3


def apply_files(payload):
    state = Path(payload['state'])
    if payload['dry_run']:
        return apply_plan(payload)
    prepared = None
    if not state.exists():
        prepared = plan(payload)
        if not prepared[0]:
            return 0
        state.mkdir(mode=0o700, parents=True)
    fd = os.open(state, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if prepared and (read(state / 'manifest.json') or read(state / 'pending.json')):
            raise ValueError('安装状态已改变，请重新预览。')
        return apply_plan(payload, prepared)
    finally:
        os.close(fd)


if __name__ == '__main__':
    data = json.load(sys.stdin)
    if sys.argv[1] in ('status', 'snapshot'):
        try:
            print(json.dumps(status(data) if sys.argv[1] == 'status' else snapshot(data)))
        except (OSError, ValueError, KeyError, TypeError) as error:
            sys.exit(str(error))
    else:
        sys.exit(apply(data, remote=True))
