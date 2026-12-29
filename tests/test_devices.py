"""Local device lifecycle with real file locks, saved snapshots and effective SSH settings."""
import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from helpers import ROOT, load

setup = load('scripts/setup_vps.py', 'setup_devices_server')
bridge = load('scripts/vps/mac-project.py', 'bridge_devices')
launcher = load('scripts/vps/claude-mac.py', 'launcher_devices')
mac = load('scripts/mac/claude', 'mac_device_entry')
cvm = load('scripts/cvm', 'cvm_devices_test')
ui = load('scripts/cvm_devices.py', 'cvm_devices_ui')
gate = load('scripts/mac/project_gate.py', 'gate_devices')


class LocalFiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.output = io.StringIO()
        self.start(contextlib.redirect_stdout(self.output))

    def start(self, patch):
        if hasattr(patch, 'start'):
            result = patch.start()
            self.addCleanup(patch.stop)
        else:
            result = patch.__enter__()
            self.addCleanup(patch.__exit__, None, None, None)
        return result


class Enrollment(LocalFiles):
    def setUp(self):
        super().setUp()
        self.entry = self.home / '.local/bin/claude-mac'
        self.entry.parent.mkdir(parents=True)
        shutil.copyfile(ROOT / 'scripts/vps/claude-mac.py', self.entry)
        self.registration = self.home / 'state/mac-connection.json'
        self.registration.parent.mkdir()
        self.table = self.home / 'mountinfo'
        self.table.write_text('1 1 0:1 / / rw - ext4 root rw\n')
        self.start(mock.patch.multiple(setup, HOME=self.home, REGISTRATION=self.registration,
                                       MOUNTINFO=self.table, BRIDGE=ROOT / 'scripts/vps/mac-project.py'))
        self.peers = {i: dict(transport='tailscale', tailscale_ip='100.64.0.%d' % i,
                              user='private', home='/Users/private') for i in (1, 2, 3, 12)}
        self.source = self.peers[2]['tailscale_ip']
        self.start(mock.patch.object(setup, 'as_claude', side_effect=lambda _: self.source))
        self.start(mock.patch.dict(os.environ, clear=True, PATH=os.environ['PATH']))
        self.api = dict(vars(cvm), launcher_config=lambda: ('ADMIN', '100.64.1.1', 'example'),
                        require_clean=lambda _: 'revision', query=self.query)

    def query(self, config, action, data):
        self.assertEqual(action, 'setup')
        return setup.remote(dict(data))

    def seed(self, *slots):
        self.registration.write_text(json.dumps(setup.registration_for({i: self.peers[i] for i in slots})))
        return self.registration.read_bytes()

    def test_discovery_and_identity_verification_never_adopt_changed_records(self):
        self.assertEqual(setup.discovery(self.source)['role'], 'new')
        self.seed(1)
        self.assertEqual(setup.discovery(self.source)['alias'], 'mac-project-2')
        self.assertEqual(setup.discovery(self.source)['role'], 'join')
        self.seed(1, 2)
        discovered = setup.discovery(self.source)
        self.assertEqual(discovered['role'], 'member')
        self.assertNotIn(self.source, str(discovered))
        action = dict(action='access', address='x', shared=False, peer=self.peers[2].copy(),
                      bridge='', project='sample', expected_registration=discovered['registration_hash'])
        with mock.patch.object(setup, 'check_access') as check:
            self.assertTrue(setup.remote(action)['ok'])
            self.source = self.peers[1]['tailscale_ip']
            with self.assertRaisesRegex(ValueError, '已变化'):
                setup.remote(action)
            self.source = self.peers[2]['tailscale_ip']
            self.seed(1, 2, 3)
            with self.assertRaisesRegex(ValueError, '已变化'):
                setup.remote(action)
            check.assert_called_once()

    def test_remove_preview_confirmation_readback_and_unchanged_ssh_alias(self):
        old = self.seed(1, 2, 12)
        self.assertEqual(ui.manage(['devices'], self.api), 0)
        self.assertIn('mac-project-12', self.output.getvalue())
        self.assertNotIn('private', self.output.getvalue())
        self.assertNotIn('100.64', self.output.getvalue())
        self.assertEqual(ui.manage(['devices', 'remove', '1', '--dry-run'], self.api), 0)
        self.assertEqual(self.registration.read_bytes(), old)
        self.assertEqual(list(self.registration.parent.iterdir()), [self.registration])
        with mock.patch.object(ui, 'confirm') as prompt:
            self.assertEqual(ui.manage(['devices', 'remove', '1'], self.api), 0)
            prompt.assert_called_once()
            self.assertEqual(next(self.registration.parent.glob('*.cvm-backup-*')).read_bytes(), old)
            self.assertEqual(ui.manage(['devices', 'remove', '12'], self.api), 0)
        self.assertEqual(setup.discovery(self.source)['alias'], 'mac-project-2')
        data = json.loads(self.registration.read_bytes())
        self.assertEqual(bridge.devices_for(data), {'b-': self.peers[2]})
        with mock.patch.dict(os.environ, SSH_CONNECTION=self.source + ' 55555 100.64.1.1 22'):
            self.assertEqual(bridge.select_mac(data, None)[0], 'b-')
        with mock.patch.dict(os.environ, SSH_CONNECTION='100.64.0.1 55555 100.64.1.1 22'), self.assertRaises(ValueError):
            bridge.select_mac(data, None)
        self.assertEqual(setup.discovery('100.64.0.3')['alias'], 'mac-project-3')
        with mock.patch.object(setup, 'check_access', return_value='m3-' + 'a' * 64):
            plan = setup.add_mac(dict(peer=self.peers[3], project='x', bridge='', action='add-plan'))
            self.assertEqual(plan['alias'], 'mac-project-3')

    def test_retiring_middle_device_does_not_reassign_history_or_consent(self):
        self.seed(1, 2, 3)
        self.source = self.peers[1]['tailscale_ip']
        with mock.patch.object(ui, 'confirm'):
            ui.devices(self.api, 2, False)
        devices = bridge.devices_for(json.loads(self.registration.read_bytes()))
        self.assertEqual(devices, {'a-': self.peers[1], 'm3-': self.peers[3]})
        self.assertEqual(setup.discovery('100.64.0.4')['alias'], 'mac-project-4')
        peer = 'm3-' + 'a' * 64
        project = '/demo/repo'
        with mock.patch.object(bridge, 'STATE', self.registration), mock.patch.dict(
                os.environ, MAC_PROJECT_DIR=project,
                MAC_PROJECT_MOUNT=str(launcher.project_mount(self.registration.parent, project.encode(), peer))):
            self.assertEqual(bridge.select_mac(json.loads(self.registration.read_bytes()),
                                                launcher.project_binding(project.encode(), peer))[0], 'm3-')

    def test_removal_checks_all_windows_mounts_and_changes_during_confirmation(self):
        old = self.seed(1, 2, 3)
        with self.assertRaisesRegex(ValueError, '另一台'):
            ui.devices(self.api, 2, True)
        with mock.patch.object(ui, 'confirm', side_effect=lambda _: self.seed(1, 2, 3, 12)), \
                self.assertRaisesRegex(ValueError, '已变化'):
            ui.devices(self.api, 1, False)
        self.assertIn(12, setup.device_map(self.registration.read_bytes()))
        self.registration.write_bytes(old)
        fd = os.open(self.registration.parent, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH)
            with self.assertRaisesRegex(ValueError, '启动'):
                ui.devices(self.api, 1, True)
        finally:
            os.close(fd)
        with mock.patch('runpy.run_path', return_value={'registered_processes': lambda c: {c: [1]}}), \
                self.assertRaisesRegex(ValueError, '活跃项目'):
            ui.devices(self.api, 1, True)
        self.table.write_text('1 1 0:1 / %s/projects/x rw - fuse.sshfs x rw\n' % self.registration.parent)
        with self.assertRaisesRegex(ValueError, '挂载'):
            ui.devices(self.api, 1, True)
        self.assertEqual(self.registration.read_bytes(), old)
        self.assertEqual(list(self.registration.parent.iterdir()), [self.registration])

    def test_unknown_duplicate_or_ambiguous_registration_never_becomes_first_install(self):
        for raw in ('{}', '{"primary":{}}', '{"slots":{}}', '{"slots":{"01":{}}}', '{"slots":{},"slots":{}}',
                    json.dumps({'primary': self.peers[1], 'secondary': self.peers[1]}),
                    json.dumps(dict(self.peers[1], slots={'1': self.peers[1]}))):
            self.registration.write_text(raw)
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                setup.discovery(self.source)
            self.assertEqual(self.registration.read_text(), raw)


class Switch(LocalFiles):
    def setUp(self):
        super().setUp()
        self.old = dict(ssh_alias='OLD', session_ssh_alias='OLD-DAILY', tailscale_host='100.64.1.1',
                        host_key_alias='old.example', mosh=False, local_only='preserve')
        self.new = dict(ssh_alias='NEXT', session_ssh_alias='NEXT-DAILY', tailscale_host='100.64.1.2',
                        host_key_alias='new.example', mosh=True, extra='not imported')
        self.current = self.home / 'launcher.json'
        self.target = self.home / 'target.json'
        self.raw = json.dumps(self.old, indent=4).encode()
        self.current.write_bytes(self.raw)
        self.target.write_text(json.dumps(self.new))
        self.start(mock.patch.dict(os.environ, CLAUDE_MAC_CONFIG=str(self.current)))
        self.state = self.home / 'leases'
        self.state.mkdir(mode=0o700)
        self.active = dict(vars(gate), STATE=self.state)
        original = ui.runpy.run_path
        self.start(mock.patch('runpy.run_path', side_effect=lambda p: self.active if p.endswith('project_gate.py')
                              else original(p)))
        self.api = dict(vars(cvm), launcher_module=lambda: mac, require_clean=lambda _: 'test')
        self.verify = self.start(mock.patch.object(ui, 'verify_target', return_value='verified'))
        self.confirm = self.start(mock.patch.object(ui, 'confirm'))

    def test_atomic_switch_retains_preferences_backup_and_switch_back(self):
        self.assertEqual(ui.manage(['switch-vps', str(self.target), '--dry-run'], self.api), 0)
        self.assertEqual(self.current.read_bytes(), self.raw)
        self.confirm.assert_not_called()
        self.assertEqual(ui.manage(['switch-vps', str(self.target)], self.api), 0)
        self.assertEqual(self.verify.call_count, 3)
        updated = json.loads(self.current.read_bytes())
        self.assertEqual(updated['local_only'], 'preserve')
        self.assertFalse(updated['mosh'])
        self.assertNotIn('extra', updated)
        self.assertEqual(updated['ssh_alias'], 'NEXT')
        backup, = self.home.glob('*.cvm-backup-*')
        self.assertEqual(backup.read_bytes(), self.raw)
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        self.assertEqual(ui.switch_vps(self.api, backup, False), 0)
        self.assertEqual(json.loads(self.current.read_bytes()), self.old)

    def test_changed_input_or_target_never_commits(self):
        self.confirm.side_effect = lambda _: self.target.write_text(json.dumps(self.new) + ' ')
        with self.assertRaisesRegex(ValueError, '已变化'):
            ui.switch_vps(self.api, self.target, False)
        self.confirm.side_effect = None
        self.verify.side_effect = ['v1', 'v2']
        with self.assertRaisesRegex(ValueError, '已变化'):
            ui.switch_vps(self.api, self.target, False)
        self.assertEqual(self.current.read_bytes(), self.raw)
        self.assertFalse(list(self.home.glob('*.cvm-backup-*')))

    def test_live_lease_opened_during_confirmation_prevents_switch(self):
        with (self.state / 'sample.lease').open('wb') as stream:
            stream.write(b'{"window":"sample"}')
            stream.flush()
            self.confirm.side_effect = lambda _: fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            with self.assertRaisesRegex(ValueError, '仍有本机授权'):
                ui.switch_vps(self.api, self.target, False)
        self.assertEqual(self.current.read_bytes(), self.raw)

    def test_symlink_duplicate_keys_writable_or_wrong_target_rejected(self):
        self.target.write_text('{"ssh_alias":1,"ssh_alias":2}')
        with self.assertRaisesRegex(ValueError, '重复'):
            ui.switch_vps(self.api, self.target, True)
        self.target.unlink()
        self.target.symlink_to(self.current)
        with self.assertRaises(OSError):
            ui.switch_vps(self.api, self.target, True)
        self.target.unlink()
        self.target.write_bytes(self.raw)
        with self.assertRaisesRegex(ValueError, '另一台'):
            ui.switch_vps(self.api, self.target, True)
        self.target.chmod(0o666)
        with self.assertRaisesRegex(ValueError, '不可写'):
            ui.switch_vps(self.api, self.target, True)
        self.verify.assert_not_called()

    def test_real_target_checks_stop_on_wrong_scope_or_unmatched_installation(self):
        config = mac.load_config(self.new, include_mosh=True)
        status = dict(matches_repository=True, installed_at='test', commit='commit', files={'x': '正常'}, pending=None)
        connection = dict(mac=True, peer='peer', cli='version', routing='Bash|Monitor', sessions=[], mounts={'total': 0})
        auth = {'logged_in': True}
        def query(settings, action, data, *, fresh):
            self.assertTrue(fresh)
            self.assertEqual(settings, config[:3])
            if action == 'setup':
                self.assertEqual(data['action'], 'target-login')
                return auth
            if action == 'status':
                return status
            return dict({"scope": cvm.digest(os.fsencode(data["project"]))}, **connection)
        plan = {'files': [{'path': 'x'}]}
        self.api.update(installation_plans=lambda: dict(mac=plan, vps=plan), project_account=lambda: True,
                        file_manager=lambda: {'status': lambda _: status}, query=query,
                        verified_environment=lambda *a, **k: ({}, True))
        self.verify.side_effect = self.real_check
        helper = dict(infer_launcher=lambda *a: self.new,
                      current_installation=load('scripts/cvm_setup.py', 'switch_setup').current_installation)
        with mock.patch('runpy.run_path', return_value=helper), mock.patch.object(
                mac, 'check_login', return_value=('OK', '')) as login:
            self.assertEqual(self.verify(self.api, mac, config)[0], 'peer')
            login.assert_called_once_with(config, fresh=True)
            auth['logged_in'] = False
            with self.assertRaisesRegex(ValueError, '尚未登录'):
                self.verify(self.api, mac, config)
            connection['scope'] = 'mismatch'
            with self.assertRaisesRegex(ValueError, '回连授权'):
                self.verify(self.api, mac, config)
            status['matches_repository'] = False
            with self.assertRaisesRegex(ValueError, '安装未完成'):
                self.verify(self.api, mac, config)

    real_check = staticmethod(ui.verify_target)
