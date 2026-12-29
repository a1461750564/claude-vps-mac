import contextlib
import io
import json
import os
from pathlib import Path
import pwd
import selectors
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from helpers import Exec, ROOT, load

mac_project = load('scripts/vps/mac-project.py', 'mac_project')
checks = load('scripts/cvm_checks.py', 'mac_project_checks')
PROJECT = '/Volumes/示例盘/示例项目/demo app'
ENV = dict(TZ='America/Los_Angeles', LANG='en_US.UTF-8', LC_ALL='en_US.UTF-8', LANGUAGE='en_US:en')


class Command(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.state = Path(self.directory.name, 'mac-connection.json')
        self.settings = Path(self.directory.name, 'settings.json')
        settings = mock.patch.object(mac_project, 'SETTINGS', self.settings)
        settings.start()
        self.addCleanup(settings.stop)
        clean = mock.patch.dict(os.environ, MAC_PROJECT_DIR='', MAC_PROJECT_MOUNT='', CVM_GRANT='a' * 64,
                                SSH_CONNECTION='100.64.1.2 123 100.64.1.3 22')
        clean.start()
        os.environ.pop('MAC_PROJECT_PEER', None)
        self.addCleanup(clean.stop)
        self.data = {'transport': 'tailscale', 'user': 'example', 'home': '/Users/example',
                     'tailscale_ip': '100.64.1.2'}
        self.state.write_text(json.dumps(self.data))
        config = Path(self.directory.name, 'ssh.config')
        config.write_text((ROOT / 'examples/vps-ssh.config').read_text().replace(
            '__MAC_TAILSCALE_IPV4__', self.data['tailscale_ip']).replace('__MAC_USERNAME__', self.data['user']))
        config.chmod(0o600)
        ssh = mock.patch.object(mac_project, 'SSH_CONFIG', config)
        ssh.start()
        self.addCleanup(ssh.stop)
        patcher = mock.patch.object(mac_project, 'STATE', self.state)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.directory.cleanup)

    def run_main(self, *args):
        with mock.patch('sys.argv', ['mac-project', *args]), mock.patch('os.execv', side_effect=Exec) as execv:
            with self.assertRaises(Exec):
                mac_project.main()
        return execv.call_args[0][1]

    def test_exec_round_trips_project_and_script_through_both_shells(self):
        script = "printf '%s' \"$HOME\"; echo 'a b' | cat; exit 4"
        argv = self.run_main('exec', PROJECT, script)
        self.assertEqual(argv[:2], ['/usr/bin/ssh', '-T'])
        self.assertEqual(argv[-2], 'mac-project')
        self.assertEqual(shlex.split(argv[-1]), ['cvm-tool-v2:' + 'a' * 64, 'example', '/Users/example', PROJECT,
                         mac_project.VERIFY + mac_project.GUARD, PROJECT, script])

    def test_check_reports_the_host(self):
        command = shlex.split(self.run_main('check')[-1])
        self.assertEqual(command[4], mac_project.VERIFY + mac_project.CHECK)
        self.assertEqual(command[1:4], ['example', '/Users/example', ''])
        self.assertEqual(command[5:], [mac_project.registration()[2]])

    def test_single_sftp_requires_gate_and_rechecks_identity(self):
        os.environ.update(MAC_PROJECT_DIR=PROJECT, MAC_PROJECT_PEER=mac_project.registration()[2])
        cmd = self.run_main('sftp', '-s', 'other', 'sftp')
        self.assertEqual(cmd[-2], 'mac-project')
        self.assertEqual(shlex.split(cmd[-1]), ['cvm-sftp-v2:' + 'a' * 64, 'example', '/Users/example', PROJECT])
        self.state.write_text(json.dumps(dict(self.data, home='/Users/changed')))
        with self.assertRaisesRegex(SystemExit, '挂载不匹配'):
            self.run_main('sftp')

    def test_session_check_does_not_print_the_maintenance_inventory(self):
        os.environ['MAC_PROJECT_DIR'] = PROJECT
        argv = self.run_main('check')
        self.assertIn('ForwardAgent=no', argv)
        payload = shlex.split(argv[-1])[4]
        self.assertEqual(payload[len(mac_project.VERIFY):], 'print("OK")')
        check = shlex.split(self.run_main('check', PROJECT)[-1])
        self.assertEqual(check[4], mac_project.VERIFY + mac_project.CHECK)
        self.assertEqual(check[-2:], [PROJECT, 'OK'])

    def test_project_exec_only_passes_deployed_locale_not_other_settings(self):
        os.environ.update(MAC_PROJECT_DIR=PROJECT, TZ='UTC', LC_ALL='C')
        script = "echo 'a b'; echo $LANG"
        for env in [ENV, dict(TZ='Asia/Tokyo', LANG='ja_JP.UTF-8', LC_ALL='ja_JP.UTF-8', LANGUAGE='ja_JP:ja')]:
            self.settings.write_text(json.dumps({'env': dict(env, OTHER='private-value', PATH='/vps')}))
            remote = self.run_main('exec', PROJECT, script)[-1]
            self.assertNotIn('private-value', remote)
            command = shlex.split(remote)
            self.assertEqual(command[5:], [PROJECT, script, *env.values()])
        self.assertEqual(os.environ['TZ'], 'UTC')

    def test_invalid_user_settings_never_start_a_project_command(self):
        os.environ['MAC_PROJECT_DIR'] = PROJECT
        for raw in (None, '{', '[]', '{}', '{"env":null}', json.dumps({'env': dict(ENV, TZ='../etc/localtime')}),
                    json.dumps({'env': dict(ENV, LC_ALL='C')}), json.dumps({'env': dict(ENV, LANGUAGE='other')}),
                    json.dumps({'env': dict(ENV, LANG='bad; exit 0')})):
            if raw is not None:
                self.settings.write_text(raw)
            with self.subTest(raw=raw), contextlib.redirect_stderr(io.StringIO()) as error, \
                    mock.patch.object(mac_project.os, 'execv') as ssh, \
                    mock.patch('sys.argv', ['mac-project', 'exec', PROJECT, 'true']), self.assertRaises(SystemExit):
                mac_project.main()
            ssh.assert_not_called()
            self.assertIn('settings.json', error.getvalue())
        self.run_main('check', PROJECT)

    @unittest.skipUnless(sys.platform == 'darwin', 'executes the Mac kqueue guard')
    def test_routed_child_and_deep_probe_use_vps_values_only_for_the_command(self):
        account = pwd.getpwuid(os.getuid())
        project = Path(self.directory.name, 'private project')
        project.mkdir()
        (project / 'locale.py').write_text('raise SystemExit("project module loaded")')
        (project / 'source.txt').touch()
        (project / 'outside').symlink_to(project.parent)
        startup = Path(self.directory.name, 'injected.bash')
        startup.write_text('echo unexpected-startup; exit 9')
        self.settings.write_text(json.dumps({'env': dict(ENV, PATH='/vps-only')}))
        os.environ.update(MAC_PROJECT_DIR=PROJECT, TZ='Asia/Shanghai', LC_ALL='C', LC_TIME='C',
                          SSH_CONNECTION='sample', SSH_CLIENT='sample', SSH_AUTH_SOCK='sample',
                          EXAMPLE_PRIVATE='sample', LOGNAME='sample', USER='sample', BASH_ENV=str(startup))
        original = os.environ.copy()

        def local_transport(argv, env):
            self.assertEqual(argv[0], checks.RUN)
            remote = self.run_main('exec', str(project), argv[1])[-1]
            args = shlex.split(remote)
            command = [sys.executable, '-I', '-c', args[4], *args[1:3], *args[5:]]
            # Execute the actual SSH payload locally, using the registered Mac account.
            return subprocess.check_output(command, text=True, timeout=10,
                                           cwd=project, env=dict(original, HOME=str(project / 'home'),
                                                    TMPDIR=str(project / 'tmp'), XDG_CACHE_HOME=str(project / 'cache'),
                                                    npm_config_cache=str(project / 'cache/npm'), PIP_CACHE_DIR=str(project / 'cache/pip'),
                                                    GIT_CONFIG_GLOBAL=str(project / 'gitconfig'), CVM_PROJECT_SCOPE='sample')).strip()

        with mock.patch.object(mac_project, 'registration', return_value=(account.pw_name, account.pw_dir, 'peer')), \
                mock.patch.object(checks, 'invoke', side_effect=local_transport):
            with self.assertRaisesRegex(ValueError, '项目外目录'):
                checks.check_tool_environment({}, ENV)
            self.assertEqual(local_transport([checks.RUN, 'echo "$HOME"'], {}), str(project / 'home'))
            self.assertEqual(local_transport([checks.RUN, 'printf "%s" "$USER$LOGNAME$SSH_AUTH_SOCK$EXAMPLE_PRIVATE"'], {}), '')
            self.assertEqual(local_transport([checks.RUN, 'test -z "$LC_TIME" && echo "$PATH"'], {}),
                             original['PATH'])
        self.assertEqual(os.environ, original)

    def test_registration_must_match_real_ssh_g_without_contacting_a_host(self):
        user, home, peer = mac_project.registration()
        self.assertEqual((user, home), ('example', '/Users/example'))
        self.assertRegex(peer, '^[0-9a-f]{64}$')
        for changes in ({'user': 'other'}, {'tailscale_ip': '100.64.1.3'}, {'transport': 'public'},
                        {'tailscale_ip': '192.0.2.1'}, {'home': 'relative'}):
            with self.subTest(changes=changes), self.assertRaises(SystemExit):
                self.state.write_text(json.dumps(dict(self.data, **changes)))
                mac_project.registration()

    def test_explicit_config_checked_for_both_command_and_sftp(self):
        os.environ.update(MAC_PROJECT_DIR=PROJECT, MAC_PROJECT_PEER=mac_project.registration()[2])
        for action in ('check', 'sftp'):
            argv = self.run_main(action)
            self.assertEqual(argv[argv.index('-F') + 1], str(mac_project.SSH_CONFIG))
            self.assertIn('ProxyCommand=none', argv)
        mac_project.SSH_CONFIG.chmod(0o666)
        with mock.patch('subprocess.run') as parse, self.assertRaisesRegex(SystemExit, '不可写'):
            mac_project.registration()
        parse.assert_not_called()
        mac_project.SSH_CONFIG.chmod(0o600)
        with mock.patch('os.geteuid', return_value=999999), self.assertRaisesRegex(SystemExit, '当前用户'):
            mac_project.registration()

    def test_changed_peer_fails_before_ssh_exec(self):
        with mock.patch.dict(os.environ, MAC_PROJECT_PEER='0' * 64), mock.patch('os.execv') as execute, \
                mock.patch('sys.argv', ['mac-project', 'exec', PROJECT, 'true']), self.assertRaises(SystemExit):
            mac_project.main()
        execute.assert_not_called()

    def test_wrong_remote_identity_never_runs_bash(self):
        result = subprocess.run([sys.executable, '-c', mac_project.VERIFY + mac_project.GUARD,
                                 'wrong-user', '/Users/other', self.directory.name, 'echo should-not-run'],
                                capture_output=True, text=True, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('未执行命令', result.stderr)
        self.assertEqual(result.stdout, '')

    def test_rejects_bad_usage(self):
        for args in (['exec', 'relative/path', 'ls'], ['exec', '/ok'], ['nope'], ['exec', '/a\nb', 'ls']):
            with self.subTest(args=args), mock.patch('sys.argv', ['mac-project', *args]):
                with self.assertRaises(SystemExit):
                    mac_project.main()

    def test_requires_registration(self):
        self.state.unlink()
        with mock.patch('sys.argv', ['mac-project', 'check']), self.assertRaises(SystemExit):
            mac_project.main()


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@unittest.skipUnless(sys.platform == 'darwin', 'the guard uses macOS kqueue process events')
class Guard(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

    def guard(self, script, prefix=''):
        if script.startswith('export MAC_PROJECT_DIR='):
            prefix += (ROOT / 'scripts/mac/output_filter.py').read_text() + '\n'
        return [sys.executable, '-I', '-S', '-B', '-c', prefix + mac_project.GUARD, self.directory.name, script]

    def test_verified_account_can_execute_and_check_project_settings(self):
        account = pwd.getpwuid(os.getuid())
        def invoke(body, argument):
            return subprocess.run([sys.executable, '-c', mac_project.VERIFY + body, account.pw_name,
                                   account.pw_dir, self.directory.name, argument], text=True, capture_output=True,
                                  env=dict(os.environ, HOME=self.directory.name, CVM_PROJECT_SCOPE='sample'), timeout=10)
        result = invoke(mac_project.GUARD, 'echo verified')
        self.assertEqual((result.returncode, result.stdout), (0, 'verified\n'), result.stderr)
        self.assertEqual(invoke(mac_project.CHECK, 'peer').stdout, 'peer\n')
        overview = subprocess.run([sys.executable, '-c', mac_project.VERIFY + mac_project.CHECK,
                                   account.pw_name, account.pw_dir, 'a' * 64],
                                  env=dict(os.environ, HOME=self.directory.name, CVM_PROJECT_SCOPE='sample'), capture_output=True,
                                  check=True, text=True, timeout=10)
        self.assertIn('peer: ' + 'a' * 64, overview.stdout.splitlines())
        settings = Path(self.directory.name, '.claude/settings.local.json')
        settings.parent.mkdir()
        for value in ('{"disableAllHooks":true}', '{"env":{"CLAUDE_CODE_SIMPLE":"1"}}'):
            settings.write_text(value)
            blocked = invoke(mac_project.CHECK, 'peer')
            self.assertNotEqual(blocked.returncode, 0)
            self.assertIn('禁用', blocked.stderr)
        settings.write_text('{"env":{"CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS":"0"}}')
        self.assertIn('Git 快照', invoke(mac_project.CHECK, 'peer').stderr)
        settings.write_text('{"permissions":{"additionalDirectories":["/tmp"]}}')
        self.assertIn('permissions.additionalDirectories', invoke(mac_project.CHECK, 'peer').stderr)
        settings.write_text('{"includeGitInstructions":true}')
        self.assertEqual(invoke(mac_project.CHECK, 'peer').stdout, 'peer\n')

    def wait_gone(self, pid):
        deadline = time.monotonic() + 6
        while alive(pid) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertFalse(alive(pid), 'process %d survived the guard' % pid)

    def test_exit_status_and_streams_pass_through(self):
        result = subprocess.run(self.guard('pwd; echo err >&2; exit 7'), capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 7)
        self.assertEqual(os.path.realpath(result.stdout.strip()), os.path.realpath(self.directory.name))
        self.assertEqual(result.stderr, 'err\n')

    def test_stdin_passes_through(self):
        result = subprocess.run(self.guard('cat'), input='hello\n', capture_output=True, text=True, timeout=20)
        self.assertEqual(result.stdout, 'hello\n')

    def test_native_stderr_handles_split_paths_without_rewriting_stdout(self):
        root = Path(self.directory.name).resolve() / 'Café "test"'
        root.mkdir()
        raw = str(root) + '/src/file'
        script = r"""
import os,sys,unicodedata
path = sys.argv[1]
os.write(1, path.encode() + b'\0\xff\n')
for form in ('NFC', 'NFD'):
    for byte in ('error: ' + unicodedata.normalize(form, path) + '\n').encode():
        os.write(2, bytes([byte]))
    quoted = unicodedata.normalize(form, path).encode().replace(b'"', b'\\"')
    os.write(2, b'error: ' + b''.join(b'\\%03o' % c if c >= 128 else bytes([c]) for c in quoted) + b'\n')
os.write(2,b'/Users/synthetic/dev/.ssh/config\r\n' + b'a' * 70000 + b'/Users/synthetic/tmp\n')
os.write(2,b'fatal: /Volumes/Example/src')
sys.exit(17)
"""
        command = 'exec ' + shlex.join(['env', sys.executable, '-I', '-B', '-c', script, raw])
        result = subprocess.run(self.guard(command), cwd=root, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 17)
        self.assertEqual(result.stdout, raw.encode() + b'\0\xff\n')
        self.assertEqual(result.stderr, b'error: [project]/src/file\n' * 4 +
                         b'[local]/dev/.ssh/config\r\n[diagnostic too long]\nfatal: [local]/src')

    @unittest.skipUnless(shutil.which('rg'), 'requires real ripgrep')
    def test_deep_validates_real_git_commit_and_native_diagnostics_locally(self):
        root = Path(self.directory.name).resolve() / '项目 空格'
        root.mkdir()
        mount = Path('/virtual/temporary-mount')
        git = load('scripts/vps/mac-git.py', 'probe_git')
        rg = load('scripts/vps/mac-rg.py', 'probe_rg')
        runner = load('scripts/vps/mac-run.py', 'probe_run')
        call = subprocess.run
        def transport(argv, **kw):
            if argv[0] == checks.RUN:
                cwd, script = runner.plan(str(root), str(mount), str(mount), argv[1])
            else:
                tool = git if Path(argv[0]).name == 'git' else rg
                cwd, script, _ = tool.plan(str(root), str(mount), str(mount), argv[1:], {})
            command = self.guard(script)
            command[-2] = cwd
            return call(command, cwd=root, **kw)
        env = dict(HOME=str(root), PATH=os.environ['PATH'], MAC_PROJECT_DIR=str(root))
        with mock.patch('subprocess.run', side_effect=transport):
            checks.check_git_and_rg(mount, env)
        self.assertEqual((root / 'cvm-message/sample').read_text(), 'sample')

    def test_routed_output_is_filtered_before_ssh_even_on_failure(self):
        raw = 'worker {"email":"demo@example.invalid","access_token":"synthetic","order":123456}'
        masked = 'worker {"email":"[email]","access_token":"[redacted]","order":123456}'
        emit = r"printf '%s\n' " + shlex.quote(raw)
        for command in (emit, emit + " | sed -n 1p", emit + " | awk '{print}'",
                        'echo "$(' + emit + ')"', "cat <<'END'\n" + raw + "\nEND",
                        "bash <<'END'\n" + emit + "\nEND", "for n in 1; do " + emit + "; done"):
            for status in (0, 17):
                script = 'export MAC_PROJECT_DIR="$PWD"\n{\n' + command + '\n}\n' + emit + ' >&2\nexit ' + str(status)
                with self.subTest(command=command, status=status):
                    result = subprocess.run(self.guard(script), capture_output=True, timeout=10, text=True)
                    self.assertEqual((result.returncode, result.stdout, result.stderr),
                                     (status, masked + '\n', masked + '\n'))

    def test_failed_programs_return_only_filtered_bytes_before_hooks(self):
        raw = 'worker {"email":"demo@example.invalid","access_token":"synthetic","order":123456}'
        safe = 'worker {"email":"[email]","access_token":"[redacted]","order":123456}\n'
        prelude = 'export MAC_PROJECT_DIR="$PWD"\n'
        commands = [(r"printf '%s\n' " + shlex.quote(raw) + '; false', 1, ''),
                    (shlex.join(['python3', '-I', '-c',
                                 'import sys; print(sys.argv[1]); print(sys.argv[1], file=sys.stderr); sys.exit(3)', raw]), 3, safe)]
        if shutil.which('node'):
            commands.append((shlex.join(['node', '-e',
                                         'console.log(process.argv[1]); console.error(process.argv[1]); process.exitCode=3',
                                         raw]), 3, safe))
        for command, status, err in commands:
            with self.subTest(command=command):
                result = subprocess.run(self.guard(prelude + command), capture_output=True, timeout=10, text=True)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (status, safe, err))
        command = shlex.join(['python3', '-I', '-c', 'import sys; raise RuntimeError(sys.argv[1])',
                              'test error demo@example.invalid 203.0.113.7 password: synthetic'])
        result = subprocess.run(self.guard(prelude + command), capture_output=True, timeout=10, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn('RuntimeError: test error [email] [ip] password: [redacted]', result.stderr)
        self.assertNotRegex(result.stderr, r'example\.invalid|203\.0\.113\.7|synthetic')

    def test_missing_or_broken_mac_filter_never_falls_back_to_raw(self):
        argv = self.guard('touch should-not-run')
        argv[-1] = 'export MAC_PROJECT_DIR="$PWD"\n' + argv[-1]
        result = subprocess.run(argv, capture_output=True, timeout=10, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('未执行命令', result.stderr)
        self.assertFalse(Path(self.directory.name, 'should-not-run').exists())
        argv = self.guard('export MAC_PROJECT_DIR="$PWD"\nprintf synthetic-output')
        signature = '    def feed(self, data, *, eof=False):'
        argv[5] = argv[5].replace(signature, signature + '\n        raise ValueError("synthetic-error")')
        result = subprocess.run(argv, capture_output=True, timeout=10, text=True)
        self.assertEqual((result.returncode, result.stdout), (1, ''))
        self.assertIn('脱敏失败', result.stderr)
        self.assertNotIn('synthetic', result.stderr)

    def test_failed_routed_diagnostics_filter_both_streams_without_losing_exit_status(self):
        script = """export MAC_PROJECT_DIR="$PWD"
python3 -I -c 'import os, sys
print("Authorization: Bearer stdout")
sys.stderr.write("  File " + chr(34) + "/Users/demo/src/test.py" + chr(34) + "\\n")
sys.stderr.write("    print(\\"/Users/demo\\")\\n")
sys.stderr.write("x\\n" * 80000)
sys.stderr.write("Error: request Authorization: Bearer synthetic")
sys.exit(17)'"""
        result = subprocess.run(self.guard(script), capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 17, result.stderr[:300])
        self.assertEqual(result.stdout, b'Authorization: [redacted]\n')
        self.assertEqual(result.stderr, b'  File "~/src/test.py"\n    print("/Users/demo")\n' +
                         b'x\n' * 80000 + b'Error: request Authorization: [redacted]')
        for tail in (' 2>&1 | cat', ' 2> raw.txt; cat raw.txt'):
            script = 'export MAC_PROJECT_DIR="$PWD"\npython3 -c \'import sys;sys.stderr.write("Cookie: synthetic")\''
            result = subprocess.run(self.guard(script + tail), capture_output=True, timeout=10, check=True)
            self.assertEqual((result.stdout, result.stderr), (b'Cookie: [redacted]', b''))
        self.assertEqual(Path(self.directory.name, 'raw.txt').read_bytes(), b'Cookie: synthetic')

    def test_routed_monitor_flushes_during_silence(self):
        script = """export MAC_PROJECT_DIR="$PWD"
printf 'worker {\\n'
read -r -t 8 answer || exit 9
printf 'READY\\n'
"""
        with subprocess.Popen(self.guard(script), stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(proc.stdout, selectors.EVENT_READ)
                    self.assertTrue(selector.select(4))
                    self.assertEqual(os.read(proc.stdout.fileno(), 4096), b'worker {\n')
                    self.assertIsNone(proc.poll())
            finally:
                out, err = proc.communicate(b'go\n', timeout=10)
        self.assertEqual((proc.returncode, out, err), (0, b'READY\n', b''))

    def test_guard_cleans_up_while_a_partial_error_is_buffered(self):
        script = """export MAC_PROJECT_DIR="$PWD"
python3 -c 'import os, time
os.write(2, b"Authorization: Bearer synthetic")
print(os.getpid(), flush=True)
time.sleep(20)'"""
        proc = subprocess.Popen(self.guard(script), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        pid = int(proc.stdout.readline())
        proc.stdout.close()
        _, err = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 129)
        self.assertNotIn(b'synthetic', err)
        self.wait_gone(pid)

    def test_unavailable_mac_timezone_or_locale_stops_before_running_bash(self):
        for env in (dict(ENV, TZ='Invalid/Nowhere'), dict(ENV, LANG='zz_ZZ.UTF-8', LC_ALL='zz_ZZ.UTF-8')):
            result = subprocess.run([*self.guard('echo should-not-run'), *env.values()],
                                    text=True, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn('Mac 不支持', result.stderr)
            self.assertEqual(result.stdout, '')

    def test_leftover_background_processes_are_cleaned_up(self):
        result = subprocess.run(self.guard('sleep 30 >/dev/null 2>&1 & echo $!'),
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0)
        self.wait_gone(int(result.stdout))

    def test_transient_group_probe_permission_error_is_retried(self):
        prefix = r'''
import errno, os, sys
real_killpg = os.killpg
denied_probe = False
def killpg(pgid, sig):
    global denied_probe
    if sig == 0 and not denied_probe:
        denied_probe = True
        sys.stderr.write('injected transient EPERM\n')
        raise PermissionError(errno.EPERM, 'transient zombie-only group')
    return real_killpg(pgid, sig)
os.killpg = killpg
'''
        result = subprocess.run(self.guard('sleep 30 >/dev/null 2>&1 & echo $!', prefix),
                                capture_output=True, text=True, timeout=20)
        self.wait_gone(int(result.stdout))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, 'injected transient EPERM\n')

    def test_persistent_group_permission_error_is_reported(self):
        prefix = r'''
import errno, os
def killpg(pgid, sig):
    raise PermissionError(errno.EPERM, 'persistent group permission failure')
os.killpg = killpg
'''
        result = subprocess.run(self.guard('true', prefix), capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 1)
        self.assertIn('PermissionError', result.stderr)
        self.assertIn('persistent group permission failure', result.stderr)

    def test_closed_channel_ends_the_whole_group(self):
        process = subprocess.Popen(self.guard('sleep 30 & echo $!; wait'), stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, text=True)
        pid = int(process.stdout.readline())
        process.stdout.close()  # What an interrupted SSH channel looks like to the guard.
        self.assertEqual(process.wait(timeout=10), 129)
        self.wait_gone(pid)

    def test_failed_registration_stops_new_work_and_cleans_an_existing_child(self):
        prefix = """
import select, subprocess, sys
real = select.kqueue
class Fault:
    def __init__(self):
        self.queue = real()
    def control(self, changes, *args):
        if changes and changes[0].filter == select.%s:
            if changes[0].filter == select.KQ_FILTER_PROC:
                print(changes[0].ident, flush=True)
            raise OSError('injected registration error')
        return self.queue.control(changes, *args)
select.kqueue = Fault
"""
        for event in ('KQ_FILTER_WRITE', 'KQ_FILTER_PROC'):
            result = subprocess.run(self.guard('sleep 20', prefix % event), capture_output=True, text=True, timeout=8)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('断线监听失败', result.stderr)
            if event == 'KQ_FILTER_PROC':
                self.wait_gone(int(result.stdout))
            else:
                self.assertFalse(result.stdout)

    def test_signal_during_spawn_waits_for_child_pid_before_cleanup(self):
        prefix = """
import os, signal, subprocess
spawn = subprocess.Popen
def interrupted_spawn(*args, **kwargs):
    process = spawn(*args, **kwargs)
    print(process.pid, flush=True)
    os.kill(os.getpid(), signal.SIGTERM)
    return process
subprocess.Popen = interrupted_spawn
"""
        result = subprocess.run(self.guard('sleep 20', prefix), capture_output=True, text=True, timeout=8)
        self.assertEqual(result.returncode, 128 + signal.SIGTERM, result.stderr)
        self.wait_gone(int(result.stdout))

    def test_termination_ends_the_whole_group(self):
        process = subprocess.Popen(self.guard('sleep 30 & echo $!; wait'), stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, text=True)
        pid = int(process.stdout.readline())
        process.send_signal(signal.SIGTERM)
        self.assertEqual(process.wait(timeout=10), 128 + signal.SIGTERM)
        process.stdout.close()
        self.wait_gone(pid)

    def test_missing_directory_is_reported(self):
        result = subprocess.run([sys.executable, '-c', mac_project.GUARD, '/nonexistent/dir', 'true'],
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 1)
        self.assertIn('cannot enter', result.stderr)
        self.assertIn('/nonexistent/dir', result.stderr)
        routed = subprocess.run(result.args + ['UTC', 'en_US.UTF-8', 'en_US.UTF-8', 'en_US:en'],
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(routed.returncode, 1)
        self.assertIn('cannot enter', routed.stderr)
        self.assertNotIn('/nonexistent/dir', routed.stderr)


if __name__ == '__main__':
    unittest.main()
