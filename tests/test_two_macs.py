"""Exercise independent devices and simultaneous local tool chains. Only ssh -G touches OpenSSH."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
import io
import hashlib
import json
import os
import shlex
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from helpers import Exec, ROOT, load

bridge = load('scripts/vps/mac-project.py', 'dual_bridge')
launcher = load('scripts/vps/claude-mac.py', 'dual_launcher')
checks = load('scripts/cvm_checks.py', 'dual_checks')
cvm = load('scripts/cvm', 'dual_cvm')
setup = load('scripts/setup_vps.py', 'dual_setup')
PROJECT = '/Volumes/Example/项目/demo app'
SOURCES = ['100.64.0.2 41000 100.64.0.1 22', '100.64.0.3 41000 100.64.0.1 22']
ALIASES = ['mac-project', 'mac-project-2']


class TwoMacs(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.control = self.home / 'claude-vps-mac'
        self.control.mkdir()
        self.state = self.control / 'mac-connection.json'
        self.config = self.home / 'ssh.config'
        self.settings = self.home / '.claude/settings.json'
        self.settings.parent.mkdir()
        self.settings.write_text(json.dumps({'env': dict(TZ='UTC', LANG='en_US.UTF-8',
                                                          LC_ALL='en_US.UTF-8', LANGUAGE='en_US:en')}))

        def example(name):
            return ((ROOT / 'examples' / name).read_text()
                    .replace('__MAC_TAILSCALE_IPV4__', '100.64.0.2')
                    .replace('__SECOND_MAC_TAILSCALE_IPV4__', '100.64.0.3')
                    .replace('__MAC_USERNAME__', 'same').replace('__SECOND_MAC_USERNAME__', 'same'))

        self.state.write_text(example('mac-connection-dual.json'))
        self.data = json.loads(self.state.read_text())
        self.config.write_text(example('vps-ssh.config') + '\n' + example('vps-ssh-second.config'))
        self.config.chmod(0o600)
        for patch in (mock.patch.multiple(bridge, STATE=self.state, SETTINGS=self.settings, SSH_CONFIG=self.config),
                      mock.patch.dict(os.environ, clear=True, CVM_GRANT='d' * 64, HOME=str(self.home), PATH=os.environ['PATH'])):
            patch.start()
            self.addCleanup(patch.stop)

    def bind(self, slot):
        with mock.patch.dict(os.environ, SSH_CONNECTION=SOURCES[slot]):
            return bridge.registration()[2]

    def session(self, peer):
        mount = launcher.project_mount(self.control, PROJECT.encode(), peer)
        return dict(MAC_PROJECT_PEER=launcher.project_binding(PROJECT.encode(), peer),
                    MAC_PROJECT_DIR=PROJECT, MAC_PROJECT_MOUNT=str(mount))

    def execute(self, *args):
        with mock.patch('sys.argv', ['mac-project', *args]), mock.patch('os.execv', side_effect=Exec) as run:
            with self.assertRaises(Exec):
                bridge.main()
        return run.call_args.args[1]

    def extra_device(self, n):
        address = '100.64.0.%d' % (n + 1)
        peer = dict(self.data['secondary'], tailscale_ip=address)
        block = (ROOT / 'examples/vps-ssh-second.config').read_text()
        block = (block.replace('__SECOND_MAC_USERNAME__', 'same')
                 .replace('__SECOND_MAC_TAILSCALE_IPV4__', address).replace('-2', '-' + str(n))
                 .replace('_2_', '_%d_' % n).replace('cvm-b-', 'cvm-m%d-' % n))
        with self.config.open('a') as config:
            config.write('\n' + block)
        return peer, address + ' 41000 100.64.0.1 22'

    def test_numbered_mount_launches_detached_with_the_right_sshfs_target(self):
        self.data['mac-15'], source = self.extra_device(15)
        self.state.write_text(json.dumps(self.data))
        with mock.patch.dict(os.environ, SSH_CONNECTION=source):
            peer = bridge.registration()[2]
        point = launcher.project_mount(self.control, PROJECT.encode(), peer)
        current = {point: ('fuse.sshfs', launcher.mount_source(point.name, peer))}
        with mock.patch.object(launcher, 'mounts', side_effect=[{}, current]), mock.patch('os.chdir'), \
                mock.patch.object(launcher, 'probe_mount', return_value=None), \
                mock.patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0)) as mount:
            launcher.mount_project(PROJECT, point, peer)
        self.assertEqual(mount.call_args.args[0][1], 'mac-project-15:' + PROJECT)
        self.assertIs(mount.call_args.kwargs['start_new_session'], True)
        with mock.patch.dict(os.environ, mount.call_args.kwargs['env'], clear=True):
            self.assertEqual(self.execute('sftp')[-2], 'mac-project-15')

    def test_multi_mac_same_path_binds_tools_mount_and_receipts_without_alias_reuse(self):
        before = [self.session(self.bind(i)) for i in range(2)]
        sources = list(SOURCES)
        for n in range(3, 13):
            self.data['mac-%d' % n], source = self.extra_device(n)
            sources.append(source)
        self.state.write_text(json.dumps(self.data))
        self.assertEqual(before, [self.session(self.bind(i)) for i in range(2)])
        sessions, masters, records = set(), set(), set()
        for n, src in enumerate(sources, 1):
            alias = 'mac-project' if n == 1 else 'mac-project-%d' % n
            with mock.patch.dict(os.environ, SSH_CONNECTION=src):
                peer = bridge.registration()[2]
                self.assertRegex(peer, '^' + launcher.PEER_PATTERN + '$')
                self.assertEqual(cvm.peer_id({'mac': [0, 'peer: ' + peer]}), peer)
                if n >= 3:
                    self.assertIn('Mac %d' % n, cvm.device_label(peer))
                self.assertEqual(self.execute('watch', peer, 'c' * 64)[-2], alias)
            record = launcher.device_control(self.control, peer)
            records.add(record)
            env = self.session(peer)
            point = Path(env['MAC_PROJECT_MOUNT'])
            sessions.add(point)
            with mock.patch.dict(os.environ, env):
                with mock.patch('subprocess.run', wraps=subprocess.run) as ssh:
                    cmd = self.execute('exec', PROJECT, 'pwd')
                    self.assertEqual(ssh.call_count, 1)
                self.assertEqual(cmd[-2], alias)
                masters.add(next(k for k in cmd if k.startswith('ControlPath=')))
                self.assertEqual(self.execute('sftp')[-2], alias)
                with mock.patch.dict(os.environ, SSH_CONNECTION=sources[n % len(sources)]), self.assertRaises(SystemExit):
                    self.execute('sftp')
        self.assertEqual([len(i) for i in (sessions, masters, records)], [12, 12, 12])
        del self.data['mac-3']
        self.state.write_text(json.dumps(self.data))
        with mock.patch.dict(os.environ, env):
            self.assertEqual(self.execute('sftp')[-2], 'mac-project-12')
        with mock.patch.dict(os.environ, SSH_CONNECTION=sources[2]), self.assertRaises(SystemExit):
            bridge.registration()

    def test_add_third_and_fourth_with_pending_window_and_repeat_registration(self):
        launcher_path = self.home / '.local/bin/claude-mac'
        launcher_path.parent.mkdir(parents=True)
        shutil.copyfile(ROOT / 'scripts/vps/claude-mac.py', launcher_path)
        table = self.home / 'mounts'
        table.write_text('1 1 0:1 / / rw - ext4 root rw\n')
        entry = self.home / 'bridge'
        entry.write_text('')
        with mock.patch.multiple(setup, REGISTRATION=self.state, HOME=self.home, MOUNTINFO=table, BRIDGE=entry):
            for n in (3, 4):
                peer, source = self.extra_device(n)
                old = self.state.read_bytes()
                request = dict(bridge='', project=PROJECT, action='add-plan', peer=peer,
                               launcher_hash=hashlib.sha256(launcher_path.read_bytes()).hexdigest())
                with mock.patch.dict(os.environ, SSH_CONNECTION=source), mock.patch.object(
                        setup, 'check_access', side_effect=lambda _, data, *args: bridge.registration(data)[2]):
                    plan = setup.add_mac(request)
                    self.assertEqual(plan['alias'], 'mac-project-%d' % n)
                    self.assertEqual(self.state.read_bytes(), old)
                    with mock.patch('runpy.run_path', return_value={'registered_processes': lambda _: {1: [1]}}), \
                            self.assertRaisesRegex(ValueError, '活跃项目'):
                        setup.add_mac(dict(request, action='add-mac', **plan))
                    self.assertEqual(self.state.read_bytes(), old)
                    for invalid in ('', 'invalid mount table'):
                        table.write_text(invalid)
                        with self.assertRaisesRegex(ValueError, '挂载表'):
                            setup.add_mac(dict(request, action='add-mac', **plan))
                        self.assertEqual(self.state.read_bytes(), old)
                    table.write_text('1 1 0:1 / / rw - ext4 root rw\n')
                    result = setup.add_mac(dict(request, action='add-mac', **plan))
                    self.assertEqual(Path(result['backup']).read_bytes(), old)
                    repeat = setup.add_mac(request)
                    self.assertFalse(repeat['new_peer'])
                    self.assertIsNone(setup.add_mac(dict(request, action='add-mac', **repeat))['backup'])
                    self.data['mac-%d' % n] = peer
                    self.assertEqual(json.loads(self.state.read_text()), self.data)

    def test_unknown_source_public_fallback_or_ambiguous_registration_never_connects(self):
        for connection in ('', '100.64.0.2', '100.64.0.8 123 100.64.0.1 22',
                           '192.0.2.4 123 100.64.0.1 22', '100.64.0.2 123 192.0.2.1 22'):
            with self.subTest(connection=connection), mock.patch.dict(os.environ, SSH_CONNECTION=connection), \
                    mock.patch('subprocess.run') as run, self.assertRaises(SystemExit):
                self.execute('check', PROJECT)
            run.assert_not_called()
        os.environ['SSH_CONNECTION'] = SOURCES[0]
        for data in ({'primary': self.data['primary']}, dict(self.data, secondary=self.data['primary']),
                     dict(self.data, third={}), dict(self.data, secondary=None)):
            with self.subTest(data=data), self.assertRaises(SystemExit):
                bridge.registration(data)
        self.state.write_text('{"primary": {}, "primary": {}}')
        with self.assertRaisesRegex(SystemExit, '重复'):
            bridge.registration()

    def test_single_mac_rejects_public_ssh_and_unregistered_private_mac(self):
        self.state.write_text(json.dumps(self.data['primary']))
        with mock.patch.dict(os.environ, SSH_CONNECTION='192.0.2.4 123 192.0.2.1 22'):
            with self.assertRaises(SystemExit):
                bridge.registration()
        with self.assertRaisesRegex(SystemExit, '尚未登记'):
            self.bind(1)

    def test_window_watch_pins_original_source_without_grant_or_shared_master(self):
        for i, alias in enumerate(ALIASES):
            peer = self.bind(i)
            with mock.patch.dict(os.environ, SSH_CONNECTION=SOURCES[i]):
                key = 'f' * 64
                command = self.execute('watch', peer, key)
                self.assertEqual(command[-2], alias)
                self.assertEqual(shlex.split(command[-1]), ['cvm-watch-v1:' + key, 'same', '/Users/same'])
                self.assertIn('ControlPath=none', command)
                self.assertIn('ControlPersist=no', command)
                self.assertNotIn(os.environ['CVM_GRANT'], str(command))
                with self.assertRaises(SystemExit):
                    self.execute('watch', self.bind(1 - i), key)
                with self.assertRaises(SystemExit):
                    self.execute('watch', peer, key + '.bad')

    def test_bound_ssh_and_sftp_reconnect_use_one_master_per_mac(self):
        for i, alias in enumerate(ALIASES):
            peer = self.bind(i)
            self.assertRegex(peer, '^[ab]-[0-9a-f]{64}$')
            with mock.patch.dict(os.environ, self.session(peer)):
                shell = self.execute('exec', PROJECT, 'pwd')
                sftp = self.execute('sftp', '-x', '-2', alias, '-s', 'sftp')
                self.assertEqual(shell[-2], alias)
                self.assertEqual(sftp[-2], alias)
                self.assertEqual(shlex.split(sftp[-1]), ['cvm-sftp-v2:' + 'd' * 64, 'same', '/Users/same', PROJECT])
                ticket = launcher.tool_ticket('d' * 64 + '.' + 'a' * 32)
                with mock.patch.dict(os.environ, CVM_GRANT=ticket, CVM_SESSION_ID='window'):
                    argv = self.execute('exec', PROJECT, 'pwd')
                    self.assertIn('ControlMaster=no', argv)
                    self.assertNotIn('d' * 64, argv[-1])
                    self.assertIn(ticket, argv[-1])
                    with self.assertRaises(SystemExit):
                        self.execute('sftp')
                for argv in (shell, sftp):
                    self.assertIn('ControlPath=~/.ssh/cvm-' + 'ab'[i] + '-%C', argv)
                with mock.patch.dict(os.environ, SSH_CONNECTION=SOURCES[1-i]), self.assertRaises(SystemExit):
                    self.execute('exec', PROJECT, 'pwd')
        with mock.patch.dict(os.environ, MAC_PROJECT_DIR=PROJECT), self.assertRaisesRegex(SystemExit, '缺少'):
            self.execute('exec', PROJECT, 'pwd')
        with self.assertRaisesRegex(SystemExit, '缺少'):
            self.execute('sftp')

    def test_credential_target_drift_and_downgrade_do_not_redirect_open_tools(self):
        peer = self.bind(1)
        original = self.config.read_text()
        os.environ.update(self.session(peer))
        for before, after in [('100.64.0.3', '100.64.0.2'), ('claude-mac-project-2', 'changed')]:
            self.config.write_text(original.replace(before, after))
            for command in [('exec', PROJECT, 'pwd'), ('sftp', '-2', ALIASES[1], '-s', 'sftp')]:
                with self.subTest(command=command), self.assertRaises(SystemExit):
                    self.execute(*command)
        self.config.write_text(original)
        self.state.write_text(json.dumps(self.data['primary']))
        with self.assertRaises(SystemExit):
            self.execute('exec', PROJECT, 'pwd')

    def test_project_binding_cannot_be_reused_for_another_project_or_a_legacy_reconnect(self):
        for i in range(2):
            peer = self.bind(i)
            original = self.session(peer)
            other = PROJECT + '/different'
            binding = launcher.project_binding(other.encode(), peer)
            self.assertNotEqual(original['MAC_PROJECT_PEER'], binding)
            mount = launcher.project_mount(self.control, other.encode(), peer)
            with mock.patch.dict(os.environ, dict(original, MAC_PROJECT_DIR=other, MAC_PROJECT_MOUNT=str(mount))):
                with self.assertRaisesRegex(SystemExit, '挂载不匹配'):
                    self.execute('sftp')
                os.environ['MAC_PROJECT_PEER'] = binding
                self.assertEqual(self.execute('sftp')[-2], ALIASES[i])
            with mock.patch.dict(os.environ, dict(original, MAC_PROJECT_PEER=peer)), self.assertRaises(SystemExit):
                self.execute('sftp')

    def test_idle_cleanup_releases_only_the_callers_own_mounts(self):
        peers = [self.bind(i) for i in range(2)]
        mounts = {}
        (self.control / 'mounts').mkdir()
        for peer in peers:
            point = launcher.project_mount(self.control, PROJECT.encode(), peer)
            mounts[point] = ('fuse.sshfs', launcher.mount_source(point.name, peer))
        for peer, own in zip(peers, mounts):
            with mock.patch.object(launcher, 'mounts', return_value=mounts), mock.patch('subprocess.run') as run:
                launcher.release_idle_mounts(self.control, None, peer)
                self.assertEqual([call.args[0][-1] for call in run.call_args_list], [str(own)])

    def test_mixed_session_variables_and_settings_overrides_fail_before_ssh(self):
        a, b = self.bind(0), self.bind(1)
        for key in ('MAC_PROJECT_DIR', 'MAC_PROJECT_MOUNT', 'MAC_PROJECT_PEER', 'SSH_CONNECTION', 'CVM_GRANT'):
            with self.assertRaisesRegex(RuntimeError, '路由变量'):
                launcher.check_overrides(['--settings', json.dumps({'env': {key: 'other'}})])
        for old, other in [(a, b), (b, a)]:
            with mock.patch.dict(os.environ, self.session(old)), mock.patch('os.execv') as run:
                os.environ['MAC_PROJECT_PEER'] = self.session(other)['MAC_PROJECT_PEER']
                for args in [('sftp',), ('exec', PROJECT, 'pwd')]:
                    with mock.patch('sys.argv', ['mac-project', *args]), self.assertRaisesRegex(SystemExit, '挂载不匹配'):
                        bridge.main()
                run.assert_not_called()

    def test_same_path_separates_mount_locks_sessions_and_idle_cleanup(self):
        key = hashlib.sha256(PROJECT.encode()).hexdigest()
        proc = self.home / 'proc'
        mounts = {}
        for i, alias in enumerate(ALIASES):
            peer = self.bind(i)
            control = launcher.device_control(self.control, peer)
            session = launcher.project_mount(self.control, PROJECT.encode(), peer)
            self.assertEqual(session.parent, self.control / 'projects')
            self.assertRegex(session.name, '^[a-f0-9]{64}$')
            if not i:
                self.assertEqual(control, self.control)
                self.assertEqual(session.name, key)
            else:
                self.assertNotEqual(control, self.control)
            self.assertNotIn(session, mounts)

            def mount(argv, **kwargs):
                self.assertEqual(argv[1], alias + ':' + PROJECT)
                self.assertIn('ssh_command=/usr/local/bin/mac-project sftp', argv[-1])
                self.assertIn('contain_symlinks', argv[-1].split(','))
                self.assertEqual(kwargs['env']['MAC_PROJECT_PEER'], self.session(peer)['MAC_PROJECT_PEER'])
                source = argv[-1].split(',')[0].split('=')[1]
                self.assertNotIn(peer, source)
                self.assertRegex(source, '^mac-project-[0-9a-f]{64}-[0-9a-f]{64}-g[0-9a-f]{64}$')
                mounts[session] = ('fuse.sshfs', source)
                self.assertTrue(launcher.owned(session, mounts[session]))
                return subprocess.CompletedProcess(argv, 0)

            with mock.patch.object(launcher, 'mounts', return_value=mounts), \
                    mock.patch.object(launcher, 'probe_mount', return_value=None), mock.patch('os.chdir'), \
                    mock.patch('subprocess.run', side_effect=mount) as run:
                launcher.mount_project(PROJECT, session, peer)
                launcher.release_idle_mounts(self.control, session, peer)
                self.assertEqual(run.call_count, 1)
            self.assertTrue((self.control / 'mounts' / (session.name + '.lock')).is_file())
            with mock.patch('sys.argv', ['claude-mac', '--mac-project', PROJECT, '--grant', 'd' * 64 + '.' + 'f' * 32, '--', '-c']), \
                    mock.patch.dict(os.environ, SSH_CONNECTION=SOURCES[i]), mock.patch('os.geteuid', return_value=1000), \
                    mock.patch.object(launcher, 'check_routing', return_value='Bash|Monitor'), \
                    mock.patch.object(launcher, 'private_projects'), mock.patch.object(launcher, 'watch_exit'), \
                    mock.patch.object(launcher, 'mount_project') as mounted, mock.patch.object(launcher, 'release_idle_mounts'), \
                    mock.patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, peer, '')), \
                    mock.patch.object(launcher, 'launch_session') as launch:
                launcher.main()
            mounted.assert_called_once_with(PROJECT, session, peer)
            root, argv, env = launch.call_args.args
            self.assertEqual(root, self.control)
            self.assertEqual(argv[1:], ['--append-system-prompt', '当前项目命令运行于 macOS，使用 Bash 3.2 和 BSD 命令行工具。', '-c'])
            self.assertEqual(launch.call_args.kwargs, {'peer': peer, 'monitor': mock.ANY})
            self.assertEqual(env['MAC_PROJECT_PEER'], self.session(peer)['MAC_PROJECT_PEER'])
            self.assertRegex(env['MAC_PROJECT_PEER'], '^[0-9a-f]{64}$')
            self.assertNotIn(peer, str(env))
            self.assertNotIn('/devices/', env['MAC_PROJECT_MOUNT'])
            self.assertNotIn('SSH_CONNECTION', env)
            pid = 401 + i
            record = str(pid) + '-' + 'e' * 32
            with mock.patch.object(launcher, 'private_projects') as isolate, \
                    mock.patch('os.execve', side_effect=Exec), self.assertRaises(Exec):
                launcher.launch_session(root, argv, env, peer=peer)
            isolate.assert_called_once_with(session)
            self.assertTrue((control / 'sessions.lock').is_file())
            (control / 'session-pids' / record).touch()
            (proc / str(pid)).mkdir(parents=True)
            fields = ['CVM_SESSION_ID=' + record, 'MAC_PROJECT_DIR=' + PROJECT,
                      'MAC_PROJECT_MOUNT=' + env['MAC_PROJECT_MOUNT']]
            (proc / str(pid) / 'environ').write_bytes(('\0'.join(fields) + '\0').encode())
        for i in range(2):
            self.assertEqual(launcher.active_sessions(self.control, proc, peer=self.bind(i)),
                             [{'pid': 401+i, 'project': PROJECT}])

    def test_status_and_sessions_only_query_the_callers_directory(self):
        points = {}
        for peer in (self.bind(0), self.bind(1)):
            point = launcher.project_mount(self.control, PROJECT.encode(), peer)
            points[point] = ('fuse.sshfs', launcher.mount_source(point.name, peer))
        points[self.control / 'projects' / ('c' * 64)] = ('fuse.sshfs', 'foreign')
        for i in range(2):
            peer = self.bind(i)
            report = {'mac': [0, 'peer: ' + peer, '']}
            self.assertEqual(cvm.peer_id(report), peer)
            self.assertIn('Mac ' + 'AB'[i], cvm.device_label(peer))
            with mock.patch.dict(os.environ, SSH_CONNECTION=SOURCES[i]), \
                    mock.patch.multiple(checks, HOME=self.home, verified=lambda *_: True), \
                    mock.patch('runpy.run_path', side_effect=[vars(launcher), vars(bridge)]), \
                    mock.patch.object(launcher, 'mounts', return_value=points), \
                    mock.patch.object(launcher, 'active_sessions', return_value=[]) as sessions:
                report = checks.session_report({})
                self.assertEqual(report['sessions'], [])
                self.assertEqual(report['mounts'], dict(total=1, unmatched=1, missing=0))
                self.assertNotIn(peer, str(report))
                sessions.assert_called_once_with(self.control, peer=peer, observed=mock.ANY)
                self.assertEqual(len(sessions.call_args.kwargs['observed']), 1)
            with mock.patch.dict(os.environ, SSH_CONNECTION=SOURCES[i]), \
                    mock.patch.multiple(checks, HOME=self.home, verified=lambda *_: True), \
                    mock.patch('runpy.run_path', side_effect=[vars(launcher), vars(bridge)] * 3), \
                    mock.patch.object(launcher, 'mounts', side_effect=[points, {}, OSError()]), \
                    mock.patch.object(launcher, 'active_sessions', return_value=[
                        dict(project=PROJECT, pid=20), dict(project=PROJECT, pid=21)]):
                self.assertEqual(checks.session_report({})['mounts'], dict(total=1, unmatched=0, missing=0))
                self.assertEqual(checks.session_report({})['mounts'], dict(total=0, unmatched=0, missing=1))
                self.assertIsNone(checks.session_report({})['mounts'])

    def test_report_matches_mount_generation_and_individual_live_windows(self):
        gate = load('scripts/mac/project_gate.py', 'local_report')
        proc, state = self.home / 'proc', self.home / 'leases'
        state.mkdir(mode=0o700)
        peer = self.bind(1)
        records = launcher.device_control(self.control, peer) / 'session-pids'
        records.mkdir(parents=True)
        point = launcher.project_mount(self.control, PROJECT.encode(), peer)
        source = ('fuse.sshfs', launcher.mount_source(point.name, peer))
        lease = state / 'current.lease'
        lease.write_text(json.dumps(dict(root=[PROJECT, 1, 2], window='1' * 32, token='d' * 64)))
        for pid, token, label in [(31, 'd', '1'), (32, 'd', '2'), (33, 'c', '3')]:
            marker = str(pid) + '-' + 'a' * 32
            (records / marker).touch()
            folder = proc / str(pid)
            folder.mkdir(parents=True)
            fields = dict(CVM_SESSION_ID=marker, MAC_PROJECT_DIR=PROJECT, MAC_PROJECT_MOUNT=str(point),
                          CVM_GRANT=launcher.tool_ticket(token * 64 + '.' + label * 32))
            (folder / 'environ').write_bytes(b'\0'.join((k+'='+v).encode() for k,v in fields.items()))
        module = dict(vars(launcher), mounts=lambda: {point: source},
                      active_sessions=lambda control, **kw: launcher.active_sessions(control, proc, **kw))
        with mock.patch.dict(os.environ, SSH_CONNECTION=SOURCES[1]), \
                mock.patch.multiple(checks, HOME=self.home, verified=lambda *_: True), \
                mock.patch('runpy.run_path', side_effect=[module, vars(bridge)]):
            report = checks.session_report({})
        self.assertEqual([row['state'] for row in report['sessions']], ['current', 'current', 'previous'])
        self.assertNotIn('d' * 64, str(report))
        self.assertNotIn(source[1], str(report))
        with lease.open('r') as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            windows = cvm.live_windows(dict(vars(gate), STATE=state))
        with mock.patch.object(cvm, 'live_windows', return_value=windows), \
                mock.patch('sys.stdout', new_callable=io.StringIO) as out:
            self.assertTrue(cvm.show_sessions(report))
        self.assertIn('共 1 个会话', out.getvalue())
        self.assertIn('旧窗口待退出', out.getvalue())
        self.assertIn('PID 32, 33', out.getvalue())
        self.assertNotIn('冲突', out.getvalue())
        self.assertNotIn(report['sessions'][0]['window'], out.getvalue())
        self.assertEqual(cvm.live_windows(dict(vars(gate), STATE=state)), set())
        self.assertTrue(lease.exists())
        with mock.patch.object(cvm, 'live_windows', return_value=None), \
                mock.patch('sys.stdout', new_callable=io.StringIO) as out:
            self.assertFalse(cvm.show_sessions(report))
        self.assertIn('窗口授权无法核实', out.getvalue())

    def test_deep_uses_b_for_mount_parallel_commands_and_cleanup(self):
        peer = self.bind(1)
        token = 'f' * 32
        project = '/tmp/cvm-check-' + token
        session = launcher.project_mount(self.control, project.encode(), peer)
        config = self.home / 'ssh_config.d'
        config.mkdir()
        (config / 'sample.conf').touch()
        self.settings.write_text((ROOT / 'examples/claude-settings.json').read_text())
        self.addCleanup(os.chdir, os.getcwd())

        def channels(path, env):
            self.assertEqual(path, project)
            with mock.patch.dict(os.environ, env, clear=True):
                self.assertEqual(bridge.registration()[2], peer)
            return [1000, 2000]

        with mock.patch.dict(os.environ, SSH_CONNECTION=SOURCES[1]), \
                mock.patch.multiple(checks, HOME=self.home, SSH_CONFIG_DIR=config,
                                    verified=lambda *_: True, concurrent_channels=channels, check_window_cleanup=mock.DEFAULT) as extra, \
                mock.patch.object(checks, 'check_sshfs_links') as links, \
                mock.patch.object(checks, 'private_ssh_probe') as probe, \
                mock.patch.object(checks, 'invoke', side_effect=[peer, '2.1.358', 'Bash|Monitor onFailure=block']), \
                mock.patch.object(checks, 'exercise', return_value=(42, {}, {})) as exercise, \
                mock.patch.object(checks, 'check_exit_cleanup') as automatic, \
                mock.patch.object(checks, 'check_remount') as remount, \
                mock.patch.object(checks, 'cleanup') as cleanup, \
                mock.patch.object(launcher, 'needs_mount_upgrade', return_value=False) as options, \
                mock.patch.object(launcher, 'mount_project') as mount, mock.patch.object(launcher, 'mounts', return_value={}), \
                mock.patch('runpy.run_path', return_value=vars(launcher)):
            result = checks.deep(dict(peer=peer, project=project, token=token, checksums={}, cli='2.1.358', environment={}))
        self.assertIs(result['ssh_config_d'], True)
        extra['check_window_cleanup'].assert_called_once()
        self.assertTrue(result['window_cleanup'])
        self.assertIs(result['privacy']['vps_limits_off'], True)
        self.assertIs(result['privacy']['symlinks'], True)
        links.assert_called_once_with(session, token)
        mount.assert_called_once_with(project, session, peer)
        self.assertEqual(probe.call_args.args[0], session)
        self.assertEqual(probe.call_args.args[1]['MAC_PROJECT_PEER'], launcher.project_binding(project.encode(), peer))
        self.assertNotIn('SSH_CONNECTION', probe.call_args.args[1])
        self.assertEqual(exercise.call_args.args[:3], (project, session, launcher.project_binding(project.encode(), peer)))
        source = ('fuse.sshfs', launcher.mount_source(session.name, peer))
        options.assert_called_once_with(session, source[1])
        self.assertEqual(automatic.call_args.args[1:], (self.control, session, source, peer))
        self.assertEqual(remount.call_args.args[1:], (project, session, peer, source, token))
        self.assertEqual(cleanup.call_args.args[1:], (self.control, session, source))

    def test_enrollment_preserves_original_and_rejects_changed_address(self):
        original = json.dumps(self.data['primary'], indent=4).encode()
        self.state.write_bytes(original)
        settings = self.settings.read_bytes()
        source = (ROOT / 'scripts/vps/mac-project.py').read_text() + '''
SSH_CONFIG = pathlib.Path(%r)
def local_ssh(_, argv):
    assert argv[-2] == 'mac-project-2'
    if 'test -r .' not in argv[-1]:
        print('system: Darwin', 'user: same', 'home: /Users/same', 'git: git', 'rg: rg',
              'scope: ' + hashlib.sha256(os.fsencode(%r)).hexdigest(),
              'peer: ' + shlex.split(argv[-1])[-1], sep='\\n')
    raise SystemExit(0)
os.execv = local_ssh
''' % (str(self.config), PROJECT)
        entry = self.home / '.local/bin/claude-mac'
        entry.parent.mkdir(parents=True)
        shutil.copyfile(ROOT / 'scripts/vps/claude-mac.py', entry)
        request = dict(bridge=source, project=PROJECT, action='add-plan', peer=self.data['secondary'],
                       launcher_hash=hashlib.sha256(entry.read_bytes()).hexdigest())
        mountinfo = self.home / 'mountinfo'
        mountinfo.write_text('1 1 0:1 / / rw - ext4 root rw\n')
        entry = self.home / 'bridge'
        entry.write_text(source)
        with mock.patch.multiple(setup, REGISTRATION=self.state, HOME=self.home, MOUNTINFO=mountinfo, BRIDGE=entry), \
                mock.patch.dict(os.environ, SSH_CONNECTION=SOURCES[1]):
            plan = setup.add_mac(request)
            self.assertEqual(self.state.read_bytes(), original)
            self.assertTrue(plan['new_peer'])
            self.state.write_bytes(original + b' ')
            with self.assertRaisesRegex(ValueError, '已变化'):
                setup.add_mac(dict(request, action='add-mac', **plan))
            self.assertEqual(self.state.read_bytes(), original + b' ')
            self.state.write_bytes(original)
            with mock.patch('runpy.run_path', return_value={'registered_processes': lambda _: [1]}), \
                    self.assertRaisesRegex(ValueError, '活跃项目'):
                setup.add_mac(dict(request, action='add-mac', **plan))
            lock = os.open(self.control, os.O_RDONLY)
            try:
                fcntl.flock(lock, fcntl.LOCK_SH)
                with self.assertRaisesRegex(ValueError, '正在启动'):
                    setup.add_mac(dict(request, action='add-mac', **plan))
            finally:
                os.close(lock)
            self.assertEqual(self.state.read_bytes(), original)
            mountinfo.write_text('1 2 3:4 / %s/projects/old rw - fuse.sshfs x rw\n' %
                                 str(self.control).replace(' ', r'\040'))
            with self.assertRaisesRegex(ValueError, '挂载'):
                setup.add_mac(dict(request, action='add-mac', **plan))
            self.assertEqual(self.state.read_bytes(), original)
            mountinfo.write_text('1 1 0:1 / / rw - ext4 root rw\n')
            entry.write_text(source + '# changed\n')
            with self.assertRaisesRegex(ValueError, '回连入口'):
                setup.add_mac(dict(request, action='add-mac', **plan))
            self.assertEqual(self.state.read_bytes(), original)
            entry.write_text(source)
            result = setup.add_mac(dict(request, action='add-mac', **plan))
            self.assertEqual(Path(result['backup']).read_bytes(), original)
            self.assertEqual(json.loads(self.state.read_bytes()), self.data)
            second = setup.add_mac(request)
            self.assertFalse(second['new_peer'])
            self.assertIsNone(setup.add_mac(dict(request, action='add-mac', **second))['backup'])
            with self.assertRaisesRegex(ValueError, '未替换'):
                setup.add_mac(dict(request, peer=dict(request['peer'], user='unexpected')))
            with self.assertRaisesRegex(ValueError, '已有多台 Mac'):
                setup.verify_peer(source, self.data['primary'], PROJECT)
            self.assertEqual(self.settings.read_bytes(), settings)

    @unittest.skipUnless(shutil.which('rg'), 'requires real ripgrep')
    def test_parallel_wrappers_preserve_each_binding_without_client_addresses(self):
        # Use actual wrapper subprocesses, the real OpenSSH config parser and three
        # temporary projects. Replace only the network exec with a local transport.
        self.data['mac-3'], third = self.extra_device(3)
        self.state.write_text(json.dumps(self.data))
        aliases = [*ALIASES, 'mac-project-3']
        endpoint = self.home / 'local-bridge'
        code = (ROOT / 'scripts/vps/mac-project.py').read_text()
        stub = """
SSH_CONFIG = pathlib.Path(%r)
def local_ssh(_, argv):
    args = shlex.split(argv[-1])
    protocol = 'cvm-search-v3:' if args[6].startswith('exec rg ') or args[6].endswith('cat source.txt') else 'cvm-tool-v2:'
    assert args[0] == protocol + 'd' * 64 and args[3] == args[5] == %r
    os.chdir(pathlib.Path.home() / argv[-2])
    os.execvpe('/bin/bash', ['bash', '-c', args[6].replace(args[5], os.getcwd())], os.environ)
os.execv = local_ssh
""" % (str(self.config), PROJECT)
        endpoint.write_text(code.replace("if __name__ == '__main__':", stub + "\nif __name__ == '__main__':"))
        endpoint.chmod(0o700)
        tools = {}
        for name in ('mac-run', 'mac-git', 'mac-rg'):
            tools[name] = self.home / name
            src = (ROOT / 'scripts/vps' / (name + '.py')).read_text()
            tools[name].write_text(src.replace('/usr/local/bin/mac-project', str(endpoint)))
            tools[name].chmod(0o700)
        for alias in aliases:
            folder = self.home / alias
            folder.mkdir()
            subprocess.run(['git', 'init', '-q', '--template=', str(folder)], cwd=folder, check=True)
            (folder / 'source.txt').write_text(alias + '\n')
            subprocess.run(['git', 'config', '--local', 'test.machine', alias], cwd=folder, check=True)

        def run(i):
            env = dict(os.environ, **self.session(peers[i]), CVM_REQUIRE_MAC_ROUTE='1')
            mount = Path(env['MAC_PROJECT_MOUNT'])
            mount.mkdir(parents=True)
            for name, args in [('mac-run', ['cat source.txt']), ('mac-git', ['config', '--get', 'test.machine']),
                               ('mac-rg', ['--no-filename', 'mac-project', 'source.txt'])]:
                output = subprocess.check_output([str(tools[name]), *args], cwd=mount, env=env, text=True, timeout=15)
                self.assertEqual(output.strip(), aliases[i])
            subprocess.run([str(tools['mac-run']), 'printf "%s" ' + str(i) + ' > reply'], check=True,
                           cwd=mount, env=env, timeout=15)

        peers = [self.bind(i) for i in range(2)]
        with mock.patch.dict(os.environ, SSH_CONNECTION=third):
            peers.append(bridge.registration()[2])
        with ThreadPoolExecutor(max_workers=3) as workers:
            list(workers.map(run, range(3)))
        self.assertEqual([(self.home / alias / 'reply').read_text() for alias in aliases], ['0', '1', '2'])
