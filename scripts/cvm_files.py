"""One host's bridge files. Sent over SSH as source, with the fixed destination list on stdin."""
import base64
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
        item = read(path)
        ensure(digest(json.dumps(item, sort_keys=True).encode()) == path.stem, '历史清单校验失败 ' + str(path))
        history.append(item)
    return history


def restore_version(state, version, desired_files):
    selected = [item for item in versions(state) if item['commit'] == version]
    ensure(len(selected) == 1, '没有唯一匹配的本机安装记录，请用 cvm status 查看可回退版本。')
    recorded = selected[0]['files']
    ensure(compatible(version, recorded, desired_files), '目标版本的文件清单不同，请按文档逐项回退。')
    for path, old in recorded.items():
        info = desired_files[path]
        if info['value'].startswith('link:'):
            ensure(old == info['value'], '历史链接目标异常 ' + path)
        else:
            ensure(re.fullmatch('[a-f0-9]{64}', old) and digest((state / 'objects' / old).read_bytes()) == old,
                   '历史文件校验失败 ' + path)
            info['value'] = old
    return recorded


def original(state, path, origin):
    if origin is None or origin == 'legacy':
        return None, None
    ensure(re.fullmatch(r'[0-9]+T[0-9]+Z', origin['backup']), '备份编号无效')
    source = state / 'backups' / origin['backup'] / path.lstrip('/')
    ensure(matches(metadata(source), origin['info']), '原文件备份已变化或丢失 ' + path)
    return origin['info'], source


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
    files = {}
    for name, want in targets.items():
        safe_parent(Path(name))
        current = metadata(Path(name))
        if pending and name in pending['steps']:
            files[name] = progress(state, pending, name, current)
        elif name in expected:
            files[name] = '正常' if matches(current, dict(want, value=expected[name])) else '偏离清单'
        elif current and not expected:
            files[name] = '未接管'
    labels = [item['commit'] for item in versions(state)]
    return {'commit': manifest.get('commit'), 'installed_at': manifest.get('installed_at'),
            'matches_repository': expected == {name: info['value'] for name, info in targets.items()},
            'manifest_digest': digest(json.dumps(manifest, sort_keys=True).encode()) if manifest else None,
            'files': files, 'versions': sorted(name for name in labels if labels.count(name) == 1),
            'pending': pending and pending['operation']}


def snapshot(payload):
    """Bind setup and maintenance to the files and records the user saw."""
    state = Path(payload['state'])
    paths = [Path(entry['path']) for entry in payload['files']]
    paths.extend(state / name for name in ('manifest.json', 'pending.json'))
    observed = []
    for path in paths:
        safe_parent(path)
        observed.append(metadata(path))
    return digest(json.dumps(observed, sort_keys=True).encode())


def plan(payload):
    state = Path(payload['state'])
    action = payload.get('action', 'install')
    ensure(action in ('install', 'upgrade', 'rollback', 'uninstall'), '未知维护操作')
    ensure(action == 'install' or not payload['adopt'], '只有 install 支持 --adopt。')
    targets = {entry['path']: desired(entry) for entry in payload['files']}
    for name in targets:
        safe_parent(Path(name))
    if 'snapshot' in payload:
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
    if pending:
        paths = set(pending['steps']) | set(pending['unchanged'])
        ensure(pending['operation'] == operation and paths == set(targets),
               '有未完成的操作 ' + pending['operation'] + '，请先运行 cvm status。')
        ensure(not pending.get('adopt') or payload['adopt'], '上次为接管安装，请重新核对 --adopt。')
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
    ensure(action not in ('upgrade', 'rollback') or known, '缺少安装记录，请先使用 cvm setup。')
    if action == 'rollback' and version != manifest.get('commit'):
        requested = restore_version(state, version, targets)
    elif action == 'rollback':
        requested = known
        for name, value in known.items():
            targets[name]['value'] = value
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
                ensure(origin != 'legacy', '缺少状态栏安装前记录，无法自动回退 ' + name)
                print('回退不修改用户设置，请先核对 statusLine 注册。')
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


def apply(payload):
    state = Path(payload['state'])
    try:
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
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(error)
        return 3


if __name__ == '__main__':
    data = json.load(sys.stdin)
    if sys.argv[1] in ('status', 'snapshot'):
        try:
            print(json.dumps(status(data) if sys.argv[1] == 'status' else snapshot(data)))
        except (OSError, ValueError, KeyError, TypeError) as error:
            sys.exit(str(error))
    else:
        sys.exit(apply(data))
