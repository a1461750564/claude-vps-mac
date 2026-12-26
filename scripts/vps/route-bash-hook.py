#!/usr/bin/python3
"""PreToolUse routes Bash/Monitor. PostToolUse redacts Bash display metadata.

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
CONTROL_WORDS = OPENS | {'fi', 'done', 'esac', '}'}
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


def tokens(command, *, display=False):
    """Tokenize each logical line once, including multiline quoted arguments."""
    if re.fullmatch(r'[a-zA-Z0-9_./ -]+', command):
        return [*command.split(), ';']
    import shlex
    result = []
    for line in logical_lines(without_heredoc_bodies(command)):
        line = protect_punctuation(line)
        if display and '>' in line:
            # Keep file arguments distinct: "cat 1 >&2" reads a file, "cat 1>&2" does not.
            line = re.sub(r'(?<![^\s;)(|&])[12]?>[ \t]*(?:&[12]|/dev/null)(?=$|[\s;)&|])', ' ', line)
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


def file_dump(code):
    """An inline interpreter may be displaying a JSON file as source."""
    return re.search(r'\b(?:open\(|read_text\(|read_bytes\(|readFileSync\(|readFile\(|fileinput\.|'
                     r'sys\.stdin\.read\(|process\.stdin\b)', code) is not None


def producer(args, *, nested=False):
    """Only opt in producers whose output has a known metadata format."""
    start = next((i for i, arg in enumerate(args) if not ASSIGNMENT.match(arg)), len(args))
    if start == len(args):
        return None  # Literal variable assignments have no stdout.
    if args[start:start + 2] in (['command', '-v'], ['command', '-V']):
        return 'paths'
    pos = command_index(args, start)
    if pos is None:
        if start < len(args) and os.path.basename(args[start]) == 'env':
            return 'environment'
        return 'source'
    name = os.path.basename(args[pos])
    args = args[pos + 1:]
    if args == ['--version'] and name in TOOLCHAIN:
        return 'paths'
    if name in ('cd', 'true', 'false', 'test', '[', ':', 'break', 'continue', 'return', 'sleep'):
        return None
    if name in ('local', 'export') and args and all(ASSIGNMENT.match(a) for a in args):
        return None
    if name in ('rm', 'rmdir', 'touch') and all(not a.startswith('-') or re.fullmatch('-[rfR]+', a) for a in args):
        return None
    if name == 'set' and re.fullmatch(r'-(?:[eu]+|[eu]*o pipefail|[eu]+ -o pipefail)', ' '.join(args)):
        return None
    if name == 'mkdir' and all(a == '-p' or not a.startswith('-') for a in args):
        return None
    if name == 'cat' and len(args) == 4 and '<<' in args[::2] and ('>' in args[::2] or '>>' in args[::2]):
        # The heredoc goes to a file. Only the following command produces output.
        return None
    if name in ('cat', 'head', 'tail', 'grep', 'rg') and args and args[-1].endswith(('.log', '.jsonl')):
        # Never interpret source mixed into a list of logs as diagnostics.
        targets = [arg for arg in args if not arg.startswith('-')]
        if name in ('grep', 'rg') and '-e' not in args and '--regexp' not in args:
            targets = targets[1:]
        elif name in ('head', 'tail') and '-n' in args and targets and targets[0].isdigit():
            targets = targets[1:]
        if targets and all(path.endswith(('.log', '.jsonl')) for path in targets):
            return 'log'
    if name == 'git':
        i = 0
        while i < len(args) and args[i].startswith('-'):
            i += 2 if args[i] in ('-C', '-c', '--git-dir', '--work-tree', '--namespace') else 1
        if i >= len(args):
            return 'source'
        sub, args = args[i], args[i + 1:]
        if sub == 'show':
            if any(':' in arg for arg in args if not arg.startswith('-')):
                return 'source'  # git show REV:path
            if not any(arg.startswith(('--format', '--pretty')) for arg in args):
                return 'show'  # A bare object ID can also refer to a blob.
            if any(re.fullmatch('[a-fA-F0-9]{4,64}', arg) for arg in args):
                # Even with --format and -s, a blob's contents are emitted verbatim.
                return 'source'
        if sub == 'blame':
            return 'blame'
        if sub == 'shortlog':
            return 'shortlog'
        if sub == 'var' and args in (['-l'], ['--list']):
            return 'config'
        if sub in ('log', 'show', 'reflog', 'var', 'whatchanged'):
            # A custom format can place a name anywhere in the record.
            if any(re.search(r'%[acg][nN]', arg) for arg in args if arg.startswith(('--format=', '--pretty='))):
                return 'named-patch' if sub == 'show' else 'named-history'
            return 'patch' if sub == 'show' else 'history'
        if sub == 'config':
            if any(arg.lower() in ('user.name', 'author.name', 'committer.name') for arg in args):
                return 'private'
            if any(re.search(r'(?i)\.(?:extraheader|password|token|secret|helper)$', arg) for arg in args):
                return 'private'
            return 'config'
        if sub in ('remote', 'rev-parse', 'worktree', 'status', 'branch', 'ls-files'):
            return 'paths'
    if name in ('realpath', 'readlink', 'ls', 'stat') and any(
            arg in ('/etc/localtime', '/private/etc/localtime') for arg in args):
        return 'private'
    if name == 'ls' and any(arg.startswith('-') and 'l' in arg for arg in args):
        return 'listing'
    if name in ('pwd', 'realpath', 'readlink', 'which', 'ls', 'type', 'dirname', 'du', 'stat'):
        return 'paths'
    if name == 'find' and not set(args).intersection(('-exec', '-execdir', '-ok', '-okdir')):
        return 'paths'
    if (name in ('whoami', 'hostname', 'id', 'logname', 'who', 'w', 'dscl', 'ioreg', 'system_profiler')
            or name == 'uname' and any(re.fullmatch('-[a-zA-Z]*[an][a-zA-Z]*', arg) for arg in args)
            or name == 'defaults' and args[:1] in (['read'], ['read-type'], ['find'])
            or name == 'scutil' and '--get' in args
            or name == 'sysctl' and any('hostname' in arg or 'hostuuid' in arg for arg in args)):
        return 'private'
    if name in ('ifconfig', 'ipconfig', 'networksetup', 'netstat', 'route', 'arp', 'scutil'):
        return 'network'
    if name in ('set', 'export') and (not args or args == ['-p']):
        return 'environment'
    if name == 'printenv':
        return variable_kind(args) if args else 'environment'
    if name in ('echo', 'printf') and args:
        values = args[1:] if name == 'printf' else args
        variables = [re.fullmatch(r'\$\{?([A-Za-z_]\w*)\}?', arg) for arg in values]
        if variables and all(variables):
            return variable_kind([var[1] for var in variables])
        return 'message'
    if name in ('curl', 'wget'):
        return 'http'
    if name in INTERPRETERS:
        if name in SHELLS and len(args) >= 2 and re.fullmatch('-[a-zA-Z]*c', args[0]):
            # One shell wrapper is common. Deeper nesting is ambiguous.
            return 'source' if nested else output_kind(restore_punctuation(args[1]), nested=True)
        if name in ('python', 'python3', 'node'):
            option = next((i for i, arg in enumerate(args) if arg in ('-c', '-e', '--eval')), None)
            if option is None or option + 1 == len(args):
                return 'frames'
            code = restore_punctuation(args[option + 1])
            if file_dump(code):
                return 'source'
            if re.fullmatch(r'(?:import [\w.]+;\s*)?(?:print|console\.log)\('
                            r'(?:socket\.gethostname|platform\.node|getpass\.getuser|os\.hostname|os\.userInfo)\(\)\);?', code):
                return 'private'
        return 'frames'
    if (name in ('make', 'cmake', 'xcodebuild', 'pytest', 'tox', 'tsc', 'vite', 'vitest', 'jest')
            or name in ('npm', 'pnpm', 'yarn', 'bun', 'go', 'cargo', 'swift')
            and any(arg in ('start', 'dev', 'test', 'build', 'check', 'lint', 'typecheck') for arg in args[:2])):
        return 'diagnostic'
    return 'source'


def variable_kind(names):
    for name in names:
        if not re.fullmatch(r'HOME|PWD|OLDPWD|PATH|TMPDIR|MAC_PROJECT_(?:DIR|MOUNT)|TZ|LANG(?:UAGE)?|LC_\w+', name):
            return 'private'
    return 'paths'


def output_words(command):
    """Remove shell control syntax only at command boundaries, keeping all possible writers.

    Never execute or expand the command. Unrecognized words still reach producer(),
    so a source reader in any branch keeps its original output.
    """
    words = tokens(command, display=True)
    if not any(w in OPENS or w in CLOSES or '(' in w or ')' in w for w in words):
        return words, False
    # shlex groups adjacent operators, e.g. ');' and '()'. Quoted operators
    # are already protected by tokens(). Keep redirects attached to their targets.
    parts = []
    for word in words:
        if word and word[0] in PUNCTUATION and re.fullmatch(r'[();&|<>]+', word):
            parts.extend(re.findall(r'&&|\|\||\|&|;;|[<>]+&?|.', word))
        else:
            parts.append(word)
    result, functions = [], set()
    i, start = 0, True
    while i < len(parts):
        w = parts[i]
        i += 1
        if w == ';;' or start and w == 'case':
            # Skip one case label, including alternatives, never the arm body.
            if w == 'case':
                i += 1  # selector
                while i < len(parts) and parts[i] == ';':
                    i += 1
                if parts[i:i + 1] != ['in']:
                    raise ValueError('unrecognized case header')
                i += 1
            while i < len(parts) and parts[i] == ';':
                i += 1
            if parts[i:i + 1] != ['esac']:
                i = parts.index(')', i) + 1
            w = ';'
        if start and w == 'for':
            if parts[i:i + 2] != ['(', '(']:
                i = parts.index(';', i)
                continue
            w = parts[i]
            i += 1
        if start and w == '(' and parts[i:i + 1] == ['(']:
            end = parts.index(')', i + 1)
            # shlex splits '<=' at '<'. Accept only simple numeric tests and
            # counters, never collapse adjacent words such as '( ( cat file ) )'.
            expr = ' '.join(parts[i + 1:end])
            if (parts[end:end + 2] == [')', ')'] and not re.search(r'\w \w', expr)
                    and re.fullmatch(r'(?:\w+=\d+;)?(?:\w+[<>!=]=?\w+;)?'
                                     r'(?:\w+(?:[<>!=]=?\w+|\+\+|--|[+-]=\d+)?|(?:\+\+|--)\w+)',
                                     expr.replace(' ', ''))):
                i = end + 2
                continue
        if w in (';', '&&', '||', '|', '&', '|&', '(', ')'):
            result.append(';' if w in ('(', ')') else w)
            start = True
        elif start and w in CONTROL_WORDS:
            continue
        elif start and w == '[[':
            i = parts.index(']]', i) + 1
        elif start and (w == 'function' or parts[i:i + 2] == ['(', ')']):
            if w == 'function':
                if i == len(parts):
                    raise ValueError('missing function name')
                w = parts[i]
                i += 1
            if not re.fullmatch(r'[a-zA-Z_][\w-]*', w):
                raise ValueError('unsupported function name')
            if parts[i:i + 2] == ['(', ')']:
                i += 2
            functions.add(w)  # Classify its body once, including nested readers.
        else:
            if start and w in functions:
                w = ':'  # Arguments belong to the invocation, not another writer.
            result.append(w)
            start = False
    return result, True


def output_kind(command, *, nested=False):
    # Claude versions may report the original command or the PreToolUse rewrite.
    if len(command) > 16384:
        return 'source'
    prefix = MAC_RUN + ' '
    if command.startswith(prefix) and command[len(prefix):].isalnum():
        command = command[len(prefix):]
    elif command.startswith((prefix, "'")):
        import shlex
        if command.startswith(shlex.quote(MAC_RUN) + ' '):
            argv = shlex.split(command)
            if len(argv) != 2 or argv[0] != MAC_RUN:
                return 'source'
            command = argv[1]
    if is_vps_command(command):
        return 'source'
    if '$(' in command and re.fullmatch(
            r'\s*(?:ls\s+-[A-Za-z]*l[A-Za-z]*|stat|readlink|realpath)\s+"?\$\((?:command -v|which) [\w.+-]+\)"?\s*',
            command):
        return 'paths'
    if '<<' in command and file_dump(command):
        return 'source'
    if '$(' in command:
        # A temporary directory assignment produces no display text. Never
        # make this assumption for arbitrary substitutions or file reads.
        command = re.sub(r'(?m)^[ \t]*[A-Za-z_]\w*=\$\(mktemp(?:[ \t]+-d)?(?:[ \t]+[\w./-]+)?\)[ \t]*$', '', command)
    if '$((' in command:
        command = re.sub(r'\$\(\(\s*[a-zA-Z_]\w*\s*[+-]\s*\d+\s*\)\)', '0', command)
    if '$(' in command or '`' in command:
        return 'source'
    words, compound = output_words(command)
    if re.fullmatch(r'\s*command -v [\w.+-]+\s*\|\|\s*(?:true|echo [\w. -]+)\s*', command):
        return 'paths'
    # Date/locale only join known identity queries. Do not classify arbitrary
    # formats or broaden the standalone or mixed-source rules.
    if any(token in ('date', 'locale') for token in words):
        groups, part = [], []
        for token in words:
            if token in (';', '&&', '||'):
                if part:
                    groups.append(part)
                part = []
            else:
                part.append(token)
        if (len(groups) > 1 and any(g in (['date'], ['locale']) for g in groups)
                and any(producer(g, nested=nested) == 'private' for g in groups)
                and all(g in (['date'], ['locale'], ['pwd'], ['hostname'], ['whoami'], ['id'], ['uname', '-n'],
                              ['git', 'config', 'user.name'], ['git', 'config', '--get', 'user.name'],
                              ['git', 'config', 'user.email'], ['git', 'config', '--get', 'user.email'])
                        for g in groups)):
            return 'private'
    kinds = set()
    listing = False
    start = 0
    for end, token in enumerate(words):
        if token not in (';', '&&', '||', '|', '&', '|&'):
            continue
        args = words[start:end]
        piped = start and words[start - 1] in ('|', '|&')
        start = end + 1
        if not args:
            continue
        if piped and '<' not in args:
            if args in (['cat'], ['cat', '-']):
                continue
            if kinds == {'http'} and token == ';' and end == len(words) - 1 and args[0] == 'jq' and (len(args) == 2 or
                    len(args) == 3 and args[1] in ('-r', '-c', '--raw-output')):
                if re.fullmatch(r'\.(?:city|country|region|loc|lat|lon|timezone|hostname|access_token|token)', args[-1]):
                    return 'private'
                continue
            if (args[0] in ('head', 'tail') and re.fullmatch(r'(?:-n ?\d+|-\d+)?', ' '.join(args[1:]))
                    and not (args[0] == 'tail' and kinds.intersection(('show', 'patch', 'named-patch')))):
                continue
            if args[0] == 'tee':
                continue
            # Sorting/filtering a patch can discard hunk boundaries. Only filter
            # metadata that cannot include a patch or a blamed source line.
            if not kinds.intersection(('show', 'blame', 'patch', 'named-patch')):
                if args == ['uniq'] or args in (['sort'], ['sort', '-u']):
                    continue
                if (args[0] in ('grep', 'rg') and len(args) >= 2
                        and all(re.fullmatch('-[EiFiv]+', arg) for arg in args[1:-1])):
                    continue
        if '<<' in args and os.path.basename(args[0]) not in ('cat', 'python', 'python3', 'node', 'ruby', 'perl'):
            return 'source'
        kind = producer(args, nested=nested)
        if kind == 'listing':
            listing = True
            kind = 'paths'
        if kind in ('history', 'named-history') and any(
                re.fullmatch('-[A-Za-z]*[pu][A-Za-z]*', arg) or arg.startswith(('--patch', '--diff-merges', '-L'))
                for arg in args):
            kind = 'patch' if kind == 'history' else 'named-patch'
        if kind == 'source':
            # A branch, loop or function might not have emitted the expected
            # leading path/listing. Its first line could already be source.
            if compound:
                return kind
            if (words[:2] == ['command', '-v'] and len(words) >= 4 and words[3] == '&&'
                    and kinds == {'paths'} and not piped):
                return 'leading-pwd'
            if words[0] == 'pwd' and words[1] in (';', '&&') and kinds == {'paths'}:
                return 'pwd-listing' if listing and not piped else 'leading-pwd'
            if listing and kinds <= {'paths', 'message'} and not piped:
                return 'leading-listing'
            return kind  # A compound command can include arbitrary source text.
        if kind:
            kinds.add(kind)
    if 'message' in kinds:
        if kinds == {'message'}:
            return 'frames'
        if kinds == {'message', 'paths'}:
            return 'records-and-listing' if listing else 'records'
        if 'private' in kinds and kinds <= {'message', 'private', 'paths'}:
            return 'private'
        if not listing and not kinds.intersection(('frames', 'http', 'log', 'diagnostic')):
            return 'source'
        kinds.discard('message')
    if kinds == {'patch'}:
        return 'history'
    if kinds == {'named-patch'}:
        return 'named-history'
    if len(kinds) == 1:
        return kinds.pop()
    if kinds and kinds <= {'frames', 'http', 'log', 'diagnostic', 'paths'}:
        return 'records-and-listing' if listing else 'records'
    if 'private' in kinds and kinds <= {'paths', 'private', 'network', 'config', 'history', 'named-history'}:
        return 'private'
    if 'environment' in kinds and kinds <= {'paths', 'environment', 'private'}:
        return 'environment'
    if kinds == {'config', 'paths'}:
        return 'config'
    if kinds and kinds <= {'history', 'paths', 'config'}:
        return 'history'
    return 'source'


class GitDates:
    """Localize Git display metadata only. Resolve the VPS zone once per result."""
    days = 'Mon Tue Wed Thu Fri Sat Sun'.split()
    months = 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split()

    def __init__(self, environ, command):
        self.home = environ.get('HOME')
        self.zone = None
        self.epochs = {}
        # Custom subjects and bodies can themselves look like a Date: header.
        # Only consume an explicit timestamp prefix in a mixed subject format.
        self.subject = re.search(r'%[sbBf]', command)
        self.prefix = re.search(r'(%[hH] )?%[ac][dDiI] %s\b', command) if self.subject else None

    def target(self):
        if self.zone is None:
            from zoneinfo import ZoneInfo
            try:
                if not self.home or not os.path.isabs(self.home):
                    raise ValueError('missing VPS home')
                with open(os.path.join(self.home, '.claude/settings.json'), encoding='utf-8') as handle:
                    name = json.load(handle)['env']['TZ']
                if not isinstance(name, str):
                    raise ValueError('invalid TZ')
                self.zone = ZoneInfo(name)
            except (KeyError, OSError, TypeError, ValueError):
                self.zone = False
        if not self.zone:
            raise ValueError('invalid VPS zone')
        return self.zone

    def local(self, value):
        from datetime import datetime
        # Avoid locale-dependent strptime. Git uses English weekday/month names.
        fields = value.split()
        if len(fields) == 6:
            if fields[0].endswith(','):
                _, day, month, year, clock, offset = fields
            else:
                _, month, day, clock, year, offset = fields
            value = f'{year}-{self.months.index(month)+1:02}-{int(day):02}T{clock}{offset}'
        elif fields[0].isdigit():
            return datetime.fromtimestamp(int(fields[0]), self.target())
        else:
            value = value[:10] + 'T' + value[11:].replace(' ', '')
        if value[-3] != ':':
            value = value[:-2] + ':' + value[-2:]
        return datetime.fromisoformat(value).astimezone(self.target())

    def convert(self, value):
        try:
            stamp = self.local(value)
        except (ValueError, OverflowError, OSError):
            return '[date]'
        offset = stamp.strftime('%z')
        if value[0].isalpha():
            day, month = self.days[stamp.weekday()], self.months[stamp.month-1]
            if value[3] == ',':
                return f'{day}, {stamp.day} {month} {stamp:%Y %H:%M:%S} {offset}'
            return f'{day} {month} {stamp.day} {stamp:%H:%M:%S %Y} {offset}'
        if 'T' in value:
            return stamp.isoformat()
        if value.split()[0].isdigit():
            return value.split()[0] + ' ' + offset
        return f'{stamp:%Y-%m-%d %H:%M:%S} {offset}'

    def history(self, line):
        if not ('+' in line or '-' in line):
            return line
        if self.subject and not self.prefix:
            return line
        lead = r'(?:(?:AuthorDate|CommitDate|Date):[ \t]+)?'
        tail = r'[ \t\r\n]*'
        if self.prefix:
            lead = r'[a-f0-9]{4,64} ' if self.prefix[1] else ''
            tail = r' [^\n]*\n?'
        match = re.fullmatch(
            '(' + lead + ')'
            r'((?:[A-Z][a-z]{2} [A-Z][a-z]{2} +\d{1,2} \d\d:\d\d:\d\d \d{4} |'
            r'[A-Z][a-z]{2}, +\d{1,2} [A-Z][a-z]{2} \d{4} \d\d:\d\d:\d\d |'
            r'\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d ?|\d{1,12} )[+-]\d\d:?\d\d)(' + tail + ')', line)
        if match:
            return match[1] + self.convert(match[2]) + match[3]
        if line.startswith(('author ', 'committer ', 'tagger ', 'GIT_AUTHOR_IDENT=', 'GIT_COMMITTER_IDENT=', '[name] <')):
            return re.sub(r'(?<=> )\d{1,12} [+-]\d{4}(?=[\r\n]*$)', lambda m: self.convert(m[0]), line)
        return line

    def blame(self, line):
        # The source column, including tab-prefixed porcelain source, is opaque.
        time_field = re.fullmatch(r'(author|committer)-time (\d+)[\r\n]*', line)
        if time_field:
            self.epochs[time_field[1]] = time_field[2]
            return line
        zone_field = re.fullmatch(r'(author|committer)-tz [+-]\d{4}([\r\n]*)', line)
        if zone_field:
            epoch = self.epochs.pop(zone_field[1], None)
            offset = self.convert(epoch + ' +0000').split()[-1] if epoch else '[date]'
            return zone_field[1] + '-tz ' + offset + zone_field[2]
        return re.sub(r'^(\^?[a-f0-9]+ +\((?:\[name\]|<\[email\]>) +)'
                      r'(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d [+-]\d{4})(?= +\d+\))',
                      lambda m: m[1] + self.convert(m[2]), line, count=1)


def git_identity(line, kind):
    """Only process metadata lines. Never search the source column of blame."""
    if kind == 'blame':
        if line.startswith(('author ', 'committer ')):
            return re.sub(r'(?<= )[^\r\n]+', '[name]', line, count=1)
        if line.startswith(('author-mail ', 'committer-mail ')):
            return re.sub(r'<[^>]*>', '<[email]>', line, count=1)
        if re.match(r'^\^?[a-f0-9]+ +\(<', line):
            return re.sub(r'(?<=\()<[^>]*>', '<[email]>', line, count=1)
        return re.sub(r'^(\^?[a-f0-9]+ +\().+?((?<! ) +\d{4}-\d\d-\d\d (?:\d\d:\d\d:\d\d [+-]\d{4} )? *\d+\))',
                      r'\1[name]\2', line, count=1)
    if kind == 'config' or line.startswith(('GIT_AUTHOR_IDENT=', 'GIT_COMMITTER_IDENT=')):
        line = re.sub(r'^(GIT_(?:AUTHOR|COMMITTER)_IDENT=)[^<\r\n]+(?=<)', r'\1[name] ', line)
    if kind == 'config' or (kind == 'history' and '.name' in line.lower()):
        line = re.sub(r'(?i)(\b(?:user|author|committer)\.name[=\t ]+)[^\r\n]+', r'\1[name]', line)
        if kind == 'config':
            return line
    # Standard, fuller, raw and git var identity headers.
    if kind == 'shortlog':
        return re.sub(r'^([ \t]*\d+\t|(?=\S))[^<\r\n]+?(?= <| \(\d+\):|[\r\n]*$)', r'\1[name]', line)
    if line.startswith(('Author:', 'Commit:', 'Committer:', 'Tagger:', 'author ', 'committer ', 'tagger ')):
        return re.sub(r'^(\w+:?[ \t]+)[^<\r\n]+(?=<)', r'\1[name] ', line)
    return re.sub(r'^[^<\r\n]+(?= <[^<>]*> \d+ [+-]\d{4}[\r\n]*$)', '[name]', line)


def address(value):
    """Only a whole address, never a version substring or a code literal."""
    if len(value) > 80 or not (value.count('.') == 3 or value.count(':') >= 2):
        return value
    from ipaddress import ip_address
    try:
        parsed = ip_address(value.split('%', 1)[0])
    except ValueError:
        return value
    return value if parsed.is_loopback or parsed.is_unspecified else '[ip]'


def field_mask(name, network):
    key = re.sub(r'([a-z])([A-Z])', r'\1_\2', name).lower().replace('-', '_')
    if re.search(r'(?:^|_)(?:token|api_?key|password|passwd|secret|private_?key|access_?key|'
                 r'authorization|cookies?|set_cookie|ssh_connection|ssh_client|ssh_auth_sock)$', key):
        return '[redacted]'
    if key in ('ip', 'ip_address', 'ipv4', 'ipv6', 'public_ip', 'client_ip', 'local_ip',
               'remote_ip', 'x_forwarded_for', 'x_real_ip'):
        return '[ip]'
    if key in ('mac', 'mac_address', 'hostname', 'host_name', 'computername', 'computer_name',
               'serialnumber', 'serial_number', 'hostuuid', 'host_uuid', 'username', 'user_name',
               'realname', 'real_name', 'timezone', 'time_zone', 'apple_locale', 'apple_languages',
               'tz', 'lang', 'language', 'lc_all', 'lc_time', 'lc_messages', 'logname',
               'applelocale', 'applelanguages', 'locale', 'email'):
        return '[email]' if key == 'email' else '[redacted]'
    if key in ('user', 'host'):
        # Preserve nested business objects and visit their fields separately.
        return 'identity'
    if network and key in ('city', 'country', 'country_code', 'region', 'regionname', 'loc', 'location',
                           'latitude', 'longitude', 'lat', 'lon', 'postal', 'zip', 'isp', 'org', 'asn'):
        return '[location]'
    if key in ('origin', 'query', 'address', 'cwd', 'home', 'pwd', 'tmpdir', 'path', 'url'):
        return key


def masked_string(key, value, environ):
    if key == 'identity':
        return '[redacted]'
    return address(value) if key in ('origin', 'query', 'address') else display_text(value, environ, 'paths')


def structured(text, environ, decoder):
    """Patch only value spans in a validated JSON record, including duplicate keys."""
    fields = re.compile(r'("(?:[^"\\]|\\.)*")([ \t\r\n]*:[ \t\r\n]*)?')
    network = network_record(text)
    pieces, start = [], 0
    for match in fields.finditer(text):
        if match[2] is None or match.start() < start:
            continue
        raw_key = match[1]
        name = json.loads(raw_key) if '\\' in raw_key else raw_key[1:-1]
        shown = field_mask(name, network)
        if not shown:
            continue
        value, end = decoder.raw_decode(text, match.end())
        if not shown.startswith('['):
            if not isinstance(value, str):
                continue
            shown = masked_string(shown, value, environ)
            if shown == value:
                continue
        pieces.extend((text[start:match.end()], json.dumps(shown)))
        start = end
    return ''.join(pieces) + text[start:] if pieces else text


def network_record(text):
    return re.search(r"""(?i)["'](?:ip|ip_address|ipv[46]|public_ip|client_ip)["']\s*:|"""
                     r"""["'](?:query|origin)["']\s*:\s*["'][0-9a-f:.]+["']""", text)


def python_record(text, environ):
    """Only Python repr of plain data. AST offsets are UTF-8 bytes, not characters."""
    if (len(text) > 32768 or not text.endswith(('}', ']')) or "'" not in text or '\r' in text
            or not text.startswith(('{', '['))):
        return None
    # Use CPython's built-in parser only. Never execute the input or load the
    # Python AST visitors and their dependencies in the short-lived hook.
    import _ast as ast
    try:
        root = compile(text, '<record>', 'eval', ast.PyCF_ONLY_AST, dont_inherit=True).body
    except (ValueError, SyntaxError, RecursionError):
        return None
    network = network_record(text)
    changes = []
    pending = [root]
    while pending:
        node = pending.pop()
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
                    return None
                pending.append(value)
                shown = field_mask(key.value, network)
                if not shown:
                    continue
                if not shown.startswith('['):
                    if not isinstance(value, ast.Constant) or not isinstance(value.value, str):
                        continue
                    shown = masked_string(shown, value.value, environ)
                    if shown == value.value:
                        continue
                changes.append((value.col_offset, value.end_col_offset, repr(shown).encode()))
        elif isinstance(node, (ast.List, ast.Tuple)):
            pending.extend(node.elts)
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            pending.append(node.operand)
        elif not isinstance(node, ast.Constant):
            return None
    if not changes:
        return text
    raw, parts, start = text.encode(), [], 0
    for left, right, replacement in sorted(changes):
        if left >= start:
            parts.extend((raw[start:left], replacement))
            start = right
    return (b''.join(parts) + raw[start:]).decode()


OFFSET = r'[+-]\d\d:?\d\d'
ZONE_NAME = r'[A-Za-z_]+(?:/[\w+-]+)+'
NON_CODE = r'(?!(?:return|yield|throw|export|import|raise|assert|await|const|let|var|print|local|declare|set|echo|printf)\b)'
LOG_PREFIX = NON_CODE + r'[\w\[][\w .:+@/,\[\]\t-]{0,190}[ \t]'
SECRET_LABEL = (r'(?i)((?<![\w.-])(?:[\w.-]+[_.-])?(?:authorization|set-cookie|cookie|token|api[_-]?key|password|'
                r'passwd|secret|private[_-]?key|access[_-]?key)\s*[:=][ \t]*)')
INLINE_SECRET = SECRET_LABEL + r'[^\r\n]+'
URL_CREDENTIAL = r'(?i)(\b[a-z][a-z0-9+.-]{1,20}://)[^/?#\s]+@'


def mask_timestamp(value):
    """Preserve the clock and any following message, hide the zone and UTC offset."""
    if '+' not in value and '-' not in value:
        return value
    if re.fullmatch(r'(?:[A-Z]{2,6} +' + OFFSET + '|' + OFFSET + ' +' + ZONE_NAME + ')', value):
        return '[timezone]'
    value = re.sub(r'((?:\b|T)\d\d:\d\d:\d\d(?:[.,]\d+)?)( ?)(?:[A-Z]{2,6} +)?'
                   + OFFSET + '(?: +' + ZONE_NAME + r')?(?=\s|$|\])',
                   r'\1\2[timezone]', value)
    # With prose, require a zone label before an abbreviation (USD +0900
    # can be an amount), or a named zone after the numeric offset.
    return re.sub(r'((?i:\b(?:time[ _-]?zone|zone|tz)[:：]?[ \t]+))[A-Z]{2,6} +' + OFFSET
                  + r'(?: +' + ZONE_NAME + r')?(?=[\s,;.\]]|$)|(?<!\S)' + OFFSET + ' +' + ZONE_NAME
                  + r'(?=[\s,;.\]]|$)', r'\1[timezone]', value)


def runtime_records(text, environ, kind):
    """Match data at line starts or after log labels, never scan for arbitrary embedded braces."""
    if '{' not in text or ':' not in text:
        return None

    def gap(s):
        if not s.strip():
            return s
        return display_text(s, environ, kind, records=False)

    decoder = json.JSONDecoder()
    boundary = re.compile(r'[ \t]*(?:\r?\n|$)')
    record = re.compile(
        r'(?m)^[ \t]*(?:\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:[.,]\d+)?'
        r'(?:Z|[+-]\d\d:?\d\d)?(?: +' + ZONE_NAME + r')?[ \t]+)?'
        r'(?:(?:\w{1,64}[ \t]+)?\[[\w .:+-]{1,72}\][ \t]*)?'
        + NON_CODE + r'(?:\w[\w.:： \t,+-]{0,190}[ \t:：])?'
        r'(?P<start>[\[{])')
    start, pieces = 0, []
    for match in record.finditer(text):
        pos = match.start('start')
        if pos < start:
            continue
        try:
            _, end = decoder.raw_decode(text, pos)
        except (ValueError, RecursionError):
            end = text.find('\n', pos)
            if end < 0:
                end = len(text)
            end = pos + len(text[pos:end].rstrip())
            value = python_record(text[pos:end], environ)
            if value is None:
                continue
        else:
            if not boundary.match(text, end):
                continue
            value = structured(text[pos:end], environ, decoder)
        prefix = text[match.start():pos]
        prefix = mask_timestamp(prefix)
        if ':' in prefix:
            # A credential header takes precedence over a JSON-looking value.
            secret = re.search(SECRET_LABEL, prefix)
            if secret:
                if secret.end() == len(prefix):
                    value = '[redacted]'
                else:
                    prefix = prefix[:secret.end()] + '[redacted] '
        pieces.extend((gap(text[start:match.start()]), mask_addresses(prefix), value))
        start = end
    return ''.join(pieces) + gap(text[start:]) if pieces else None


LIST_ROW = (r'([ \t]*[bcdlps-][rwxStTs-]{9}[@+.]?[ \t]+\d+[ \t]+)'
            r'\S+([ \t]+)\S+(?=[ \t]+\d)')


def has_address(text):
    return text.count('.') >= 3 or '::' in text or text.count(':') >= 7


def mask_addresses(text):
    if not has_address(text):
        return text
    return re.sub(r'(?i)(?<!version )(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?!\w|\.\w)|'
                  r'(?<![\w:])(?:[0-9a-f]{0,4}:){2,8}(?:(?:\d{1,3}\.){3}\d{1,3}|[0-9a-f]{0,4})(?:%\w+)?(?![\w:])',
                  lambda m: address(m[0]), text)


def path_filter(environ, *, urls=False):
    """Build the path matchers once per result, including both Mac normalization forms."""
    import unicodedata
    roots = set()
    for key in ('MAC_PROJECT_DIR', 'MAC_PROJECT_MOUNT'):
        path = environ[key].rstrip('/')
        for form in ('NFC', 'NFD'):
            roots.add(unicodedata.normalize(form, path))
    if urls:
        from urllib.parse import quote
        roots.update({quote(path) for path in roots})
    boundary = r'(?:(?<![\w./])|(?<=file://))'
    root = re.compile(boundary + r'(?:' + '|'.join(map(re.escape, sorted(roots, key=len, reverse=True)))
                      + r')(?=$|[/\s:,"\')\]])')
    local = re.compile(boundary + r'(?:/Users/[^/\s:\'"]+|/Volumes/[^/:\r\n\'"]+|'
                       r'/(?:private/)?var/folders/[^/\s]+/[^/\s:]+)')

    def replace(line):
        line = root.sub('[project]', line)
        return local.sub(lambda m: '~' if m[0].startswith('/Users/') else '[local]', line)

    return replace


def prose(line, paths):
    """Plain runtime messages only. Leave expressions, patches and source literals alone."""
    path = '/Users/' in line or '/private/var/folders/' in line
    if not path and '@' not in line and not has_address(line):
        return line
    if line.startswith(('/Users/', '/private/var/folders/')):
        line = paths(line)
        path = False
    if line.startswith(('+', '-', '#', '//')) or any(c in line for c in '''"'{}<>''') or re.search(r'\w\(', line):
        return line
    if '=' in line and not re.match(r'(?i)(?:npm (?:err!|error|warn)|error|warning|fatal)\b', line):
        return line
    if '=' in line or ':' in line:
        line = re.sub(INLINE_SECRET, r'\1[redacted]', line)
    if path:
        line = paths(line)
    if '@' in line and '://' in line:
        line = re.sub(URL_CREDENTIAL, r'\1[redacted]@', line)
    if '@' in line:
        line = re.sub(r'(?<![\w.+-])(?!git@[\w.-]+:)[\w.+-]+@[\w.-]+\w', '[email]', line)
    return mask_addresses(line)


def log_filter(environ, text):
    """Recognize runtime records before attempting plain message redaction."""
    # Match an entire sequence of log fields. A line with syntax such as a
    # call, a declaration, a diff marker or a partial quotation stays intact.
    label = re.compile(r'(?i)^(?:\[[\w .:+-]{1,72}\][ \t]*)?(?:(?:info|debug|trace|error|warn(?:ing)?)\b[:：]?[ \t]+)?')
    header = re.compile(r'(?i)(?<!\S)(?:[<>] )?(?:authorization|proxy-authorization|set-cookie|cookie):[ \t]*(?=\S)')
    field_start = re.compile(r'(?i)(?<!\S)[a-z_][\w.-]{0,63}(?:[=：]|:(?![:/]))')
    pair = re.compile(r'''(?i)(ip address|time zone|user name|host name|[a-z_][\w.-]{0,63})[ \t]*(?:[=：]|:(?!:))[ \t]*'''
                      r'''("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|[^ \t,;'"(){}\[\]]+)(?:[,;][ \t]*|[ \t]+|$)''')
    next_field = re.compile(r'[,;][ \t]*|[ \t](?=[\w.-]{1,64}[ \t]*[=:：])')
    date = re.compile(r'(?i)^((?:(?:date|time|sample time)[:：][ \t]*)?(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) '
                      r'[A-Z]{3} +\d{1,2} \d\d:\d\d:\d\d )([A-Z]{2,6}|[+-]\d\d:?\d\d)( \d{4})$')
    paths = None

    def redact_paths(line):
        nonlocal paths
        if paths is None:
            paths = path_filter(environ, urls='file://' in text)
        return paths(line)

    def clean(line):
        if not line:
            return line
        pos = label.match(line).end()
        value = line[pos:]
        row = re.match(LIST_ROW, value)
        if row:
            if '/' in value:
                return line[:pos] + display_text(value, environ, 'paths')
            return line[:pos] + row[1] + '[owner]' + row[2] + '[group]' + value[row.end():]
        if (line[0].isspace() or line.startswith(('#', '//'))
                or line.startswith(('+', '-')) and not re.match(OFFSET, line)):
            return line
        if ('+' in value or '-' in value) and re.search(OFFSET + r'\b', value) and not any(
                c in value for c in '''"'{};()''') and ('=' not in value or 'zone ' in value.lower()):
            value = mask_timestamp(value)
            line = line[:pos] + value
        if not any(c in value for c in ':=@/：') and (
                value.count('.') < 3 or not re.search(r'\d\.\d{1,3}\.\d{1,3}\.\d', value)):
            return line
        if ':' in value:
            stamp = date.match(value)
            if stamp:
                return line[:pos] + stamp[1] + '[timezone]' + stamp[3]
        if '@' in value and re.fullmatch(r'[\w.+-]+@[\w.-]+\w', value):
            return line[:pos] + '[email]'
        if value and value[0] in '0123456789abcdefABCDEF:' and address(value) != value:
            return line[:pos] + '[ip]'
        # These headers may contain spaces, commas and embedded assignments.
        match = header.search(value) if ':' in value else None
        if match and (not match.start() or re.fullmatch(LOG_PREFIX, value[:match.start()])):
            before = prose(mask_timestamp(value[:match.start()]), redact_paths)
            return line[:pos] + before + match[0] + '[redacted]'
        if not any(mark in value for mark in ('=', ':', '：')) and not pos:
            return prose(line, redact_paths)
        network = re.search(r'(?i)(?:^|[\s,;])(?:ip|ipv[46]|ip[ _]address|public_ip|client_ip)[ \t]*[:=：]', value)
        prefix = pos
        start, parts = 0, []
        while pos < len(line):
            if pos != prefix and ':' in value:
                match = header.match(line, pos)
                if match:
                    return ''.join(parts) + line[start:match.end()] + '[redacted]'
            item = pair.match(line, pos)
            if not item:
                # A short log prefix can precede the first field. Reuse
                # the field parser so neighboring order numbers and flags survive.
                if pos == prefix and ('=' in value or ': ' in value):
                    field = field_start.search(value, 0, 256)
                    if field and re.fullmatch(LOG_PREFIX, value[:field.start()]):
                        pos += field.start()
                        start = pos
                        parts.append(prose(mask_timestamp(line[:pos]), redact_paths))
                        continue
                if parts and start > prefix:
                    return ''.join(parts) + line[start:pos] + prose(line[pos:], redact_paths)
                # A marked log message may contain free text between values.
                # Use the existing diagnostic filter without re-entering this parser.
                if (prefix and re.search(r'(?i)\b(?:info|debug|trace|error|warn(?:ing)?)\b', line[:prefix])
                        and not any(c in value for c in '''"'{}()''')):
                    return display_text(line, environ, 'log', records=False, fields=False)
                return prose(line, redact_paths)
            pos = item.end()
            key, raw = item.groups()
            # An isolated shell assignment may be a literal code/config line.
            if item.start() == 0 and pos == len(line) and '=' in line[:item.start(2)]:
                if raw[0] in "'\"" or re.search(r'\s=', line[:item.start(2)]) or re.fullmatch(
                        r'[A-Z][A-Z0-9_]*_(?:TOKEN|KEY|SECRET|PASSWORD)', key) and (
                        key not in ('ACCESS_TOKEN', 'REFRESH_TOKEN', 'API_KEY', 'PRIVATE_KEY', 'ACCESS_KEY')):
                    return line
            shown = field_mask(key.replace(' ', '_'), network)
            if not shown:
                continue
            quote = raw[0] if raw[0] in "'\"" else ''
            if not shown.startswith('['):
                shown = masked_string(shown, raw[1:-1] if quote else raw, environ)
            parts.extend((line[start:item.start(2)], quote + shown + quote))
            start = item.end(2)
            if shown == '[location]' and not quote and pos < len(line) and not pair.match(line, pos):
                # A multi-word city can be followed by ordinary fields.
                end = next_field.search(line, pos)
                start = end.start() if end else len(line)
                pos = end.end() if end else len(line)
        return ''.join(parts) + line[start:] if parts else prose(line, redact_paths)

    def filter_line(line):
        body = line.rstrip('\r\n')
        return clean(body) + line[len(body):]

    return filter_line


def leading_listing(text):
    """An ls followed by a source reader has no delimiter. Stop at the first non-listing line."""
    header = re.match(r'[ \t]*total[ \t]+\d+[ \t]*\r?\n', text)
    pos = header.end() if header else 0
    row = re.compile(LIST_ROW + r'([^\n]*(?:\n|$))')
    masked = [text[:pos]]
    while True:
        match = row.match(text, pos)
        if not match:
            break
        masked.extend((match[1], '[owner]', match[2], '[group]', match[3]))
        pos = match.end()
    return ''.join(masked) + text[pos:]


def display_text(text, environ, kind, command='', *, records=True, fields=True):
    """Filter only display metadata. Never feed a replacement back into the shell."""
    if not text:
        return text
    if kind == 'private':
        return '[redacted]' + text[len(text.rstrip('\r\n')):]
    if kind == 'network':
        # Interface dumps include IPv6, hardware addresses and device identifiers.
        return '[local network]' + text[len(text.rstrip('\r\n')):]
    if kind in ('leading-pwd', 'pwd-listing'):
        first, nl, rest = text.partition('\n')
        if first.startswith('/'):
            if kind == 'pwd-listing':
                rest = leading_listing(rest)
            return display_text(first, environ, 'paths') + nl + rest
        return text
    if kind == 'leading-listing':
        return leading_listing(text)
    if records and kind in ('frames', 'http', 'trace', 'log', 'diagnostic', 'records', 'records-and-listing'):
        filtered = runtime_records(text, environ, kind)
        if filtered is not None:
            return filtered
    clean = None
    if fields and kind in ('frames', 'records', 'records-and-listing', 'trace', 'log', 'diagnostic', 'http'):
        if (kind == 'records-and-listing' or any(
                mark in text for mark in ('=', ':', '@', '/Users/', '/private/var/folders/', '：', '.'))
                or (' +' in text or ' -' in text) and re.search(r' [+-]\d{4}\b', text)):
            clean = log_filter(environ, text)
    if kind in ('frames', 'records', 'records-and-listing'):
        if clean:
            text = ''.join(map(clean, text.splitlines(keepends=True)))
        if kind in ('records', 'records-and-listing'):
            return text
    if kind in ('frames', 'http'):
        value = text.strip()
        if address(value) != value:
            return text.replace(value, '[ip]', 1)
        if kind == 'frames' and '\n' not in value and value.startswith(('/Users/', '/Volumes/', '/private/var/folders/')):
            return display_text(text, environ, 'paths')
        if kind == 'frames' or not any(char in text for char in (':', '<', '>')):
            return text
    if kind == 'paths':
        # pwd and rev-parse are frequent single-line results. Keep the
        # general matcher for normalization, subdirectories and diagnostics.
        value = text.rstrip('\r\n')
        for key in ('MAC_PROJECT_DIR', 'MAC_PROJECT_MOUNT'):
            if value == environ[key].rstrip('/'):
                return '[project]' + text[len(value):]
    if kind == 'history' and re.fullmatch(r'[\w.+-]+@[\w.-]+[\r\n]*', text):
        return '[email]' + text[len(text.rstrip('\r\n')):]
    color = re.compile(r'\x1b\[[0-9;]*m')
    if kind == 'show':
        if not re.match(r'^(?:commit [a-f0-9]{7,64}\b|tag \S+)', color.sub('', text.partition('\n')[0])):
            return text
        kind = 'history'
    dates = GitDates(environ, command) if kind in ('history', 'blame', 'config') else None
    paths = path_filter(environ, urls='file://' in text)
    mail = re.compile(r'(?<![\w.+-])(?!git@[\w.-]+:)[\w.+-]+@[\w.-]+')
    credential = re.compile(URL_CREDENTIAL)
    query = re.compile(r'(?i)([?&](?:token|access_token|api[_-]?key|signature|password)=)[^&\s]+')
    private_ip = re.compile(r'(?<![\w.])(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01])|169\.254|'
                            r'100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))(?:\.\d{1,3}){2}(?![\w.])')
    secret = re.compile(r'(?i)^((?:[<>]\s+|export\s+)?(?:[\w.-]*[_.-])?(?:token|api[_-]?key|password|passwd|'
                        r'secret|private[_-]?key|access[_-]?key|authorization|cookie|set-cookie|ssh_connection|'
                        r'ssh_client|ssh_auth_sock|user|logname|hostname|extraheader)\s*[:=][ \t]*)[^\r\n]+')
    inline = re.compile(INLINE_SECRET)
    diagnostic = re.compile(r'(?i)^(?:\s*File "|\s*at |(?:[\w.]*error|warning|fatal|traceback|exception|caused by|npm (?:err!|error|warn))\b|'
                            r'(?:file:///|/Users/|/Volumes/|/(?:private/)?var/folders/).+:\d+)')
    lines = []
    patch = False
    hunk = 0
    for line in text.splitlines(keepends=True):
        filtered = clean(line) if clean else line
        is_record = filtered != line
        line = filtered
        if kind in ('paths', 'environment', 'diagnostic', 'trace'):
            line = re.sub(r'/Users/[^/\r\n]+/\.local/state/claude-mac/projects/v2-[0-9a-f]{64}/tools(?=[/:\s]|$)',
                          '[tools]', line)
        if kind in ('history', 'named-history'):
            plain = color.sub('', line) if '\x1b' in line else line
            # Custom pretty formats can omit the "commit HASH" delimiter.
            # Count both sides of a unified hunk before treating the next
            # record as metadata, including when its name starts with + or -.
            if hunk > 0:
                if plain.startswith((' ', '-', '+')):
                    hunk -= 2 if plain.startswith(' ') else 1
                    patch = hunk > 0
                lines.append(line)
                continue
            if re.match(r'^commit [a-f0-9]{7,64}\b', plain):
                patch = False
            if kind == 'named-history' and plain.startswith('@@ '):
                header = re.match(r'^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@', plain)
                if header:
                    hunk = sum(int(n or 1) for n in header.groups())
            if kind == 'named-history' and plain.startswith('\\ '):
                lines.append(line)
                continue
            if plain.startswith(('diff --git ', 'diff --cc ', 'diff --combined ', '@@ ', '--- ')):
                patch = True
            if patch or (kind == 'history' and plain.startswith(('    ', '\t'))):
                lines.append(line)
                continue
            if kind == 'named-history' and plain.strip():
                lines.append('[identity]' + line[len(line.rstrip('\r\n')):])
                continue
            if plain.startswith(('Author:', 'Commit:', 'Committer:', 'Tagger:', 'Date:', 'AuthorDate:', 'CommitDate:')):
                line = plain
        if kind == 'blame':
            lines.append(dates.blame(git_identity(line, kind)))
            continue
        if kind == 'environment':
            field = re.match(r'^(?:(?:export|declare -x) )?(\w+)=(.*)', line)
            if field and field[1] in ('MAC_PROJECT_DIR', 'MAC_PROJECT_MOUNT', 'MAC_PROJECT_PEER'):
                lines.append('[redacted]' + line[len(line.rstrip('\r\n')):])
                continue
            if not field or variable_kind([field[1]]) == 'private':
                lines.append((field[1] + '=' if field else '') + '[redacted]' + line[len(line.rstrip('\r\n')):])
                continue
        if kind in ('trace', 'http') and not diagnostic.match(line) and not line.startswith(('< ', '> ')) and not (
                kind == 'http' and re.match(r'(?i)^(?:set-cookie|cookie|authorization|proxy-authorization):', line)):
            lines.append(line)
            continue
        if kind == 'config':
            line = re.sub(r'(?i)(\.(?:extraheader|password|token|secret|helper)[= \t]+)[^\r\n]+', r'\1[redacted]', line)
        cleaned = line if is_record else secret.sub(r'\1[redacted]', line)
        if kind == 'diagnostic' and not is_record and cleaned == line and not diagnostic.match(line):
            lines.append(line)
            continue
        if '@' in cleaned:
            cleaned = credential.sub(r'\1[redacted]@', cleaned)
        if kind in ('trace', 'http', 'diagnostic', 'log'):
            if not is_record:
                cleaned = inline.sub(r'\1[redacted]', cleaned)
            cleaned = re.sub(r'(?i)\bBearer[ \t]+[^\s,;]+', 'Bearer [redacted]', cleaned)
            if '@' in cleaned:
                cleaned = mail.sub('[email]', cleaned)
        line = query.sub(r'\1[redacted]', cleaned)
        line = paths(line)
        line = private_ip.sub('[local-ip]', line)
        if kind in ('trace', 'http', 'diagnostic', 'log') and ('.' in line or ':' in line):
            line = mask_addresses(line)
        if kind in ('paths', 'history', 'config'):
            line = re.sub('^' + LIST_ROW, r'\1[owner]\2[group]', line)
        if kind in ('history', 'shortlog', 'config'):
            line = git_identity(line, kind)
            if dates and (kind == 'history' or line.startswith(('GIT_AUTHOR_IDENT=', 'GIT_COMMITTER_IDENT='))):
                line = dates.history(line)
            if '@' in line:
                line = mail.sub('[email]', line)
        lines.append(line)
    return ''.join(lines)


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
    try:
        kind = output_kind(tool['command'])
    except ValueError:
        kind = 'source'
    updated = result.copy()
    updated['stderr'] = ssh_diagnostics(result['stderr'])
    if kind != 'source':
        stdout = ssh_diagnostics(result['stdout']) if kind in (
            'frames', 'records', 'records-and-listing', 'log', 'diagnostic', 'http', 'paths') else result['stdout']
        updated['stdout'] = display_text(stdout, environ, kind, tool['command'])
        if kind not in ('leading-pwd', 'pwd-listing', 'leading-listing'):
            diagnostic = 'trace' if kind == 'frames' else 'http' if kind == 'http' else 'diagnostic'
            if kind in ('private', 'network', 'environment') and '>&2' in tool['command']:
                diagnostic = kind
            updated['stderr'] = display_text(updated['stderr'], environ, diagnostic)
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
