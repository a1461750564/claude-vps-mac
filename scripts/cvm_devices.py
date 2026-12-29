"""Deliberate, previewable changes to Mac routing. No editing SSH or Claude settings."""
import argparse
import json
import os
from pathlib import Path
import runpy
import stat
import sys
import tempfile


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def confirm(text):
    require(sys.stdin.isatty(), '请先用 --dry-run 核对，在交互终端确认后才能写入。')
    require(input('输入 %s 确认，其他输入取消  ' % text).strip() == text, '已取消，未执行。')


def devices(api, number, preview):
    root = api['ROOT']
    config = api['launcher_config']()
    request = dict(address=config[1], launcher_hash=api['digest']((root / 'scripts/vps/claude-mac.py').read_bytes()),
                   bridge_hash=api['digest']((root / 'scripts/vps/mac-project.py').read_bytes()))

    def remote(action):
        return api['query'](config, 'setup', dict(request, action=action))

    catalog = remote('devices')
    target = None
    for row in catalog['devices']:
        print('%d  %s  %s  %d 个窗口%s' % (row['number'], row['alias'], row['label'], row['sessions'],
                                         '  ← 本机' if row['current'] else ''))
        if row['number'] == number and not row['current']:
            target = row
    if number is None:
        return 0
    require(target, '请从列表选择另一台 Mac 的编号。')
    request.update(number=number, registration_hash=catalog['registration_hash'])
    print('只移除 %s 的回连登记。不会撤销 SSH 密钥或删除项目、会话记录。' % target['alias'])
    remote('remove-plan')
    if preview:
        print('预览通过，未移除。')
        return 0
    revision = api['require_clean'](['scripts'])
    confirm('remove ' + target['label'])
    require(config == api['launcher_config']() and revision == api['require_clean'](['scripts']),
            '启动器或仓库已变化，请重新预览。')
    result = remote('remove-mac')
    print('登记备份', result['backup'])
    expected = [row for row in catalog['devices'] if row['number'] != number]
    actual = remote('devices')['devices']
    def identities(rows):
        return [(d['number'], d['alias'], d['label'], d['current']) for d in rows]
    require(identities(expected) == identities(actual), '移除后登记发生变化，请核对 devices 和备份，勿重复移除。')
    print('已核对剩余设备。退役时还需单独撤销对应的 SSH 授权。')
    return 0


def read_config(path):
    # Both inputs are local files owned by the launcher user, not URLs or shell fragments.
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o022
                and info.st_size <= 65536, '配置必须是本人所有、其他人不可写的小型普通文件。')
        raw = stream.read(65537)
    def unique(pairs):
        require(len(dict(pairs)) == len(pairs), '配置含重复字段，请先核对。')
        return dict(pairs)
    value = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(value, dict), '请指定 launcher.json 格式的配置文件。')
    return raw, value


def prepare_switch(launcher, current, target):
    raw, original = read_config(current)
    incoming, selected = read_config(target)
    old = launcher.load_config(original, include_mosh=True)
    new = launcher.load_config(selected, include_mosh=True)
    require(new[4] and old[1] != new[1], '请指定另一台 VPS，并使用独立的日常 SSH 入口。')
    # Preserve local preferences, even when the target came from a different Mac.
    result = dict(original)
    for key in ('ssh_alias', 'tailscale_host', 'host_key_alias', 'session_ssh_alias'):
        result[key] = selected[key]
    return raw, incoming, result, launcher.load_config(result, include_mosh=True)


def verify_target(api, launcher, settings):
    root = api['ROOT']
    admin, address, key, _, daily = settings
    helper = runpy.run_path(str(root / 'scripts/cvm_setup.py'))
    inferred = helper['infer_launcher'](admin, daily, False)
    require(inferred['tailscale_host'] == address and inferred['host_key_alias'] == key,
            '目标配置与 SSH 别名不一致。请先核对私网地址、端口和主机密钥别名。')
    api['project_account']()
    login, detail = launcher.check_login(settings, fresh=True)
    require(login == 'OK', detail)
    config = settings[:3]
    plans = api['installation_plans']()
    local = api['file_manager']()['status'](plans['mac'])
    remote = api['query'](config, 'status', plans['vps'], fresh=True)
    for name, info, plan in [('Mac', local, plans['mac']), ('VPS', remote, plans['vps'])]:
        require(helper['current_installation'](info, plan), name + ' 安装未完成或与仓库不同，请先核对 status。')
    checksums = {dest: api['digest']((root / source).read_bytes()) for source, dest, *_ in api['VPS_FILES']}
    with api['check_directory']() as project:
        data = api['query'](config, 'connection', dict(project=project, checksums=checksums), fresh=True)
        require(data.get('mac') and data.get('peer') and data.get('scope') == api['digest'](os.fsencode(project))
                and data.get('routing') == 'Bash|Monitor' and data.get('cli'), '目标 VPS 版本、路由或回连授权未通过。')
        require(data.get('sessions') == [] and (data.get('mounts') or {}).get('total') == 0,
                '目标 VPS 仍有本机项目或挂载，暂不切换。')
    env, monitor = api['verified_environment'](config, runtime=True, fresh=True)
    require(monitor, '目标 VPS 缺少窗口退出监听。')
    state = api['query'](config, 'setup', dict(action='target-login', address=address), fresh=True)
    require(state.get('logged_in') is True, '目标 VPS 上的 Claude 尚未登录。')
    return data['peer'], data['cli'], env, local.get('manifest_digest'), remote.get('manifest_digest')


def switch_vps(api, target, preview):
    launcher = api['launcher_module']()
    current = launcher.config_path()
    inputs = prepare_switch(launcher, current, target)
    raw, _, value, settings = inputs
    gate = runpy.run_path(str(api['ROOT'] / 'scripts/mac/project_gate.py'))
    def idle():
        require(not any(gate['live_records'](gate['STATE'], prune=False)), '仍有本机授权，请先退出项目会话。')
    # Only hold this lock for local checks and the final atomic replacement.
    if os.path.lexists(gate['STATE']):
        with gate['registry'](gate['STATE']):
            idle()
    print('仅切换本机启动器到 %s（%s），保留个人偏好，不迁移登录和历史记录。' % settings[:2])
    before = verify_target(api, launcher, settings)
    if preview:
        print('目标安装、双向连接与路由已核对，未切换。')
        return 0
    revision = api['require_clean'](['scripts'])
    confirm('switch ' + settings[0])
    require(inputs == prepare_switch(launcher, current, target) and revision == api['require_clean'](['scripts']),
            '配置或仓库已变化，未切换。')
    require(before == verify_target(api, launcher, settings), '目标 VPS 或本机安装已变化，未切换。')
    with gate['registry'](gate['STATE']):
        idle()
        require(inputs == prepare_switch(launcher, current, target), '配置已变化，未切换。')
        with tempfile.NamedTemporaryFile(dir=current.parent, prefix=current.name + '.cvm-backup-',
                                         delete=False) as backup:
            backup.write(raw)
        print('本机启动器备份', backup.name)
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=current.parent, mode='w', encoding='utf-8', delete=False) as stream:
                temp = Path(stream.name)
                stream.write(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
            require(read_config(current)[0] == raw, '原配置已变化，未切换。')
            os.replace(temp, current)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
        require(read_config(current)[1] == value, '切换后读回异常，请核对备份。')
    print('已切换。请运行 scripts/cvm status 和 scripts/cvm doctor --deep。')
    return 0


def manage(argv, api):
    parser = argparse.ArgumentParser(prog='scripts/cvm ' + argv[0])
    if argv[0] == 'devices':
        commands = parser.add_subparsers(dest='action')
        remove = commands.add_parser('remove', help='移除另一台 Mac 的回连登记')
        remove.add_argument('number', type=int)
        remove.add_argument('--dry-run', action='store_true')
        options = parser.parse_args(argv[1:])
        if options.action is None:
            return devices(api, None, True)
        return devices(api, options.number, options.dry_run)
    parser.add_argument('target', type=Path)
    parser.add_argument('--dry-run', action='store_true')
    options = parser.parse_args(argv[1:])
    return switch_vps(api, options.target, options.dry_run)
