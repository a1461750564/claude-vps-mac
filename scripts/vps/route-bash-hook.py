#!/usr/bin/python3
"""PreToolUse routes Bash/Monitor. PostToolUse masks VPS SSH warnings and the grant.

Installed as ~/.claude/hooks/route-bash-to-mac.py for the claude user. Commands
stay on the VPS when they carry `#vps` at the end of their first or last line, are
a bare `cd` (the mount mirrors the Mac tree, so the shell cwd keeps persisting), or
run a program that exists only on the VPS: mac-project itself, ~/.claude files (skill
scripts), or files under the VPS home or Claude temp directory outside the mount.
The rest of such a command runs there too, except project toolchains (package
managers, builds, tests, project scripts): mixed with those it is refused, not guessed.
Routing failures deny the call. PostToolUse only changes selected display fields.
"""
import time

if __name__ == '__main__':
    started = time.monotonic_ns()
    started_ms = time.time_ns() // 1_000_000

import json
import os
import re
import sys

MAC_RUN = os.path.expanduser('~/.local/bin/mac-run')
VPS_MARK = r'(^|\s)#vps\s*$'
BARE_CD = r'''cd(\s+("[^"]*"|'[^']*'|[^\s;&|<>`$()'"]+))?'''
HEREDOC = r'''(?<!<)<<(?!<)(-?)\s*(["']?)([A-Za-z_][A-Za-z0-9_]*)\2'''
QUOTED_OR_ESCAPED = r'''\\.|'[^']*'|"(?:[^"\\]|\\.)*"'''
PUNCTUATION = '();&|<>'
LITERAL_PUNCTUATION = str.maketrans({char: '\0%d' % index for index, char in enumerate(PUNCTUATION)})
# After these words the next word is a command; after the closing ones it is not.
OPENS = {'then', 'do', 'else', 'elif', 'if', 'while', 'until', '!', '{'}
CLOSES = {'done', 'fi', 'esac', '}', 'for', 'case', 'select', 'function'}
SHELLS = {'sh', 'bash', 'zsh', 'dash', 'ksh'}
INTERPRETERS = SHELLS | {'python', 'python3', 'node', 'perl', 'ruby'}
# Project toolchains must run on the Mac; next to a VPS-only program they are refused.
TOOLCHAIN = {
    'npm', 'npx', 'pnpm', 'yarn', 'bun', 'deno', 'corepack', 'make', 'cmake', 'cargo', 'go', 'swift',
    'xcodebuild', 'xcrun', 'pod', 'pip', 'pip3', 'uv', 'poetry', 'pytest', 'tox', 'tsc', 'vite', 'vitest',
    'jest', 'playwright', 'electron-forge', 'envkit', 'brew', 'open', 'osascript', 'launchctl', 'sudo',
    'moli', 'pipx', 'uvx',
}
INLINE = {'-c', '-e', '-', '--eval'}
ASSIGNMENT = re.compile(r'[A-Za-z_][A-Za-z0-9_]*=')
# Options taking a separate value, and flags, for transparent command prefixes.
WRAPPERS = {
    'env': ({'-u', '--unset', '-C', '--chdir'}, {'-', '-i', '--ignore-environment', '-0', '--null'}),
    'command': (set(), {'-p'}),
    'exec': ({'-a'}, {'-c', '-l'}),
    'nohup': (set(), set()),
    'time': (set(), {'-p'}),
    'nice': ({'-n', '--adjustment'}, set()),
    'timeout': ({'-s', '--signal', '-k', '--kill-after'}, {'--foreground', '--preserve-status', '-v', '--verbose'}),
}


class Refused(Exception):
    """A command that cannot run correctly on either host as written."""


def protect_punctuation(command):
    # shlex strips quoting and would otherwise make a literal '|' look like a pipe.
    return re.sub(QUOTED_OR_ESCAPED, lambda match: match[0].translate(LITERAL_PUNCTUATION),
                  command, flags=re.DOTALL)


def restore_punctuation(word):
    return re.sub(r'\x00([0-6])', lambda match: PUNCTUATION[int(match[1])], word)


def without_heredoc_bodies(command):
    """Heredoc bodies are data: drop them so their lines are not read as commands."""
    if '<<' not in command:
        return command
    kept, pending = [], []
    for line in command.split('\n'):
        if pending:
            strip_tabs, delimiter = pending[0]
            if (line.lstrip('\t') if strip_tabs else line) == delimiter:
                pending.pop(0)
            continue
        kept.append(line)
        pending += [(match.group(1) == '-', match.group(3))
                    for match in re.finditer(HEREDOC, protect_punctuation(line))]
    return '\n'.join(kept)


def logical_lines(command):
    """Split outside quotes and escapes, ignoring quotes inside shlex comments."""
    if '\n' not in command:
        yield command
        return
    start = 0
    for match in re.finditer(QUOTED_OR_ESCAPED + r'|#[^\n]*|\n', command, re.DOTALL):
        if match[0] == '\n':
            yield command[start:match.start()]
            start = match.end()
    yield command[start:]


def tokens(command):
    """Tokenize each logical line once, including multiline quoted arguments."""
    if re.fullmatch(r'[a-zA-Z0-9_./ -]+', command):
        return [*command.split(), ';']
    import shlex
    result = []
    for line in logical_lines(without_heredoc_bodies(command)):
        line = protect_punctuation(line)
        lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        result.extend(lexer)
        result.append(';')
    return result


def command_index(words, index):
    """Look through chained wrappers, staying within this simple command."""
    while index < len(words) and os.path.basename(words[index]) in WRAPPERS:
        wrapper = os.path.basename(words[index])
        valued, flags = WRAPPERS[wrapper]
        index += 1
        while index < len(words) and words[index].startswith('-'):
            option = words[index]
            index += 1
            if option == '--':
                break
            if option in valued:
                if index >= len(words) or set(words[index]) <= set(PUNCTUATION):
                    return None
                index += 1
            elif (option not in flags and option.partition('=')[0] not in valued
                  and not (len(option) > 2 and option[:2] in valued)):
                return None  # e.g. env -S, whose argument is itself a command line
        if wrapper == 'env':
            while index < len(words) and ASSIGNMENT.match(words[index]):
                index += 1
        elif wrapper == 'timeout':
            if index >= len(words) or set(words[index]) <= set(PUNCTUATION):
                return None
            index += 1  # duration
    if index < len(words) and not set(words[index]) <= set(PUNCTUATION):
        return index
    return None


def programs(command):
    """(command word, program file) for every simple command; the file differs for interpreters."""
    found, expecting, skip_target = [], True, False
    words = tokens(command)
    for index, word in enumerate(words):
        if skip_target:
            skip_target = False
            continue
        if word and set(word) <= set('();&|'):
            expecting = True
        elif word and set(word) <= set('<>&|0123456789') and ('<' in word or '>' in word):
            skip_target = True  # Redirection target, not a command.
        elif not expecting:
            continue
        elif word in OPENS:
            pass
        elif word in CLOSES:
            expecting = False
        elif ASSIGNMENT.match(word):
            pass  # Assignment prefix.
        else:
            actual = command_index(words, index)
            if actual is not None:
                index = actual
                word = words[index]
            program = word
            if os.path.basename(word) in FILE_READERS:
                check_read(words, index)
            if os.path.basename(word) in INTERPRETERS:
                program = '-'  # Inline code or stdin unless a script file follows.
                for argument in words[index + 1:]:
                    if set(argument) <= set('();&|<>') or argument in INLINE:
                        break
                    if not argument.startswith('-'):
                        program = argument
                        break
            found.append((restore_punctuation(word), restore_punctuation(program)))
            expecting = False
    return found


FILE_READERS = {'cat', 'head', 'tail', 'less', 'more', 'bat', 'sed', 'awk', 'grep', 'rg', 'jq'}
PRIVATE_FILE = (r'(?:\.env(?:\.local|\.(?:development|production|test|staging)(?:\.local)?)?|'
                r'\.npmrc|\.pypirc|id_rsa|id_ed25519|id_ecdsa|id_dsa)')


def check_read(words, index):
    """Refuse explicit file dumps, not build inputs, search terms or shell data."""
    reader = os.path.basename(words[index])
    pattern = reader in ('sed', 'awk', 'grep', 'rg', 'jq')
    redirect = skip = False
    for arg in words[index + 1:]:
        if arg and set(arg) <= set('();&|'):
            break
        if skip:
            skip = False
        elif arg in ('-g', '--glob', '--iglob', '-n', '-m', '-A', '-B', '-C') and (
                reader in ('grep', 'rg') and arg != '-n' or reader in ('head', 'tail') and arg == '-n'):
            skip = True
        elif arg in ('-e', '--regexp', '-f', '--file', '--files'):
            pattern = False
            skip = arg in ('-e', '--regexp')
        elif arg == '<':
            redirect = True
        elif arg.startswith(('>', '<<')):
            skip = True
        elif arg.startswith('-'):
            if arg.startswith(('-e', '--regexp=')):
                pattern = False
        elif pattern and not redirect:
            pattern = False
        elif (arg in ('$GIT_CONFIG_GLOBAL', '${GIT_CONFIG_GLOBAL}')
              or re.fullmatch(PRIVATE_FILE, os.path.basename(arg))):
            raise Refused('项目会话不直接展示凭据文件或 Git 署名配置，请使用公开模板或检查变量是否已设置。')


def vps_only(program, environ):
    """mac-project, or a file that exists only on the VPS (outside the project mount)."""
    if os.path.basename(program) == 'mac-project':
        return True
    home = environ.get('HOME') or os.path.expanduser('~')
    # `~` also exists on the Mac; only the CLI's own ~/.claude (skills, agents) is the VPS's.
    for prefix in ('~/.claude/', '$HOME/.claude/', '${HOME}/.claude/'):
        if program.startswith(prefix):
            program = home.rstrip('/') + '/.claude/' + program[len(prefix):]
    mount = environ['MAC_PROJECT_MOUNT'].rstrip('/')
    roots = (home.rstrip('/') + '/', '/tmp/claude-%d/' % os.getuid())
    if program == mount or program.startswith(mount + '/') or not program.startswith(roots):
        return False
    # The state directory may be reached through an alias (~/claude-vps-mac -> original);
    # a project file named that way is still the mount, not a VPS-only program.
    real = os.path.realpath(program)
    return not (real == mount or real.startswith(mount + '/'))


def project_program(word, program, environ):
    # An unresolved wrapper is ambiguous. Never let a VPS sibling pull its
    # entire opaque command line onto the VPS.
    name = os.path.basename(word)
    if name in TOOLCHAIN or name in WRAPPERS or name == 'eval' or (name in SHELLS and program == '-'):
        return True
    if vps_only(program, environ):
        return False
    if program != word and program != '-':
        return True
    if not os.path.isabs(program):
        return '/' in program
    mount_prefix = environ['MAC_PROJECT_MOUNT'].rstrip('/') + '/'
    return (program.startswith(environ['MAC_PROJECT_DIR'].rstrip('/') + '/')
            or program.startswith(mount_prefix)
            or os.path.realpath(program).startswith(mount_prefix))


def is_vps_command(command):
    if '#vps' not in command:
        return False
    # Count only a shell comment. Quoted newlines are not line boundaries.
    text = command.strip()
    visible = without_heredoc_bodies(text)
    first, last = text.split('\n')[0], text.split('\n')[-1]
    if not (re.search(VPS_MARK, first) or re.search(VPS_MARK, last)):
        return False
    for token in re.finditer(QUOTED_OR_ESCAPED + r"""|['"]|(?<!\S)#[^\n]*""", visible, re.DOTALL):
        if token[0] in ("'", '"'):
            return False
        if token[0].rstrip() == '#vps' and (
                '\n' not in visible[:token.start()] or token.end() == len(visible) and visible.endswith(last)):
            return True
    return False


def decide(event, environ):
    project = environ.get('MAC_PROJECT_DIR')
    mount = environ.get('MAC_PROJECT_MOUNT')
    if not project and not mount and not environ.get('MAC_PROJECT_PEER'):
        return None  # Not a Mac project session.
    if not project or not mount or not project.startswith('/') or not mount.startswith('/'):
        raise Refused('项目会话信息不完整，命令未执行。请重新打开项目。')
    tool_input = event['tool_input']
    if event.get('tool_name') == 'Monitor' and 'ws' in tool_input:
        if 'command' in tool_input:
            raise Refused('Monitor 不可同时包含 ws 和 command。')
        return None  # WebSocket watches have no shell command to route.
    command = tool_input['command']
    if not isinstance(command, str):
        raise TypeError('Bash command is not a string')
    stripped = command.strip()
    if is_vps_command(stripped):
        return None
    cd = re.fullmatch(BARE_CD, stripped) if stripped.startswith('cd') else None
    if cd:
        # Only translate the actual project and its children, never a sibling
        # or the same string inside another path.
        arg = cd[2] or ''
        quote = arg[:1] if arg[:1] in ('"', "'") else ''
        path = arg[1:-1] if quote else arg
        if path == project or path.startswith(project + '/'):
            if not re.fullmatch(r'[\w./-]+', mount):
                raise Refused('挂载路径包含特殊字符，请用相对路径切换目录。')
            return dict(tool_input, command='cd ' + quote + mount + path[len(project):] + quote)
        return None
    try:
        found = programs(stripped)
    except ValueError as error:
        if 'mac-project' in stripped:
            raise Refused('无法解析命令，请核对引号并分开执行。') from error
        found = []  # Let the Mac shell report syntax errors for ordinary commands.
    if any(vps_only(program, environ) for _, program in found):
        if any(project_program(word, program, environ) for word, program in found):
            raise Refused('项目命令和其他工具不能混合执行，请拆成两条命令。')
        return None  # mac-project or a VPS-only program cannot run on the Mac.
    if command.isascii() and command.isalnum() and re.fullmatch(r'[/a-zA-Z0-9_.-]+', MAC_RUN):
        return dict(tool_input, command=MAC_RUN + ' ' + command)
    import shlex
    return dict(tool_input, command=shlex.quote(MAC_RUN) + ' ' + shlex.quote(command))


def ssh_diagnostics(text):
    """SSH writes multiplexing warnings outside the remote command's stderr."""
    if '/.ssh/' not in text:
        return text
    path = re.compile(r'/(?:home/[^/\s]+|Users/[^/\s]+|root)/\.ssh/[^ \t\r\n):\'"]+')
    return re.sub(r'(?im)^(?:ssh: |warning: )?(?:control[ \t]*socket|controlpath|unix_listener|'
                  r'muxserver_listen|mux_client_\w+|auto-mux)\b[^\r\n]*',
                  lambda m: path.sub('[ssh-path]', m[0]), text)


def result_output(event, environ):
    """PostToolUse only replaces Claude's view of a successful text result."""
    if (event.get('tool_name') != 'Bash' or not all(environ.get(k, '').rstrip('/').startswith('/')
            for k in ('MAC_PROJECT_DIR', 'MAC_PROJECT_MOUNT'))):
        return
    result = event.get('tool_response')
    tool = event.get('tool_input')
    if (not isinstance(result, dict) or not isinstance(tool, dict) or not isinstance(tool.get('command'), str)
            or result.get('isImage') or result.get('interrupted') or result.get('backgroundTaskId')
            or not all(isinstance(result.get(k), str) and '\x00' not in result[k] for k in ('stdout', 'stderr'))):
        return
    # The Mac has already filtered its streams. Only SSH itself can produce
    # multiplexing diagnostics here. Never reinterpret the project's stdout.
    updated = result.copy()
    updated['stderr'] = ssh_diagnostics(result['stderr'])
    token = environ.get('CVM_GRANT')
    if token:
        for field in ('stdout', 'stderr'):
            updated[field] = updated[field].replace(token, '[redacted]')
    if updated != result:
        return {'hookSpecificOutput': {'hookEventName': 'PostToolUse', 'updatedToolOutput': updated}}


def deny(reason):
    print(json.dumps({'hookSpecificOutput': {
        'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
        'permissionDecisionReason': reason}}, ensure_ascii=False))


def main():
    event = None
    ready = time.monotonic_ns()
    received = ready
    try:
        event = json.load(sys.stdin)
        received = time.monotonic_ns()
        if event.get('hook_event_name') == 'PostToolUse':
            output = result_output(event, os.environ)
            if output:
                print(json.dumps(output))
            return
        if event.get('hook_event_name', 'PreToolUse') != 'PreToolUse':
            return
        updated = decide(event, os.environ)
    except Refused as error:
        deny(str(error))
        return
    except Exception:  # Fail closed: never fall back to the VPS silently.
        if isinstance(event, dict) and event.get('hook_event_name') == 'PostToolUse':
            print('Bash 返回脱敏失败，结果可能包含原文。', file=sys.stderr)
            return
        deny('项目命令预检失败，命令未执行。请检查项目会话。')
        return
    else:
        if updated is not None:
            # Only the active CLI mode can authorize automatic approval.
            decision = 'allow' if event.get('permission_mode') == 'bypassPermissions' else 'ask'
            print(json.dumps({'hookSpecificOutput': {
                'hookEventName': 'PreToolUse', 'permissionDecision': decision,
                'updatedInput': updated}}, ensure_ascii=False))
    finally:
        if (os.environ.get('CVM_HOOK_TIMING') == '1' and os.environ.get('MAC_PROJECT_DIR')
                and isinstance(event, dict) and __name__ == '__main__'):
            sys.stdout.flush()
            end = time.monotonic_ns()
            # stderr only. Never include input, commands, paths or tool IDs.
            print('cvm-hook-ms', started_ms, round((ready - started) / 1e6, 3),
                  round((received - ready) / 1e6, 3), round((end - received) / 1e6, 3),
                  file=sys.stderr)


if __name__ == '__main__':
    main()
