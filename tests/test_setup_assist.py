"""Exercise the Mac setup entry with real SSH resolution and an isolated local installation."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from helpers import ROOT
from test_setup import CONFIG, ENV, PEER, cvm, launcher, wizard


class AutoSetup(unittest.TestCase):
    def test_remaining_member_keeps_number_after_primary_removal(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(wizard.setup_role(dict(role='member', registered=1, alias='mac-project-2',
                                                    registration_hash='a' * 64)), 'member')

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.ssh = self.home / 'ssh.config'
        self.path = self.home / 'launcher.json'
        self.ssh.write_text('''Host CLAUDE-VPS
    User root
Host CLAUDE-SESSION
    User claude
Host *
    Port 2222
    HostName 100.64.1.3
    HostKeyAlias vps.example.net
    StrictHostKeyChecking yes
    IdentityFile ~/.ssh/private-name
''')
        self.auto = dict(CONFIG, session_ssh_alias='CLAUDE-SESSION', mosh=False)
        self.actions = []
        self.install = mock.Mock(wraps=self.install_local)
        self.doctor = mock.Mock(return_value=0)
        self.registration = dict(registered=0, role='new', alias='mac-project', registration_hash=None)
        self.shared = dict(commit=None, pending=None, files={})
        self.snap = mock.Mock(return_value={'vps': 'server'})
        self.commands = []
        self.run = subprocess.run

    def ssh_command(self, args, **kwargs):
        if args[:2] == ['/bin/zsh', '-lc']:
            return subprocess.CompletedProcess(args, 0)
        self.commands.append(args)
        self.assertEqual(args[:4], ['/usr/bin/ssh', '-G', '-T', '--'])
        return self.run(args[:3] + ['-F', str(self.ssh)] + args[3:], **kwargs)

    def install_local(self, target, **kwargs):
        # Only the real Mac-side installer may write inside this temporary HOME.
        if target == 'mac':
            return cvm.apply(dict(kwargs['prepared'], dry_run=kwargs['dry_run']))
        return 0

    def transport(self, config, action, data, capture):
        self.assertEqual(config, launcher.load_config(CONFIG))
        key = data.get('action', action)
        self.actions.append(key)
        role = self.registration['role']
        if key == 'access':
            self.assertFalse(data['shared'])
            self.assertEqual(data['expected_registration'], 'a' * 64)
        if key == 'discovery':
            self.assertEqual(set(data), {'action', 'address'})
        response = {
            'discovery': self.registration,
            'inspect': dict(env=ENV, memory=6000, free=[10000, 10000], source_ip=PEER['tailscale_ip'],
                            installed=role != 'new', mosh=False, arch='aarch64', pidfd=True),
            'status': self.shared, 'environment': ENV, 'access': {'ok': True},
            'add-plan': {'new_peer': True, 'alias': 'mac-project-3', 'registration_hash': 'a' * 64},
            'add-mac': {'backup': 'backup'}, 'peer': {'new_peer': True},
            'plan': {'changed': True, 'digest': None, 'bypass': False},
            'prepare': {'version': '2.1.314', 'backup': None, 'digest': 'updated'},
            'configure': {'backup': None}, 'auth': {'logged_in': True},
        }[key]
        return subprocess.CompletedProcess([], 0, json.dumps(response), '')

    def registered(self, role):
        self.registration = dict(role=role, registered=2 if role == 'join' else 3,
                                 alias='mac-project' if role == 'primary' else 'mac-project-3',
                                 registration_hash='a' * 64)
        self.shared = dict(commit='docs', installed_at='now', matches_repository=True, pending=None,
                           files={path: '正常' for _, path, *_ in cvm.VPS_FILES})

    def execute(self, *answers, preview=False):
        self.actions.clear()
        self.commands.clear()
        self.install.reset_mock()
        self.doctor.reset_mock()
        log = io.StringIO()
        account = mock.Mock(pw_name='demo', pw_dir='/Users/demo')
        with mock.patch.dict(os.environ, HOME=str(self.home), CLAUDE_MAC_CONFIG=str(self.path)), \
                mock.patch.object(wizard, 'project_account', return_value=(account, ROOT)), \
                mock.patch.object(launcher, 'route_status', return_value=('OK', 'route')), \
                mock.patch.object(launcher, 'check_login', return_value=('OK', 'ssh')), \
                mock.patch('sys.platform', 'darwin'), mock.patch('os.getuid', return_value=501), \
                mock.patch('sys.stdin.isatty', return_value=not preview), \
                mock.patch('subprocess.run', side_effect=self.ssh_command), \
                mock.patch('builtins.input', side_effect=answers), contextlib.redirect_stdout(log), \
                contextlib.redirect_stderr(log):
            def plans():
                with mock.patch('subprocess.run', self.run):
                    return cvm.installation_plans()

            result = wizard.setup(['--auto'] + (['--dry-run'] if preview else []), ROOT, lambda: launcher,
                                  self.transport, self.install, lambda _: 'first', self.doctor, self.snap, plans)
        self.output = log.getvalue()
        self.assertNotIn('private-name', self.output)
        self.assertNotIn('a' * 64, self.output)
        return result

    def test_ssh_g_infers_new_install_and_preview_does_not_create_files(self):
        self.assertEqual(self.execute(preview=True), 0, self.output)
        self.assertEqual([args[-1] for args in self.commands], ['CLAUDE-VPS', 'CLAUDE-SESSION'])
        self.assertEqual(self.actions, ['discovery', 'inspect', 'peer', 'status', 'plan'])
        self.assertEqual(list(self.home.iterdir()), [self.ssh])
        self.assertEqual(self.execute('', '', ENV['TZ'], ENV['LANG'], '', '', '', '', '', 'setup'), 0, self.output)
        self.assertEqual(self.actions[-3:], ['prepare', 'configure', 'auth'])
        self.assertEqual(json.loads(self.path.read_text()), self.auto)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.doctor.assert_called_once()

    def test_unsafe_or_conflicting_aliases_stop_before_connection(self):
        original = self.ssh.read_text()
        for change in ('StrictHostKeyChecking no', 'StrictHostKeyChecking accept-new', 'Port 23',
                       'HostName 100.64.1.20', 'HostKeyAlias different.example', 'User root'):
            with self.subTest(option=change):
                self.ssh.write_text(original.replace('User claude', change + '\n    User claude'))
                self.assertEqual(self.execute(preview=True), 1)
                self.assertFalse(self.actions)
        self.ssh.write_text(original.replace('HostKeyAlias vps.example.net', ''))
        self.assertEqual(self.execute(preview=True), 1)
        self.assertFalse(self.actions)
        self.assertEqual(self.execute('-oBad', ''), 1)
        self.assertFalse(self.commands)
        self.assertFalse(self.path.exists())

    def test_legacy_public_template_never_connects_to_public_address(self):
        self.ssh.write_text(self.ssh.read_text().replace(CONFIG['tailscale_host'], 'example.invalid'))
        self.assertEqual(self.execute(preview=True), 1)
        self.assertFalse(self.actions)
        self.registered('join')
        self.assertEqual(self.execute('', '', CONFIG['tailscale_host'], ENV['TZ'], ENV['LANG'], 'cancel'), 1)
        self.assertIn('已取消', self.output)
        self.assertNotIn('add-mac', self.actions)
        self.assertFalse(self.path.exists())

    def test_new_requires_empty_server_even_when_peer_is_missing(self):
        for partial in (dict(commit='old'), dict(files={'script': '未接管'}), dict(pending='install old')):
            self.shared.update(partial)
            self.assertEqual(self.execute(preview=True), 1)
            self.assertIn('缺少登记', self.output)
            self.install.assert_not_called()
            self.assertNotIn('prepare', self.actions)
            self.shared.update(commit=None, pending=None, files={})

    def test_new_member_never_configures_shared_cli_or_overwrites_personal_json(self):
        self.registered('join')
        raw = json.dumps(dict(self.auto, custom='untouched'))
        self.path.write_text(raw)
        self.assertEqual(self.execute(ENV['TZ'], ENV['LANG'], 'setup'), 0, self.output)
        self.assertEqual(self.actions, ['discovery', 'inspect', 'add-plan', 'status', 'add-mac', 'auth'])
        self.assertFalse(self.commands)
        self.assertEqual(self.path.read_text(), raw)
        self.assertTrue(all(call.args[0] == 'mac' for call in self.install.call_args_list))

    def test_mismatched_registration_cannot_advance_from_discovery_to_join(self):
        self.registered('join')
        self.registration['registration_hash'] = 'b' * 64
        self.assertEqual(self.execute(preview=True), 1)
        self.assertIn('已变化', self.output)
        self.install.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_existing_members_repair_missing_entry_once_without_shared_changes(self):
        self.registered('member')
        self.assertEqual(self.execute('', '', 'setup'), 0, self.output)
        self.assertEqual(self.actions, ['discovery', 'inspect', 'environment', 'access', 'status',
                                        'environment', 'access', 'auth'])
        entry = self.home / '.local/bin/claude'
        self.assertEqual(entry.read_bytes(), (ROOT / 'scripts/mac/claude').read_bytes())
        self.registered('primary')
        self.assertEqual(self.execute(), 0, self.output)
        self.assertIn('无需重复安装', self.output)
        self.install.assert_not_called()
        self.assertEqual(self.actions, ['discovery', 'inspect', 'environment', 'access', 'status'])
        self.path.unlink()
        self.assertEqual(self.execute('', '', 'setup'), 0, self.output)
        self.install.assert_not_called()
        self.assertEqual(json.loads(self.path.read_text()), self.auto)
        entry.unlink()
        self.assertEqual(self.execute('setup'), 0, self.output)
        self.assertTrue(entry.is_file())
        self.assertTrue(all(call.args[0] == 'mac' for call in self.install.call_args_list))

    def test_existing_server_version_conflict_never_updates_one_side(self):
        self.registered('member')
        self.shared['matches_repository'] = False
        self.assertEqual(self.execute(preview=True), 1)
        self.assertIn('upgrade --dry-run', self.output)
        self.install.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_existing_registration_changed_while_confirming_aborts_local_repair(self):
        self.registered('primary')
        transport = self.transport

        def revoke(*args, **kwargs):
            response = transport(*args, **kwargs)
            if self.actions.count('access') == 2:
                return subprocess.CompletedProcess([], 1, '', '登记已变化')
            return response

        with mock.patch.object(self, 'transport', side_effect=revoke):
            self.assertEqual(self.execute('', '', 'setup'), 1)
            self.assertIn('登记已变化', self.output)
        self.assertTrue(all(call.kwargs['dry_run'] for call in self.install.call_args_list))
        self.assertFalse(self.path.exists())
        self.doctor.assert_not_called()
