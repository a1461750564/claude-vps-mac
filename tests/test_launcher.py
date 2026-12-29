from contextlib import nullcontext
import json
import os
import shlex
import subprocess
import tempfile
import unittest
from unittest import mock

from helpers import Exec, ROOT, load

launcher = load('scripts/mac/claude', 'mac_launcher')
CONFIG = {'ssh_alias': 'CLAUDE-VPS', 'tailscale_host': '100.70.1.2', 'host_key_alias': 'vps.example.net'}
CWD = '/Volumes/示例盘/示例项目/demo app'


class Tty:
    def __init__(self, tty):
        self.tty = tty

    def isatty(self):
        return self.tty


class WantsMosh(unittest.TestCase):
    def test_interactive_conversations_use_mosh(self):
        for args in ([], ['-c'], ['--model', 'opus'], ['修复登录问题'], ['fix the login bug'],
                     ['--permission-mode', 'manual']):
            with self.subTest(args=args):
                self.assertTrue(launcher.wants_mosh('claude', args, True, '/opt/mosh'))

    def test_everything_else_uses_ssh(self):
        cases = [('claude', ['mcp', 'list'], True, '/m'), ('claude', ['update'], True, '/m'),
                 ('claude', ['--help'], True, '/m'), ('claude', ['-v'], True, '/m'),
                 ('claude', ['-p', 'hi'], True, '/m'), ('claude', ['--print', 'hi'], True, '/m'),
                 ('claude-ssh', [], True, '/m'), ('claude', [], False, '/m'), ('claude', [], True, None)]
        for case in cases:
            with self.subTest(case=case):
                self.assertFalse(launcher.wants_mosh(*case))

    def test_port_pool_probe(self):
        for output, full in (('0\n', False), ('3', False), ('4', True), ('7', True), ('', True), ('x', True)):
            with self.subTest(output=output):
                self.assertEqual(bool(launcher.mosh_unavailable(output)), full)

    def test_probe_distinguishes_missing_server_failed_ss_and_empty_pool(self):
        with tempfile.TemporaryDirectory() as directory:
            def probe():
                result = subprocess.run(['/bin/sh', '-c', launcher.MOSH_PROBE], env={'PATH': directory},
                                        text=True, capture_output=True, check=True, timeout=5)
                return launcher.mosh_unavailable(result.stdout)

            os.symlink('/usr/bin/wc', directory + '/wc')
            self.assertIn('mosh-server', probe())
            os.symlink('/bin/sh', directory + '/mosh-server')
            self.assertIn('无法确认', probe())
            for body, expected in [('echo partial; exit 1', '无法确认'), ('exit 0', None),
                                   ('echo partial', '无法确认'),
                                   ('for i in 1 2 3 4; do echo U 0 0 0.0.0.0:6000$i; done', '已满'),
                                   ('for i in 1 2; do echo U 0 0 0.0.0.0:6000$i; echo U 0 0 [::]:6000$i; done', None)]:
                with open(directory + '/ss', 'w') as handle:
                    handle.write('#!/bin/sh\n' + body + '\n')
                os.chmod(directory + '/ss', 0o700)
                reason = probe()
                if expected:
                    self.assertIn(expected, reason)
                else:
                    self.assertIsNone(reason)


class LoadConfig(unittest.TestCase):
    def load_with(self, data):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'launcher.json')
            with open(path, 'w') as handle:
                handle.write(data if isinstance(data, str) else json.dumps(data))
            with mock.patch.dict(os.environ, {'CLAUDE_MAC_CONFIG': path}):
                return launcher.load_config()

    def test_valid_configuration(self):
        self.assertEqual(self.load_with(CONFIG), ('CLAUDE-VPS', '100.70.1.2', 'vps.example.net'))
        self.assertTrue(launcher.load_config(CONFIG, include_mosh=True)[3])
        self.assertFalse(launcher.load_config(dict(CONFIG, mosh=False), include_mosh=True)[3])

    def test_invalid_configurations_stop_before_connecting(self):
        bad = [dict(CONFIG, tailscale_host='__VPS_TAILSCALE_IPV4__'), dict(CONFIG, tailscale_host='8.8.8.8'),
               dict(CONFIG, ssh_alias='bad alias'), dict(CONFIG, ssh_alias='-oProxyCommand=x'),
               dict(CONFIG, host_key_alias='a b'), dict(CONFIG, host_key_alias='__VPS_PUBLIC_HOSTNAME_OR_IP__'),
               dict(CONFIG, mosh='false'), {'ssh_alias': 'x'}, 'not json']
        bad += [dict(CONFIG, session_ssh_alias=value) for value in ('claude-vps', '', None, 'bad name', '-p')]
        for data in bad:
            with self.subTest(data=data), self.assertRaises(SystemExit):
                self.load_with(data)

    def test_missing_file(self):
        with mock.patch.dict(os.environ, {'CLAUDE_MAC_CONFIG': '/nonexistent/launcher.json'}):
            with self.assertRaises(SystemExit):
                launcher.load_config()


class Diagnosis(unittest.TestCase):
    def test_openssh_does_not_route_through_another_mac(self):
        for directive in ('ProxyJump other-mac', 'ProxyCommand ssh other-mac -W %h:%p'):
            with self.subTest(directive=directive), tempfile.TemporaryDirectory() as directory:
                path = os.path.join(directory, 'ssh.config')
                with open(path, 'w') as handle:
                    handle.write('Host *\n    ' + directive + '\n')
                for daily in (None, 'DAILY'):
                    result = subprocess.run(['/usr/bin/ssh', '-G', '-T', '-F', path,
                                             *launcher.ssh_options('vps.example.net', daily),
                                             '-o', 'HostName=' + CONFIG['tailscale_host'], daily or 'ADMIN'],
                                            text=True, capture_output=True, check=True, timeout=5)
                    self.assertNotIn('other-mac', result.stdout)

    def test_openssh_resolves_distinct_accounts_keys_and_control_sockets(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'ssh.config')
            templates = [(ROOT / 'examples' / name).read_text()
                         for name in ('mac-ssh.config', 'mac-session-ssh.config')]
            with open(path, 'w') as handle:
                handle.write('\n'.join(templates).replace('__VPS_PUBLIC_HOSTNAME_OR_IP__', CONFIG['host_key_alias']))
            effective = []
            for alias in ('CLAUDE-VPS', 'CLAUDE-SESSION'):
                options = launcher.ssh_options(CONFIG['host_key_alias'], alias == 'CLAUDE-SESSION')
                result = subprocess.run(['/usr/bin/ssh', '-G', '-T', '-F', path, *options,
                                         '-o', 'HostName=' + CONFIG['tailscale_host'], alias],
                                        text=True, capture_output=True, check=True, timeout=5)
                fields = dict(line.split(None, 1) for line in result.stdout.splitlines() if ' ' in line)
                self.assertEqual(fields['hostkeyalias'], CONFIG['host_key_alias'])
                self.assertIn(fields['forwardagent'], ('no', 'false'))
                self.assertIn(fields['stricthostkeychecking'], ('yes', 'true'))
                effective.append(fields)
            self.assertEqual([item['user'] for item in effective], ['root', 'claude'])
            for key in ('controlpath', 'identityfile'):
                self.assertNotEqual(effective[0][key], effective[1][key])

    def test_fresh_verification_ignores_preexisting_multiplexers(self):
        with tempfile.TemporaryDirectory() as directory:
            config = os.path.join(directory, 'ssh.config')
            with open(config, 'w') as handle:
                handle.write('Host *\n ControlMaster auto\n ControlPersist 1h\n ControlPath ~/.ssh/old-master\n')
            for daily in (None, 'daily'):
                options = launcher.ssh_options('example.invalid', daily, fresh=True)
                result = subprocess.run(['/usr/bin/ssh', '-G', '-T', '-F', config, *options, 'example.invalid'],
                                        text=True, capture_output=True, check=True, timeout=5)
                fields = dict(line.split(None, 1) for line in result.stdout.splitlines() if ' ' in line)
                self.assertIn(fields['controlmaster'], ('false', 'no'))
                self.assertIn(fields['controlpersist'], ('false', 'no', '0'))
                self.assertIn(fields.get('controlpath'), (None, 'none'))

    def test_new_account_is_checked_without_management_fallback(self):
        settings = launcher.load_config(dict(CONFIG, session_ssh_alias='DAILY'), include_mosh=True)
        with mock.patch('subprocess.run') as run:
            self.assertEqual(launcher.check_login(launcher.load_config(CONFIG, include_mosh=True))[0], 'WARN')
            run.assert_not_called()
            for code, user, level in [(0, 'root', 'FAIL'), (255, '', 'FAIL'), (0, 'claude\n', 'OK')]:
                run.return_value = subprocess.CompletedProcess([], code, user, '')
                self.assertEqual(launcher.check_login(settings)[0], level)
                self.assertIn('User=claude', run.call_args.args[0])
                self.assertEqual(run.call_args.args[0][-2], 'DAILY')
                self.assertNotIn('CLAUDE-VPS', run.call_args.args[0])
            run.side_effect = subprocess.TimeoutExpired('ssh', 20)
            self.assertEqual(launcher.check_login(settings)[0], 'FAIL')

    def test_route_reports_the_actual_interface_without_asserting_which_vpn(self):
        for interface, level in (('utun5', 'OK'), ('en1', 'WARN'), ('bridge0', 'WARN')):
            result = subprocess.CompletedProcess([], 0, '  gateway: 192.0.2.1\n  interface: ' + interface + '\n')
            with self.subTest(interface=interface), mock.patch('subprocess.run', return_value=result) as run:
                status, detail = launcher.route_status(CONFIG['tailscale_host'])
                self.assertEqual(status, level)
                self.assertIn(interface, detail)
                self.assertEqual(run.call_args[0][0], ['/sbin/route', '-n', 'get', CONFIG['tailscale_host']])

    def test_unavailable_route_diagnostic_is_only_a_warning(self):
        with mock.patch('subprocess.run', side_effect=subprocess.TimeoutExpired('route', 3)):
            self.assertEqual(launcher.route_status(CONFIG['tailscale_host'])[0], 'WARN')

    def test_only_known_direct_connect_errors_are_reported_as_network(self):
        prefix = 'ssh: connect to host 100.70.1.2 port 2222: '
        for reason in ('Operation timed out', 'Connection timed out', 'Network is unreachable', 'No route to host'):
            self.assertIn('Tailscale', launcher.ssh_failure(255, prefix + reason, '100.70.1.2'))
        for code, message in ((1, prefix + 'Operation timed out'), (255, prefix + 'Connection refused'),
                              (255, prefix + 'Operation timed out\nPermission denied'),
                              (255, 'Connection timed out during banner exchange'),
                              (255, 'ssh: connect to host 100.70.1.3 port 22: Operation timed out')):
            self.assertNotIn('Tailscale', launcher.ssh_failure(code, message, '100.70.1.2'))


class Main(unittest.TestCase):
    def launch(self, args, tty=True, probe=(0, '1\n'), mosh='/opt/homebrew/bin/mosh', name='claude', error='',
               prefer_mosh=True, daily=None):
        ready = subprocess.CompletedProcess([], probe[0], stdout=probe[1], stderr=error)
        with mock.patch('sys.platform', 'darwin'), mock.patch('sys.argv', ['/x/' + name, *args]), \
                mock.patch('sys.stdin', Tty(tty)), mock.patch('sys.stdout', Tty(tty)), \
                mock.patch('sys.stderr'), mock.patch.object(launcher, 'load_config',
                                                return_value=('CLAUDE-VPS', '100.70.1.2', 'vps', prefer_mosh, daily)), \
                mock.patch('shutil.which', return_value=mosh), mock.patch('os.getcwd', return_value=CWD), \
                mock.patch.object(launcher, 'route_status', return_value=('WARN', 'en1')) as route, \
                mock.patch('subprocess.run', return_value=ready) as run, \
                mock.patch.object(launcher, 'lease', return_value=nullcontext('a' * 64 + '.' + 'b' * 32)) as lease, \
                mock.patch('subprocess.call', side_effect=Exec) as client:
            try:
                with self.assertRaises(Exec):
                    launcher.main()
            except SystemExit:
                client.assert_not_called()
                lease.assert_not_called()
                raise
            finally:
                self.assertEqual(route.call_count, int(probe[0] != 0))
            lease.assert_called_once_with(CWD, temporary=args in (['--version'], ['-v']), window=True)
            self.assertTrue(client.call_args.kwargs['close_fds'])
        return run, client.call_args.args[0]

    def remote(self, *args):
        return ['/root/.local/bin/claude-mac', '--mac-project', CWD, '--grant', 'a' * 64 + '.' + 'b' * 32, '--', *args]

    def test_preflight_timeout_or_target_change_cannot_start_a_session(self):
        old = ('ADMIN', '100.70.1.2', 'old', False, 'DAILY')
        new = ('NEW', '100.70.1.3', 'new', False, 'DAILY2')
        with mock.patch('sys.platform', 'darwin'), mock.patch.object(launcher, 'load_config', side_effect=[old, old, new]), \
                mock.patch('subprocess.run', side_effect=[subprocess.TimeoutExpired('ssh', 20),
                                                          subprocess.CompletedProcess([], 0)]) as run, \
                mock.patch.object(launcher, 'lease', return_value=nullcontext('ticket')) as lease, \
                mock.patch('subprocess.call') as client:
            with self.assertRaisesRegex(SystemExit, '预检超时'):
                launcher.main()
            self.assertEqual(run.call_args.kwargs['timeout'], 20)
            lease.assert_not_called()
            with self.assertRaisesRegex(SystemExit, '已切换 VPS'):
                launcher.main()
            client.assert_not_called()

    def test_daily_never_switches_to_root_on_ssh_mosh_or_public_fallback(self):
        for options in ({}, {'tty': False}):
            run, launch = self.launch(['-c'], daily='DAILY', **options)
            probe = run.call_args.args[0]
            for command in (probe, launch):
                self.assertIn('DAILY', command)
                self.assertNotIn('CLAUDE-VPS', command)
                self.assertIn('User=claude', ' '.join(command))
                self.assertIn('ControlPath=~/.ssh/claude-session-%C', ' '.join(command))
                self.assertIn('BatchMode=yes', ' '.join(command))
            self.assertIn('/home/claude/.local/bin/claude-mac', ' '.join(launch))
            self.assertNotIn('/root/', ' '.join(launch))

    def test_mosh_can_be_disabled_without_losing_the_explicit_entry(self):
        self.assertEqual(self.launch([], prefer_mosh=False)[1][0], '/usr/bin/ssh')
        self.assertTrue(self.launch([], prefer_mosh=False, name='claude-mosh')[1][0].endswith('/mosh'))

    def test_interactive_session_starts_mosh_on_the_tailnet(self):
        run, argv = self.launch(['-c'])
        self.assertIn('BatchMode=no', run.call_args[0][0])
        self.assertIn('ss -Hlun', run.call_args[0][0][-1])
        self.assertIn('--port=60001:60004', argv)
        self.assertIn('HostName=100.70.1.2', argv[1])
        self.assertIn('BatchMode=yes', argv[1])  # Reuse the password-authenticated master.
        self.assertEqual(argv[argv.index('--') + 1:], ['CLAUDE-VPS', *self.remote('-c')])

    def test_non_interactive_call_uses_ssh_and_round_trips_arguments(self):
        tricky = ['-p', "it's $HOME; `x` \"q\""]
        run, argv = self.launch(tricky, tty=False)
        self.assertIn('BatchMode=yes', run.call_args[0][0])
        self.assertIn('BatchMode=yes', argv)
        self.assertIn('-T', argv)
        self.assertIn('HostName=100.70.1.2', argv)
        self.assertEqual(shlex.split(argv[-1]), self.remote(*tricky))

    def test_tailscale_failure_never_uses_public_ssh(self):
        for daily in (None, 'DAILY'):
            with self.assertRaises(SystemExit):
                self.launch([], probe=(255, ''), daily=daily,
                            error='ssh: connect to host 100.70.1.2 port 22: Operation timed out\n')

    def test_no_replay_after_key_authentication_or_ambiguous_failures(self):
        for error in ('Host key verification failed.', 'REMOTE HOST IDENTIFICATION HAS CHANGED!',
                      'Permission denied (publickey).', 'Connection reset by peer', '', 'unknown error'):
            with self.subTest(error=error), self.assertRaises(SystemExit) as raised:
                self.launch(['-p', 'write once'], probe=(255, ''), error=error)
            self.assertEqual(raised.exception.code, 255)

    def test_full_port_pool_uses_ssh(self):
        _, argv = self.launch([], probe=(0, '4\n'))
        self.assertIn('-tt', argv)

    def test_mosh_preflight_does_not_change_account_or_try_public_ssh(self):
        for output in ('missing', 'unknown', 'banner\n0', '-1'):
            run, argv = self.launch(['-c'], daily='DAILY', probe=(0, output))
            run.assert_called_once()
            self.assertEqual(argv[0], '/usr/bin/ssh')
            self.assertIn('HostName=100.70.1.2', argv)
            self.assertEqual(argv[-2], 'DAILY')

    def test_forced_ssh_name(self):
        run, argv = self.launch([], name='claude-ssh')
        self.assertEqual(run.call_args[0][0][-1], 'true')
        self.assertIn('-tt', argv)

    def test_refuses_to_run_off_the_mac(self):
        with mock.patch('sys.platform', 'linux'), self.assertRaises(SystemExit):
            launcher.main()


if __name__ == '__main__':
    unittest.main()
