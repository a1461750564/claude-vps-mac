import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest

from helpers import ROOT, load

hook = load('scripts/vps/route-bash-hook.py', 'route_bash_hook')
ENV = {'MAC_PROJECT_DIR': '/Volumes/示例盘/项目 A', 'MAC_PROJECT_MOUNT': '/home/claude/claude-vps-mac/projects/abc'}


def decide(command, env=ENV, **fields):
    return hook.decide({'tool_input': dict(fields, command=command)}, env)


class Decide(unittest.TestCase):
    def assertRouted(self, command):
        updated = decide(command)
        self.assertEqual(shlex.split(updated['command']), [hook.MAC_RUN, command])

    def test_ordinary_commands_go_to_the_mac(self):
        for command in ('git status --short', 'cd docs && ls', 'echo "#vps" | cat',
                        "printf '%s\\n' \"it's\"", 'cat <<EOF\nx\nEOF', 'echo $HOME; exit 3'):
            with self.subTest(command=command):
                self.assertRouted(command)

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
        for command in ('pnpm test && sh ~/.claude/skills/c/s.sh', 'mac-project exec /x true; npm run build',
                        'mac-project check; ./scripts/build.sh',
                        'mac-project check; ' + ENV['MAC_PROJECT_MOUNT'] + '/scripts/build.sh',
                        'mac-project check; python3 scripts/report.py', 'node build.mjs | sh ~/.claude/skills/c/s.sh'):
            with self.subTest(command=command):
                with self.assertRaises(hook.Refused) as caught:
                    decide(command, env=env)
                self.assertIn('#vps', str(caught.exception))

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


class HookProcess(unittest.TestCase):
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
        self.assertIn('#vps', specific['permissionDecisionReason'])
        self.assertNotIn('hook 出错', specific['permissionDecisionReason'])

if __name__ == '__main__':
    unittest.main()
