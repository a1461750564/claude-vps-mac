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
SHELLS = {'sh', 'bash', 'zsh', 'dash', 'ksh'}
INTERPRETERS = SHELLS | {'python', 'python3', 'node', 'perl', 'ruby'}
# Project toolchains must run on the Mac; next to a VPS-only program they are refused.
TOOLCHAIN = {
    'npm', 'npx', 'pnpm', 'yarn', 'bun', 'deno', 'corepack', 'make', 'cmake', 'cargo', 'go', 'swift',
    'xcodebuild', 'xcrun', 'pod', 'pip', 'pip3', 'uv', 'poetry', 'pytest', 'tox', 'tsc', 'vite', 'vitest',
    'jest', 'playwright', 'electron-forge', 'envkit', 'brew', 'open', 'osascript', 'launchctl', 'sudo',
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
        lexer = shlex.shlex(protect_punctuation(line), posix=True, punctuation_chars=True)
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


def producer(args):
    """Only opt in producers whose output has a known metadata format."""
    start = next((i for i, arg in enumerate(args) if not ASSIGNMENT.match(arg)), len(args))
    pos = command_index(args, start)
    if pos is None:
        if start < len(args) and os.path.basename(args[start]) == 'env':
            return 'environment'
        return 'source'
    name = os.path.basename(args[pos])
    args = args[pos + 1:]
    if name in ('cd', 'true', 'false'):
        return None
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
    if name in ('pwd', 'realpath', 'readlink', 'which', 'ls', 'type', 'dirname', 'du', 'stat'):
        return 'paths'
    if name == 'find' and not set(args).intersection(('-exec', '-execdir', '-ok', '-okdir')):
        return 'paths'
    if name in ('whoami', 'hostname', 'id') or (name == 'uname' and args == ['-n']):
        return 'private'
    if name in ('ifconfig', 'ipconfig'):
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
    if name in INTERPRETERS or name in ('curl', 'wget'):
        return 'frames'
    if (name in ('make', 'cmake', 'xcodebuild', 'pytest', 'tox', 'tsc', 'vite', 'vitest', 'jest')
            or name in ('npm', 'pnpm', 'yarn', 'bun', 'go', 'cargo', 'swift')
            and any(arg in ('test', 'build', 'check', 'lint', 'typecheck') for arg in args[:2])):
        return 'diagnostic'
    return 'source'


def variable_kind(names):
    for name in names:
        if not re.fullmatch(r'HOME|PWD|OLDPWD|PATH|TMPDIR|MAC_PROJECT_(?:DIR|MOUNT)|TZ|LANG(?:UAGE)?|LC_\w+', name):
            return 'private'
    return 'paths'


def output_kind(command):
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
    if is_vps_command(command) or '<<' in command or '$(' in command or '`' in command:
        return 'source'
    words = tokens(command)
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
                and any(producer(g) == 'private' for g in groups)
                and all(g in (['date'], ['locale'], ['pwd'], ['hostname'], ['whoami'], ['id'], ['uname', '-n'],
                              ['git', 'config', 'user.name'], ['git', 'config', '--get', 'user.name'],
                              ['git', 'config', 'user.email'], ['git', 'config', '--get', 'user.email'])
                        for g in groups)):
            return 'private'
    kinds = set()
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
        kind = producer(args)
        if kind in ('history', 'named-history') and any(
                re.fullmatch('-[A-Za-z]*[pu][A-Za-z]*', arg) or arg.startswith(('--patch', '--diff-merges', '-L'))
                for arg in args):
            kind = 'patch' if kind == 'history' else 'named-patch'
        if kind == 'source':
            return kind  # A compound command can include arbitrary source text.
        if kind:
            kinds.add(kind)
    if kinds == {'patch'}:
        return 'history'
    if kinds == {'named-patch'}:
        return 'named-history'
    if len(kinds) == 1:
        return kinds.pop()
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


def display_text(text, environ, kind, command=''):
    """Filter only display metadata. Never feed a replacement back into the shell."""
    if not text:
        return text
    if kind == 'private':
        return '[redacted]' + text[len(text.rstrip('\r\n')):]
    if kind == 'network':
        # Interface dumps include IPv6, hardware addresses and device identifiers.
        return '[local network]' + text[len(text.rstrip('\r\n')):]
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
    import unicodedata
    roots = {}
    for key in ('MAC_PROJECT_DIR', 'MAC_PROJECT_MOUNT'):
        path = environ[key].rstrip('/')
        for form in ('NFC', 'NFD'):
            roots[unicodedata.normalize(form, path)] = '[project]'
    if 'file://' in text:
        from urllib.parse import quote
        roots.update({quote(path): value for path, value in roots.items()})
    boundary = r'(?:(?<![\w./])|(?<=file://))'
    root = re.compile(boundary + r'(?:' + '|'.join(map(re.escape, sorted(roots, key=len, reverse=True)))
                      + r')(?=$|[/\s:,"\')\]])')
    local = re.compile(boundary + r'(?:/Users/[^/\s:\'"]+|/Volumes/[^/:\r\n\'"]+|'
                       r'/(?:private/)?var/folders/[^/\s]+/[^/\s:]+)')
    mail = re.compile(r'(?<![\w.+-])(?!git@[\w.-]+:)[\w.+-]+@[\w.-]+')
    credential = re.compile(r'(?i)(\b[a-z][a-z0-9+.-]{1,20}://)[^/?#\s]+@')
    query = re.compile(r'(?i)([?&](?:token|access_token|api[_-]?key|signature|password)=)[^&\s]+')
    private_ip = re.compile(r'(?<![\w.])(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01])|169\.254|'
                            r'100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))(?:\.\d{1,3}){2}(?![\w.])')
    secret = re.compile(r'(?i)^((?:[<>]\s+|export\s+)?(?:[\w.-]*[_.-])?(?:token|api[_-]?key|password|passwd|'
                        r'secret|private[_-]?key|access[_-]?key|authorization|cookie|set-cookie|ssh_connection|'
                        r'ssh_client|ssh_auth_sock|user|logname|hostname|extraheader)\s*[:=][ \t]*)[^\r\n]+')
    diagnostic = re.compile(r'(?i)^(?:\s*File "|\s*at |(?:error|warning|fatal|traceback|exception|caused by|npm (?:err!|error|warn))\b|'
                            r'(?:file:///|/Users/|/Volumes/|/(?:private/)?var/folders/).+:\d+)')
    lines = []
    patch = False
    hunk = 0
    for line in text.splitlines(keepends=True):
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
        if kind == 'frames' and not diagnostic.match(line) and not line.startswith(('< ', '> ')):
            lines.append(line)
            continue
        if kind == 'config':
            line = re.sub(r'(?i)(\.(?:extraheader|password|token|secret|helper)[= \t]+)[^\r\n]+', r'\1[redacted]', line)
        cleaned = secret.sub(r'\1[redacted]', line)
        if kind == 'diagnostic' and cleaned == line and not diagnostic.match(line):
            lines.append(line)
            continue
        line = credential.sub(r'\1[redacted]@', cleaned)
        line = query.sub(r'\1[redacted]', line)
        line = root.sub(lambda match: roots[match[0]], line)
        line = local.sub(lambda m: '~' if m[0].startswith('/Users/') else '[local]', line)
        line = private_ip.sub('[local-ip]', line)
        if kind == 'paths':
            line = re.sub(r'^([bcdlps-][rwxStTs-]{9}[@+.]?\s+\d+\s+)\S+(\s+)\S+(?=\s+\d+)',
                          r'\1[owner]\2[group]', line)
        if kind in ('history', 'shortlog', 'config'):
            line = git_identity(line, kind)
            if dates and (kind == 'history' or line.startswith(('GIT_AUTHOR_IDENT=', 'GIT_COMMITTER_IDENT='))):
                line = dates.history(line)
            if '@' in line:
                line = mail.sub('[email]', line)
        lines.append(line)
    return ''.join(lines)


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
        return
    updated = result.copy()
    if kind not in ('source', 'frames'):
        updated['stdout'] = display_text(result['stdout'], environ, kind, tool['command'])
    if kind != 'source':
        updated['stderr'] = display_text(result['stderr'], environ, 'frames' if kind == 'frames' else 'diagnostic')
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
