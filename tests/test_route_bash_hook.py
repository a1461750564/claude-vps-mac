import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from helpers import ROOT, load

hook = load('scripts/vps/route-bash-hook.py', 'route_bash_hook')
ENV = {'MAC_PROJECT_DIR': '/Volumes/示例盘/项目 A', 'MAC_PROJECT_MOUNT': '/home/claude/claude-vps-mac/projects/abc'}


def decide(command, env=ENV, **fields):
    return hook.decide({'tool_input': dict(fields, command=command)}, env)


class Decide(unittest.TestCase):
    def test_direct_credential_reads_only(self):
        for cmd in ('cat .env', 'head -10 config/.env.local', 'cd sub && /bin/cat .env.production.local',
                    'grep token .npmrc', 'awk 1 .pypirc', 'rg -e secret id_ed25519', 'cat < .env',
                    'command cat "$GIT_CONFIG_GLOBAL"', 'cat "${GIT_CONFIG_GLOBAL}" | head'):
            with self.subTest(cmd=cmd), self.assertRaisesRegex(hook.Refused, '凭据'):
                decide(cmd)
        for cmd in ('cat .env.example', 'cat .env.template', 'cat id_ed25519.pub', 'rg .env src', 'rg --files -g .env',
                    'npm run build --env-file .env', 'git status .env', 'test -f .env', 'cat <<EOF\ncat .env\nEOF'):
            self.assertRouted(cmd)

    def assertRouted(self, command):
        updated = decide(command)
        self.assertEqual(shlex.split(updated['command']), [hook.MAC_RUN, command])

    def test_ordinary_commands_go_to_the_mac(self):
        for command in ('git status --short', 'cd docs && ls', 'echo "#vps" | cat',
                        "printf '%s\\n' \"it's\"", 'cat <<EOF\nx\nEOF', 'echo $HOME; exit 3'):
            with self.subTest(command=command):
                self.assertRouted(command)

    def test_simple_commands_and_quoted_multiline_are_parsed_once(self):
        with mock.patch.object(shlex, 'shlex', wraps=shlex.shlex) as parse:
            for command in ['hostname', 'git log -1', 'uname -s', 'pwd', 'whoami']:
                self.assertIn('mac-run', decide(command)['command'])
            self.assertEqual(parse.call_count, 0)
            cmd = "python3 -c 'print(1)" + '\nprint("one line")' * 350 + "\n# mac-project check'"
            self.assertIn('mac-run', decide(cmd)['command'])
            self.assertEqual(parse.call_count, 1)
        self.assertRouted(cmd)
        self.assertIsNone(decide("echo ok # don't wrap\nmac-project check"))
        self.assertIsNone(decide('echo "a\n# test\nb"\nmac-project check'))
        self.assertRouted('echo "one\\\ntwo"\npwd')
        self.assertIsNone(decide('echo one \\\ntwo\nmac-project check'))
        self.assertIsNone(decide(cmd + '\nmac-project check'))
        with self.assertRaises(hook.Refused):
            decide(cmd + '\nmac-project check\npnpm test')
        with self.assertRaises(hook.Refused):
            decide("echo 'unclosed\nmac-project check")

    def test_other_tool_fields_are_kept(self):
        updated = decide('npm test', timeout=5000, run_in_background=True, description='t')
        self.assertEqual((updated['timeout'], updated['run_in_background'], updated['description']),
                         (5000, True, 't'))

    def test_explicit_vps_commands_stay(self):
        for command in ('uname -s #vps', 'uname -s   #vps  ', 'python3 - <<EOF #vps\nprint(1)\nEOF',
                        'a\nb\nuname -s #vps', 'mac-project exec "$MAC_PROJECT_DIR" true'):
            with self.subTest(command=command):
                self.assertIsNone(decide(command))

    def test_vps_mark_only_counts_at_first_or_last_line_end(self):
        self.assertRouted('a\necho x #vps\nb')
        self.assertRouted('echo #vpsx')
        for command in ("printf 'sample #vps\n' && npm test", 'echo "example #vps\n"',
                        'cat <<EOF\n#vps\nEOF', 'echo one # ordinary #vps'):
            self.assertRouted(command)

    def test_bare_cd_stays_so_the_cwd_persists(self):
        for command in ('cd', 'cd docs', 'cd ..', 'cd "two words"', "cd 'x y'"):
            with self.subTest(command=command):
                self.assertIsNone(decide(command))

    def test_cd_to_a_mac_path_maps_back_to_the_mount(self):
        updated = decide('cd "/Volumes/示例盘/项目 A/docs"')
        self.assertEqual(updated['command'], 'cd "/home/claude/claude-vps-mac/projects/abc/docs"')
        env = {'MAC_PROJECT_DIR': '/Volumes/示例盘/proj', 'MAC_PROJECT_MOUNT': '/m/abc'}
        self.assertEqual(decide('cd /Volumes/示例盘/proj/src', env=env)['command'], 'cd /m/abc/src')
        for path in ('/Volumes/示例盘/proj-other', '/tmp/Volumes/示例盘/proj'):
            self.assertIsNone(decide('cd ' + path, env=env))

    def test_unquoted_path_with_spaces_is_not_a_bare_cd(self):
        # Two words after cd are a shell error; it runs on the Mac and reports it.
        self.assertRouted('cd /Volumes/示例盘/项目 A/docs')

    def test_outside_a_mac_project_session_nothing_changes(self):
        self.assertIsNone(decide('ls', env={}))
        for partial in ({'MAC_PROJECT_DIR': '/x'}, {'MAC_PROJECT_MOUNT': '/m'}, {'MAC_PROJECT_PEER': 'abc'}):
            with self.assertRaises(hook.Refused):
                decide('ls', env=partial)

    def test_non_string_commands_are_rejected(self):
        with self.assertRaises(TypeError):
            hook.decide({'tool_input': {'command': ['ls']}}, ENV)

    def test_mac_project_anywhere_in_command_position_stays(self):
        for command in ('for f in a b; do mac-project exec /x "cat $f" > "$f"; done',
                        'x=$(mac-project exec /x true); echo "$x"',
                        'mkdir -p /tmp/o && mac-project exec /x \'cat a.png\' > /tmp/o/a.png',
                        'mac-project exec /x \'tar -cf - out\' | tar -xf - -C /tmp/o',
                        '# fetch\nP=1 /usr/local/bin/mac-project exec /x true',
                        'mac-project exec /x "cat s.json" > /tmp/o/s.json && python3 -I -c "print(1)"',
                        'echo "<<EOF"\nmac-project check',
                        'mac-project check; ps aux | grep -c sshfs', "mac-project exec /x 'ls' | python3 - <<EOF\nimport sys\nEOF"):
            with self.subTest(command=command):
                self.assertIsNone(decide(command))

    def test_mac_project_as_data_still_goes_to_the_mac(self):
        for command in ('rg -n "mac-project exec" docs', 'echo "a; mac-project b"', 'cat a | grep mac-project',
                        'printf "%s\\n" "|" mac-project', r'printf "%s\n" \; mac-project',
                        "cat > notes.md <<'EOF'\nmac-project exec /x true\nEOF", "echo 'unbalanced",
                        "echo 'x' > mac-project.txt"):
            with self.subTest(command=command):
                self.assertRouted(command)

    def test_unparsed_mac_project_cannot_pull_another_command_onto_vps(self):
        for command in ("mac-project check; pnpm test; echo '", 'env mac-project check && echo "'):
            with self.subTest(command=command), self.assertRaisesRegex(hook.Refused, '无法解析'):
                decide(command)

    def test_vps_only_programs_stay(self):
        env = dict(ENV, HOME='/home/claude')
        scratch = '/tmp/claude-%d/s/scratchpad' % os.getuid()
        for command in ('IMPECCABLE_LAUNCHER_PROBE=1 sh "/home/claude/.claude/skills/impeccable/scripts/impeccable" context',
                        'python3 ~/.claude/skills/check/scripts/scan.py src', 'bash $HOME/.claude/skills/x/run.sh',
                        scratch + '/probe.sh', 'python3 -I ' + scratch + '/a.py out.json | head'):
            with self.subTest(command=command):
                self.assertIsNone(decide(command, env=env))

    def test_project_files_and_stdin_scripts_are_not_vps_only(self):
        env = dict(ENV, HOME='/home/claude')
        for command in ('sh /home/claude/claude-vps-mac/projects/abc/scripts/x.sh', 'python3 - <<EOF\nprint(1)\nEOF',
                        'node scripts/build.mjs', 'cat ~/.zshrc', '~/.local/bin/claude --version',
                        'bash -n x.sh && $HOME/bin/tool'):
            with self.subTest(command=command):
                self.assertEqual(shlex.split(decide(command, env=env)['command'])[1], command)

    def test_project_files_reached_through_the_state_alias_go_to_the_mac(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = os.path.realpath(temporary)
            mount = os.path.join(home, 'legacy-state/projects/abc')
            os.makedirs(os.path.join(mount, 'scripts'))
            os.symlink(os.path.join(home, 'legacy-state'), os.path.join(home, 'claude-vps-mac'))
            env = dict(ENV, HOME=home, MAC_PROJECT_MOUNT=mount)
            aliased = 'sh ' + home + '/claude-vps-mac/projects/abc/scripts/x.sh'
            self.assertEqual(shlex.split(decide(aliased, env=env)['command'])[1], aliased)
            self.assertIsNone(decide('sh ' + home + '/claude-vps-mac/tools/x.sh', env=env))

    def test_vps_program_mixed_with_mac_work_is_refused(self):
        env = dict(ENV, HOME='/home/claude')
        self.assertRouted('moli --version')
        self.assertRouted('command -v moli && moli --version')
        for command in ('pnpm test && sh ~/.claude/skills/c/s.sh', 'mac-project exec /x true; npm run build',
                        'moli --version && ~/.claude/skills/test.sh', 'pipx list; mac-project check',
                        'mac-project check; ./scripts/build.sh',
                        'mac-project check; ' + ENV['MAC_PROJECT_MOUNT'] + '/scripts/build.sh',
                        'mac-project check; python3 scripts/report.py', 'node build.mjs | sh ~/.claude/skills/c/s.sh'):
            with self.subTest(command=command):
                with self.assertRaises(hook.Refused) as caught:
                    decide(command, env=env)
                self.assertIn('拆成两条', str(caught.exception))
                self.assertNotRegex(str(caught.exception), r'(?i)mac|vps|ssh|/home/')

    def test_transparent_wrappers_do_not_hide_the_real_program(self):
        for command in ('env CI=1 pnpm test', 'command npm test', 'timeout 60 npm test',
                        'nohup pnpm test', 'exec npm test', 'time -p pnpm test', 'nice -n 5 npm test',
                        "sh -c 'npm test'", "bash -lc 'pnpm test'", "eval 'pnpm test'",
                        '/usr/bin/env -u HOME CI=1 command -p npm run build',
                        'timeout --kill-after=3 -s TERM 5s env -i -- CI=1 python3 scripts/test.py',
                        'env -S "npm test"', 'env --unknown value npm test'):
            with self.subTest(command=command):
                self.assertRouted(command)
                with self.assertRaises(hook.Refused):
                    decide('mac-project check && ' + command)
                self.assertIsNone(decide('mac-project check && ' + command + ' #vps'))
        self.assertIsNone(decide('timeout 10s env A=1 mac-project check | head'))
        self.assertIsNone(decide('command python3 ~/.claude/skills/check.py'))
        with self.assertRaises(hook.Refused):
            decide('pnpm test; env -u PATH mac-project check')


mac_output = load('scripts/mac/output_filter.py', 'mac_output')


class BashResult(unittest.TestCase):
    project = '/Volumes/Test Disk/équipe/示例 A'
    mount = '/home/claude/projects/unique-id'
    env = dict(MAC_PROJECT_DIR=project, MAC_PROJECT_MOUNT=mount)
    mail = 'tester+git@host.invalid'
    author = 'Author: Tester <' + mail + '>'
    masked_author = 'Author: [name] <[email]>'
    sample = author + '\n' + project + '/demo.py\nEXAMPLE_TOKEN=sample\n'
    diagnostic = masked_author + '\n' + project + '/demo.py\nEXAMPLE_TOKEN=[redacted]\n'

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.env = dict(self.env, HOME=temp.name)
        self.settings = Path(temp.name, '.claude/settings.json')
        self.settings.parent.mkdir()
        self.zone('UTC')

    def zone(self, name):
        self.env['TZ'] = name

    def event(self, command, stdout, stderr='', **extra):
        response = dict(stdout=stdout, stderr=stderr, interrupted=False, isImage=False, exitCode=0)
        response.update(extra)
        return dict(hook_event_name='PostToolUse', tool_name='Bash', tool_input={'command': command},
                    tool_response=response)

    def filtered(self, event, env):
        """Run the two real stages in order, with a synthetic transport."""
        cmd = event['tool_input']['command']
        if cmd.startswith(hook.MAC_RUN + ' '):
            cmd = shlex.split(cmd)[1]
        if cmd.rstrip().endswith('#vps'):
            return hook.result_output(event, env)
        policy = mac_output.OutputFilter(cmd, env)
        original = event['tool_response']
        response = original.copy()
        for fd, key in enumerate(('stdout', 'stderr'), 1):
            response[key] = policy.stream(fd).feed(original[key].encode(), eof=True).decode()
        post = hook.result_output(dict(event, tool_response=response), env)
        if post:
            return post
        if response != original:
            return {'hookSpecificOutput': {'hookEventName': 'PostToolUse', 'updatedToolOutput': response}}

    def displayed(self, command, stdout, stderr=''):
        event = self.event(command, stdout, stderr)
        result = self.filtered(event, self.env)
        self.assertEqual(event, self.event(command, stdout, stderr))
        self.assertIsNotNone(result, command)
        specific = result['hookSpecificOutput']
        self.assertEqual(specific['hookEventName'], 'PostToolUse')
        shown = specific['updatedToolOutput']
        self.assertEqual(shown, dict(event['tool_response'], stdout=shown['stdout'], stderr=shown['stderr']))
        return shown['stdout'], shown['stderr']

    def test_discovery_hides_user_and_project_identifier_without_rewriting_source(self):
        directory = '/Users/demo/.local/state/claude-mac/projects/v2-' + 'b' * 64 + '/tools'
        for cmd in ('command -v moli', 'command -V moli', 'type -p moli', 'which moli',
                    'command -v moli && moli --version', 'command -v moli || echo missing', 'readlink "$(which moli)"'):
            stdout = 'moli is ' + directory + '/moli\nmoli 1.1.35\n'
            self.assertEqual(self.displayed(cmd, stdout)[0], stdout.replace(directory, '[tools]'))
        self.assertEqual(self.displayed('command -v other', '/Users/demo/.local/bin/other')[0],
                         '~/.local/bin/other')
        listing = 'lrwxr-xr-x  1 demo  staff  14 Jan 12 12:00 ' + directory + '/moli -> /Users/demo/.local/bin/moli'
        self.assertEqual(self.displayed('ls -l "$(command -v moli)"', listing)[0],
                         'lrwxr-xr-x  1 [owner]  [group]  14 Jan 12 12:00 [tools]/moli -> ~/.local/bin/moli')
        mixed = directory + '/moli\nconst path = "' + directory + '";\n'
        self.assertEqual(self.displayed('command -v moli && cat demo.py', mixed)[0],
                         mixed.replace(directory, '[tools]', 1))
        self.assertIsNone(self.filtered(self.event('cat demo.py', directory), self.env))

    def test_live_grant_is_never_echoed_in_bash_results(self):
        token = 'b' * 64
        self.env['CVM_GRANT'] = token
        self.assertEqual(self.displayed('cat source.py', 'ok ' + token, token), ('ok [redacted]', '[redacted]'))
        self.assertIsNone(self.filtered(self.event('cat source.py', 'a' * 64), self.env))

    def test_cli_result_after_pre_hook_and_unicode_paths(self):
        import unicodedata
        with mock.patch.object(hook, 'MAC_RUN', str(Path(self.env['HOME'], '.local/bin/mac-run'))):
            command = decide('cd "子目录" && pwd', self.env)['command']
        text = (unicodedata.normalize('NFD', self.project) + '/子目录\n' + self.mount + '/sub\n'
                + '/Users/tester/.local/bin\n/private/var/folders/ab/random/T/tmp\n'
                + self.project + '2/sibling\n')
        self.assertEqual(Path(shlex.split(command)[0]).name, 'mac-run')
        shown = mac_output.OutputFilter(shlex.split(command)[1], self.env).stream(1).feed(text.encode(), eof=True)
        event = self.event(command, shown.decode())
        run = subprocess.run(['/usr/bin/python3', '-I', '-S', str(ROOT / 'scripts/vps/route-bash-hook.py')],
                             input=json.dumps(event), text=True, capture_output=True,
                             env=dict(os.environ, **self.env), check=True, timeout=10)
        self.assertEqual(run.stdout, '')
        self.assertEqual(shown.decode(), '[project]/子目录\n[project]/sub\n'
                         '~/.local/bin\n[local]/T/tmp\n[local]/équipe/示例 A2/sibling\n')
        self.assertNotIn('tester', run.stdout + run.stderr)

    def test_history_and_config_across_wrappers(self):
        self.assertEqual(self.displayed('git log -1', self.author + '\r\n')[0], self.masked_author + '\r\n')
        colored = '\033[1mAuthor:\033[m Test Name <' + self.mail + '>'
        self.assertEqual(self.displayed('git log --color=always', colored)[0], self.masked_author)
        names = 'user.name=Tester\nGIT_AUTHOR_IDENT=Tester <' + self.mail + '> 123 +0000\n'
        self.assertEqual(self.displayed('git var -l', names)[0],
                         'user.name=[name]\nGIT_AUTHOR_IDENT=[name] <[email]> 123 +0000\n')
        for cmd in ('git -C sub show --format=%ae HEAD', 'git log --format=%ce'):
            self.assertEqual(self.displayed(cmd, self.mail)[0], '[email]')
        for cmd in ('command git log --format="%an <%ae>" | head -n 1', 'git log --pretty=format:%cN',
                    'git show -s --format=%an HEAD'):
            self.assertEqual(self.displayed(cmd, 'Test Name\r\n')[0], '[identity]\r\n')
        for cmd in ('git var GIT_AUTHOR_IDENT', 'git var GIT_COMMITTER_IDENT'):
            self.assertEqual(self.displayed(cmd, 'Test Name <' + self.mail + '> 123 +0000')[0],
                             '[name] <[email]> 123 +0000')
        for cmd in ('git config user.name', 'git config --global --get user.name', 'git config get author.name',
                    'git config committer.name', 'git config user.name && git config user.email'):
            self.assertEqual(self.displayed(cmd, 'Test Name\n')[0], '[redacted]\n')
        listing = 'file:/Users/tester/.gitconfig\tuser.name=Test Name\nuser.email=' + self.mail + '\n'
        self.assertEqual(self.displayed('git config --list --show-origin', listing)[0],
                         'file:~/.gitconfig\tuser.name=[name]\nuser.email=[email]\n')
        combined = 'user.name=Tester\n' + self.author
        self.assertEqual(self.displayed('git config --list && git log -1', combined)[0],
                         'user.name=[name]\n' + self.masked_author)
        self.assertEqual(self.displayed('git config user.name && git log -1', 'Tester\n' + self.author)[0],
                         '[redacted]')
        self.assertEqual(self.displayed('git config user.email', self.mail)[0], '[email]')
        self.assertEqual(self.displayed('git config --get http.extraHeader', 'Bearer example')[0], '[redacted]')
        self.assertEqual(self.displayed('env LANG=C git shortlog -sne', '     9\tTester <' + self.mail + '>')[0],
                         '     9\t[name] <[email]>')
        self.assertEqual(self.displayed('git shortlog -s', '     9\tTester')[0], '     9\t[name]')
        self.assertEqual(self.displayed('git log --format=%ae | sort -u', self.mail)[0], '[email]')
        self.assertIsNone(self.filtered(self.event('git config -l', 'remote.origin.url=git@host.invalid:r'), self.env))

    def test_git_dates_use_fixed_offset_regardless_of_tool_zone(self):
        self.zone('America/Los_Angeles')
        samples = [
            ('Date:   Mon Dec 21 15:18:55 2026 +0800', 'Date:   Mon Dec 21 07:18:55 2026 +0000'),
            ('AuthorDate: 2026-07-02 10:00:00 +0800', 'AuthorDate: 2026-07-02 02:00:00 +0000'),
            ('CommitDate: 2026-03-08T10:00:00+00:00', 'CommitDate: 2026-03-08T10:00:00+00:00'),
            ('2026-03-08T09:59:59+00:00', '2026-03-08T09:59:59+00:00'),
            ('2026-01-01 09:45:00 +0545', '2026-01-01 04:00:00 +0000'),
            ('Mon, 21 Dec 2026 15:18:55 +0800', 'Mon, 21 Dec 2026 07:18:55 +0000'),
            ('1797837535 +0800', '1797837535 +0000'),
            ('\033[1mDate:\033[m   Mon Dec 21 15:18:55 2026 +0800', 'Date:   Mon Dec 21 07:18:55 2026 +0000'),
        ]
        data, expected = ['\r\n'.join(part) + '\r\n' for part in zip(*samples)]
        with mock.patch('builtins.open', wraps=open) as read:
            self.assertEqual(self.displayed('git log --format=fuller', data)[0], expected)
            self.assertEqual(sum(str(call.args[0]) == str(self.settings) for call in read.call_args_list), 0)
        self.zone('Asia/Kathmandu')
        self.assertEqual(self.displayed('git log -1 --format=%ai', samples[4][0])[0],
                         '2026-01-01 04:00:00 +0000')
        self.assertEqual(self.displayed('git log --pretty=raw', 'author Tester <x@y.test> 1797837535 +0800')[0],
                         'author [name] <[email]> 1797837535 +0000')

    def test_missing_zone_never_uses_the_device_default(self):
        raw = self.author + '\nDate:   Mon Dec 21 15:18:55 2026 +0800\n'
        for invalid in (None, 3, '../invalid', 'Missing/Zone'):
            self.zone(invalid)
            self.assertEqual(self.displayed('git log -1', raw)[0], self.masked_author + '\nDate:   Mon Dec 21 07:18:55 2026 +0000\n')
        for command in ('cat data', 'git show HEAD:sample', 'git diff', 'git log -1 #vps'):
            self.assertIsNone(self.filtered(self.event(command, raw), self.env))

        self.assertEqual(self.displayed('git log -p | tail -1', raw)[0], self.masked_author + '\nDate:   Mon Dec 21 07:18:55 2026 +0000\n')

    def test_blame_offsets_keep_source_and_unix_seconds(self):
        self.zone('America/Los_Angeles')
        stamp = '2026-12-21 15:18:55 +0800'
        data = '^abc1234 (Tester  ' + stamp + ' 1) ' + stamp + '\n'
        self.assertEqual(self.displayed('git blame sample.py', data)[0],
                         '^abc1234 ([name]  2026-12-21 07:18:55 +0000 1) ' + stamp + '\n')
        email = data.replace('Tester', '<' + self.mail + '>')
        self.assertEqual(self.displayed('git blame -e sample.py', email)[0],
                         '^abc1234 (<[email]>  2026-12-21 07:18:55 +0000 1) ' + stamp + '\n')
        data = 'author-time 1797837535\nauthor-tz +0800\ncommitter-time 1797837535\ncommitter-tz +0800\n\t' + stamp
        self.assertEqual(self.displayed('git blame --porcelain sample.py', data)[0],
                         data.replace('-tz +0800', '-tz +0000'))

    def test_preserve_commit_message_and_patch_including_secret_lookalikes(self):
        source = '    ' + self.author + '\ndiff --git a/a b/a\n--- a/a\n+++ b/a\n@@ -1 +1 @@\n+' + self.sample
        header = 'commit abcdef123\n' + self.author + '\n'
        masked = header.replace(self.author, self.masked_author)
        self.assertEqual(self.displayed('git log -p', header + source + header)[0], masked + source + masked)
        self.assertIsNone(self.filtered(self.event('git show HEAD', source), self.env))
        colored = header + '\033[1mdiff --git a/demo b/demo\033[m\n+' + self.sample
        self.assertEqual(self.displayed('git show --color=always HEAD', colored)[0],
                         colored.replace(self.author, self.masked_author, 1))
        self.assertIsNone(self.filtered(self.event('git show a0b1c2d', self.sample), self.env))
        self.assertEqual(self.displayed('git show --format=%an HEAD', 'Tester\n' + source[source.index('diff '):])[0],
                         '[identity]\n' + source[source.index('diff '):])
        for cmd in ('git log -p | grep Author', 'git log --patch | sort', 'git show HEAD | rg Author',
                    'git show --format=%an HEAD | grep Author', 'git log -p --format=%an | tail -1'):
            self.assertIsNone(self.filtered(self.event(cmd, '+' + self.sample), self.env))

    def test_actual_cross_zone_commit_only_changes_the_display(self):
        self.zone('America/Los_Angeles')
        with tempfile.TemporaryDirectory() as folder:
            env = dict(PATH=os.environ['PATH'], HOME=folder, LC_ALL='C', TZ='America/Los_Angeles',
                       GIT_CONFIG_NOSYSTEM='1', GIT_AUTHOR_DATE='1797837535 +0800',
                       GIT_COMMITTER_DATE='1797837535 +0800')

            def run(*args):
                return subprocess.run(args, cwd=folder, env=env, capture_output=True, check=True, timeout=10).stdout

            run('git', 'init', '-q', '--template=')
            run('git', 'config', 'user.name', 'Tester')
            run('git', 'config', 'user.email', self.mail)
            config = Path(folder, '.git/config').read_bytes()
            sample = b'Date:   Mon Dec 21 15:18:55 2026 +0800'
            Path(folder, 'demo').write_bytes(sample + b'\n')
            run('git', 'add', 'demo')
            tree = run('git', 'write-tree').decode().strip()
            commit = run('git', 'commit-tree', tree, '-m', sample.decode()).decode().strip()
            original = run('git', 'cat-file', 'commit', commit)
            self.assertEqual(original.count(b'1797837535 +0800'), 2)
            cmd = 'git show ' + commit + ' | tee result.patch'
            raw = run('/bin/bash', '-c', cmd)
            self.assertEqual(raw.count(sample), 3)
            shown = self.displayed(cmd, raw.decode())[0].encode()
            self.assertEqual(shown, raw.replace(sample, b'Date:   Mon Dec 21 07:18:55 2026 +0000', 1)
                             .replace(self.author.encode(), self.masked_author.encode(), 1))
            self.assertEqual(Path(folder, 'result.patch').read_bytes(), raw)
            self.assertEqual(run('git', 'cat-file', 'commit', commit), original)
            self.assertEqual(Path(folder, '.git/config').read_bytes(), config)
            for fmt in ('%s', '%B', '%b'):
                data = run('git', 'log', '-1', '--format=' + fmt, commit).decode()
                self.assertIsNone(self.filtered(self.event('git log --format=' + fmt, data), self.env))
            for fmt in ('%h %ai %s', '%H %ci %s', '%ad %s'):
                data = run('git', 'log', '-1', '--format=' + fmt, commit).decode()
                command = decide("git log -1 --format='" + fmt + "' " + commit)['command']
                result = self.displayed(command, data)[0]
                self.assertIn('07:18:55', result)
                self.assertTrue(result.endswith(sample.decode() + '\n'))
            for fmt in ('%ai', '%aI', '%ci', '%cI', '%aD', '%ad'):
                data = run('git', 'log', '-1', '--format=' + fmt, commit).decode()
                result = self.displayed('git log -1 --format=' + fmt + ' ' + commit, data)[0]
                self.assertIn('07:18:55', result)
                self.assertIn('+0000', result.replace(':', ''))

    def test_actual_git_output_and_redirect_stay_byte_exact(self):
        with tempfile.TemporaryDirectory() as folder:
            env = dict(PATH=os.environ['PATH'], HOME=folder, LC_ALL='C', GIT_CONFIG_NOSYSTEM='1',
                       GIT_AUTHOR_DATE='1797837535 +0000', GIT_COMMITTER_DATE='1797837535 +0000')

            def run(*args):
                return subprocess.run(args, cwd=folder, env=env, capture_output=True, check=True, timeout=10).stdout

            run('git', 'init', '-q', '--template=')
            run('git', 'config', '--local', 'user.name', 'Tester')
            run('git', 'config', '--local', 'user.email', self.mail)
            config = Path(folder, '.git/config').read_bytes()
            self.assertEqual(self.displayed('git config user.name', run('git', 'config', 'user.name').decode())[0],
                             '[redacted]\n')
            source = (self.sample + 'print("original")\n').encode()
            project = Path(folder)
            (project / 'sample.py').write_bytes(source)
            run('git', 'add', 'sample.py')
            tree = run('git', 'write-tree').decode().strip()
            commit = run('git', 'commit-tree', tree, '-m', 'initial').decode().strip()
            command = 'git show --color=always ' + commit + ' | tee saved.patch'
            raw = run('/bin/bash', '-c', command)
            self.assertIn(self.mail.encode(), raw)
            displayed = self.displayed(command, raw.decode())[0].encode()
            before, patch = raw.split(b'diff --git ', 1)
            self.assertEqual(displayed, before.replace(self.author.encode(), self.masked_author.encode())
                             + b'diff --git ' + patch)
            identity = run('git', 'log', '-1', '--format=%an <%ae> %cn <%ce>', commit).decode()
            self.assertEqual(identity, f'Tester <{self.mail}> Tester <{self.mail}>\n')
            self.assertEqual(self.displayed('git log -1 --format="%an <%ae> %cn <%ce>" ' + commit, identity)[0],
                             '[identity]\n')
            self.assertEqual(Path(folder, '.git/config').read_bytes(), config)
            self.assertEqual((project / 'saved.patch').read_bytes(), raw)
            self.assertEqual((project / 'sample.py').read_bytes(), source)
            blob = run('git', 'show', commit + ':sample.py').decode()
            self.assertIsNone(self.filtered(self.event('git show ' + commit + ':sample.py', blob), self.env))
            blob_id = run('git', 'rev-parse', commit + ':sample.py').decode().strip()
            for cmd in ('git show -s --format=%an ' + blob_id,
                        'git show --format=%an ' + commit + ' | grep Author',
                        'git log -p --format=%an ' + commit + ' | tail -2'):
                raw = run('/bin/bash', '-c', cmd).decode()
                self.assertTrue(raw)
                self.assertIsNone(self.filtered(self.event(cmd, raw), self.env))
            blame = run('git', 'blame', commit, '--', 'sample.py').decode()
            masked = self.displayed('git blame ' + commit + ' -- sample.py', blame)[0]
            self.assertEqual(masked, blame.replace('(Tester ', '([name] '))
            (project / 'sample.py').write_bytes(source + b'last line')
            run('git', 'add', 'sample.py')
            other = run('git', 'commit-tree', run('git', 'write-tree').decode().strip(),
                        '-p', commit, '-m', 'second').decode().strip()
            command = 'git log -p --format=%an ' + other
            raw = run('/bin/bash', '-c', command).decode()
            self.assertEqual(raw.splitlines().count('Tester'), 2)
            self.assertEqual(self.displayed(command, raw)[0], raw.replace('Tester\n', '[identity]\n'))

    def test_blame_only_attribution_is_changed(self):
        code = 'print("' + self.mail + '", "' + self.project + '")'
        line = '^ab124a3 (Test Name    2026-01-01 12:01:02 +0000  1) ' + code
        self.assertEqual(self.displayed('git blame script.py', line)[0], line.replace('Test Name', '[name]'))
        line = 'author Test Name\ncommitter Tester\n\tauthor Test Name'
        self.assertEqual(self.displayed('git blame --porcelain script.py', line)[0],
                         'author [name]\ncommitter [name]\n\tauthor Test Name')
        line = 'ab124a3 (<' + self.mail + '> 2026-01-01 1) ' + code
        self.assertEqual(self.displayed('git blame -e script.py', line)[0], line.replace(self.mail, '[email]', 1))
        line = 'author-mail <' + self.mail + '>\n\t' + code
        self.assertEqual(self.displayed('git blame --porcelain script.py', line)[0],
                         line.replace(self.mail, '[email]', 1))

    def test_project_path_display_and_shell_variables_have_no_device_labels(self):
        for root in (self.project, self.mount):
            self.assertEqual(self.displayed('pwd', root + '\n')[0], '[project]\n')
            self.assertEqual(self.displayed('git rev-parse --show-toplevel', root)[0], '[project]')
        output = f'MAC_PROJECT_DIR={self.project}\nMAC_PROJECT_MOUNT={self.mount}\nMAC_PROJECT_PEER=sample\n'
        self.assertEqual(self.displayed('env', output)[0], '[redacted]\n' * 3)
        self.assertIsNone(self.filtered(self.event('cat config.txt', output), self.env))

    def test_environment_and_remote_credentials(self):
        env = ('LANG=en_US.UTF-8\nHOME=/Users/tester\nSSH_CONNECTION=sample\n'
               'EXAMPLE_TOKEN=sample\nCUSTOM_VAR=sample\ncontinued\nTZ=UTC\n')
        for cmd in ('env', 'printenv', 'export -p', 'set', 'env | grep -i TOKEN', 'printenv | rg TOKEN'):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.displayed(cmd, env)[0], 'LANG=en_US.UTF-8\nHOME=~\nSSH_CONNECTION=[redacted]\n'
                                 'EXAMPLE_TOKEN=[redacted]\nCUSTOM_VAR=[redacted]\n[redacted]\nTZ=UTC\n')
        for cmd in ('whoami', 'hostname', 'id -un', 'printenv CUSTOM_VAR', 'echo "$EXAMPLE_TOKEN"'):
            self.assertEqual(self.displayed(cmd, 'sample\n')[0], '[redacted]\n')
        self.assertEqual(self.displayed('echo "$HOME"', '/Users/tester')[0], '~')
        self.assertEqual(self.displayed('git remote -v', 'origin https://login:sample@repo.invalid/r?token=sample&x=1')[0],
                         'origin https://[redacted]@repo.invalid/r?token=[redacted]&x=1')
        config = 'file:/Users/tester/.gitconfig\thttp.https://example.invalid/.extraheader=Bearer example\n'
        self.assertEqual(self.displayed('git config --list --show-origin', config)[0],
                         'file:~/.gitconfig\thttp.https://example.invalid/.extraheader=[redacted]\n')

    def test_network_identifiers_and_interpreter_source(self):
        self.assertEqual(self.displayed('ipconfig getifaddr en0', '192.168.1.2\n')[0], '[local network]\n')
        stderr = 'error: 100.65.1.2:22, 192.168.1.10, 172.16.2.3, 10.0.0.9, 127.0.0.1\n'
        expected = 'error: [local-ip]:22, [local-ip], [local-ip], [local-ip], 127.0.0.1\n'
        self.assertEqual(self.displayed('python3 example.py', self.sample, stderr), (self.diagnostic, expected))
        self.assertEqual(self.displayed('curl -v example.invalid', self.sample, '> Authorization: example\n'),
                         (self.diagnostic, '> Authorization: [redacted]\n'))

    def test_toolchain_diagnostic_frames_and_headers(self):
        err = '  File "' + self.project + '/demo.py", line 7\n    print("/Users/tester")\n'
        stdout = 'error: /Users/tester/src/file:30\nAuthorization: Bearer sample\n> Cookie: sample\n'
        self.assertEqual(self.displayed('npm test', stdout, err),
                         ('error: ~/src/file:30\nAuthorization: [redacted]\n> Cookie: [redacted]\n',
                          err.replace(self.project, '[project]')))

    def test_node_file_urls_and_combined_identity_queries(self):
        err = '    at main (' + Path(self.project).as_uri() + '/index.js:12:9)\n'
        self.assertEqual(self.displayed('node index.js', 'process.exit(1)', err),
                         ('process.exit(1)', '    at main (file://[project]/index.js:12:9)\n'))
        self.assertEqual(self.displayed('pwd && hostname', self.project + '\ntester\n')[0], '[redacted]\n')
        self.assertEqual(self.displayed('pwd && env', self.project + '\nCUSTOM_VAR=sample\n')[0],
                         '[redacted]\nCUSTOM_VAR=[redacted]\n')
        self.assertEqual(self.displayed('ls -al', '-rw-r--r--@ 1 tester staff 42 Jan 12 12:00 demo.py')[0],
                         '-rw-r--r--@ 1 [owner] [group] 42 Jan 12 12:00 demo.py')

    def test_only_common_identity_and_time_queries_are_added(self):
        for command in ('git config user.name; date', 'hostname; date; locale', 'whoami && date'):
            self.assertEqual(self.displayed(command, 'example\nFri Dec 25\n')[0], '[redacted]\n')
        for command in ('date', 'locale', 'uname -s', 'hostname; date; cat sample', 'date "+%Y"; hostname'):
            self.assertEqual(self.displayed(command, self.sample)[0], self.diagnostic)

    def test_host_queries_and_ip_responses(self):
        for command in ('uname -a', 'scutil --get ComputerName', 'sysctl -n kern.hostname',
                        'python3 -c "import socket; print(socket.gethostname())"',
                        'curl -s example.invalid | jq -r .city',
                        'readlink /etc/localtime', 'defaults read -g AppleLanguages', 'dscl . -read /Users/test'):
            self.assertEqual(self.displayed(command, 'sample\n')[0], '[redacted]\n')
        for command in ('networksetup -getinfo Wi-Fi', 'ifconfig en0', 'scutil --dns'):
            self.assertEqual(self.displayed(command, 'sample\n')[0], '[local network]\n')
        for command in ('curl -s https://example.invalid', 'python3 addr.py', 'node inspect.js',
                        'curl -s example.invalid | jq -r .ip'):
            for raw in ('203.0.113.5', '2001:db8::1', 'fe80::123%en0'):
                self.assertEqual(self.displayed(command, raw + '\n')[0], '[ip]\n')
            for value in ('127.0.0.1', '::1', '1.0.0', 'v2.0.1.1', 'const ip = "203.0.113.5"'):
                self.assertIsNone(self.filtered(self.event(command, value), self.env))

    def test_json_preserves_unrelated_fields_spacing_and_literals(self):
        raw = ('{\n  "ip": "203.0.113.9", "city":"Sample City", "lat":-10.1, "timezone":"Test/Area",\n'
               '  "data":[{"access_token":"opaque","email":"x@y.test","ok":true}], "count": 2.5000\n}\n')
        want = ('{\n  "ip": "[ip]", "city":"[location]", "lat":"[location]", "timezone":"[redacted]",\n'
                '  "data":[{"access_token":"[redacted]","email":"[email]","ok":true}], "count": 2.5000\n}\n')
        for command in ('curl -s https://example.invalid', 'python3 api.py', "python3 - <<'PY'\nprint(1)\nPY", 'npm test'):
            self.assertEqual(self.displayed(command, raw)[0], want)
        for command in ('cat data.json', 'git diff', 'git show HEAD:data.json', 'rg ip data.json',
                        'python3 -c \'print(open("sample.json").read())\'',
                        'python3 - <<PY\nprint(Path("sample.json").read_text())\nPY',
                        'node -e \'console.log(fs.readFileSync("sample.json"))\'',
                        'python3 api.py #vps'):
            self.assertIsNone(self.filtered(self.event(command, raw), self.env))
        raw = '{"city":"Example","location":"warehouse","code":"token=unchanged"}'
        self.assertIsNone(self.filtered(self.event('python3 report.py', raw), self.env))

    def test_structured_records_in_runtime_output(self):
        raw = ('{"ip":"203.0.113.9","city":"Demo","timezone":"Test/Zone",\n'
               ' "items":[{"access_token":"fake","email":"x@y.test"}],"n":2.5000}')
        want = ('{"ip":"[ip]","city":"[location]","timezone":"[redacted]",\n'
                ' "items":[{"access_token":"[redacted]","email":"[email]"}],"n":2.5000}')
        for cmd in ('python3 api.py', 'echo start && python3 api.py', 'node demo.js', 'cat worker.log',
                    'npm test', 'curl -s https://example.invalid', 'cd demo && python3 api.py'):
            for label in ('', 'response: ', '[INFO] ', '响应：', 'INFO ', '[12:00:01] INFO response: '):
                with self.subTest(cmd=cmd, label=label):
                    text = 'start\r\n' + label + raw + '\n{"city":"warehouse"}\ndone\n'
                    self.assertEqual(self.displayed(cmd, text)[0], text.replace(raw, want))
        self.assertEqual(self.displayed('python3 api.py', '', 'info\n' + raw + '\nend')[1],
                         'info\n' + want + '\nend')

    def test_python_dict_values_preserve_unrelated_bytes(self):
        raw = repr({'标签': "don't", 'ip': '203.0.113.7', 'city': 'Demo', 'userName': 'fake',
                    'items': [{'access_token': ['fake'], 'ok': True, 'timeZone': None}],
                    'sample': '{"email":"literal"}', 'value': -3.5})
        want = repr({'标签': "don't", 'ip': '[ip]', 'city': '[location]', 'userName': '[redacted]',
                     'items': [{'access_token': '[redacted]', 'ok': True, 'timeZone': '[redacted]'}],
                     'sample': '{"email":"literal"}', 'value': -3.5})
        text = 'response: ' + raw + '\r\ndone\n'
        self.assertEqual(self.displayed('python3 api.py', text)[0], text.replace(raw, want))

    def test_same_runtime_data_through_real_shell_and_hook(self):
        raw = {'username': 'test', 'hostname': 'box.invalid', 'email': 'x@y.invalid',
               'ip': '203.0.113.7', 'timezone': 'Sample/Zone', 'access_token': 'fake', 'ok': True}
        want = {k: {'email': '[email]', 'ip': '[ip]', 'ok': True}.get(k, '[redacted]') for k in raw}
        for label in ('', 'response: ', '[INFO] profile: ', 'stdout ', 'worker ', '2026-01-01 12:00:00 INFO user '):
            message = label + json.dumps(raw)
            for cmd in (r"printf '%s\n' " + shlex.quote(message), 'echo ' + shlex.quote(message),
                        "set -euo pipefail\npython3 -I -B - <<'PY'\nprint(" + repr(message) + ')\nPY'):
                with self.subTest(cmd=cmd):
                    executable = ['/bin/bash', '--noprofile', '--norc', '-c', cmd]
                    text = subprocess.check_output(executable, env={'PATH': '/usr/bin:/bin'}, text=True)
                    self.assertEqual(text, message + '\n')
                    for original in (cmd, decide(cmd)['command']):
                        self.assertEqual(self.displayed(original, text)[0], label + json.dumps(want) + '\n')

    def test_timestamped_logs_keep_order_numbers_whitespace_and_literal_code(self):
        prefix = '2026-01-01T12:34:56.123+09:00 [INFO] user '
        raw = ('[{\r\n  "access_token":"fake", "password": "test", "order":123, "amount":9.70,\n'
               '  "items":[{"email":"demo@example.invalid"}],"ok":false,"code":"token=literal"\n}]\r\n')
        expected = raw.replace('"fake"', '"[redacted]"').replace('"test"', '"[redacted]"').replace(
            'demo@example.invalid', '[email]')
        line = prefix + raw + "worker {'language': 'x', 'count': 2}\n"
        shown = prefix.replace('+09:00', '[timezone]') + expected + "worker {'language': '[redacted]', 'count': 2}\n"
        for cmd in ('python3 demo.py', 'node demo.js', 'printf "%s" demo', 'npm test', 'cat logs.jsonl'):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.displayed(cmd, line, line), (shown, shown))

    def test_plain_messages_mask_addresses_and_timezones_in_both_streams(self):
        raw = ('Connected to 203.0.113.7:22 and [2001:db8::7] as demo+test@example.invalid in /Users/demo/src.\r\n'
               'User ::ffff:192.0.2.8; mail demo@example.invalid; site https://example.invalid\n'
               'From /Users/demo/a to 203.0.113.7.\n'
               'Sat Jan  1 00:00:00 TST +0900 2000\n2026-01-01T12:34:56-04:00 Test/Zone\n'
               'TST +0900\n+09:00 Test/Zone\nnpm ERR! 203.0.113.7 password: synthetic\n')
        want = ('Connected to [ip]:22 and [[ip]] as [email] in ~/src.\r\n'
                'User [ip]; mail [email]; site https://example.invalid\nFrom ~/a to [ip].\n'
                'Sat Jan  1 00:00:00 [timezone] 2000\n2026-01-01T12:34:56[timezone]\n'
                '[timezone]\n[timezone]\nnpm ERR! [ip] password: [redacted]\n')
        for cmd in ('python3 demo.py', 'node demo.js', 'echo demo', 'set -e\npython3 a.py', 'npm run build'):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.displayed(cmd, raw, raw), (want, want))

    def test_prefix_cannot_disable_header_or_address_redaction(self):
        raw = ('Authorization: Bearer fake {"ok":true}\nworker 203.0.113.7 {"token":"fake"}\n'
               'Cookie: {"nested":"fake"}\n/Users/demo/file(1).txt\n')
        want = ('Authorization: [redacted] {"ok":true}\nworker [ip] {"token":"[redacted]"}\n'
                'Cookie: [redacted]\n~/file(1).txt\n')
        self.assertEqual(self.displayed('python3 demo.py', raw, raw), (want, want))

    def test_real_compounds_keep_the_producers_result_in_either_stream(self):
        record = ('worker {"username":"demo","email":"x@y.invalid","ip":"203.0.113.7",'
                  '"access_token":"fake","order":17,"amount":99.80,"ok":true}\n'
                  'ControlSocket /home/demo/.ssh/cvm-test already exists, disabling multiplexing\n'
                  'worker Cookie: session=fake\nserver zone TST +0900\n')
        masked = ('worker {"username":"[redacted]","email":"[email]","ip":"[ip]",'
                  '"access_token":"[redacted]","order":17,"amount":99.80,"ok":true}\n'
                  'ControlSocket [ssh-path] already exists, disabling multiplexing\n'
                  'worker Cookie: [redacted]\nserver zone [timezone]\n')
        emit = 'printf %s ' + shlex.quote(record)
        for template in ('EMIT', '{ EMIT; }', '(EMIT)', 'true; { EMIT; }', 'EMIT | cat',
                         '( { EMIT; } 2>/dev/null )', 'if command -v printf >/dev/null; then EMIT; fi',
                         'for n in a; do EMIT; done', 'while true; do EMIT; break; done',
                         'until false; do EMIT; break; done', 'if [ 1 = 1 ]; then EMIT; fi',
                         'if false; then :; elif [[ a == a ]]; then EMIT; else :; fi',
                         'sample() { EMIT; }; sample', 'function sample { EMIT; }; sample',
                         'case a in a|b) EMIT;; *) :;; esac',
                         'for ((n=0; n<1; n++)); do EMIT; done',
                         'for ((n=0; n<=0; ++n)); do EMIT; done',
                         'n=0; while ((n <= 0)); do EMIT; ((++n)); done',
                         'n=0; while [ "$n" -lt 1 ]; do EMIT; n=$((n+1)); done',
                         'set -e\nsample () {\n for n in a; do\n  if true; then (EMIT); fi\n done\n}\nsample',
                         'true && ( { EMIT; } | cat )', 'bash -c ' + shlex.quote('{ ' + emit + '; }')):
            for redirect in ('', ' 1>&2'):
                cmd = template.replace('EMIT', emit) + redirect
                with self.subTest(template=template, redirect=redirect):
                    run = subprocess.run(['/bin/bash', '--noprofile', '--norc', '-c', cmd],
                                         env={'PATH': '/usr/bin:/bin'}, text=True, capture_output=True,
                                         check=True, timeout=5)
                    self.assertEqual((run.stdout, run.stderr), ('', record) if redirect else (record, ''))
                    for original in (cmd, decide(cmd)['command']):
                        self.assertEqual(self.displayed(original, run.stdout, run.stderr),
                                         ('', masked) if redirect else (masked, ''))

    def test_sensitive_headers_and_timezones_after_prose(self):
        raw = ('2026-01-01 12:00:00 INFO Authorization: Bearer fake_token\r\n'
               'request header Authorization: Bearer fake_token sent\nworker Cookie: session=fake_session; key=two\n'
               'worker Set-Cookie: session=fake; Path=/\n[debug] client proxy-authorization: Basic fake\n'
               'server zone TST +0900\nserver zone +09:00 Test/Zone\n'
               'server zone TST -0430 after startup\nrequest from demo@example.invalid Authorization: Bearer fake\n'
               'worker access_token=fake order=17 ok=true\n2026-01-01 12:00:00 INFO password: fake\n'
               'worker username=demo ip=203.0.113.7 ok=true\nclient Authorization:Bearer fake\n'
               'server zone TST +0900 worker {"token":"fake","amount":99.80}\n')
        want = ('2026-01-01 12:00:00 INFO Authorization: [redacted]\r\n'
                'request header Authorization: [redacted]\nworker Cookie: [redacted]\n'
                'worker Set-Cookie: [redacted]\n[debug] client proxy-authorization: [redacted]\n'
                'server zone [timezone]\nserver zone [timezone]\n'
                'server zone [timezone] after startup\nrequest from [email] Authorization: [redacted]\n'
                'worker access_token=[redacted] order=17 ok=true\n2026-01-01 12:00:00 INFO password: [redacted]\n'
                'worker username=[redacted] ip=[ip] ok=true\nclient Authorization:[redacted]\n'
                'server zone [timezone] worker {"token":"[redacted]","amount":99.80}\n')
        for cmd in ('printf %s sample', 'python3 demo.py', 'node app.js', 'npm test', 'cat worker.log',
                    '{ printf %s sample; }', 'for n in 1; do python3 demo.py; done', 'pwd; { printf x; }'):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.displayed(cmd, raw, raw), (want, want))

    def test_compounds_only_preserve_known_file_reads(self):
        raw = ('-rw-r--r-- 1 user group 25 Jan 12 12:00 a\nworker Cookie: session=fake\n'
               'server zone TST +0900\nstdout {"password":"literal"}\n')
        for cmd in ('{ cat demo.py; }', '(rg token src)', 'for x in a; do sed -n 1p demo.py; done',
                    'if true; then git diff; fi', 'f() { cat sample.json; }; f', '(python3 api.py) #vps'):
            self.assertIsNone(self.filtered(self.event(cmd, raw), self.env), cmd)
        for cmd in ('case a in a) cat demo.py;; *) printf x;; esac', 'printf x | cat sample.py >&2',
                    'printf x | cat 1 >&2', 'printf x | cat < demo.py', 'while read line; do echo "$line"; done < demo.py',
                    'if false; then ls -la; else cat demo.py; fi', '{ python3 test.py; cat demo.py; }',
                    'f() { pwd; }; cat demo.py', '( ( cat demo.py ) ); printf x',
                    '{ cat <<EOF\n' + raw + 'EOF\n}', '{ printf "%s" "$(cat demo.py)"; }',
                    'if true; then unknown; fi'):
            with self.subTest(cmd=cmd):
                shown = self.displayed(cmd, raw, raw)
                for stream in shown:
                    self.assertNotIn('session=fake', stream)
                    self.assertNotIn('literal', stream)
        code = ('const s = "worker Cookie: session=fake";\nprint("server zone TST +0900")\n'
                'return "Authorization: Bearer literal"\n# server zone +09:00 Test/Zone\n'
                '+request header Authorization: Bearer fake\n-logger Cookie: session=fake\n'
                'export access_token=literal\nconst token="fake";\nlet password="literal";\n'
                'echo access_token=literal\nprintf "worker Cookie: session=fake"\n'
                'order USD +0900\nversion 1.2.3.4\n')
        self.assertIsNone(self.filtered(self.event('cat test.sh', code), self.env))
        expected = (code.replace('Bearer literal', '[redacted]').replace('+09:00 Test/Zone', '[timezone]')
                    .replace('Bearer fake', '[redacted]').replace('-logger Cookie: session=fake', '-logger Cookie: [redacted]')
                    .replace('access_token=literal', 'access_token=[redacted]')
                    .replace('printf "worker Cookie: session=fake"', 'printf "worker Cookie: [redacted]"'))
        for cmd in ('(printf %s sample)', '{ node foo.js; }', 'python3 sample.py'):
            self.assertEqual(self.displayed(cmd, code, code), (expected, expected))

    def test_explicit_identity_redirection_is_private_on_stderr(self):
        for cmd in ('if true; then whoami; fi 1>&2', '{ hostname >&2; }', '(git config user.name) >&2',
                    'f() { local tag=fake; printf "%s" "$tag"; }; f >&2'):
            with self.subTest(command=cmd):
                self.assertEqual(self.displayed(cmd, '', 'demo\n'), ('', '[redacted]\n'))
        self.assertEqual(self.displayed('{ whoami; }', 'demo', 'warning\n'), ('[redacted]', 'warning\n'))
        self.assertEqual(self.displayed('printf \'{"ok":"%s"}\' "$API_KEY"', '{"ok":"fake"}')[0], '[redacted]')

    def test_tee_keeps_compound_output_intact_on_disk(self):
        raw = 'worker Cookie: session=fake\nserver zone TST +0900\n'
        cmd = '{ printf %s ' + shlex.quote(raw) + '; } | tee sample.py'
        shown = 'worker Cookie: [redacted]\nserver zone [timezone]\n'
        with tempfile.TemporaryDirectory() as root:
            shell = ['/bin/bash', '--noprofile', '--norc', '-c']
            for command, expected in [(cmd, shown), ('for f in sample.py; do cat "$f"; done', raw)]:
                out = subprocess.check_output(shell + [command], cwd=root, env={'PATH': '/usr/bin:/bin'}, timeout=5)
                self.assertEqual(out, raw.encode())
                event = self.event(decide(command)['command'], out.decode())
                result = self.filtered(event, self.env)
                actual = result['hookSpecificOutput']['updatedToolOutput'] if result else event['tool_response']
                self.assertEqual(actual['stdout'], expected)
            self.assertEqual(Path(root, 'sample.py').read_bytes(), raw.encode())

    def test_repeated_paths_build_one_matcher_and_preserve_project_suffixes(self):
        env = dict(self.env, MAC_PROJECT_DIR='/Users/demo/project')
        line = 'From /Users/demo/project/src in /Users/demo/bin\n'
        with mock.patch.object(mac_output, 'path_filter', wraps=mac_output.path_filter) as prepare:
            result = self.filtered(self.event('python3 demo.py', line * 100), env)
        self.assertEqual(result['hookSpecificOutput']['updatedToolOutput']['stdout'],
                         'From [project]/src in ~/bin\n' * 100)
        prepare.assert_called_once()

    def test_ssh_multiplex_warnings_keep_reason_and_file_stdout(self):
        socket = '/home/demo/.ssh/cvm-b0123'
        warning = ('ControlSocket ' + socket + ' already exists, disabling multiplexing\r\n'
                   'muxserver_listen: link mux listener ' + socket + '.tmp => ' + socket + ': File exists\n'
                   'Control socket connect(' + socket + '): Connection refused\n'
                   'unix_listener: cannot bind to path ' + socket + ': No such file or directory\n')
        safe = warning.replace(socket + '.tmp', '[ssh-path]').replace(socket, '[ssh-path]')
        for cmd in ('cat example.py', 'rg message .', 'git diff', 'cat sample.json'):
            self.assertEqual(self.displayed(cmd, warning, warning), (warning, safe))
        self.assertEqual(self.displayed('python3 api.py', warning, warning), (safe, safe))
        self.assertEqual(self.displayed('ls -l', warning, warning), (safe, safe))

    def test_free_text_does_not_rewrite_source_or_version_strings(self):
        code = ('const x = {"token":"literal"};\nreturn {"token":"literal"}\nyield [{"ip":"203.0.113.7"}]\n'
                'print("demo@example.invalid /Users/demo 203.0.113.7")\n'
                '# From 203.0.113.7\n+stdout {"token":"literal"}\n'
                'version 1.2.3.4, v1.2.3.4 at 127.0.0.1 and ::1, order 123.456.780.900\n')
        logs = 'stdout {"token":"literal"}\ndemo@example.invalid from 203.0.113.7\n'
        self.assertIsNone(self.filtered(self.event('cat test.py', code), self.env))
        expected = code.replace('return {"token":"literal"}', 'return {"token":"[redacted]"}').replace(
            'yield [{"ip":"203.0.113.7"}]', 'yield [{"ip":"[ip]"}]').replace('# From 203.0.113.7', '# From [ip]').replace(
            '+stdout {"token":"literal"}', '+stdout {"token":"[redacted]"}')
        for cmd in ('python3 api.py', 'printf "%s" demo'):
            self.assertEqual(self.displayed(cmd, code, code), (expected, expected))
        for cmd in ('cat sample.json', 'cat a.py', 'rg x .', 'git diff'):
            self.assertIsNone(self.filtered(self.event(cmd, logs), self.env))
        self.assertEqual(self.displayed('python3 api.py && cat a.py', logs + code)[0],
                         'stdout {"token":"[redacted]"}\n[email] from [ip]\n' + expected)

    def test_identity_objects_keep_business_data_and_marked_logs_mask_addresses(self):
        raw = {'user': {'id': 12, 'email': 'dev@example.invalid'}, 'host': {'ok': True},
               'actor': {'user': 'demo', 'host': 'box.invalid'}}
        want = {'user': {'id': 12, 'email': '[email]'}, 'host': {'ok': True},
                'actor': {'user': '[redacted]', 'host': '[redacted]'}}
        for command in ('printf "%s" sample', 'python3 api.py'):
            for encode in (repr, json.dumps):
                text = '[INFO] connected from 203.0.113.7 as dev@example.invalid\n' + encode(raw)
                expected = '[INFO] connected from [ip] as [email]\n' + encode(want)
                self.assertEqual(self.displayed(command, text)[0], expected)

    def test_runtime_fields_dates_and_paths_between_records(self):
        raw = ('start\n[INFO] username=demo hostname=box.invalid email=demo@example.invalid '
               'ip=203.0.113.7 timezone=Sample/Zone access_token="demo text" ok=true\r\n'
               'profile: {"LANG":"xx_YY","timeZone":"Example/Zone","code":"email=x"}\n'
               'hostname: machine.invalid\nemail: demo@example.invalid\nip: 2001:db8::1\n'
               'timezone=Test/Zone\naccess_token=demo\n/Users/demo/project\n'
               'Sat Jan  1 00:00:00 XYZ 2000\n{"ok":true}\nend')
        want = ('start\n[INFO] username=[redacted] hostname=[redacted] email=[email] '
                'ip=[ip] timezone=[redacted] access_token="[redacted]" ok=true\r\n'
                'profile: {"LANG":"[redacted]","timeZone":"[redacted]","code":"email=x"}\n'
                'hostname: [redacted]\nemail: [email]\nip: [ip]\n'
                'timezone=[redacted]\naccess_token=[redacted]\n~/project\n'
                'Sat Jan  1 00:00:00 [timezone] 2000\n{"ok":true}\nend')
        for command in ('python3 api.py', 'node sample.js', 'printf "%s" demo', 'npm run dev', 'npm start',
                        'set -e\npython3 api.py', 'cat worker.log', 'npm test'):
            with self.subTest(command=command):
                self.assertEqual(self.displayed(command, raw, raw), (want, want))

    def test_runtime_records_keep_code_and_shell_data(self):
        code = ('const test = {"email":"x@test.invalid"};\nusername = "demo"\nuser = current_user\n'
                'access_token="literal"\nprint("hostname=demo")\n+ip=203.0.113.7\n'
                '  File "literal.py", line 3\n    access_token=literal\n')
        self.assertIsNone(self.filtered(self.event('cat sample.py', code), self.env))
        expected = (code.replace('= "demo"', '= "[redacted]"').replace('current_user', '[redacted]')
                    .replace('literal"', '[redacted]"').replace('203.0.113.7', '[ip]')
                    .replace('access_token=literal', 'access_token=[redacted]'))
        for cmd in ('python3 demo.py', 'printf "%s" example', 'echo example'):
            self.assertEqual(self.displayed(cmd, code)[0], expected)
        text = 'hostname=demo ip=203.0.113.7\n/Users/demo/project\n{"token":"sample"}\n'
        for cmd in ('cat config.py', 'set -e\ncat config.py', 'git diff', 'rg name .'):
            self.assertIsNone(self.filtered(self.event(cmd, text), self.env))
        for cmd in ('set -eu\npython3 api.py\ncat example.py', 'printf "%s" "$(cat config.py)"'):
            self.assertEqual(self.displayed(cmd, text)[0], 'hostname=[redacted] ip=[ip]\n~/project\n{"token":"[redacted]"}\n')

    def test_fields_with_delimiters_and_location_keep_neighboring_values(self):
        data = ('trace: username=demo,host=sample;email=x@y.invalid ok=true\n'
                'IP address: 203.0.113.4, City: Sample City, ok: 1\n'
                'ip=203.0.113.5 city=Test City token=sample count=2\n'
                'Time zone: Test/Zone\nLC_ALL=xx_YY\n')
        want = ('trace: username=[redacted],host=[redacted];email=[email] ok=true\n'
                'IP address: [ip], City: [location], ok: 1\n'
                'ip=[ip] city=[location] token=[redacted] count=2\n'
                'Time zone: [redacted]\nLC_ALL=[redacted]\n')
        for cmd in ('printf "%s" sample', 'python3 sample.py', 'cat demo.log', 'npm run build'):
            self.assertEqual(self.displayed(cmd, data)[0], want)
        log = 'username=demo trace=http://test:secret@example.invalid'
        self.assertEqual(self.displayed('cat demo.log', log)[0], 'username=[redacted] trace=http://[redacted]@example.invalid')

    def test_setup_heredoc_and_runtime_record_keep_separate_roles(self):
        sample = '{"email":"x@y.test","token":"one","token":"two"}'
        for first in ("cat > demo.py <<'PY'", 'cat <<PY > demo.py'):
            cmd = first + '\nprint(1)\nPY\npython3 demo.py'
            self.assertEqual(self.displayed(decide(cmd)['command'], sample)[0],
                             '{"email":"[email]","token":"[redacted]","token":"[redacted]"}')
        for cmd in ('cat <<PY\n' + sample + '\nPY', 'bash <<EOF\ncat example.py\nEOF'):
            self.assertEqual(self.displayed(cmd, sample)[0], '{"email":"[email]","token":"[redacted]","token":"[redacted]"}')
        self.assertIsNone(self.filtered(self.event('cat > demo.py <<PY\nprint(1)\nPY\ncat demo.py', sample), self.env))

    def test_mixed_logs_do_not_hide_unrelated_values_or_skip_adjacent_headers(self):
        raw = ('Authorization: Bearer fake\n[INFO] {"ip":"203.0.113.7","city":"Sample"}\n'
               'Cookie: fake\n{"city":"warehouse","info":"literal"}\n')
        self.assertEqual(self.displayed('cat sample.log', raw)[0],
                         'Authorization: [redacted]\n[INFO] {"ip":"[ip]","city":"[location]"}\n'
                         'Cookie: [redacted]\n{"city":"warehouse","info":"literal"}\n')

    def test_listing_in_compounds_only_changes_owner_columns(self):
        raw = ('total 8\n  drwxr-xr-x+  2 user_a  group_b   64 Jan 12 12:00 .\r\n'
               '-rw-r--r--@ 1 user_a group_b 1.2K Jan 12 12:00 a b.py\n')
        want = raw.replace('user_a', '[owner]').replace('group_b', '[group]')
        for cmd in ('ls -la', 'mkdir -p demo && ls -la demo', 'cd demo && /bin/ls -lah',
                    'set -e\nls -la', 'set -eu -o pipefail\nfolder=demo\nls -la "$folder"',
                    'set -euo pipefail\nd=$(mktemp -d)\nls -la "$d"',
                    'set -eu\nmkdir demo\ntouch demo/sample.py\nls -la demo\nrm -rf demo',
                    'env LC_ALL=C ls -l demo', 'ls -la | head -n 3', 'ls -la | cat',
                    'mkdir -p demo\ncat > demo/a <<EOF\nok\nEOF\nls -la demo'):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.displayed(cmd, raw)[0], want)
                self.assertEqual(self.displayed(decide(cmd)['command'], raw)[0], want)
        code = 'const sample = {"access_token":"literal"};\n' + self.sample + raw
        self.assertEqual(self.displayed('ls -la && cat demo.py', raw + code)[0], want + code)
        self.assertEqual(self.displayed('pwd; ls -la; cat demo.py', self.project + '\n' + raw + code)[0],
                         '[project]\n' + want + code)
        record = '{"ip":"203.0.113.7"}\n'
        plain = '-rw-r--r-- 1 demo staff 8 Jan 12 12:00 README\n'
        masked = plain.replace('demo staff', '[owner] [group]')
        self.assertEqual(self.displayed('printf "%s" sample\nls -l', record + plain)[0],
                         '{"ip":"[ip]"}\n' + masked)
        self.assertEqual(self.displayed('ls -l && python3 api.py', plain + 'ok')[0], masked + 'ok')
        self.assertEqual(self.displayed('ls -la && python3 api.py', raw + record)[0], want + '{"ip":"[ip]"}\n')
        self.assertEqual(self.displayed('python3 - <<PY\nprint(1)\nPY\nls -la', record + raw)[0],
                         '{"ip":"[ip]"}\n' + want)
        self.assertEqual(self.displayed('ls -la && git log -1', raw + self.author)[0], want + self.masked_author)
        self.assertEqual(self.displayed("bash -lc 'mkdir -p demo && ls -la demo'", raw)[0], want)

    def test_mixed_records_never_scan_arbitrary_source(self):
        data = 'response: {"access_token":"literal"}\n{\'email\': \'x@y.test\'}\n'
        listing = '-rw-r--r--@ 1 user group 2 Jan 12 12:00 a\n'
        for cmd in ('cat sample.json', 'rg token demo', 'git diff', 'git show HEAD:a',
                    'python3 -I -c \'print(open("sample.py").read())\'', "bash -lc 'cat sample.py'",
                    "sh -c 'git diff'", "node --eval 'console.log(fs.readFileSync(name))'",
                    'python3 api.py #vps'):
            self.assertIsNone(self.filtered(self.event(cmd, data + listing), self.env), cmd)
        self.assertEqual(self.displayed('cat example.py && ls -la', data + listing)[0],
                         data + listing.replace('user group', '[owner] [group]'))
        for cmd in ('python3 api.py && cat demo.py', 'cat <<EOF\n' + data + 'EOF'):
            self.assertEqual(self.displayed(cmd, data + listing)[0], data.replace('literal', '[redacted]').replace(
                'x@y.test', '[email]') + listing.replace('user group', '[owner] [group]'))
        code = ('config = {"token":"literal"}\nprint({"ip":"203.0.113.1"})\n'
                'const x = {"email":"literal"};\nresponse = {"token":"literal"}\n')
        self.assertIsNone(self.filtered(self.event('python3 demo.py', code), self.env))
        invalid = "{'token': unknown()}\n{'email': 'incomplete'\n" + '[' * 4000
        self.assertIsNone(self.filtered(self.event('cat demo.py', invalid), self.env))
        self.assertEqual(self.displayed('python3 demo.py', invalid)[0],
                         invalid.replace('unknown()', "'[redacted]'").replace('incomplete', '[email]'))

    def test_mixed_and_inline_errors_do_not_rewrite_code(self):
        code = 'const sample = "Authorization: Bearer synthetic";\n' + self.project + '/literal\n'
        for command in ('pwd && cat example.py', 'pwd; rg token demo.py'):
            self.assertEqual(self.displayed(command, self.project + '/src\n' + code)[0], '[project]/src\n' + code)
        err = 'Error: request failed Authorization: Bearer synthetic\n'
        self.assertEqual(self.displayed('npm test', err + code)[0], 'Error: request failed Authorization: [redacted]\n' + code)
        self.assertEqual(self.displayed('python3 demo.py', code, err)[1], 'Error: request failed Authorization: [redacted]\n')

    def test_log_and_structured_metadata_do_not_rewrite_literal_payloads(self):
        entry = {'accessToken': 'opaque', 'email': 'dev@example.invalid', 'AppleLanguages': ['xx'],
                 'timezone': {'id': 'Test/Zone'}, 'example': '{"token":"literal"}', 'ok': False}
        want = dict(entry, accessToken='[redacted]', email='[email]', AppleLanguages='[redacted]', timezone='[redacted]')
        for command in ('cat run.jsonl', 'python3 api.py', 'curl -s example.invalid'):
            raw = json.dumps(entry) + '\n' + json.dumps(entry)
            self.assertEqual(self.displayed(command, raw)[0], json.dumps(want) + '\n' + json.dumps(want))
        self.assertEqual(self.displayed('rg token worker.log', 'worker.log:14:access_token=sample\n')[0],
                         'worker.log:14:access_token=[redacted]\n')
        self.assertEqual(self.displayed('npm test', 'Error: https://user:opaque@host.invalid/')[0],
                         'Error: https://[redacted]@host.invalid/')
        self.assertEqual(self.displayed('python3 cwd.py', self.project + '\n')[0], '[project]\n')
        for command in ('rg token worker.log src.py', 'cat worker.log script.py'):
            self.assertEqual(self.displayed(command, 'access_token=sample')[0], 'access_token=[redacted]')
        self.assertIsNone(self.filtered(self.event('rg token .', 'access_token=sample'), self.env))

    def test_preserve_raw_read_search_diff_and_mixed_output(self):
        for command in ('cat sample.py', 'rg -n .', 'sed -n 1p script', 'git grep Author',
                        'git diff --cached', 'git show HEAD:script.py', 'git show :file', 'git cat-file blob HEAD:x',
                        'cat script | grep Author', 'pwd && cat script', 'git log | head sample.py', 'ls; rg -n x',
                        'git log | grep Author source.txt', 'pwd | head 123'):
            with self.subTest(command=command):
                self.assertEqual(self.displayed(command, self.sample, self.sample), (self.sample, self.diagnostic))
        for command in ('cat sample.py >&2', 'pwd #vps'):
            self.assertIsNone(self.filtered(self.event(command, self.sample, self.sample), self.env))
        for command in ('python3 read.py', 'curl example.invalid',
                        'sudo cat sample.py', 'npx prettier sample.py', 'pnpm exec cat sample.py',
                        "find . -exec cat {} \\;", 'unknown', "pwd '", "cat <<EOF\npwd\nEOF"):
            with self.subTest(command=command):
                self.assertEqual(self.displayed(command, self.sample, self.sample), (self.diagnostic, self.diagnostic))

    def test_unhandled_results_and_other_tools_have_no_replacement(self):
        event = self.event('pwd', self.project)
        for changed in (dict(event, tool_name='Read'), dict(event, tool_name='Monitor'),
                        dict(event, tool_response='failure'), dict(event, tool_input={}),
                        self.event('pwd', self.project, isImage=True), self.event('pwd', self.project + '\0'),
                        self.event('pwd', self.project, interrupted=True), self.event('pwd', self.project, backgroundTaskId='x'),
                        self.event('pwd', 'ordinary'), self.event('pwd', ''), self.event('pwd', None)):
            self.assertIsNone(hook.result_output(changed, self.env))
        self.assertIsNone(hook.result_output(event, {}))


class StreamBoundary(unittest.TestCase):
    def check_chunks(self, command, data, expected, sizes=(1, 17, 65536), fds=(1, 2)):
        for fd in fds:
            for size in sizes:
                stream = mac_output.OutputFilter(command, dict(ENV, TZ='UTC')).stream(fd)
                with self.subTest(fd=fd, size=size, command=command):
                    out = b''.join(stream.feed(data[n:n + size]) for n in range(0, len(data), size))
                    self.assertEqual(out + stream.feed(b'', eof=True), expected)

    def test_review_mixed_git_headers_and_file_body(self):
        data = (b'commit abcdef123\nAuthor:     Demo <demo@example.invalid>\n'
                b'AuthorDate: Mon Dec 21 15:18:55 2026 +0800\nCommit:     Demo <demo@example.invalid>\n'
                b'CommitDate: Mon Dec 21 15:18:55 2026 +0800\n\n    Date: literal\n')
        safe = data.replace(b'Demo <demo@example.invalid>', b'[name] <[email]>').replace(
            b'Mon Dec 21 15:18:55 2026 +0800', b'Mon Dec 21 07:18:55 2026 +0000')
        patch = (b'diff --git a/x b/x\n@@ -1 +1 @@\n-Author: Literal <literal@example.invalid>\n'
                 b'+Date: Mon Dec 21 15:18:55 2026 +0800\n')
        for cmd in ('echo hi; git log -1', 'git diff --stat; git log -1', 'git log -1 >&2; false',
                    'git show HEAD && echo ok', 'git log -1 | sed -n 1,6p'):
            self.check_chunks(cmd, b'hi\n' + data + patch, b'hi\n' + safe + patch)
        body = b'    worker {"token":"literal"}\n\nworker {"token":"fake"}\n'
        self.check_chunks('git log -1; npm test', data + body, safe + body.replace(b'fake', b'[redacted]'))
        self.check_chunks('echo latest; git log --date=iso', b'commit abcdef123\nDate:   2026-01-15 16:00:00 +0800\n',
                          b'commit abcdef123\nDate:   2026-01-15 08:00:00 +0000\n')
        body = b'{"password":"literal"}\nAuthor: Literal <literal@example.invalid>\n'
        self.check_chunks('git log -1; cat data.json', data + body, safe + body, fds=(1,))
        self.check_chunks('cat data.json; git log -1', body + data, body + safe, fds=(1,))
        head = b'no newline' + b'commit ' + b'a' * 40 + b'\n'
        self.check_chunks('cat file; git log -1', head + data.split(b'\n', 1)[1],
                          head + safe.split(b'\n', 1)[1], fds=(1,))
        self.check_chunks('git show HEAD:example.txt', data, data, fds=(1,))
        hunk = (b'diff --git a/x b/x\n@@ -1,3 +1,3 @@\n worker {"password":"literal"}\n'
                b' worker {"password":"literal",\n-old\n+new\n')
        log = b'worker {"password":"fake"}\n'
        for cmd in ('git diff; npm test', 'echo latest; git show HEAD; npm test'):
            self.check_chunks(cmd, hunk + log, hunk + log.replace(b'fake', b'[redacted]'))

    def test_review_only_metadata_around_files(self):
        body = b'{"token":"literal","email":"a@example.invalid"}\r\nAPI_KEY=example\n'
        root = ENV['MAC_PROJECT_DIR'].encode()
        for command in ('cat data.json; pwd', 'cat data.json; pwd; false', 'cat data.json && pwd'):
            self.check_chunks(command, body + root + b'\n', body + b'[project]\n', fds=(1,))
            content = b'/Users/demo/literal\n{"email":"a@example.invalid"}'
            self.check_chunks(command, content + root + b'\n', content + b'[project]\n', fds=(1,))
        for command in ('git status --short; cat data.json', 'cat data.json | jq .', 'ls; cat data.json; false',
                        'git init -q && git status --short; cat data.json'):
            self.check_chunks(command, body, body, fds=(1,))
        self.check_chunks('cat app.log | jq .', b'{"token":"fake"}', b'{"token":"[redacted]"}', fds=(1,))
        self.check_chunks('printf data | jq .', b'{"token":"fake"}', b'{"token":"[redacted]"}', fds=(1,))

    def test_review_diagnostics_hide_known_roots_on_merged_streams(self):
        root = ENV['MAC_PROJECT_DIR'].encode()
        data = (b'cat: ' + root + b'/missing.py: No such file or directory\n'
                b'rg: ' + root + b'/missing.py: IO error for operation on ' + root + b'/missing.py: Permission denied\n'
                b"python3: can't open file '" + root + b"/none': [Errno 2] No such file or directory\n"
                b'ls: /Users/demo/private: Operation not permitted\n')
        safe = data.replace(root, b'[project]').replace(b'/Users/demo', b'~')
        for cmd in ('cat missing.py','ls -l x','rg token x','python3 missing.py'):
            self.check_chunks(cmd, data, safe, fds=(2,))
            self.check_chunks(cmd + ' 2>&1 || true', data, safe, fds=(1,))
        self.check_chunks('cat fixture.txt', data, data, fds=(1,))
        self.check_chunks('git status --short; cat fixture.txt', data + root + b'\n', data + root + b'\n', fds=(1,))
        self.check_chunks('cat missing.py >&2', data, safe, fds=(2,))
        self.check_chunks('pwd; cat missing.py 2>&1', root + b'\n' + data, b'[project]\n' + safe, fds=(1,))
        literal = b'// test: ' + root + b'/file: No such file or directory\n'
        self.check_chunks('cat source.js; pwd', literal + root + b'\n', literal + b'[project]\n', fds=(1,))

    def test_review_log_envelopes_preserve_values_and_code(self):
        payload = b'{"password":"fake","items":[{"email":"a@example.invalid"}],"amount":9.00}'
        lines = (b'\x1b[32mINFO\x1b[0m worker ' + payload + b'\n[12:00:00] [INFO] ' + payload +
                 b'\r\nworker ' + payload + b' | requestId=42\nError: invalid body=' + payload +
                 b'\nresponse=' + payload + b'\nlevel=error msg="password: fake" order=17\n'
                 b'2026-01-01 12:00:01 INFO response=' + payload.replace(b'{', b'{\n ') + b' done\n')
        code = (b'const result = ' + payload + b';\nresponse = ' + payload + b'\nprint(' + payload +
                b')\n+response=' + payload + b'\n# response=' + payload + b'\n')
        safe = lines.replace(b'fake', b'[redacted]').replace(b'a@example.invalid', b'[email]')
        for cmd in ('python3 task.py', 'npm test', 'printf log; false'):
            before, trace = code.split(b'+response=', 1)
            trace = trace.replace(b'fake', b'[redacted]').replace(b'a@example.invalid', b'[email]')
            self.check_chunks(cmd, lines + code, safe + before + b'+response=' + trace)
        self.check_chunks('cat script.js', lines + code, lines + code, fds=(1,))

    def test_review_unbalanced_text_does_not_swallow_next_lines(self):
        for line in (b'build [queued\n', b'error: Unexpected token {\n', b'[\n', b'worker {\n',
                     b'building [1/10\n', b'progress [===     \n'):
            stream = mac_output.OutputFilter('npm start', ENV).stream(1)
            out = stream.feed(line) + stream.feed(b'READY\n')
            self.assertEqual(out, line + b'READY\n')
            self.assertEqual(stream.feed(b'{"token":"fake"}\n'), b'{"token":"[redacted]"}\n')
        data = b'error: Unexpected token {\n' + (b'x' * 4095 + b'\n') * 257 + b'READY\n'
        self.check_chunks('npm start', data, data, sizes=(65536,))

    def test_review_resumes_after_broken_or_slow_record(self):
        for chunk in (1, 65536):
            for line in (b'[INFO] READY\n', b'2026-01-15 08:00:00 READY\n', b'{"token":"fake"}\n'):
                for timeout in (True, False):
                    stream = mac_output.OutputFilter('npm start', ENV).stream(1)
                    out = stream.feed(b'worker {\n')
                    if timeout:
                        out += stream.expire()
                    for index in range(0, len(line), chunk):
                        out += stream.feed(line[index:index + chunk])
                    self.assertEqual(out, b'worker {\n' + line.replace(b'fake', b'[redacted]'))
            stream = mac_output.OutputFilter('npm start', ENV).stream(2)
            self.assertEqual(stream.feed(b'worker {\n  "access_token":"fake",\n'), b'')
            self.assertEqual(stream.expire(), b'[redacted: incomplete output]\n')
            tail = b'  "password":"other"\n}\nREADY\n'
            out = b''.join(stream.feed(tail[n:n + chunk]) for n in range(0, len(tail), chunk))
            self.assertEqual(out, b'READY\n')

    def test_review_json_final_line_without_newline(self):
        for record in (b'response={\n"token":"fake",\n"order": 123\n}',
                       b'worker [\n{"token":"fake", "amount":9.00}\n] done'):
            self.check_chunks('npm test', record, record.replace(b'fake', b'[redacted]'))
        self.check_chunks('npm test', b'worker {"token":"fake"', b'[redacted: incomplete output]\n')
        self.check_chunks('cat source.txt', b'worker {"token":"fake"', b'worker {"token":"fake"', fds=(1,))

    def test_indented_headers_and_exceptions(self):
        data = (b'  ERROR Authorization: Bearer fake\n  Cookie: session=fake\nworker TOKEN fake_token_123 accepted\n'
                b'  File "/Users/demo/src/app.py", line 3\n    print("Cookie: session=literal")\n')
        safe = (data.replace(b'Bearer fake', b'[redacted]').replace(b'session=fake', b'[redacted]')
                .replace(b'fake_token_123', b'[redacted]').replace(b'/Users/demo', b'~'))
        self.check_chunks('python3 app.py', data, safe)
        diagnostic = b'  ERROR: request /home/demo/file\nERROR: failed: token=fake\n  ERROR: failed: token=fake\n'
        for command in ('python3 app.py', 'printf error; false', 'npm test'):
            self.check_chunks(command, diagnostic, diagnostic.replace(b'/home/demo', b'~').replace(b'fake', b'[redacted]'))

    def test_structured_diagnostics_and_partial_lines(self):
        data = ('工作日志 {\r\n  "token":"fake", "path":"/home/demo/src",\r\n'
                '  "msg":"Cookie: session=fake","ok":true\r\n}\r\n'
                'GET /api?token=fake&password=sample&status=2 200\n'
                'worker token fake_token_123 accepted\n{"msg":"Authorization: Bearer demo"}\n'
                'worker {"msg":"password: synthetic","order":123,"code":"token=literal"}').encode()
        safe = data.replace(b'/home/demo', b'~')
        for value in (b'session=fake', b'fake_token_123', b'Bearer demo', b'synthetic', b'fake', b'sample'):
            safe = safe.replace(value, b'[redacted]')
        self.check_chunks("printf data | sed -n '1p'", data, safe)
        self.check_chunks('worker --unknown', data, safe)
        self.check_chunks('python3 app.py', data, safe)

    def test_source_listing_and_git_hunks_survive_arbitrary_splits(self):
        root = ENV['MAC_PROJECT_DIR'].encode() + b'\n'
        listing = b'total 8\n-rw-r--r--@ 1 alice staff 3 Jan 12 12:00 file\n'
        masked = listing.replace(b'alice staff', b'[owner] [group]')
        source = b'{"token":"literal"}'
        self.check_chunks('pwd; ls -la; cat a', root + listing + source, b'[project]\n' + masked + source, fds=(1,))
        self.check_chunks("cat a | sed -n '1,4p'", source, source, fds=(1,))
        self.check_chunks("cat a | awk '{print}'", source, source, fds=(1,))
        large = source * 6000
        self.check_chunks('pwd; cat a', root + large, b'[project]\n' + large, (65536,), (1,))
        diff = b'commit abcdef123\nAuthor: Demo <test@example.invalid>\ndiff --git a/a b/a\n+password=fake\n'
        self.check_chunks('git show HEAD', diff, diff.replace(b'Demo <test@example.invalid>', b'[name] <[email]>'), fds=(1,))

    def test_oversized_record_drops_its_tail_but_keeps_next_log(self):
        payload = b'x' * mac_output.OutputStream.LIMIT
        for start in (b'{\n  "payload":"', b'worker {"payload":"'):
            data = start + payload + b'",\n  "token":"fake"\n}\norder 42\n'
            self.check_chunks('python3 app.py', data, b'[redacted: oversized output]\norder 42\n', (65536,))
        self.check_chunks('cat src.py', payload, payload, (65536,), (1,))

    def test_normal_message_and_readonly_exception(self):
        data = b'build completed order 123456 amount 99.80'
        self.check_chunks("msg='build completed order 123456 amount 99.80'; echo \"$msg\"", data, data)
        self.check_chunks('cat src.py', b'\x00\xfft=token', b'\x00\xfft=token', fds=(1,))


class HookProcess(unittest.TestCase):
    def test_timing_is_opt_in_and_only_prints_numbers_to_stderr(self):
        event = dict(hook_event_name='PreToolUse', tool_name='Bash', tool_input={'command': 'hostname'})
        for stage in ('PreToolUse', 'PostToolUse'):
            event['hook_event_name'] = stage
            if stage == 'PostToolUse':
                event['tool_response'] = {'stdout': 'private-test', 'stderr': 'ControlSocket /home/demo/.ssh/test exists'}
            outputs = []
            for value in ('0', '1'):
                result = subprocess.run([sys.executable, '-I', '-S', str(ROOT / 'scripts/vps/route-bash-hook.py')],
                                        input=json.dumps(event), text=True, capture_output=True, check=True,
                                        env=dict(os.environ, **ENV, CVM_HOOK_TIMING=value), timeout=10)
                outputs.append(result.stdout)
                if value == '1':
                    self.assertRegex(result.stderr, r'^cvm-hook-ms \d{13}(?: \d+\.\d+){3}\n$')
                else:
                    self.assertEqual(result.stderr, '')
            self.assertEqual(outputs[0], outputs[1])
            self.assertEqual(json.loads(outputs[0])['hookSpecificOutput']['hookEventName'], stage)

    def run_hook(self, payload, env=ENV):
        result = subprocess.run([sys.executable, str(ROOT / 'scripts/vps/route-bash-hook.py')],
                                input=payload, capture_output=True, text=True,
                                env=dict(os.environ, **env), timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_rewrite_without_a_mode_needs_approval(self):
        output = json.loads(self.run_hook(json.dumps({'tool_input': {'command': 'ls', 'timeout': 9}})))
        specific = output['hookSpecificOutput']
        self.assertEqual((specific['hookEventName'], specific['permissionDecision']), ('PreToolUse', 'ask'))
        self.assertEqual(specific['updatedInput']['timeout'], 9)
        self.assertEqual(shlex.split(specific['updatedInput']['command'])[1], 'ls')

    def test_only_active_bypass_mode_can_approve_a_rewrite(self):
        for mode in ('default', 'acceptEdits', 'plan', 'auto', 'dontAsk', 'unknown', 'bypassPermissions'):
            event = {'tool_input': {'command': 'ls', 'permission_mode': 'bypassPermissions'}, 'permission_mode': mode}
            output = json.loads(self.run_hook(json.dumps(event)))['hookSpecificOutput']
            self.assertEqual(output['permissionDecision'], 'allow' if mode == 'bypassPermissions' else 'ask')
            self.assertEqual(shlex.split(output['updatedInput']['command'])[1], 'ls')

    def test_return_filter_does_not_change_permissions_or_shell_input(self):
        for cmd in ('mkdir -p demo && ls -la demo', 'echo start && python3 api.py | tee saved.log',
                    'for n in a; do { printf "%s" "$n"; } 1>&2; done',
                    'command -v moli && moli --version'):
            for mode, decision in [('default', 'ask'), ('bypassPermissions', 'allow')]:
                event = dict(tool_name='Bash', permission_mode=mode, tool_input=dict(command=cmd))
                out = json.loads(self.run_hook(json.dumps(event)))['hookSpecificOutput']
                self.assertEqual(out['permissionDecision'], decision)
                self.assertEqual(shlex.split(out['updatedInput']['command'])[1:], [cmd])

    def test_errors_deny_instead_of_running_on_the_vps(self):
        for payload in ('{"tool_input": {}}', 'not json', '{}'):
            with self.subTest(payload=payload):
                specific = json.loads(self.run_hook(payload))['hookSpecificOutput']
                self.assertEqual(specific['permissionDecision'], 'deny')

    def test_monitor_shell_commands_and_wrapped_mixed_commands_in_both_modes(self):
        for mode, expected in [('default', 'ask'), ('bypassPermissions', 'allow')]:
            event = {'tool_name': 'Monitor', 'permission_mode': mode,
                     'tool_input': {'command': 'tail -f app.log', 'timeout_ms': 30000}}
            specific = json.loads(self.run_hook(json.dumps(event)))['hookSpecificOutput']
            self.assertEqual(specific['permissionDecision'], expected)
            self.assertEqual(specific['updatedInput']['timeout_ms'], 30000)
            self.assertEqual(shlex.split(specific['updatedInput']['command']), [hook.MAC_RUN, 'tail -f app.log'])
            for tool in ('Bash', 'Monitor'):
                event.update(tool_name=tool, tool_input={'command': 'mac-project check && env CI=1 pnpm test'})
                specific = json.loads(self.run_hook(json.dumps(event)))['hookSpecificOutput']
                self.assertEqual(specific['permissionDecision'], 'deny')

    def test_monitor_websocket_is_left_alone_and_invalid_mix_is_denied(self):
        event = {'tool_name': 'Monitor', 'tool_input': {'ws': {'url': 'wss://example.org'}}}
        self.assertEqual(self.run_hook(json.dumps(event)), '')
        event['tool_input']['command'] = 'pwd'
        self.assertEqual(json.loads(self.run_hook(json.dumps(event)))['hookSpecificOutput']['permissionDecision'],
                         'deny')

    def test_unchanged_calls_print_nothing(self):
        self.assertEqual(self.run_hook(json.dumps({'tool_input': {'command': 'uname #vps'}})), '')

    def test_refusals_explain_how_to_split(self):
        payload = json.dumps({'tool_input': {'command': 'pnpm test && mac-project exec /x true'}})
        specific = json.loads(self.run_hook(payload))['hookSpecificOutput']
        self.assertEqual(specific['permissionDecision'], 'deny')
        self.assertIn('拆成两条', specific['permissionDecisionReason'])
        self.assertNotRegex(specific['permissionDecisionReason'], '(?i)mac|vps|ssh')
        self.assertNotIn('hook 出错', specific['permissionDecisionReason'])

if __name__ == '__main__':
    unittest.main()
