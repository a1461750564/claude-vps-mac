import contextlib
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import pwd
import re
import selectors
import signal
import shlex
import shutil
import struct
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

from helpers import ROOT, load

gate = load('scripts/mac/project_gate.py', 'project_gate')
bridge = load('scripts/vps/mac-project.py', 'gate_bridge')
launcher = load('scripts/vps/claude-mac.py', 'gate_launcher')
checks = load('scripts/cvm_checks.py', 'gate_checks')
mac_rg = load('scripts/vps/mac-rg.py', 'gate_rg')
mac_git = load('scripts/vps/mac-git.py', 'gate_git')
mac_run = load('scripts/vps/mac-run.py', 'gate_run')
hook = load('scripts/vps/route-bash-hook.py', 'gate_hook')


class Gate(unittest.TestCase):
    def test_preflight_requires_matching_protected_mac_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            entry = Path(tmp) / 'project_gate.py'
            entry.write_bytes(Path(gate.__file__).read_bytes())
            policy = entry.with_name('output_filter.py')
            original = Path(gate.__file__).with_name(policy.name)
            stat_result = mock.Mock(st_uid=0, st_mode=0o100644)
            policy_stat = mock.Mock(st_uid=0, st_mode=0o100644)
            with mock.patch.object(gate, 'ENTRY', entry), mock.patch.object(
                    Path, 'lstat', autospec=True, side_effect=lambda p: policy_stat if p == policy else stat_result):
                with self.assertRaises(FileNotFoundError):
                    gate.preflight()
                policy.write_bytes(b'old')
                with self.assertRaisesRegex(ValueError, '入口版本'):
                    gate.preflight()
                policy.write_bytes(original.read_bytes())
                self.assertEqual(gate.preflight().pw_uid, os.getuid())
                for uid, mode in ((123, 0o100644), (0, 0o100664), (0, 0o120755)):
                    policy_stat.st_uid, policy_stat.st_mode = uid, mode
                    with self.subTest(uid=uid, mode=mode):
                        with self.assertRaisesRegex(ValueError, 'root'):
                            gate.preflight()

    def test_tool_discovery_only_follows_recognized_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            folder = home / '.local/bin'
            folder.mkdir(parents=True)

            def executable(path, sample=b'\xcf\xfa\xed\xfe'):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(sample)
                path.chmod(0o755)
                return path

            binary = executable(folder / 'local-cli')
            (folder / 'alias').symlink_to(binary)
            (folder / 'cycle').symlink_to('cycle')
            (folder / 'broken').symlink_to('missing')
            (folder / 'external').symlink_to(executable(home / 'Documents/tool'))
            (folder / 'secret').symlink_to(executable(home / '.ssh/private'))
            (folder / 'claude-ssh').symlink_to(binary)
            (folder / 'cvm-probe-tool').symlink_to(binary)
            executable(folder / 'my-helper', b'#!/bin/bash\nprivate=sample')
            executable(folder / 'writable').chmod(0o777)
            os.link(home / 'Documents/tool', folder / 'hardlink')
            for name in ('.bun/bin', '.cargo/bin', 'go/bin'):
                user_tool = executable(home / name / 'custom')
                self.assertEqual(gate.discover_tools(home)['custom'][0], user_tool)
                user_tool.unlink()
            for prefix in ('.nvm/versions/node/v20.1.0', '.local/share/fnm/node-versions/v22.2.1/installation'):
                node = executable(home / prefix / 'bin/node')
                npm = executable(home / prefix / 'lib/node_modules/npm/bin/npm-cli.js', b'#!/usr/bin/env node\n')
                (npm.parent.parent / 'package.json').write_text('{}')
                (node.parent / 'npm').symlink_to(npm)
                with mock.patch.dict(os.environ, PATH=str(home / 'Documents') + ':' + str(node.parent)):
                    tools = gate.discover_tools(home)
                self.assertEqual(set(tools), {'local-cli', 'alias', 'node', 'npm'})
                self.assertEqual(tools['npm'][1], {'package': [npm.parent.parent]})
                self.assertEqual(tools['local-cli'][1], {'metadata': [binary]})
                self.assertEqual(tools['alias'][0], binary)
            folder.chmod(0o777)
            with mock.patch.dict(os.environ, PATH=str(folder)):
                self.assertEqual(gate.discover_tools(home), {})

    def test_envkit_selects_only_the_configured_distribution(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(gate, 'BASE_PATH', '/usr/bin:/bin'):
            root = Path(tmp).resolve()
            home, data = root / 'login', root / 'tools and services'
            marker = home / 'Library/Application Support/envkit.datadir'
            marker.parent.mkdir(parents=True)
            marker.write_text(str(data))
            prefix = data / 'services/nodejs/24.1.0'
            package = prefix / 'lib/node_modules/npm'
            (package / 'bin').mkdir(parents=True)
            (package / 'package.json').write_text('{}')
            folder = prefix / 'bin'
            folder.mkdir()
            for name in ('node', 'extra'):
                (folder / name).write_bytes(b'\xcf\xfa\xed\xfe')
                (folder / name).chmod(0o755)
            for name in ('npm', 'npx'):
                program = package / 'bin' / (name + '-cli.js')
                program.write_text('#!/usr/bin/env node\n')
                program.chmod(0o755)
                (folder / name).symlink_to(program)
            config = data / 'config.toml'
            config.write_text('[services.nodejs]\nbinary = "' + str(folder / 'node') + '"\n[other]\nbinary = "ignore"')
            project = root / 'project'
            tools = gate.discover_tools(home, project)
            self.assertEqual(set(tools), {'node', 'npm', 'npx'})
            self.assertEqual(tools['node'][1], {'metadata': [folder / 'node']})
            self.assertEqual(tools['npx'][1], {'package': [package]})
            for overlap in (data, home, prefix, package):
                self.assertEqual(gate.discover_tools(home, overlap), {})
            with mock.patch.object(gate, 'BASE_PATH', str(folder)):
                self.assertEqual(gate.discover_tools(home, project), {})
            config.chmod(0o666)
            self.assertEqual(gate.discover_tools(home, project), {})
            config.chmod(0o600)
            (folder / 'npm').unlink()
            (folder / 'npm').symlink_to(folder / 'extra')
            self.assertEqual(gate.discover_tools(home, project), {})

    def test_tool_directory_never_overwrites_other_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            (work / 'tools').symlink_to(work)
            with self.assertRaises(ValueError):
                gate.prepare_tools(work, {})
            (work / 'tools').unlink()
            (work / 'tools').mkdir()
            existing = work / 'tools/other'
            existing.write_text('keep')
            with self.assertRaises(ValueError):
                gate.prepare_tools(work, {})
            self.assertEqual(existing.read_text(), 'keep')

    def test_user_tool_installations_cannot_be_the_writable_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            with mock.patch.object(gate, 'HOME', home):
                for name in (*gate.USER_BINS, *gate.PY_TOOLS, *gate.NODE_VERSIONS,
                             '.local/share/uv/python', '.local/lib/node_modules'):
                    tool = home / name / 'example'
                    tool.mkdir(parents=True, exist_ok=True)
                    with self.assertRaises(ValueError):
                        gate.approved_root(tool, home / 'state/grants')

    def test_private_filenames_agree_across_standalone_scripts(self):
        protected = set(mac_rg.PRIVATE_GLOB[2:-1].split(','))
        profile = re.search(r'#"([^"]+)"', gate.FILES)[1]
        public = {'.env.template', '.env.example', 'id_rsa.pub', 'src.py', 'app.env', '.env.local.local'}
        for name in protected | public:
            self.assertEqual(bool(re.search(profile, '/project/sub/' + name)), name in protected, name)
            self.assertEqual(bool(re.fullmatch(hook.PRIVATE_FILE, name)), name in protected, name)

    def test_unavailable_or_ineffective_sandbox_never_grants(self):
        for cause in (FileNotFoundError(), mock.Mock(returncode=1, stderr=b'failure')):
            with tempfile.TemporaryDirectory() as tmp, mock.patch('subprocess.run', side_effect=[cause]), \
                    mock.patch.object(gate, 'volume_uuid', return_value='a' * 32):
                state = Path(tmp) / 'state'
                with self.assertRaises((ValueError, OSError)), gate.grant(ROOT, state):
                    self.fail('sandbox failure was ignored')
                self.assertFalse(state.exists())

    def test_workspace_survives_mount_number_change_but_not_replacement(self):
        state = Path('/example/grants')
        with mock.patch.object(gate, 'volume_uuid', return_value='a' * 32) as volume:
            first = gate.workspace(['/project', 1, 10], state)
            self.assertRegex(first.name, r'^v2-[0-9a-f]{64}$')
            self.assertEqual(gate.workspace(['/project', 2, 10], state), first)
            self.assertNotEqual(gate.workspace(['/project', 1, 11], state), first)
            self.assertNotEqual(gate.workspace(['/another', 1, 10], state), first)
            volume.return_value = 'b' * 32
            self.assertNotEqual(gate.workspace(['/project', 1, 10], state), first)

    def test_private_directory_rejects_other_owners_links_and_replaced_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / 'dir'
            folder.mkdir()
            folder.chmod(0o755)
            link = folder.with_name('link')
            link.symlink_to(folder)
            with self.assertRaises(ValueError):
                gate.private_directory(link)
            with mock.patch('os.getuid', return_value=os.getuid() + 1), self.assertRaises(ValueError):
                gate.private_directory(folder)
            self.assertEqual(folder.stat().st_mode & 0o777, 0o755)
            other = Path(tmp) / 'other'
            other.mkdir()
            other.chmod(0o755)
            with mock.patch('os.open', return_value=os.open(other, os.O_RDONLY | os.O_DIRECTORY)), \
                    self.assertRaises(ValueError):
                gate.private_directory(folder)
            self.assertEqual(other.stat().st_mode & 0o777, 0o755)
            gate.private_directory(folder)
            self.assertEqual(folder.stat().st_mode & 0o777, 0o700)

    @mock.patch.object(gate, 'volume_uuid', return_value='a' * 32)
    def test_workspace_inventory_is_local_read_only_and_shows_project_status(self, volume):
        cvm = load('scripts/cvm', 'workspace_cvm')
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp).resolve() / 'grants'
            self.assertEqual(gate.old_workspaces(state), [])
            self.assertFalse(state.exists())
            state.mkdir(mode=0o700)
            projects = state.parent / 'projects'
            projects.mkdir(mode=0o700)
            project = state.parent / '项目 A'
            project.mkdir()
            key = gate.identity(project)
            work = gate.workspace(key, state)
            gate.prepare_workspace(work, '[user]\n')
            gate.write_private(work / 'project', str(project))
            os.utime(work / 'project', (1700000000, 1700000000))
            (work / 'cache/keep').write_bytes(os.urandom(8192))
            (work / 'tmp').chmod(0o755)
            unknown = projects / ('v2-' + 'c' * 64)
            unknown.mkdir()
            (projects / ('a' * 64)).mkdir()
            (projects / ('v2-' + 'b' * 64)).symlink_to(work)
            rows = {row[0]: row[1:] for row in gate.old_workspaces(state)}
            self.assertEqual(set(rows), {work, unknown})
            self.assertEqual(rows[unknown][-1], '未记录')
            self.assertEqual(rows[work][:2], (str(project), 1700000000))
            self.assertGreaterEqual(rows[work][2], 8)
            self.assertEqual(rows[work][-1], '存在')
            stale = state / 'stale.lease'
            stale.write_text('stale')
            with (state / 'active.lease').open('w') as held:
                fcntl.flock(held, fcntl.LOCK_EX)
                json.dump({'root': key, 'workspace': work.name}, held)
                held.flush()
                with mock.patch('runpy.run_path', return_value={'old_workspaces': lambda: gate.old_workspaces(state)}), \
                        mock.patch.object(cvm, 'vps', side_effect=AssertionError('unexpected remote call')), \
                        contextlib.redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(cvm.main(['list-old-workspaces']), 0)
                    with self.assertRaises(SystemExit):
                        cvm.main(['list-old-workspaces', '--delete'])
                for value in ('使用中', str(project), str(work), 'KiB', '最后使用 2023-', '路径未记录'):
                    self.assertIn(value, output.getvalue())
            project.rename(state.parent / 'moved')
            self.assertIn('原项目已不存在', [row[-1] for row in gate.old_workspaces(state)])
            project.mkdir()
            self.assertIn('原项目已被替换', [row[-1] for row in gate.old_workspaces(state)])
            (unknown / 'project').symlink_to(work / 'project')
            self.assertIn((None, None, '无法核实'), [(row[1], row[2], row[-1]) for row in gate.old_workspaces(state)])
            self.assertEqual((work / 'tmp').stat().st_mode & 0o777, 0o755)
            self.assertEqual((work / 'project').stat().st_mtime, 1700000000)
            self.assertEqual((work / 'cache/keep').stat().st_size, 8192)
            self.assertEqual(stale.read_text(), 'stale')
            projects.chmod(0o755)
            with self.assertRaises(ValueError):
                gate.old_workspaces(state)
            self.assertEqual(projects.stat().st_mode & 0o777, 0o755)

    def test_missing_volume_is_not_reported_as_a_deleted_project(self):
        with mock.patch.object(gate, 'identity', side_effect=FileNotFoundError()), \
                mock.patch('os.path.ismount', return_value=False):
            status = gate.project_status(Path('/Volumes/Offline/project'), None, None)
            self.assertIn('卷未挂载', status)

    def test_broad_roots_do_not_get_authorized(self):
        for root in ('/', '/Volumes', '/Users', '/Users/demo', '/Volumes/Disk', 'relative'):
            with self.assertRaises((ValueError, OSError)):
                gate.approved_root(root)

    def test_protocol_limits_directories_for_both_transports(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "项目 'a'"
            root.mkdir()
            outside = root.with_name(root.name + '-other')
            outside.mkdir()
            (root / 'link').symlink_to(outside)
            (root / 'src').mkdir()
            account = mock.Mock(pw_name='dev', pw_dir='/Users/dev')
            for action in ('cvm-tool-v2', 'cvm-sftp-v2'):
                def request(path):
                    args = [action, 'dev', '/Users/dev', str(path)]
                    if action == 'cvm-tool-v2':
                        args.extend(['pass', str(path), 'true'])
                    return gate.plan(args, account, root, outside)
                self.assertEqual(request(root / 'src')[0], '/usr/bin/sandbox-exec')
                for path in (outside, root / '..', root / 'link', '/', 'src'):
                    with self.subTest(action=action, path=path), self.assertRaises(ValueError):
                        request(path)
            for original in ('', 'id', '/usr/libexec/sftp-server', 'cvm-sftp-v2 dev /Users/dev /',
                             'cvm-tool-v2 other /Users/dev / pass arg'):
                with self.assertRaises(ValueError):
                    gate.plan(shlex.split(original), account, root, outside)


@unittest.skipUnless(sys.platform == 'darwin' and os.environ.get('CVM_TEST_SANDBOX') == '1',
                     'requires a macOS process allowed to enter a new sandbox')
class MacProfile(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(temp.cleanup)
        self.outer = Path(temp.name).resolve()
        self.root = self.outer / "项目 'test'"
        self.root.mkdir()
        self.other = self.outer / 'outside'
        self.other.write_text('outside')
        (self.root / 'link').symlink_to(self.other)
        self.state = self.outer / 'grants'
        self.account = pwd.getpwuid(os.getuid())
        self.login = self.outer / 'login'
        self.login.mkdir()
        self.config = self.login / '.gitconfig'
        self.config.write_text('[user]\n name = "Example User"\n email = dev@example.invalid\n'
                               '[credential]\n helper = private-test-helper\n[core]\n hooksPath = /not-inherited\n')
        env = mock.patch.dict(os.environ, HOME=str(self.login), XDG_CONFIG_HOME=str(self.login / '.config'))
        env.start()
        self.addCleanup(env.stop)
        self.work = gate.workspace(gate.identity(self.root), self.state)
        self.env = gate.environment(self.root, self.work)
        # Normal fixtures should never discover the developer's own tools.
        home = mock.patch.object(gate, 'HOME', self.login)
        home.start()
        self.addCleanup(home.stop)

    def helper(self, code, *args):
        program = ('import os,runpy,sys\nfrom pathlib import Path\n'
                   'gate = runpy.run_path(sys.argv[1])\nstate = Path(sys.argv[2])\n'
                   'gate["grant"].__globals__["HOME"] = Path.home()\n' + code)
        proc = subprocess.Popen([sys.executable, '-I', '-B', '-c', program, gate.__file__, self.state, *args],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        def cleanup():
            if proc.poll() is None:
                proc.kill()
            proc.communicate(timeout=6)
        self.addCleanup(cleanup)
        return proc

    def window(self, root):
        # Run the actual launcher with a local client and no SSH at all.
        proc = self.helper("""
import os, shlex, subprocess
from unittest import mock
os.chdir(sys.argv[3])
launcher = runpy.run_path(sys.argv[4])
original = subprocess.run
def probe(argv, **kwargs):
    if argv[0] == '/usr/bin/ssh':
        return subprocess.CompletedProcess(argv, 0, '', '')
    return original(argv, **kwargs)
def client(argv, **kwargs):
    remote = shlex.split(argv[-1])
    print(remote[remote.index('--grant') + 1], flush=True)
    sys.stdin.read()
    return 0
launcher['main'].__globals__.update(lease=lambda path, **opts: gate['grant'](path, state, **opts),
    load_config=lambda **_: ('example', '100.64.1.2', 'server', False, None))
with mock.patch.object(subprocess, 'run', probe), mock.patch.object(subprocess, 'call', client):
    sys.argv = ['claude']
    sys.exit(launcher['main']())
""", root, ROOT / 'scripts/mac/claude')
        token = proc.stdout.readline().decode().strip()
        if not token:
            self.fail(proc.communicate(timeout=5)[1])
        return proc, token

    def channel(self, token, root, program=None):
        action = 'cvm-sftp-v2' if program is None else 'cvm-tool-v2'
        args = [action + ':' + token, self.account.pw_name, self.account.pw_dir, str(root)]
        if program is not None:
            args += [program, str(root)]
        return self.helper('sys.exit(gate["serve"](sys.argv[3], state))', shlex.join(args))

    def sftp(self, proc, packet):
        proc.stdin.write(struct.pack('>I', len(packet)) + packet)
        proc.stdin.flush()
        with selectors.DefaultSelector() as ready:
            ready.register(proc.stdout, selectors.EVENT_READ)
            self.assertTrue(ready.select(5), 'no SFTP response')
        header = proc.stdout.read(4)
        if not header:
            self.fail(proc.communicate(timeout=5)[1])
        return proc.stdout.read(struct.unpack('>I', header)[0])

    def stat_packet(self, proc, path):
        return self.sftp(proc, struct.pack('>BII', 17, 1, len(os.fsencode(path))) + os.fsencode(path))[0]

    def test_real_sandbox_rejects_broken_profile_or_missing_parent_restriction(self):
        for profile, rules in (('SFTP', '(invalid-rule)'), ('TOOLS', gate.TOOLS + '\n(allow file-read*)')):
            with self.subTest(profile=profile), mock.patch.object(gate, profile, rules), \
                    self.assertRaisesRegex(ValueError, '沙箱自检失败'), gate.grant(self.root, self.state):
                self.fail('invalid policy granted project access')
            self.assertFalse(self.state.exists())

    def test_sandboxed_sftp_exposes_link_text_for_sshfs_containment_probe(self):
        # SSHFS needs to receive the target string before it can reject it.
        (self.root / 'source.txt').write_text('test')
        (self.root / 'links').mkdir()
        links = {'relative': 'source.txt', 'links/parent': '../source.txt', 'outside': str(self.outer)}
        for name, target in links.items():
            (self.root / name).symlink_to(target)
        window, token = self.window(self.root)
        server = self.channel(token.partition('.')[0], self.root)
        self.assertEqual(self.sftp(server, struct.pack('>BI', 1, 3))[0], 2)
        for name, target in links.items():
            path = os.fsencode(self.root / name)
            reply = self.sftp(server, struct.pack('>BII', 19, 1, len(path)) + path)  # SSH_FXP_READLINK
            self.assertEqual(reply[0], 104, name)
            size = struct.unpack('>I', reply[9:13])[0]
            self.assertEqual(reply[13:13 + size], os.fsencode(target))
        server.communicate(timeout=5)
        window.communicate(timeout=5)

    def test_live_windows_share_only_until_last_exit_then_reject_old_tools_and_sftp(self):
        first, token = self.window(self.root)
        second, same = self.window(self.root)
        self.assertNotEqual(same, token)
        self.assertEqual(same.split('.')[0], token.split('.')[0])
        server = self.channel(token.partition('.')[0], self.root)
        self.assertEqual(self.sftp(server, struct.pack('>BI', 1, 3))[0], 2)
        first.kill()
        first.wait(timeout=3)
        self.assertEqual(self.stat_packet(server, self.root), 105)
        self.assertEqual(self.channel(same, self.root, 'print("ok")').communicate(timeout=5)[0], b'ok\n')
        with self.assertRaises(ValueError):
            gate.authorized(token, self.state)
        running = self.channel(same, self.root, 'import time; print("go", flush=True); time.sleep(60)')
        self.assertEqual(running.stdout.readline(), b'go\n')
        second.kill()
        second.wait(timeout=3)
        with self.assertRaises(ValueError):
            gate.authorized(token, self.state)
        third, fresh = self.window(self.root)
        self.assertNotEqual(fresh.partition('.')[0], token.partition('.')[0])
        self.assertNotEqual(server.wait(timeout=4), 0)
        self.assertNotEqual(running.wait(timeout=4), 0)
        for code in (None, 'print("bad")'):
            rejected = self.channel(token.partition('.')[0] if code is None else launcher.tool_ticket(token), self.root, code)
            self.assertEqual(rejected.communicate(timeout=5)[0], b'')
            self.assertNotEqual(rejected.returncode, 0)
        new = self.channel(fresh.partition('.')[0], self.root)
        self.assertEqual(self.sftp(new, struct.pack('>BI', 1, 3))[0], 2)
        self.assertEqual(self.stat_packet(new, self.root), 105)
        third.communicate(timeout=5)
        self.assertNotEqual(new.wait(timeout=4), 0)

    def test_window_receipts_reconnect_and_revoke_only_the_dead_window(self):
        first, ticket = self.window(self.root)
        second, sibling = self.window(self.root)
        key = hashlib.sha256(ticket.encode()).hexdigest()

        def watch():
            remote = ['cvm-watch-v1:' + key, self.account.pw_name, self.account.pw_dir]
            return self.helper('sys.exit(gate["serve"](sys.argv[3], state))', shlex.join(remote))

        def connected():
            channel = watch()
            with selectors.DefaultSelector() as ready:
                ready.register(channel.stdout, selectors.EVENT_READ)
                self.assertTrue(ready.select(5))
            self.assertEqual(channel.stdout.readline(), ('live ' + key + '\n').encode())
            return channel

        # Dropping the receipt transport must not revoke the Mac lease.
        self.assertEqual(connected().communicate(timeout=5), (b'', b''))
        monitor = connected()
        self.assertEqual(gate.authorized(ticket, self.state), self.root)
        tool = launcher.tool_ticket(ticket)
        self.assertEqual(gate.authorized(tool, self.state), self.root)
        for candidate in (tool, tool.partition('.')[0], tool[2:].partition('.')[0]):
            with self.assertRaises(ValueError):
                gate.authorization(candidate, self.state, sftp=True)
        first.kill()
        first.wait(timeout=4)
        for receipt in (monitor, watch()):
            self.assertEqual(receipt.wait(timeout=5), 0)
            self.assertEqual(receipt.communicate(), (('closed ' + key + '\n').encode(), b''))
        for stale in (ticket, ticket.partition('.')[0], tool):
            rejected = self.channel(stale, self.root, 'print("bad")')
            self.assertFalse(rejected.communicate(timeout=5)[0])
            self.assertNotEqual(rejected.returncode, 0)
        rejected = self.channel(ticket, self.root)
        self.assertFalse(rejected.communicate(timeout=5)[0])
        self.assertNotEqual(rejected.returncode, 0)
        write = self.channel(launcher.tool_ticket(sibling), self.root, 'open("sample","w").write("ok")')
        write.communicate(timeout=5)
        self.assertEqual((self.root / 'sample').read_text(), 'ok')
        server = self.channel(sibling.partition('.')[0], self.root)
        self.assertEqual(self.sftp(server, struct.pack('>BI', 1, 3))[0], 2)
        self.assertEqual(self.stat_packet(server, self.root / 'sample'), 105)
        second.communicate(timeout=4)
        self.assertNotEqual(server.wait(timeout=4), 0)

    def test_all_channels_lost_reopen_latest_and_revoke_during_outage(self):
        # Real gate, tools, watcher and SFTP. A pipe EOF replaces the network.
        # Drop a write acknowledgement before consuming it. Reconcile by
        # reopening the file, never by issuing a second append.
        first, ticket = self.window(self.root)
        second, sibling = self.window(self.root)
        shared = ticket.partition('.')[0]
        self.assertEqual(sibling.partition('.')[0], shared)
        path = self.root / 'sample'
        path.write_bytes(b'old')

        def monitor(token, state='live'):
            key = hashlib.sha256(token.encode()).hexdigest()
            remote = ['cvm-watch-v1:' + key, self.account.pw_name, self.account.pw_dir]
            proc = self.helper('sys.exit(gate["serve"](sys.argv[3], state))', shlex.join(remote))
            with selectors.DefaultSelector() as ready:
                ready.register(proc.stdout, selectors.EVENT_READ)
                self.assertTrue(ready.select(5))
            self.assertEqual(proc.stdout.readline(), (state + ' ' + key + '\n').encode())
            return proc

        def disconnect(proc):
            proc.communicate(timeout=5)
            self.assertEqual(proc.returncode, 0)

        def field(data):
            return struct.pack('>I', len(data)) + data

        def connect(token, flags):
            proc = self.channel(token, self.root)
            self.assertEqual(self.sftp(proc, struct.pack('>BI', 1, 3))[0], 2)
            request = struct.pack('>BI', 3, 1) + field(os.fsencode(path)) + struct.pack('>II', flags, 0)
            reply = self.sftp(proc, request)
            self.assertEqual(reply[:5], struct.pack('>BI', 102, 1))
            return proc, reply[5:]

        def reopen(token, expected):
            proc, handle = connect(token, 1)
            read = struct.pack('>BI', 5, 2) + handle + struct.pack('>QI', 0, 256)
            self.assertEqual(self.sftp(proc, read), struct.pack('>BI', 103, 2) + field(expected))
            disconnect(proc)

        watch = monitor(ticket)
        command = self.start_routed(launcher.tool_ticket(sibling), 'echo started; exec sleep 30')
        with selectors.DefaultSelector() as ready:
            ready.register(command.stdout, selectors.EVENT_READ)
            self.assertTrue(ready.select(5))
        self.assertEqual(command.stdout.readline(), b'started\n')
        original, handle = connect(shared, 2 | 4)  # WRITE | APPEND
        write = struct.pack('>BI', 6, 2) + handle + struct.pack('>Q', 0) + field(b'-once')
        original.stdin.write(field(write))
        original.stdin.flush()
        with selectors.DefaultSelector() as ready:
            ready.register(original.stdout, selectors.EVENT_READ)
            self.assertTrue(ready.select(5))
        original.stdout.close()
        command.stdout.close()
        disconnect(watch)
        disconnect(original)
        self.assertEqual(command.wait(timeout=7), 129)
        self.assertEqual(path.read_bytes(), b'old-once')
        first.kill()
        first.wait(timeout=5)
        disconnect(monitor(ticket, 'closed'))
        disconnect(monitor(sibling))
        reopen(shared, b'old-once')

        # Another editor saves via rename while the transport is down.
        stale, handle = connect(shared, 2)
        replacement = self.root / 'save'
        replacement.write_bytes(b'new-once')
        replacement.replace(path)
        # Even a successful stale-handle ACK need not affect the current path.
        write = struct.pack('>BI', 6, 3) + handle + struct.pack('>Q', 0) + field(b'no-longer-current')
        self.assertEqual(self.sftp(stale, write)[:9], struct.pack('>BII', 101, 3, 0))
        disconnect(stale)
        reopen(shared, b'new-once')
        self.assertEqual(self.routed(launcher.tool_ticket(sibling), 'cat sample'), b'new-once')
        self.assertEqual(path.read_bytes(), b'new-once')
        second.kill()
        second.wait(timeout=5)
        fresh_window, fresh = self.window(self.root)
        disconnect(monitor(sibling, 'closed'))
        for token, program in ((shared, None), (launcher.tool_ticket(sibling), 'open("sample","w")')):
            rejected = self.channel(token, self.root, program)
            self.assertFalse(rejected.communicate(timeout=5)[0])
            self.assertNotEqual(rejected.returncode, 0)
        reopen(fresh.partition('.')[0], b'new-once')
        fresh_window.communicate(timeout=5)

    def test_real_window_loss_notifies_vps_waiter_without_touching_sibling(self):
        # Use real leases, kqueue, a dedicated control pipe and an actual
        # disposable target. Replace only SSH and Linux's pidfd on macOS.
        first, ticket = self.window(self.root)
        second, sibling = self.window(self.root)
        key = hashlib.sha256(ticket.encode()).hexdigest()
        startup, client = socket.socketpair()
        reader, writer = os.pipe()
        popen = subprocess.Popen
        remote = ['cvm-watch-v1:' + key, self.account.pw_name, self.account.pw_dir]

        def bridge(argv, **kwargs):
            self.assertEqual(argv[1:], ['watch', 'peer', key])
            return popen([sys.executable, '-I', '-B', '-c',
                          'import runpy,sys; from pathlib import Path; '
                          'runpy.run_path(sys.argv[1])["serve"](sys.argv[2],Path(sys.argv[3]))',
                          gate.__file__, shlex.join(remote), self.state], **kwargs)

        with startup, client, os.fdopen(reader, 'rb'), os.fdopen(writer, 'wb') as hold, \
                popen(['/bin/sleep', '10'], pass_fds=(writer,)) as target:
            hold.close()
            try:
                def close_window(receipt):
                    self.assertEqual(receipt, b'1')
                    client.sendall(b'M')
                    first.kill()
                    first.wait(timeout=4)

                def send(fd, sig):
                    self.assertEqual(fd, reader)
                    target.send_signal(sig)

                monitor = mock.Mock()
                monitor.sendall.side_effect = close_window
                monitor.fileno.return_value = startup.fileno()
                with mock.patch('subprocess.Popen', side_effect=bridge), \
                        mock.patch.object(signal, 'pidfd_send_signal', create=True, side_effect=send):
                    launcher.follow_window(reader, 'peer', key, 'source', monitor)
                self.assertEqual(target.wait(timeout=3), -signal.SIGTERM)
                self.assertEqual(gate.authorized(launcher.tool_ticket(sibling), self.state), self.root)
            finally:
                if target.poll() is None:
                    target.kill()
                second.communicate(timeout=5)

    def test_revocation_stops_a_real_guard_and_background_command(self):
        window, token = self.window(self.root)
        second, sibling = self.window(self.root)
        argv = ['cvm-tool-v2:' + launcher.tool_ticket(token), self.account.pw_name, self.account.pw_dir, str(self.root),
                bridge.VERIFY + bridge.GUARD, str(self.root), 'sleep 60 & echo $!; wait',
                'UTC', 'en_US.UTF-8', 'en_US.UTF-8', 'en_US:en']
        proc = self.helper('sys.exit(gate["serve"](sys.argv[3], state))', shlex.join(argv))
        pid = int(proc.stdout.readline())
        window.kill()
        window.wait(timeout=4)
        self.assertNotEqual(proc.wait(timeout=7), 0)
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        self.assertEqual(gate.authorized(sibling, self.state), self.root)
        second.communicate(timeout=4)

    def test_shared_mount_reuses_live_sftp_and_replaces_killed_generation(self):
        # Only the Linux kernel's mount table and mount commands are simulated.
        # Each mount opens an actual sandboxed SFTP server with the supplied grant.
        peer = 'a' * 64
        session = launcher.project_mount(self.outer, os.fsencode(self.root), peer)
        table, servers, events = {}, [], []

        def transport(argv, **kwargs):
            if argv[0] == '/usr/bin/sshfs':
                env = kwargs['env']
                self.assertEqual(env['MAC_PROJECT_DIR'], str(self.root))
                options = argv[-1].split(',')
                self.assertIn('ssh_command=/usr/local/bin/mac-project sftp', options)
                self.assertIn('contain_symlinks', options)
                table[session] = ('fuse.sshfs', options[0].split('=', 1)[1])
                servers.append(self.channel(env['CVM_GRANT'], self.root))
                self.assertEqual(self.sftp(servers[-1], struct.pack('>BI', 1, 3))[0], 2)
                events.append('mount')
            elif argv[0] == '/usr/local/bin/mac-project':
                self.assertEqual(argv[1:], ['check', str(self.root)])
                self.assertEqual(gate.authorized(os.environ['CVM_GRANT'], self.state), self.root)
                events.append('verified')
            else:
                self.assertEqual(argv, ['/usr/bin/fusermount3', '-uz', str(session)])
                table.pop(session)
                events.append('detach')
            return subprocess.CompletedProcess(argv, 0, peer, '')

        def probe(path):
            self.assertEqual(path, session)
            self.assertEqual(self.stat_packet(servers[-1], self.root), 105)

        def mount(token):
            with mock.patch.dict(os.environ, CVM_GRANT=token), mock.patch('os.chdir'), \
                    mock.patch.object(launcher, 'mounts', return_value=table), \
                    mock.patch.object(launcher, 'needs_mount_upgrade', return_value=False), \
                    mock.patch.object(launcher, 'probe_mount', side_effect=probe), \
                    mock.patch('subprocess.run', side_effect=transport):
                launcher.mount_project(str(self.root), session, peer)

        first, token = self.window(self.root)
        mount(token)
        second, same = self.window(self.root)
        mount(same)
        first.communicate(timeout=5)
        probe(session)
        self.assertEqual(events, ['mount'])
        second.kill()
        second.wait(timeout=4)
        third, fresh = self.window(self.root)
        mount(fresh)
        self.assertEqual(events, ['mount', 'verified', 'detach', 'mount'])
        self.assertNotEqual(servers[0].wait(timeout=4), 0)
        probe(session)
        third.communicate(timeout=5)
        self.assertNotEqual(servers[1].wait(timeout=4), 0)

    def test_simultaneous_projects_cannot_read_each_other_with_commands_or_sftp(self):
        peer = self.outer / 'B'
        peer.mkdir()
        roots = [self.root, peer]
        windows = [self.window(root) for root in roots]
        self.assertNotEqual(windows[0][1], windows[1][1])
        for root in roots:
            (root / 'data').write_text('only here')
        for (_, token), root, other in zip(windows, roots, reversed(roots)):
            (root / 'peer').symlink_to(other)
            script = ('from pathlib import Path\nassert Path("data").read_text() == "only here"\n'
                      'for p in ("peer/data", %r, %r):\n'
                      '    for mode in ("rb", "r+b"):\n'
                      '        try: Path(p).open(mode).close()\n'
                      '        except PermissionError: continue\n'
                      '        raise RuntimeError("cross-project open")\n'
                      'print("blocked")' % (str(other / 'data'), str(next(self.state.glob("*.lease")))))
            proc = self.channel(token, root, script)
            out, err = proc.communicate(timeout=6)
            self.assertEqual(out, b'blocked\n', err)
            for code in (None, 'print("bad")'):
                foreign = self.channel(token.partition('.')[0] if code is None else launcher.tool_ticket(token), other, code)
                self.assertEqual(foreign.communicate(timeout=6)[0], b'')
                self.assertNotEqual(foreign.returncode, 0)
            server = self.channel(token.partition('.')[0], root)
            self.assertEqual(self.sftp(server, struct.pack('>BI', 1, 3))[0], 2)
            self.assertEqual(self.stat_packet(server, root / 'data'), 105)
            for path in (other / 'data', root / 'peer/data'):
                self.assertEqual(self.stat_packet(server, path), 101)
                name = os.fsencode(path)
                for flags in (1, 2):  # SSH_FXP_OPEN, read or write without truncation
                    reply = self.sftp(server, struct.pack('>BII', 3, 2, len(name)) + name +
                                      struct.pack('>II', flags, 0))
                    self.assertEqual(reply[0], 101)
                    self.assertNotEqual(reply[5:9], bytes(4))
            server.communicate(timeout=5)
        for window, _ in windows:
            window.communicate(timeout=5)

    def test_old_record_cannot_grant_access_after_restart_or_directory_replacement(self):
        with gate.grant(self.root, self.state) as token:
            stale = next(self.state.glob('*.lease')).read_bytes()
            self.root.rename(self.outer / 'archived')
            self.root.mkdir()
            with self.assertRaises(ValueError):
                gate.authorized(token, self.state)
        # Model restored disk state without any surviving kernel locks.
        (self.state / 'restored.lease').write_bytes(stale)
        with self.assertRaises(ValueError):
            gate.authorized(token, self.state)
        with gate.grant(self.root, self.state) as fresh:
            self.assertNotEqual(fresh, token)
            with self.assertRaises(ValueError):
                gate.authorized(token, self.state)

    def test_checkout_window_and_temporary_management_grant_can_coexist(self):
        cvm = load('scripts/cvm', 'doctor_sample')
        with gate.grant(self.root, self.state, window=True) as live:
            with mock.patch.object(cvm, 'ROOT', self.root), cvm.check_directory() as sample:
                with gate.grant(sample, self.state, temporary=True) as probe:
                    self.assertEqual(gate.authorized(probe, self.state), Path(sample))
                    self.assertEqual(gate.authorized(live, self.state), self.root)
                    self.assertFalse(Path(sample).is_relative_to(self.root))
            self.assertFalse(Path(sample).exists())
            self.assertEqual(gate.authorized(live, self.state), self.root)

    def test_nested_projects_cannot_silently_expand_the_scope(self):
        nested = self.root / 'subproject'
        nested.mkdir()
        for a, b in ((self.root, nested), (nested, self.root)):
            with gate.grant(a, self.state) as token:
                with self.assertRaisesRegex(ValueError, '重叠'), gate.grant(b, self.state):
                    self.fail('overlap')
                self.assertEqual(gate.authorized(token, self.state), a)

    def test_live_pre_upgrade_lease_requires_reopening_the_project(self):
        legacy = {'root': gate.identity(self.root), 'token': 'a' * 64, 'workspace': self.work.name}
        with mock.patch.object(gate, 'live_records', return_value=[legacy]), \
                self.assertRaisesRegex(ValueError, '旧版会话'), gate.grant(self.root, self.state):
            self.fail('incompatible lease reused')
        self.assertFalse((self.work / 'tools').exists())

    def test_network_without_host_ipc(self):
        # Use real sockets in an allowed directory. No access to actual Docker,
        # ssh-agent, GUI applications or outside hosts.
        for name in ('docker.sock', 'agent.sock', 'mDNSResponder'):
            listener = socket.socket(socket.AF_UNIX)
            self.addCleanup(listener.close)
            listener.bind(str(self.root / name))
            listener.listen()
        script = """
import ctypes, os, socket, subprocess
assert not os.getenv('SSH_AUTH_SOCK')
assert socket.getaddrinfo('localhost', 443)
with socket.socket() as tcp:
    tcp.bind(('127.0.0.1', 0))
    tcp.listen()
    with socket.create_connection(tcp.getsockname(), timeout=2) as client, tcp.accept()[0] as conn:
        client.sendall(b'hello')
        assert conn.recv(5) == b'hello'
for name in ('docker.sock', 'agent.sock', 'mDNSResponder'):
    with socket.socket(socket.AF_UNIX) as client:
        try: client.connect(name)
        except PermissionError: continue
        raise RuntimeError(name)
for argv in (['/usr/bin/open', '-h'], ['/usr/bin/osascript', '-e', 'return 1']):
    try: subprocess.run(argv, capture_output=True)
    except PermissionError: continue
    raise RuntimeError(argv)
check = ctypes.CDLL('/usr/lib/system/libsystem_sandbox.dylib').sandbox_check
check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
assert check(os.getpid(), b'appleevent-send', 0) == 1
assert check(os.getpid(), b'mach-lookup', 2, b'com.apple.locationd.registration') == 1
print('ok')
"""
        with gate.grant(self.root, self.state) as token:
            proc = self.channel(token, self.root, script)
            out, err = proc.communicate(timeout=8)
            self.assertEqual(out, b'ok\n', err)

    @unittest.skipUnless(os.environ.get('CVM_TEST_PUBLIC_NETWORK') == '1', 'requires public DNS and HTTPS')
    def test_public_network_in_real_sandbox(self):
        self.node_fixture()
        (self.root / 'package.json').write_text('{"name":"test-app","private":true}')
        with gate.grant(self.root, self.state) as token:
            for hostname in ('registry.npmjs.org', 'pypi.org', 'github.com'):
                with self.subTest(hostname=hostname):
                    self.routed(token, """python3 -I -c 'import socket, sys
assert socket.getaddrinfo(sys.argv[1], 443, type=socket.SOCK_STREAM)' """ + hostname)
            with self.subTest(tool='npm'):
                self.routed(token, """
npm install --registry=https://registry.npmjs.org --fetch-retries=1 --fetch-timeout=15000 \\
  --ignore-scripts --no-audit --no-fund --save-exact is-number@7.0.0
test "$(node -p "require('./node_modules/is-number/package.json').version")" = 7.0.0
""", timeout=60)
            with self.subTest(tool='pip'):
                self.routed(token, """
python3 -m venv .venv
.venv/bin/python -m pip install --index-url https://pypi.org/simple --disable-pip-version-check \\
  --no-input --timeout 15 --retries 1 --no-deps --only-binary=:all: six==1.17.0
.venv/bin/python -I -c 'from importlib.metadata import version; assert version("six") == "1.17.0"'
""", timeout=75)
            with self.subTest(tool='git'):
                output = self.routed(token, """
GIT_TERMINAL_PROMPT=0 git -c credential.helper= ls-remote --exit-code https://github.com/octocat/Hello-World.git HEAD
""")
                self.assertRegex(output.strip(), rb'^[0-9a-f]{40}\tHEAD$')

    def run_gate(self, action, *args, data=b''):
        gate.prepare_workspace(self.work, gate.git_identity(self.root))
        original = shlex.join([action, self.account.pw_name, self.account.pw_dir, str(self.root), *args])
        argv = gate.plan(shlex.split(original), self.account, self.root, self.work)
        result = subprocess.run(argv, cwd=self.root, capture_output=True, env=self.env, input=data, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_actual_guard_shell_git_rg_and_subprocesses(self):
        script = '''
set -e
printf ok > sample
rg --no-config ok sample
git init --quiet --template=
git rev-parse --is-inside-work-tree
git status --short >/dev/null
test "$(git config --get safe.directory)" = "$PWD"
test "$(git config --get user.useConfigOnly)" = true
if cat ../outside || cat link || (echo overwrite > link) || (echo create > ../new); then exit 5; fi
python3 -I -c 'import os
try: os.listdir("..")
except PermissionError: print("blocked")
else: raise SystemExit(6)'
'''
        args = ['UTC', 'en_US.UTF-8', 'en_US.UTF-8', 'en_US:en']
        output = self.run_gate('cvm-tool-v2', bridge.VERIFY + bridge.GUARD, str(self.root), script, *args)
        self.assertEqual(output, b'ok\ntrue\nblocked\n')
        self.assertEqual(self.other.read_text(), 'outside')
        self.assertFalse((self.outer / 'new').exists())
        self.assertEqual(self.run_gate('cvm-tool-v2', bridge.VERIFY + bridge.CHECK,
                                       str(self.root), 'ok'), b'ok\n')

    def test_actual_project_development(self):
        script = """
set -e
mkdir src
printf 'example' >src/test.txt
git init --quiet --template=
git add src/test.txt
git -c user.name=Example -c user.email=test@example.invalid commit -qm sample
git show HEAD:src/test.txt
if command -v node >/dev/null; then
    node -e 'require("fs").writeFileSync("src/result", "ok")'
    test "$(cat src/result)" = ok
fi
"""
        args = ['UTC', 'en_US.UTF-8', 'en_US.UTF-8', 'en_US:en']
        output = self.run_gate('cvm-tool-v2', bridge.VERIFY + bridge.GUARD, str(self.root), script, *args)
        self.assertEqual(output, b'example')

    def start_routed(self, token, script):
        argv = ['cvm-tool-v2:' + token, self.account.pw_name, self.account.pw_dir, str(self.root),
                bridge.VERIFY + bridge.GUARD, str(self.root),
                mac_run.plan(str(self.root), '/mount', '/mount', 'set -e\n' + script)[1],
                'UTC', 'en_US.UTF-8', 'en_US.UTF-8', 'en_US:en']
        return self.helper('sys.exit(gate["serve"](sys.argv[3], state))', shlex.join(argv))

    def routed(self, token, script, *, timeout=45):
        proc = self.start_routed(token, script)
        out, err = proc.communicate(timeout=timeout)
        self.assertEqual(proc.returncode, 0, (out, err))
        return out

    def node_fixture(self):
        """Use a disposable EnvKit layout when brew is not linked."""
        if all(shutil.which(name, path=gate.BASE_PATH) for name in ('node', 'npm', 'npx')):
            return
        # No host PATH, install, personal config or additional sandbox grants.
        node, npm, npx = (shutil.which(name) for name in ('node', 'npm', 'npx'))
        self.assertTrue(node and npm and npx, '运行离线测试需要在测试进程的 PATH 提供 Node、npm 和 npx。')
        package = Path(npm).resolve().parent.parent
        self.assertEqual(package.name, 'npm')
        self.assertEqual(json.loads((package / 'package.json').read_text())['name'], 'npm')
        self.assertEqual(Path(npx).resolve().parent, Path(npm).resolve().parent)
        data = self.outer / 'EnvKit sample'
        prefix = data / 'services/nodejs/24.0.0'
        tools = prefix / 'bin'
        tools.mkdir(parents=True)
        marker = self.login / 'Library/Application Support/envkit.datadir'
        marker.parent.mkdir(parents=True)
        marker.write_text(str(data))
        (data / 'config.toml').write_text('[services.nodejs]\nbinary = "' + str(tools / 'node') + '"\n')
        shutil.copyfile(node, tools / 'node')
        (tools / 'node').chmod(0o755)
        dest = prefix / 'lib/node_modules/npm'
        shutil.copytree(package, dest, symlinks=True, ignore=shutil.ignore_patterns('.npmrc', '.env*', '.git'))
        for name, entry in (('npm', npm), ('npx', npx)):
            (tools / name).symlink_to(dest / Path(entry).resolve().relative_to(package))

    def test_actual_npm_install_and_npx(self):
        self.node_fixture()
        package = self.root / 'fixture'
        package.mkdir()
        (package / 'package.json').write_text(json.dumps(dict(name='cvm-example', version='1.0.0',
                                                               bin={'cvm-example': 'sample.js'})))
        (package / 'sample.js').write_text('#!/usr/bin/env node\nconsole.log("local-package")\n')
        (package / 'sample.js').chmod(0o755)
        (self.root / 'package.json').write_text('{"name":"app","private":true}')
        with gate.grant(self.root, self.state) as token:
            output = self.routed(token, """
npm install --offline --no-audit --no-fund --install-links ./fixture
test -f node_modules/cvm-example/sample.js
test -f package-lock.json
test "$(npm config get cache)" = "$XDG_CACHE_HOME/npm"
npx --offline --no-install cvm-example
""")
            self.assertIn(b'local-package', output.splitlines())
            config = self.outer / 'EnvKit sample/config.toml'
            if config.exists():
                self.assertEqual(self.routed(token, 'if cat ' + shlex.quote(str(config))
                                             + ' 2>/dev/null; then exit 1; fi; echo isolated'), b'isolated\n')

    def test_real_binary_alias_private_neighbors_and_isolated_path(self):
        folder = self.login / '.local/bin'
        folder.mkdir(parents=True)
        tool = folder / 'local-tool'
        shutil.copyfile('/usr/bin/true', tool)
        tool.chmod(0o755)
        (folder / 'alias-tool').symlink_to(tool.name)
        personal = folder / 'personal'
        personal.write_text('#!/bin/sh\nexit 99\n')
        personal.chmod(0o755)
        with mock.patch.dict(os.environ, PATH=str(self.login) + ':' + os.environ['PATH'],
                             PERSONAL_SAMPLE='ignored'), gate.grant(self.root, self.state) as token:
            self.assertEqual(self.routed(token, """
tool=$(command -v local-tool)
test "$tool" = "${HOME%%/*}/tools/local-tool"
test -z "${PERSONAL_SAMPLE+x}"
python3 -c 'import sys; assert not sys.flags.no_site and "site" in sys.modules'
local-tool
alias-tool
for p in "$tool" %s; do
    test -e "$p"
    test -x "$p"
    ls -l "$p" >/dev/null
    if cat "$p" >/dev/null || echo change > "$p"; then exit 6; fi
done
if cat %s || command -v personal || touch %s; then exit 7; fi
echo ok
""" % tuple(shlex.quote(str(p)) for p in (tool, personal, folder / 'created'))), b'ok\n')
        self.assertEqual(tool.read_bytes(), Path('/usr/bin/true').read_bytes())
        self.assertFalse((folder / 'created').exists())

    def test_real_global_node_tool_without_reading_neighbors(self):
        self.node_fixture()
        package = self.login / '.local/lib/node_modules/@example/cvm-sample'
        package.mkdir(parents=True)
        (package / 'package.json').write_text('{"name":"@example/cvm-sample"}')
        (package / 'helper.js').write_text('module.exports = "local-node"')
        (package / '.npmrc').write_text('synthetic')
        (package / '.env').write_text('synthetic')
        program = package / 'run.js'
        program.write_text('#!/usr/bin/env node\nconsole.log(require("./helper"))\n')
        program.chmod(0o755)
        folder = self.login / '.local/bin'
        folder.mkdir()
        (folder / 'sample-node').symlink_to(program)
        private = package.parent / 'unrelated'
        private.write_text('private')
        (folder / 'hidden').symlink_to(private)
        (package / 'other').symlink_to(private)
        (folder / 'git').symlink_to(program)
        with gate.grant(self.root, self.state) as token:
            with mock.patch.object(gate, 'discover_tools', side_effect=AssertionError('rescanned')):
                with gate.grant(self.root, self.state) as same:
                    self.assertEqual(same, token)
            self.assertEqual(self.routed(token, '''
bin="${HOME%%/*}/tools"
test "$(command -v sample-node)" = "$bin/sample-node"
test -e "$bin/sample-node" && test -x "$bin/sample-node"
test -x "$bin/git" && test "$(command -v git)" != "$bin/git"
ls -ld "$bin/sample-node" >/dev/null
if command -v hidden || ls %s || cat %s || echo bad > "$bin/sample-node" || touch "$bin/new"; then exit 5; fi
for f in .npmrc .env other; do if cat %s/"$f"; then exit 6; fi; done
sample-node
''' % tuple(shlex.quote(str(p)) for p in (folder, private, package))), b'local-node\n')
            self.assertFalse((self.work / 'tools/new').exists())
            self.assertEqual(program.read_text(), '#!/usr/bin/env node\nconsole.log(require("./helper"))\n')
            _, tools = gate.authorized(token, self.state, with_tools=True)
            for path in (program, self.work / 'tools/sample-node'):
                search = gate.sandbox(self.root, self.work, ['/bin/cat', str(path)], search=True, tools=tools)
                denied = subprocess.run(search, cwd=self.root, env=self.env, capture_output=True, timeout=5)
                self.assertNotEqual(denied.returncode, 0)
                self.assertIn(b'Operation not permitted', denied.stderr)
            server = self.channel(token, self.root)
            self.sftp(server, struct.pack('>BI', 1, 3))
            self.assertEqual(self.stat_packet(server, self.work / 'tools/sample-node'), 101)
            server.communicate(timeout=5)
            (folder / 'sample-node').unlink()
            (folder / 'sample-node').symlink_to(private)
            self.assertEqual(self.routed(token, 'sample-node'), b'local-node\n')
            # Replacing a previously approved package must never grant access to a different tree.
            package.rename(package.with_name('old'))
            package.symlink_to(self.login, target_is_directory=True)
            self.routed(token, 'if cat %s; then exit 8; fi' % shlex.quote(str(package / '.gitconfig')))
        with gate.grant(self.root, self.state) as token:
            self.routed(token, 'if command -v sample-node; then exit 1; fi')

    @unittest.skipUnless(shutil.which('pipx') and shutil.which('uv'), 'requires local pipx and uv')
    def test_real_offline_python_tools(self):
        # Build local wheels with console entry points. No package index, login or shared cache.
        env = dict(PATH=gate.BASE_PATH, HOME=str(self.login), UV_OFFLINE='1', UV_NO_CONFIG='1',
                   UV_PYTHON_DOWNLOADS='never', UV_CACHE_DIR=str(self.login / 'cache'),
                   PIPX_HOME=str(self.login / 'Library/Application Support/pipx'),
                   PIPX_BIN_DIR=str(self.login / '.local/bin'), PIP_NO_INDEX='1')
        for manager in ('pipx', 'uv'):
            name = 'demo' + manager
            wheel = self.outer / (name + '-1.0-py3-none-any.whl')
            with zipfile.ZipFile(wheel, 'w') as archive:
                prefix = name + '-1.0.dist-info/'
                archive.writestr(name + '.py', 'def run(): print("sample-' + manager + '")\n')
                archive.writestr(prefix + 'METADATA', 'Metadata-Version: 2.1\nName: ' + name + '\nVersion: 1.0\n')
                archive.writestr(prefix + 'WHEEL', 'Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n')
                archive.writestr(prefix + 'entry_points.txt', '[console_scripts]\n%s = %s:run\n' % (name, name))
                archive.writestr(prefix + 'RECORD', ''.join(p + ',,\n' for p in archive.namelist()) + prefix + 'RECORD,,\n')
            install = ['install', '--backend', 'uv'] if manager == 'pipx' else ['tool', 'install']
            subprocess.run([shutil.which(manager), *install, '--python', shutil.which('python3', path=gate.BASE_PATH),
                            str(wheel)], cwd=self.outer, env=env, capture_output=True, check=True, timeout=25)
        with gate.grant(self.root, self.state) as token:
            self.assertEqual(self.routed(token, 'demopipx\ndemouv'), b'sample-pipx\nsample-uv\n')

    def test_homebrew_libraries_read_only_without_writing_host_files(self):
        libraries = [p for p in ('/opt/homebrew/lib', '/usr/local/lib') if Path(p).is_dir()]
        if not libraries:
            self.skipTest('no Homebrew library directory')
        script = """
import ctypes, os
check = ctypes.CDLL('/usr/lib/system/libsystem_sandbox.dylib').sandbox_check
check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
for directory in %r:
    os.listdir(directory)
    for operation, expected in ((b'file-read-data', 0), (b'file-write-data', 1), (b'file-write-create', 1)):
        result = check(os.getpid(), operation, 1, directory)
        assert result == expected, (operation, directory, result)
print('ok')
""" % list(map(os.fsencode, libraries))
        with gate.grant(self.root, self.state) as token:
            proc = self.channel(token, self.root, script)
            out, err = proc.communicate(timeout=5)
            self.assertEqual(out, b'ok\n', err)

    def test_actual_python_venv_installs_a_local_wheel(self):
        wheel = 'cvm_sample-1.0-py3-none-any.whl'
        with zipfile.ZipFile(self.root / wheel, 'w') as archive:
            prefix = 'cvm_sample-1.0.dist-info/'
            archive.writestr('cvm_sample.py', 'success = True\n')
            archive.writestr(prefix + 'METADATA', 'Metadata-Version: 2.1\nName: cvm-sample\nVersion: 1.0\n')
            archive.writestr(prefix + 'WHEEL', 'Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n')
            archive.writestr(prefix + 'RECORD', 'cvm_sample.py,,\n')
        with gate.grant(self.root, self.state) as token:
            self.routed(token, """
python3 -m venv .venv
.venv/bin/python -m pip install --no-index --disable-pip-version-check ./cvm_sample-1.0-py3-none-any.whl
.venv/bin/python -c 'import cvm_sample; assert cvm_sample.success'
test "$(.venv/bin/python -m pip cache dir)" = "$XDG_CACHE_HOME/pip"
""")

    def test_actual_plain_git_commit_has_only_launcher_identity_and_local_overrides(self):
        original = self.config.read_bytes()
        window, token = self.window(self.root)
        try:
            self.routed(token, """
git init --quiet --template=
echo example > sample
git add sample
git commit -qm first
test "$(git log -1 --format='%an <%ae> / %cn <%ce>')" = 'Example User <dev@example.invalid> / Example User <dev@example.invalid>'
test "$(git config --global --name-only --list | sort)" = "$(printf 'user.email\\nuser.name')"
if git config --global user.name Unwanted; then exit 1; fi
git config user.name Local
git config user.email local@example.invalid
git commit -qm second --allow-empty
test "$(git log -1 --format='%an <%ae>')" = 'Local <local@example.invalid>'
""")
            query = "git log --format='%h %an %s'"
            self.assertRegex(self.routed(token, query), rb'^[a-f0-9]+ \[name\] second\n[a-f0-9]+ \[name\] first\n$')
            self.routed(token, query + ' | tee saved.txt > copy.txt')
            saved = (self.root / 'saved.txt').read_bytes()
            self.assertRegex(saved, rb'^[a-f0-9]+ Local second\n[a-f0-9]+ Example User first\n$')
            self.assertEqual((self.root / 'copy.txt').read_bytes(), saved)
        finally:
            window.communicate(timeout=5)
        self.assertEqual(self.config.read_bytes(), original)

    def test_refresh_signature_and_never_reuse_a_removed_email(self):
        with gate.grant(self.root, self.state) as token:
            self.routed(token, 'git init -q --template=; git commit --allow-empty -qm first')
        self.config.write_text('[user]\n name = "Writer #2"\n')
        with gate.grant(self.root, self.state) as token:
            self.routed(token, """
test "$(git config user.name)" = 'Writer #2'
if git config --get user.email; then exit 1; fi
if git commit --allow-empty -qm missing; then exit 1; fi
test "$(git rev-list --count HEAD)" = 1
""")
        self.config.unlink()
        with gate.grant(self.root, self.state) as token:
            self.routed(token, 'if git config --get user.name; then exit 1; fi')

    def test_disposable_maintenance_does_not_touch_personal_identity_or_caches(self):
        with mock.patch.object(gate, 'git_identity', side_effect=AssertionError('read personal identity')):
            with gate.grant(self.root, self.state, temporary=True) as token:
                self.routed(token, 'if git config --get user.name; then exit 1; fi')
                self.assertTrue(self.work.is_dir())
            self.assertFalse(self.work.exists())
        with gate.grant(self.root, self.state) as token:
            self.routed(token, 'echo marker > "$XDG_CACHE_HOME/test"')
            with gate.grant(self.root, self.state, temporary=True) as same:
                self.assertEqual(same, token)
                self.routed(same, 'test "$(git config user.name)" = "Example User"')
                self.assertEqual(self.routed(same, 'git config user.name'), b'[redacted]\n')
            self.assertEqual(self.routed(token, 'cat "$XDG_CACHE_HOME/test"'), b'marker\n')
        self.assertTrue(self.work.is_dir())

    def test_normal_launch_records_path_privately_and_checks_leave_timestamp_alone(self):
        record = self.work / 'project'
        with gate.grant(self.root, self.state) as token:
            self.assertEqual(record.read_text(), str(self.root))
            self.assertEqual(record.stat().st_mode & 0o777, 0o600)
            self.assertEqual(gate.old_workspaces(self.state)[0][-1], '使用中')
            self.routed(token, 'if cat "${HOME%/*}/project"; then exit 1; fi')
            os.utime(record, (100, 100))
        self.assertGreater(record.stat().st_mtime, 100)
        os.utime(record, (200, 200))
        with gate.grant(self.root, self.state, temporary=True):
            pass
        self.assertEqual(record.stat().st_mtime, 200)
        with gate.grant(self.root, self.state):
            self.assertGreater(record.stat().st_mtime, 200)

    def test_private_workspaces_are_shared_only_with_the_same_project(self):
        peer = self.outer / 'peer'
        peer.mkdir()
        work_b = gate.workspace(gate.identity(peer), self.state)
        with gate.grant(self.root, self.state) as token, gate.grant(peer, self.state) as other:
            self.routed(token, """
test "$HOME" != "$PWD" && test "$TMPDIR" != "$PWD"
test "$(git config --get safe.directory)" = "$PWD"
mkdir src
printf ok > "$HOME/readme"
printf ok > "$TMPDIR/readme"
printf ok > "$XDG_CACHE_HOME/readme"
python3 -I -c 'import tempfile, os; assert tempfile.gettempdir() == os.environ["TMPDIR"]'
""")
            for work in (self.work, work_b):
                self.assertFalse(work.is_relative_to(self.root))
                for name in ('home', 'cache', 'tmp'):
                    self.assertEqual((work / name).stat().st_mode & 0o777, 0o700)
            for name in ('home', 'tmp', 'cache'):
                (work_b / name / 'readme').write_text('other')
            for current, root, foreign in ((token, self.root, work_b), (other, peer, self.work)):
                forbidden = [foreign / 'gitconfig', self.config] + [foreign / d / 'readme' for d in ('home', 'tmp', 'cache')]
                (foreign / 'tools' / 'test').write_text('other')
                forbidden.append(foreign / 'tools' / 'test')
                script = """
import pathlib
for target in %r:
    try: pathlib.Path(target).open('rb').close()
    except PermissionError: continue
    raise RuntimeError('unexpected read')
print('ok')
""" % list(map(str, forbidden))
                proc = self.channel(current, root, script)
                out, err = proc.communicate(timeout=5)
                self.assertEqual(out, b'ok\n', err)
                (foreign / 'tools' / 'test').unlink()
            sftp = self.channel(token, self.root)
            self.assertEqual(self.sftp(sftp, struct.pack('>BI', 1, 3))[0], 2)
            for path in (self.work / 'project', self.work / 'gitconfig', self.work / 'home/readme', work_b / 'tmp/readme'):
                self.assertEqual(self.stat_packet(sftp, path), 101)
            sftp.communicate(timeout=5)
            self.assertEqual(self.routed(token, 'cat "$XDG_CACHE_HOME/readme"'), b'ok')
        with gate.grant(self.root, self.state) as new:
            self.assertNotEqual(new, token)
            self.assertEqual(self.routed(new, 'cat "$HOME/readme" "$XDG_CACHE_HOME/readme"'), b'okok')
        with self.assertRaises(ValueError):
            gate.approved_root(self.work / 'home', self.state)

    def test_replaced_workspace_is_rejected_before_a_new_command(self):
        with gate.grant(self.root, self.state) as token:
            cache = self.work / 'cache'
            cache.rename(self.work / 'old-cache')
            cache.symlink_to(self.login)
            proc = self.channel(token, self.root, 'print("unexpected")')
            out, err = proc.communicate(timeout=5)
            self.assertNotEqual(proc.returncode, 0)
            self.assertEqual(out, b'')
            self.assertIn('项目运行目录'.encode(), err)

    def test_next_command_rebuilds_private_directories_without_reopening(self):
        with gate.grant(self.root, self.state) as token:
            self.routed(token, """
echo keep > "$HOME/marker"
rmdir "$npm_config_cache" "$PIP_CACHE_DIR" "$XDG_CACHE_HOME" "$TMPDIR"
""")
            self.assertFalse((self.work / 'tmp').exists())
            self.assertFalse((self.work / 'cache').exists())
            self.routed(token, """
test "$(cat "$HOME/marker")" = keep
for d in "$TMPDIR" "$XDG_CACHE_HOME" "$npm_config_cache" "$PIP_CACHE_DIR"; do
    test -d "$d"
    printf ok > "$d/test"
done
""")
            for name in ('tmp', 'cache', 'cache/npm', 'cache/pip'):
                folder = self.work / name
                self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
                self.assertEqual((folder / 'test').read_text(), 'ok')

    def test_recreated_permissive_tmp_is_private_on_next_command_and_reopen(self):
        with gate.grant(self.root, self.state) as token:
            self.routed(token, """
umask 022
rm -rf "$TMPDIR" && mkdir "$TMPDIR"
printf keep > "$TMPDIR/marker"
""")
            tmp = self.work / 'tmp'
            self.assertEqual(tmp.stat().st_mode & 0o777, 0o755)
            self.assertEqual(self.routed(token, 'cat "$TMPDIR/marker"'), b'keep')
            self.assertEqual(tmp.stat().st_mode & 0o777, 0o700)
            self.routed(token, 'chmod 777 "$TMPDIR" "$npm_config_cache"')
        with gate.grant(self.root, self.state) as reopened:
            self.assertEqual(self.routed(reopened, 'cat "$TMPDIR/marker"'), b'keep')
            for path in (tmp, self.work / 'cache/npm'):
                self.assertEqual(path.stat().st_mode & 0o777, 0o700)

    def test_volume_uuid_keeps_workspace_but_never_validates_a_remounted_lease(self):
        key = gate.identity(self.root)
        self.assertRegex(gate.volume_uuid(self.root), r'^[0-9a-f]{32}$')
        self.assertEqual(gate.volume_uuid(self.root), gate.volume_uuid(self.outer))
        changed = [key[0], key[1] + 1, key[2]]
        self.assertEqual(gate.workspace(changed, self.state), self.work)
        with gate.grant(self.root, self.state) as token, mock.patch.object(gate, 'identity', return_value=changed):
            with self.assertRaisesRegex(ValueError, '授权'):
                gate.authorized(token, self.state)

    def test_dangling_symlinks_are_not_recreated_or_followed(self):
        with gate.grant(self.root, self.state) as token:
            for name in ('tmp', 'cache/npm', 'cache/pip'):
                target = self.login / 'missing'
                folder = self.work / name
                folder.rmdir()
                folder.symlink_to(target)
                proc = self.channel(token, self.root, 'print("unexpected")')
                out, err = proc.communicate(timeout=5)
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn('项目运行目录'.encode(), err)
                self.assertFalse(target.exists())
                self.assertTrue(folder.is_symlink())
                folder.unlink()
                self.routed(token, 'true')

    def test_actual_management_probe_matches_authorized_root(self):
        req = shlex.join(['cvm-tool-v2', self.account.pw_name, self.account.pw_dir, '',
                          bridge.VERIFY + bridge.CHECK, 'a' * 64])
        result = subprocess.run(gate.plan(shlex.split(req), self.account, self.root, self.work), cwd=self.root, capture_output=True,
                                env=self.env, input=b'', timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.decode().splitlines()
        self.assertIn('scope: ' + self.env['CVM_PROJECT_SCOPE'], lines)
        for tool in ('git', 'rg'):
            self.assertTrue(any(line.startswith(tool + ': /') for line in lines))

    def test_actual_deep_probe_in_nested_fixture(self):
        project = self.root / 'parent' / ('cvm-check-' + 'a' * 32)
        project.mkdir(parents=True)
        (project / 'source.txt').write_text('test')
        (project / 'outside').symlink_to(self.outer)
        command = checks.EXPORT_PROBE + shlex.join(['python3', '-I', '-c', checks.ENV_PROBE]) + ' "$clean"'
        self.root = project
        with gate.grant(project, self.state, temporary=True) as token:
            actual = json.loads(self.routed(token, command))
            self.assertTrue(actual['tools'])
            self.assertNotIn(str(self.login), json.dumps(actual))
            self.assertFalse(json.loads(self.routed(token, 'export PATH="/bin:$PATH"\n' + command))['tools'])
            work = gate.workspace(gate.identity(project), self.state)
            original_run, original_popen = subprocess.run, subprocess.Popen

            def local_transport(argv, start=original_run, **kwargs):
                if argv[0] == checks.RUN:
                    _, script = mac_run.plan(str(project), '/mount', '/mount', argv[1])
                    search = argv[1].startswith('cat ') and not re.search(r'[;&|()\n]+', argv[1])
                else:
                    tool = {'git': mac_git, 'rg': mac_rg}[Path(argv[0]).name]
                    _, script, _ = tool.plan(str(project), '/mount', '/mount', argv[1:], {})
                    search = tool is mac_rg
                action = 'cvm-search-v3' if search else 'cvm-tool-v2'
                request = [action + ':' + token, self.account.pw_name, self.account.pw_dir, str(project),
                           bridge.VERIFY + bridge.GUARD, str(project), script,
                           'America/Los_Angeles', 'en_US.UTF-8', 'en_US.UTF-8', 'en_US:en']
                kwargs['env'] = {'HOME': str(self.login), 'PATH': '/usr/bin:/bin'}
                program = ('import runpy, sys; from pathlib import Path; '
                           'sys.exit(runpy.run_path(sys.argv[1])["serve"](sys.argv[2], Path(sys.argv[3])))')
                return start([sys.executable, '-I', '-B', '-c', program, gate.__file__, shlex.join(request),
                              self.state], cwd=project, **kwargs)

            with mock.patch.object(checks.subprocess, 'run', side_effect=local_transport):
                checks.check_tool_environment({}, dict(TZ='America/Los_Angeles', LANG='en_US.UTF-8',
                                                       LC_ALL='en_US.UTF-8', LANGUAGE='en_US:en'))
                checks.check_mac_output({})
                checks.check_git_and_rg(Path('/mount'), {'MAC_PROJECT_DIR': str(project)})
            with mock.patch.object(checks.subprocess, 'Popen',
                                   side_effect=lambda *a, **kw: local_transport(*a, start=original_popen, **kw)):
                checks.check_live_output({})
            (work / 'tools/cvm-probe-tool').unlink()
            self.assertFalse(json.loads(self.routed(token, command))['tools'])
        self.assertFalse(work.exists())
        self.assertTrue(actual['clean'])
        self.assertTrue(actual['workspace'])
        self.assertFalse(actual['readable'])
        self.assertTrue(actual['private_defaults'])

    @unittest.skipUnless(os.environ.get('CVM_TEST_MOLI') == '1', 'requires opt-in for local Moli')
    def test_installed_moli_on_offline_page(self):
        with mock.patch.object(gate, 'HOME', Path(self.account.pw_dir)), \
                gate.grant(self.root, self.state) as token:
            output = self.routed(token, """
tool=$(command -v moli)
test "$tool" = "${HOME%/*}/tools/moli"
target=$(readlink "$tool")
for entry in "$tool" "$target"; do
    test -e "$entry"
    test -x "$entry"
    test ! -w "$entry"
    ls -l "$entry" >/dev/null
done
test ! -w "${HOME%/*}/tools"
moli --version
moli fetch 'data:text/html,<title>before</title><button onclick="document.title=123">X</button>' --eval 'document.querySelector("button").click();document.title'
""")
            self.assertRegex(output, rb'^moli [0-9][^\n]*\n123\n$')

    def test_host_time_zone_is_private_but_selected_zone_and_locale_work(self):
        with gate.grant(self.root, self.state) as token:
            self.assertEqual(self.routed(token, """
export TZ=America/Los_Angeles
test "$(date -r 1768478400 +%z)" = -0800
test "$(date -r 1784116800 +%z)" = -0700
test "$(locale charmap)" = UTF-8
for f in /private/etc/localtime /etc/localtime; do
    if readlink "$f" >/dev/null || cat "$f" >/dev/null; then exit 9; fi
done
for key in AppleLanguages AppleLocale; do
    if defaults read -g "$key" >/dev/null; then exit 10; fi
done
echo ok
"""), b'ok\n')

    def test_sensitive_files_closed_to_tools_children_sftp_and_search(self):
        (self.root / 'sub').mkdir()
        hidden = ['.env', 'sub/.env.local', 'sub/.env.production', '.npmrc', 'sub/.npmrc', '.pypirc', 'id_ed25519']
        allowed = ['.env.template', 'sub/.env.example', 'data.json', 'id_ed25519.pub']
        for name in hidden + allowed:
            (self.root / name).write_text('synthetic')
        # An executable with a protected name never becomes a tool.
        shutil.copy('/usr/bin/true', self.root / '.env.staging')
        (self.root / 'alias').symlink_to('.env')
        with gate.grant(self.root, self.state) as token:
            self.assertEqual(self.routed(token, """
if cat .env || (cd sub && cat .env.local) || cat alias || ./.env.staging; then exit 4; fi
python3 -IB - <<'PY'
import os, pathlib, sys
for name in %r:
    try: pathlib.Path(name).read_bytes()
    except FileNotFoundError: pass
    else: raise AssertionError(name)
    try: pathlib.Path(name).write_text("replacement")
    except (PermissionError, FileNotFoundError): pass
    else: raise AssertionError(name)
for operation in (lambda: os.link('.env', 'copy'), lambda: os.rename('.env', 'moved'),
                  lambda: os.remove('.npmrc'), lambda: pathlib.Path('sub/.env.test').touch()):
    try: operation()
    except (PermissionError, FileNotFoundError): pass
    else: raise AssertionError('protected mutation succeeded')
for name in %r:
    assert pathlib.Path(name).read_text() == 'synthetic'
print('ok')
PY
""" % (hidden + ['alias'], allowed)), b'ok\n')
            for name in hidden:
                self.assertEqual((self.root / name).read_text(), 'synthetic')
            search = gate.sandbox(self.root, self.work, [sys.executable, '-IB', '-c', """
import sys
for path in sys.argv[1:]:
    try:
        with open(path) as f: assert f.read() == 'synthetic'
    except PermissionError:
        continue
    print(path)
""", *hidden, 'alias', *allowed], search=True)
            self.assertEqual(subprocess.check_output(search, env=self.env, cwd=self.root, text=True).splitlines(), allowed)
            server = self.channel(token, self.root)
            self.sftp(server, struct.pack('>BI', 1, 3))
            path = os.fsencode(self.root / '.env')
            write = self.sftp(server, struct.pack('>BII', 3, 1, len(path)) + path + struct.pack('>II', 2, 0))
            self.assertEqual((write[0], write[5:9]), (101, struct.pack('>I', 3)))
            self.assertEqual((self.root / '.env').read_text(), 'synthetic')
            for name in hidden + ['alias', '/private/etc/localtime', '/etc/localtime'] + allowed:
                path = os.fsencode(self.root / name)
                reply = self.sftp(server, struct.pack('>BII', 3, 2, len(path)) + path + struct.pack('>II', 1, 0))
                self.assertEqual(reply[0], 102 if name in allowed else 101, name)
                if name not in allowed:
                    self.assertEqual(reply[5:9], struct.pack('>I', 3), name)
            server.communicate(timeout=5)

    def test_project_start_build_and_test_can_use_safe_configuration(self):
        self.node_fixture()
        for name in ('.env', '.env.local', '.env.test', '.npmrc'):
            (self.root / name).write_text('CVM_SAMPLE=private\n')
        (self.root / '.env.example').write_text('CVM_SAMPLE=development\n')
        (self.root / 'package.json').write_text(json.dumps({
            'name': 'test-only', 'private': True,
            'scripts': {step: 'node app.js ' + step for step in ('start', 'build', 'test')}}))
        (self.root / 'app.js').write_text("""
const fs = require('fs')
for (const file of ['.env', '.env.local', '.env.test', '.npmrc']) {
  try { fs.readFileSync(file); process.exit(4) }
  catch (e) { if (e.code !== 'ENOENT') throw e }
}
if (process.env.CVM_SAMPLE !== 'development') process.exit(5)
fs.writeFileSync(process.argv[2] + '.txt', 'ok')
""")
        with gate.grant(self.root, self.state) as token:
            self.routed(token, """
set -a
. ./.env.example
set +a
npm --offline start
npm --offline run build
npm --offline test
git init --quiet --template=
git add -f package.json
git status --short >/dev/null
""")
        for step in ('start', 'build', 'test'):
            self.assertEqual((self.root / (step + '.txt')).read_text(), 'ok')

    def test_actual_search_walk_and_protected_files(self):
        with gate.grant(self.root, self.state) as token:
            (self.root / '.env').write_text('marker private')
            (self.root / '.env.example').write_text('marker public')
            (self.root / 'alias').symlink_to('.env')
            args = ['UTC', 'en_US.UTF-8', 'en_US.UTF-8', 'en_US:en']
            _, command, _ = mac_rg.plan(str(self.root), '/mount', '/mount',
                                        ['--hidden', '--no-filename', '-g', '.env*', '-F', 'marker', '.'], {})
            result = self.run_gate('cvm-search-v3', bridge.VERIFY + bridge.GUARD, str(self.root), command, *args)
            self.assertEqual(result, b'marker public\n')
            self.run_gate('cvm-search-v3', bridge.VERIFY + bridge.GUARD, str(self.root),
                          'test -f .env && ! cat alias && ! cat "$GIT_CONFIG_GLOBAL"', *args)
            original_run = subprocess.run

            def local_transport(argv, **kwargs):
                if argv[0] == checks.RUN:
                    _, script = mac_run.plan(str(self.root), '/mount', '/mount', argv[1])
                    action = 'cvm-tool-v2'
                else:
                    self.assertEqual(argv[:3], [checks.BRIDGE, 'search', str(self.root)])
                    action, script = 'cvm-search-v3', argv[3]
                request = [action, self.account.pw_name, self.account.pw_dir, str(self.root),
                           bridge.VERIFY + bridge.GUARD, str(self.root), script, *args]
                kwargs['env'] = self.env
                return original_run(gate.plan(request, self.account, self.root, self.work), cwd=self.root, **kwargs)

            (self.root / 'sub').mkdir()
            (self.root / 'sub/.env.local').write_text('synthetic')
            (self.root / 'sub/.npmrc').write_text('synthetic')
            (self.root / 'config-link').symlink_to('.env')
            with mock.patch.object(checks.subprocess, 'run', side_effect=local_transport):
                checks.check_mac_files({'MAC_PROJECT_DIR': str(self.root)}, 'marker public')


    def test_actual_sftp_reads_and_writes_only_inside(self):
        def field(buf):
            return struct.pack('>I', len(buf)) + buf

        requests = [field(struct.pack('>BI', 1, 3))]
        paths = [self.other, self.root / 'link', self.root / 'sample', self.outer / 'new', self.root / 'link']
        for i, path in enumerate(paths, 1):
            flags = 1 if i < 3 else 10
            requests.append(field(struct.pack('>BI', 3, i) + field(os.fsencode(path)) + struct.pack('>II', flags, 0)))
        request = shlex.join(['cvm-sftp-v2', self.account.pw_name, self.account.pw_dir, str(self.root)])
        argv = gate.plan(shlex.split(request), self.account, self.root, self.work)
        packets = []
        with subprocess.Popen(argv, cwd=self.root, env=self.env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            with selectors.DefaultSelector() as ready:
                ready.register(proc.stdout, selectors.EVENT_READ)
                try:
                    for packet in requests:
                        proc.stdin.write(packet)
                        proc.stdin.flush()
                        self.assertTrue(ready.select(4))
                        header = proc.stdout.read(4)
                        if not header:
                            self.fail(proc.stderr.read())
                        packets.append(proc.stdout.read(struct.unpack('>I', header)[0]))
                        if len(packets) == 4 and packets[-1][0] == 102:
                            handle = packets[-1][5:]
                            requests.extend([
                                field(struct.pack('>BI', 6, 6) + handle + struct.pack('>Q', 0) + field(b'sample')),
                                field(struct.pack('>BI', 4, 7) + handle)])
                finally:
                    proc.stdin.close()
                    proc.wait(timeout=5)
        self.assertEqual([p[0] for p in packets], [2, 101, 101, 102, 101, 101, 101, 101])
        for index in (1, 2, 4, 5):
            self.assertNotEqual(packets[index][5:9], bytes(4))
        self.assertEqual(packets[6][5:9], bytes(4))
        self.assertEqual((self.root / 'sample').read_text(), 'sample')
        self.assertEqual(self.other.read_text(), 'outside')
        self.assertFalse((self.outer / 'new').exists())
