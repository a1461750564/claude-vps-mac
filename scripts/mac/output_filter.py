"""Mac-only display policy. Loaded by the trusted gate into the sandboxed guard.
The project and the remote command cannot supply the policy module.
"""
import os
import re
import time
from functools import lru_cache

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
        if '>' in line:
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


def file_dump(code):
    """A single file print, never an entire script just because it opens a file."""
    return re.fullmatch(
        r'\s*(?:print\((?:open\([^\n()]+\)\.read\(\)|(?:Path\([^\n()]+\)|\w+)\.read_text\(\))\)'
        r'|console\.log\(fs\.readFileSync\([^\n()]+\)\))\s*;?\s*', code) is not None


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
        return 'trace'
    name = os.path.basename(args[pos])
    args = args[pos + 1:]
    if args == ['--version'] and name in TOOLCHAIN:
        return 'paths'
    if name in ('cd', 'true', 'false', 'test', '[', ':', 'break', 'continue', 'return', 'sleep', 'exit'):
        return None
    if name in ('local', 'export') and args and all(ASSIGNMENT.match(a) for a in args):
        return None
    if name in ('rm', 'rmdir', 'touch') and all(not a.startswith('-') or re.fullmatch('-[rfR]+', a) for a in args):
        return None
    if name == 'set' and re.fullmatch(r'-(?:[eu]+|[eu]*o pipefail|[eu]+ -o pipefail)', ' '.join(args)):
        return None
    if name == 'mkdir' and all(a == '-p' or not a.startswith('-') for a in args):
        return None
    if name == 'wc' and args and args[0] in ('-l', '-c') and len(args) > 1:
        return 'paths'
    if name == 'echo' and not args:
        return 'label'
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
    # Positive raw cases only. A heredoc, a formatter reading a pipe or
    # a file reader alongside a logger is not evidence of file-only output.
    if name in ('cat', 'head', 'tail', 'grep', 'rg', 'sed', 'awk', 'less', 'more', 'bat', 'jq', 'nl'):
        if '<<' not in args and '<<<' not in args and not any(a.endswith(('.log', '.jsonl')) for a in args):
            operands = [a for a in args if not a.startswith('-') and a not in ('<', '>')]
            if name == 'nl' and (not operands or any(a.startswith('-') and a not in ('-ba', '-bt', '--')
                                                     or '$' in a or a.startswith('/dev/') for a in args)):
                return 'trace'
            if name == 'cat' and any('$' in a for a in operands):
                return 'trace'
            if operands and (name not in ('sed', 'awk', 'jq') or len(operands) >= 2):
                return 'raw'
    if name == 'diff' and '-' not in args and len([a for a in args if not a.startswith('-')]) >= 2:
        return 'raw'
    if name == 'git':
        i = 0
        while i < len(args) and args[i].startswith('-'):
            i += 2 if args[i] in ('-C', '-c', '--git-dir', '--work-tree', '--namespace') else 1
        if i >= len(args):
            return 'trace'
        sub, args = args[i], args[i + 1:]
        if sub == 'init' and args in (['-q'], ['--quiet']):
            return None
        if sub == 'format-patch' and '--stdout' in args:
            return 'file-metadata'
        if sub == 'cat-file' and ('-p' in args or 'commit' in args or 'tag' in args):
            return 'raw' if any(':' in arg for arg in args) else 'file-metadata'
        if sub in ('diff', 'grep', 'cat-file', 'diff-tree', 'diff-files', 'diff-index'):
            return 'raw'
        if sub == 'show':
            if any(':' in arg for arg in args if not arg.startswith('-')):
                return 'raw'  # git show REV:path
            if not any(arg.startswith(('--format', '--pretty')) for arg in args):
                return 'show'  # A bare object ID can also refer to a blob.
            if any(re.fullmatch('[a-fA-F0-9]{4,64}', arg) for arg in args):
                # Even with --format and -s, a blob's contents are emitted verbatim.
                # The metadata pass still recognizes a structured commit header.
                return 'file-metadata'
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
            if '--graph' in args and not any('%' in arg for arg in args):
                return 'file-metadata'  # Preserve lane markers and the indented message.
            return 'patch' if sub == 'show' else 'history'
        if sub == 'config':
            if any(arg.lower() in ('user.name', 'author.name', 'committer.name') for arg in args):
                return 'private'
            if any(re.search(r'(?i)\.(?:extraheader|password|token|secret|helper)$', arg) for arg in args):
                return 'private'
            return 'config'
        if sub == 'branch' and any(arg.startswith('--format') for arg in args):
            return 'trace'  # Custom rows can include identities, even alongside a file viewer.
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
            names = [var[1] for var in variables]
            if all(re.fullmatch(r'(?:msg|message|status|result|output|line|count)', key) for key in names):
                return 'message'
            return variable_kind(names)
        return 'message'
    if name in ('curl', 'wget'):
        return 'http'
    if name in INTERPRETERS:
        if name in SHELLS and len(args) >= 2 and re.fullmatch('-[a-zA-Z]*c', args[0]):
            # One shell wrapper is common. Deeper nesting is ambiguous.
            return 'trace' if nested else output_kind(restore_punctuation(args[1]), nested=True)
        if name in ('python', 'python3', 'node'):
            option = next((i for i, arg in enumerate(args) if arg in ('-c', '-e', '--eval')), None)
            if option is None or option + 1 == len(args):
                return 'frames'
            code = restore_punctuation(args[option + 1])
            if file_dump(code):
                return 'raw'
            if re.fullmatch(r'(?:import [\w.]+;\s*)?(?:print|console\.log)\('
                            r'(?:socket\.gethostname|platform\.node|getpass\.getuser|os\.hostname|os\.userInfo)\(\)\);?', code):
                return 'private'
        return 'frames'
    if (name in ('make', 'cmake', 'xcodebuild', 'pytest', 'tox', 'tsc', 'vite', 'vitest', 'jest')
            or name in ('npm', 'pnpm', 'yarn', 'bun', 'go', 'cargo', 'swift')
            and any(arg in ('start', 'dev', 'test', 'build', 'check', 'lint', 'typecheck') for arg in args[:2])):
        return 'diagnostic'
    return 'trace'


def variable_kind(names):
    for name in names:
        if not re.fullmatch(r'HOME|PWD|OLDPWD|PATH|TMPDIR|MAC_PROJECT_(?:DIR|MOUNT)|TZ|LANG(?:UAGE)?|LC_\w+', name):
            return 'private'
    return 'paths'


def output_words(command):
    """Remove shell control syntax only at command boundaries, keeping all possible writers.

    Never execute or expand the command. Unrecognized words still reach producer()
    and default to runtime filtering.
    """
    words = tokens(command)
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
    if len(command) > 16384:
        return 'trace'
    if '$(' in command and re.fullmatch(
            r'\s*(?:ls\s+-[A-Za-z]*l[A-Za-z]*|stat|readlink|realpath)\s+"?\$\((?:command -v|which) [\w.+-]+\)"?\s*',
            command):
        return 'paths'
    if '<<' in command:
        reader = re.fullmatch(r"\s*python3?\s+-\s*<<\s*['\"]?(\w+)['\"]?\n([^\n]+)\n\1\s*", command)
        if reader and file_dump(reader[2]):
            return 'raw'
    if '$(' in command:
        # A temporary directory assignment produces no display text. Never
        # make this assumption for arbitrary substitutions or file reads.
        command = re.sub(r'(?m)^[ \t]*[A-Za-z_]\w*=\$\(mktemp(?:[ \t]+-d)?(?:[ \t]+[\w./-]+)?\)[ \t]*$', '', command)
    if '$((' in command:
        command = re.sub(r'\$\(\(\s*[a-zA-Z_]\w*\s*[+-]\s*\d+\s*\)\)', '0', command)
    if '<(' in command:
        # The only transparent process substitution is a literal file copy.
        copy = re.fullmatch(r'\s*(?:cd +[\w./-]+ *&& *)?cat +<\((cat +[^()\n]+)\)\s*', command)
        return 'raw' if copy and viewer(copy[1], None) else 'trace'
    if '$(' in command or '`' in command:
        return 'trace'
    if command.lstrip().startswith('for '):
        files = re.fullmatch(r'\s*for +([A-Za-z_]\w*) +in +([\w./+-]+(?: +[\w./+-]+)*); *'
                             r'do +cat(?: +-n)? +"\$\1"; *done\s*', command)
        if files and viewer('cat ' + files[2], None):
            return 'raw'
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
            if kinds == {'raw'} and (len(args) == 3 and args[:2] == ['sed', '-n']
                                     and re.fullmatch(r'\d+(?:,(?:\d+|\$))?p', args[2])
                                     or args in (['awk', '{print}'], ['awk', '{print $0}'], ['jq', '.'], ['jq', '-c', '.'])):
                continue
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
            # No hunk boundaries survive a filtered patch. Keep these bytes
            # separate from unrelated diagnostics in other commands.
            if (kinds <= {'show', 'patch', 'named-patch'} and kinds and end == len(words) - 1
                    and args[0] in ('grep', 'rg', 'sort', 'tail') and not compound):
                return 'file-metadata'
            # Sorting/filtering a patch can discard hunk boundaries. Only filter
            # metadata that cannot include a patch or a blamed source line.
            if not kinds.intersection(('show', 'blame', 'patch', 'named-patch')):
                if args == ['uniq'] or args in (['sort'], ['sort', '-u']):
                    continue
                if (args[0] in ('grep', 'rg') and len(args) >= 2
                        and all(re.fullmatch('-[EiFiv]+', arg) for arg in args[1:-1])):
                    continue
        if '<<' in args and os.path.basename(args[0]) not in ('cat', 'python', 'python3', 'node', 'ruby', 'perl'):
            return 'trace'
        kind = producer(args, nested=nested)
        if kind == 'message' and (args[0] == 'echo' or args[:2] == ['printf', '--']):
            label = restore_punctuation(' '.join(args[2:] if args[:2] == ['printf', '--'] else args[1:]))
            # Only headings and separators may accompany a raw file. A variable,
            # a format directive or an assignment can introduce runtime values.
            if (re.fullmatch(r'(?:[A-Za-z ]{1,48}:?|[-=_.: ]{2,48}|(?:==+|---+) [A-Za-z .;]{1,48}(?:==+|---+)?)', label)
                    and not re.search(r'(?i)\b(?:token|password|secret|user|bearer|cookie|authorization)\s+\w', label)):
                kind = 'label'
        if kind == 'listing':
            listing = True
            kind = 'paths'
        if kind in ('history', 'named-history') and any(
                re.fullmatch('-[A-Za-z]*[pu][A-Za-z]*', arg) or arg.startswith(('--patch', '--diff-merges', '-L'))
                for arg in args):
            kind = 'patch' if kind == 'history' else 'named-patch'
        if kind == 'raw' and piped:
            # Explicit file arguments: this reader doesn't consume the pipe.
            files = [a for a in args[1:] if not a.startswith('-')]
            if (end == len(words) - 1 and kinds <= {'history', 'paths'} and '-' not in args
                    and (args[0] in ('head', 'tail') and files or args[0] in ('grep', 'rg') and len(files) > 1)):
                return 'raw'
            if kinds == {'raw'}:
                continue
            return 'trace'
        if (kind == 'raw' and not compound and kinds == {'paths'} and words[0] in ('pwd', 'command', 'ls')
                and end == len(words) - 1):
            if words[0] == 'pwd':
                return 'pwd-listing' if listing else 'leading-pwd'
            return 'leading-listing' if listing else 'leading-pwd'
        if kind == 'trace':
            return 'trace'
        if kind:
            kinds.add(kind)
    if 'label' in kinds:
        kinds.discard('label')
        if kinds == {'file-metadata'}:
            return 'file-metadata'
        if 'raw' not in kinds:
            kinds.add('message')
        elif kinds <= {'paths', 'raw', 'file-metadata'}:
            return 'file-metadata'
    # A file viewer mixed only with metadata still returns file bytes. Never
    # promote arbitrary log producers to readers just because a reader follows.
    if not compound and 'raw' in kinds and kinds != {'raw'} and kinds <= {
            'raw', 'paths', 'history', 'show', 'patch', 'file-metadata'}:
        return 'file-metadata'
    if 'message' in kinds:
        if kinds == {'message'}:
            return 'frames'
        if kinds == {'message', 'paths'}:
            return 'records-and-listing' if listing else 'records'
        if 'private' in kinds and kinds <= {'message', 'private', 'paths'}:
            return 'private'
        if not listing and not kinds.intersection(('frames', 'http', 'log', 'diagnostic')):
            return 'trace'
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
    return 'trace'


class GitDates:
    """Only Git display metadata uses a fixed offset. Never consult host defaults."""
    days = 'Mon Tue Wed Thu Fri Sat Sun'.split()
    months = 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split()

    def __init__(self, command=''):
        self.epochs = {}
        # Custom subjects and bodies can themselves look like a Date: header.
        self.subject = re.search(r'%[sbBf]', command)
        fields = list(re.finditer(r'%[ac][dDiI]|%g[dD]', command))
        self.date_fields = len(fields)
        self.dates_last = bool(self.subject and fields and self.subject.start() < fields[0].start())

    def local(self, value):
        from datetime import datetime, timezone
        # Avoid locale-dependent strptime. Git uses English weekday/month names.
        fields = value.split()
        if len(fields) == 6:
            if fields[0].endswith(','):
                _, day, month, year, clock, offset = fields
            else:
                _, month, day, clock, year, offset = fields
            value = f'{year}-{self.months.index(month)+1:02}-{int(day):02}T{clock}{offset}'
        elif fields[0].isdigit():
            return datetime.fromtimestamp(int(fields[0]), timezone.utc)
        else:
            value = value[:10] + 'T' + value[11:].replace(' ', '')
        if value[-3] != ':':
            value = value[:-2] + ':' + value[-2:]
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is None:
            raise ValueError('offset missing')
        return stamp.astimezone(timezone.utc)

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

    stamp = (r'(?:[A-Z][a-z]{2} [A-Z][a-z]{2} +\d{1,2} \d\d:\d\d:\d\d \d{4} |'
             r'[A-Z][a-z]{2}, +\d{1,2} [A-Z][a-z]{2} \d{4} \d\d:\d\d:\d\d |'
             r'\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d ?|\d{1,12} )[+-]\d\d:?\d\d')

    def history(self, line):
        if not ('+' in line or '-' in line):
            return line
        if self.date_fields:
            # A consumer (sort, tee) must see the original Git bytes.
            # Limit conversion to the requested fields, not subject text.
            matches = list(re.finditer(self.stamp, line))
            if len(matches) > self.date_fields and self.subject:
                matches = matches[-self.date_fields:] if self.dates_last else matches[:self.date_fields]
            chunks, cursor = [], 0
            for match in matches:
                chunks.extend((line[cursor:match.start()], self.convert(match[0])))
                cursor = match.end()
            return ''.join(chunks) + line[cursor:]
        if self.subject:
            return line
        lead = r'(?:(?:AuthorDate|CommitDate|Date):[ \t]+)?'
        tail = r'[ \t\r\n]*'
        match = re.fullmatch('(' + lead + ')(' + self.stamp + ')(' + tail + ')', line)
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


def _field_mask(name, network):
    qualified = KEY_NAMES.get(name, name)
    name = qualified.rsplit('.', 1)[-1]
    if name.endswith(('密码', '口令', '令牌', '密钥', '授权码')):
        return '[redacted]'
    if name == 'PWD':
        return 'pwd'
    # Split both sides of acronyms (dbJWT, SMTPPassword). Only a complete
    # terminal word counts: bypass and token_count are ordinary data.
    key = re.sub(r'([A-Z])([A-Z][a-z])', r'\1_\2', name)
    key = re.sub(r'([a-z0-9])([A-Z])', r'\1_\2', key).lower().replace('-', '_')
    if (key == 'key' and '.' in qualified) or len(key) > 3 and key.endswith('key'):
        # Ordinary column/cache references are checked against their values.
        return '[redacted]'
    if key in ('pgpassword', 'sid', 'login_user') or re.search(
                 r'(?:^|_)(?:token|jwt|auth|pass|pwd|password|passwd|secret|(?:auth|authorization)_?code|'
                 r'(?:api|private|access|encryption|signing|secret|auth|cipher|crypto|encrypted)_?key|'
                 r'passphrase|session_?id|authorization|cookies?|set_cookie|ssh_connection|ssh_client|ssh_auth_sock)$', key):
        return '[redacted]'
    if key in ('ip', 'ip_address', 'ipv4', 'ipv6', 'public_ip', 'client_ip', 'local_ip',
               'remote_ip', 'x_forwarded_for', 'x_real_ip'):
        return '[ip]'
    if key in ('mac', 'mac_address', 'hostname', 'host_name', 'computername', 'computer_name',
               'serial', 'serialnumber', 'serial_number', 'hostuuid', 'host_uuid', 'uid', 'gid', 'username', 'user_name',
               'realname', 'real_name', 'timezone', 'time_zone', 'apple_locale', 'apple_languages',
               'tz', 'lang', 'language', 'lc_all', 'lc_time', 'lc_messages', 'logname',
               'applelocale', 'applelanguages', 'locale', 'email'):
        return '[email]' if key == 'email' else '[redacted]'
    if key in ('msg', 'message', 'error', 'detail', 'reason'):
        return 'message'
    if key in ('user', 'host'):
        # Preserve nested business objects and visit their fields separately.
        return 'identity'
    if key in ('lat', 'lng', 'lon', 'latitude', 'longitude') or network and key in (
            'city', 'country', 'country_code', 'region', 'regionname', 'loc', 'location', 'postal', 'zip', 'isp', 'org', 'asn'):
        return '[location]'
    if key in ('origin', 'query', 'address', 'cwd', 'home', 'pwd', 'tmpdir', 'path', 'url'):
        return key


# Cache bounded, repeated field names only. Never cache inspected values.
field_mask = lru_cache(maxsize=256)(_field_mask)


@lru_cache(maxsize=128)
def reference_role(name):
    # Match the entire role, not a suffix like "QueryKey" in "secretQueryKey".
    role = name[:-3].lower().replace('-', '_').removesuffix('_')
    if role in ('primary', 'sort', 'foreign', 'partition', 'column', 'query', 'row', 'storage', 'group', 'data'):
        return 'column'
    if re.fullmatch(r'(?:table|list|form|ui|current|active|selected|default)?'
                    r'(?:active|selected|filter|menu|config|option|panel|tab|item|row|field|column|sort|group|page)',
                    role.replace('_', '')):
        return 'ui'
    return role


def ordinary_value(name, value):
    """Do not exempt all values of an overloaded field, e.g. pass or cache_key."""
    if name.lower() == 'pass':
        return type(value) is int and value >= 0
    if not isinstance(value, str) or len(name) > 100 or not name.lower().endswith('key') or len(value) > 80:
        return False
    # JSON and Python records do not get a second free-text scan. Never put
    # values into the field-name cache when checking a prospective reference.
    if (value.startswith(('sk-', 'sk_', 'rk_', 'npm_', 'ghp_', 'hf_', 'glpat-', 'xoxb-', 'pypi-',
                          'whsec_', 'ya29.', 'github_pat_')) or re.search(TYPED, value)
            or re.search(r'(?i)secret|token|password|passwd|[a-f0-9]{16,}|'
                         r'(?:api|private|access|master|signing|deploy)[_-]?key', value)):
        return False
    role = reference_role(name)
    if role in ('hot', 'shortcut'):
        return bool(re.fullmatch(r'(?i)(?:(?:ctrl|cmd|alt|shift|meta|opt|control|command|option)\+){0,4}'
                                 r'(?:[a-z0-9]|f(?:[1-9]|1\d|2[0-4])|enter|escape|space|tab|backspace|delete)', value))
    if role == 'column':
        return len(value) <= 32 and bool(re.fullmatch(r'[a-z]{1,20}(?:[_A-Z][a-z]{1,19}){0,4}', value))
    if role in ('i18n', 'translation', 'event', 'routing'):
        return bool(re.fullmatch(r'[a-z][a-z_]{0,19}(?:\.[a-z][a-z_]{0,19}){0,5}', value))
    if role == 'idempotency':
        return bool(re.fullmatch(r'[a-z]{1,16}-[0-9]{1,8}', value))
    if role == 'object':
        return bool(re.fullmatch(r'(?:[a-z][a-z_]{0,19}/)+[a-z][a-z_]{0,19}\.[a-z]{1,6}', value))
    if role == 'cache':
        if re.fullmatch(r'user:[0-9]{1,8}', value):
            return True
        return (bool(re.fullmatch(r'[a-z][a-z_]{0,19}(?:[.:/](?:[a-z][a-z_]{0,19}|[0-9]{1,8}))+', value))
                and not any(_field_mask(part, False) for part in re.split(r'[.:/]', value)[:-1]))
    if name in ('monkey', 'donkey', 'turkey'):
        return bool(re.fullmatch(r'[a-zA-Z]{1,8}', value))
    # Only a UI/data role paired with a short field path or a numbered UI item.
    # Never infer that an arbitrary key is safe just because its value is short.
    if role == 'ui' and len(value) <= 32 and not value.endswith('_key'):
        if re.fullmatch(r'(?:tab|panel|item|step|page)-[0-9]{1,4}', value):
            return True
        return bool(re.fullmatch(r'[a-z]{1,16}(?:[._A-Z][a-z]{1,16}){0,4}', value))
    return False


def masked_string(key, value, environ):
    if key == 'message':
        return display_text(value, environ, 'diagnostic', records=False)
    if key == 'identity':
        return value if value == 'localhost' else '[redacted]'
    return address(value) if key in ('origin', 'query', 'address') else display_text(value, environ, 'paths')


def scalar(value, environ, decoder, depth, state):
    """A literal in an array or a nested, JSON-encoded log value."""
    prose = '为' in value or '是' in value or ((' ' in value or '\t' in value) and has_space_key(value.lower()))
    if not prose and not any(c in value for c in ('@', '.', ':', '_', '-', '/', '{', '[', 'AKIA', 'ASIA', 'AIza')):
        return value
    if depth < 3 and value.lstrip().startswith(('{', '[')):
        try:
            decoder.decode(value)
        except (ValueError, RecursionError):
            pass
        else:
            return structured(value, environ, decoder, state, depth + 1)
    spans = []
    if prose and not source_line(value):
        credential_spans(value, spans, sentences_only=True)
    atoms(value, spans)
    if '/' in value and any(tag in value for tag in ('/Users/', '/home/', '/Volumes/', '/var/folders/',
                                                     environ['MAC_PROJECT_DIR'], environ['MAC_PROJECT_MOUNT'])):
        path_matcher(environ, value, state)(value, spans)
    return replace_spans(value, spans) if spans else value


def named_values(text, fields):
    """Index sibling name/value pairs in validated JSON without materializing a second tree."""
    stack = []
    result = {}
    # Skip quoted braces and do not pair keys across nested records or array entries.
    for token in re.finditer(fields.pattern + r'|[{}]', text):
        if token[0] == '{':
            stack.append([None, []])
        elif token[0] == '}':
            rule, offsets = stack.pop()
            if rule:
                result.update((offset, rule) for offset in offsets)
        elif stack and token[2]:
            if token[1] == '"value"':
                stack[-1][1].append(token.start())
            elif token[1] == '"name"':
                key = re.compile(r'"([\w.-]{1,80})"').match(text, token.end())
                rule = field_mask(key[1], False) if key else None
                if rule and rule.startswith('['):
                    stack[-1][0] = rule
    return result


def structured(text, environ, decoder, state, depth=0):
    """Patch only value spans in validated JSON, including duplicate keys."""
    import json
    fields = re.compile(r'("(?:[^"\\]|\\.)*")([ \t\r\n]*:[ \t\r\n]*)?')
    network = bool(network_record(text))
    named = named_values(text, fields) if '"name"' in text and '"value"' in text else {}
    changes = []
    covered = 0
    for match in fields.finditer(text):
        if match.start() < covered:
            continue
        if match[2] is None:
            # String array entries have no field name. An opaque code/example
            # string, in contrast, is consumed along with its key below.
            start, end = match.span(1)
            value = json.loads(match[1]) if '\\' in match[1] else match[1][1:-1]
            # Two-element arrays from Object.entries / exported environment pairs.
            if value and len(value) <= 80 and re.search(r'\[\s*$', text[max(0, start - 128):start]):
                pair = re.compile(r'\s*,\s*("(?:[^"\\]|\\.)+")\s*\]').match(text, end)
                rule = field_mask(value, False) if pair else None
                if rule and rule.startswith('['):
                    covered = pair.end()
                    changes.append((*pair.span(1), json.dumps(rule)))
                    continue
            shown = scalar(value, environ, decoder, depth, state)
        else:
            name = json.loads(match[1]) if '\\' in match[1] else match[1][1:-1]
            rule = named.get(match.start()) or field_mask(name, network)
            start = match.end()
            if not rule:
                if text[start] == '"':
                    if name.lower() in ('code', 'example', 'source', 'sample'):
                        covered = decoder.raw_decode(text, start)[1]
                    elif name.lower() == 'version' and re.compile(r'"(?:\d+\.){3}\d+"').match(text, start):
                        covered = decoder.raw_decode(text, start)[1]
                continue
            value, end = decoder.raw_decode(text, start)
            if rule.startswith('['):
                if value is None or isinstance(value, bool) or value == '' or ordinary_value(name, value):
                    continue
                shown = rule
            elif isinstance(value, str):
                covered = end
                if rule != 'message' or not value.lstrip().startswith(('[', '{')):
                    shown = masked_string(rule, value, environ)
                else:
                    shown = scalar(value, environ, decoder, depth, state)
            else:
                continue
        if shown != value:
            changes.append((start, end, json.dumps(shown, ensure_ascii=any(0xD800 <= ord(c) <= 0xDFFF for c in shown))))
            covered = end
    return replace_spans(text, changes) if changes else text


def network_record(text):
    return re.search(r"""(?i)["'](?:ip|ip_address|ipv[46]|public_ip|client_ip)["']\s*:|"""
                     r"""["'](?:query|origin)["']\s*:\s*["'][0-9a-f:.]+["']""", text)


def python_record(text, environ, decoder, state):
    """Only Python repr of plain data. AST offsets are UTF-8 bytes, not characters."""
    if (len(text) > 32768 or not text.endswith(('}', ']')) or "'" not in text or '\r' in text
            or not text.startswith(('{', '['))):
        return None
    # Use CPython's built-in parser only. Never execute the input or load the
    # Python AST visitors and their dependencies in the short-lived guard.
    import _ast as ast
    try:
        root = compile(text, '<record>', 'eval', ast.PyCF_ONLY_AST, dont_inherit=True).body
    except (ValueError, SyntaxError, RecursionError):
        return None
    network = bool(network_record(text))
    changes = []
    pending = [root]
    while pending:
        node = pending.pop()
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
                    return None
                shown = field_mask(key.value, network)
                if shown == '[redacted]' and isinstance(value, ast.Constant) and ordinary_value(key.value, value.value):
                    continue
                if not shown:
                    if key.value.lower() not in ('code', 'example', 'sample', 'source'):
                        pending.append(value)
                    continue
                if not shown.startswith('['):
                    if not isinstance(value, ast.Constant) or not isinstance(value.value, str):
                        pending.append(value)
                        continue
                    shown = masked_string(shown, value.value, environ)
                    if shown == value.value:
                        continue
                changes.append((value.col_offset, value.end_col_offset, repr(shown).encode()))
        elif isinstance(node, (ast.List, ast.Tuple)):
            if (len(node.elts) == 2 and all(isinstance(v, ast.Constant) and isinstance(v.value, str) for v in node.elts)):
                key, val = node.elts
                rule = field_mask(key.value, False) if val.value else None
                if rule and rule.startswith('['):
                    changes.append((val.col_offset, val.end_col_offset, repr(rule).encode()))
                    continue
            pending.extend(node.elts)
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            pending.append(node.operand)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            shown = scalar(node.value, environ, decoder, 0, state)
            if shown != node.value:
                changes.append((node.col_offset, node.end_col_offset, repr(shown).encode()))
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
SECRET_LABEL = (r'(?i)((?<![\w.-])(?:[\w.-]+[_.-])?(?:authorization|set-cookie|cookie|token|api[_-]?key|password|'
                r'passwd|secret|private[_-]?key|access[_-]?key)\s*[:=][ \t]*)')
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


# Only match a record at the start of a runtime line or after a log label.
# Keep SGR bytes in the prefix; their positions must not change JSON offsets.
SGR = r'(?:\x1b\[[0-9;]{0,48}m){0,3}'
RECORD = re.compile(
    r'(?m)^[ \t]*' + SGR +
    r'(?:\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:[.,]\d+)?'
    r'(?:Z|[+-]\d\d:?\d\d)?(?: +' + ZONE_NAME + r')?[ \t]+)?'
    r'(?:(?:\w{1,64}[ \t]+)?' + SGR + r'\[[\w .:/+-]{1,72}\]' + SGR + r'[ \t]*){0,3}'
    + SGR + r'(?:\w{1,32}\x1b\[[0-9;]*m[ \t]+)?' +
    r'(?:(?:\w[\w.:： \t,+-]{0,190}' + SGR + r'[ \t:：])?' +
    r'(?:(?:[\w.-]+=[\w./:+-]+[ \t]+){0,6}(?i:response|request|payload|body|data|json)=[ \t]*)?)'
    + SGR + r'(?P<start>[\[{])')


def runtime_records(text, environ, kind, state):
    """Match data at line starts or after log labels, never scan for arbitrary embedded braces."""
    if ('{' not in text or ':' not in text) and ('[' not in text or ('"' not in text and "'" not in text)):
        return None

    def gap(s):
        if not s.strip():
            return s
        return display_text(s, environ, kind, records=False, state=state)

    import json
    decoder = json.JSONDecoder()
    boundary = re.compile(r'(?:[ \t\r\n]|\x1b\[|$)')
    start, pieces = 0, []
    for match in re.finditer(RECORD, text):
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
            value = python_record(text[pos:end], environ, decoder, state)
            if value is None:
                continue
        else:
            if not boundary.match(text, end):
                continue
            value = structured(text[pos:end], environ, decoder, state)
        prefix = text[match.start():pos]
        # A header can have an object as its value. Otherwise all fields
        # before and after the object must pass through the same scanner.
        leading = gap(text[start:match.start()])
        if state.get('block') and prefix.isspace() and len(prefix) > state['block'][0]:
            # A nested JSON-looking line can itself be a YAML secret scalar.
            pieces.extend((leading, gap(prefix + text[pos:end])))
            start = end
            continue
        state.pop('block', None)
        if prefix and re.search(SECRET_LABEL + r'$', prefix):
            value = '[redacted]'
        if any(mark in prefix for mark in ('=', ':', '@', '/', '：', '.', '+', '-', '_')):
            prefix = gap(prefix)
        pieces.extend((leading, prefix, value))
        state.pop('columns', None)
        state.pop('named', None)
        start = end
        # Consecutive objects on one physical line share no field context.
        while True:
            adjacent = re.compile(r'[ \t]+(?=[{[])').match(text, start)
            if not adjacent:
                break
            try:
                _, end = decoder.raw_decode(text, adjacent.end())
            except (ValueError, RecursionError):
                break
            if not boundary.match(text, end):
                break
            pieces.extend((adjacent[0], structured(text[adjacent.end():end], environ, decoder, state)))
            start = end
    return ''.join(pieces) + gap(text[start:]) if pieces else None


LIST_ROW = (r'([ \t]*[bcdlps-][rwxStTs-]{9}[@+.]?[ \t]+\d+[ \t]+)'
            r'\S+([ \t]+)\S+(?=[ \t]+\d)')


def has_address(text):
    return text.count('.') >= 3 or '::' in text or text.count(':') >= 7


ADDRESS = (r'(?i)(?<!version )(?<!version=)(?<!version: )(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?!\w|\.\w)|'
           r'(?<![\w:])(?:[0-9a-f]{0,4}:){2,8}(?:(?:\d{1,3}\.){3}\d{1,3}|[0-9a-f]{0,4})(?:%\w+)?(?![\w:])')


def path_matcher(environ, text, state):
    """Compile at most one matcher per path encoding per stream, never cache values."""
    urls = 'file://' in text
    key = 'url_paths' if urls else 'paths'
    if key not in state:
        state[key] = path_filter(environ, urls=urls)
    return state[key]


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
    boundary = r'(?:(?<![\w./])|(?<=file://)|(?<=vscode://file)|(?<=-I)|(?<=-L))'
    root = re.compile(boundary + r'(?:' + '|'.join(map(re.escape, sorted(roots, key=len, reverse=True)))
                      + r')(?=$|[/\s:,"\')\]])')
    local = re.compile(boundary + r'(?:/(?:Users|home)/[^/\s:\'"]+|/Volumes/[^/:\r\n\'"]+|'
                       r'/(?:private/)?var/folders/[^/\s]+/[^/\s:]+)')

    def replace(line, spans=None):
        if spans is None:
            line = root.sub('[project]', line)
            return local.sub(lambda m: '~' if m[0].startswith(('/Users/', '/home/')) else '[local]', line)
        if environ.get('TOOLS_DIR'):
            for m in re.finditer(re.escape(environ['TOOLS_DIR']) + r'(?=/|$)', line):
                spans.append((*m.span(), '[tools]'))
        if '/tools' in line:
            for m in re.finditer(r'/Users/[^/\r\n]+/\.local/state/claude-mac/projects/v2-[0-9a-f]{64}/tools(?=[/:\s]|$)', line):
                spans.append((*m.span(), '[tools]'))
        for m in root.finditer(line):
            spans.append((*m.span(), '[project]'))
        for m in local.finditer(line):
            spans.append((*m.span(), '~' if m[0].startswith(('/Users/', '/home/')) else '[local]'))

    return replace


# Patterns are gated by literal hints. Offsets always refer to the unmodified
# line. This lets independent detectors find fields after arbitrary prose.
COLOR = re.compile(r'\x1b\[[0-9;:]{0,64}m')
LOCAL_IP = (r'(?<![\w.])(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01])|169\.254|'
            r'100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))(?:\.\d{1,3}){2}(?![\w.])')
MAIL = (r'(?<![\w.+-])(?!git@[\w.-]+:)[\w.+-]{1,128}@'
        r'(?:[\w-]{1,63}\.){1,12}[a-zA-Z]{2,63}\b')
TYPED = (r'(?<!\w)(?:gh[pousr]_[A-Za-z0-9]{30,255}|github_pat_[A-Za-z0-9_]{40,255}|'
         r'https://hooks\.slack\.(?:com|invalid)/services/[\w-]+/[\w-]+/[\w-]{16,128}|'
         r'AIza[\w-]{35}|(?:sk_live_|sk_test_|hf_)[\w-]{20,128}|'
         r'(?:sk-|npm_|xox[baprs]-|glpat-)[A-Za-z0-9_-]{12,255}|'
         r'(?:AKIA|ASIA)[A-Z0-9]{16}|eyJ[\w-]{5,2048}\.[\w-]{3,4096}\.[\w-]{3,1024})(?!\w)')
MAC = r'(?i)(?<![\w:])(?:[0-9a-f]{2}:){5}[0-9a-f]{2}(?![\w:])'
KEY_BLOCK = r'-----{} (?:[A-Z0-9]+ )*PRIVATE KEY-----'
KEY_NAMES = {
    '城市': 'city', '位置': 'location', '纬度': 'lat', '经度': 'lon', '访问令牌': 'token', '令牌': 'token',
    '密钥': 'secret', '密码': 'password', '登录密码': 'password', '新密码': 'password', '口令': 'password',
    '登录账号': 'username', '登录用户': 'username', '用户名': 'username', '用户': 'user', '账号': 'username', '姓名': 'username',
    '客户姓名': 'username', '联系人': 'username', '手机号': 'username', '身份证号': 'username', '收货地址': 'username',
    'serial number (system)': 'serial_number',
}
CHINESE_KEYS = '|'.join(sorted((name for name in KEY_NAMES if not name.isascii()), key=len, reverse=True))
KEY = (r"""(?i)(?<![\w.-])(?P<flag>--?)?(?P<quote>["']?)"""
       r'(?P<key>ip address|api key|time zone|user name|host name|serial number(?: \(system\))?|'
       r'[^\W\d][\w.-]{0,100})(?P=quote)'
       r'(?:[ \t]*(?:=>|[=：]|:(?![:/]))[ \t]*|(?(flag)[ \t]+(?=\S)|(?!)))')
VALUE = r'''"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)'|([^\s,;，；、。！？】）'"&<>{}\[\]|]+)'''
DATE = (r'(?i)^((?:(?:date|time|sample time)[:：][ \t]*)?(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) '
        r'[A-Z]{3} +\d{1,2} \d\d:\d\d:\d\d )([A-Z]{2,6}|[+-]\d\d:?\d\d)( \d{4})$')


def replace_spans(line, spans, colors=()):
    """Keep the widest match at a shared start. Carry SGR sequences across replacements."""
    if len(spans) == 1 and not colors:
        left, right, shown = spans[0]
        return line[:left] + shown + line[right:]
    parts, start = [], 0
    markers = iter(colors)
    marker = next(markers, None)

    def emit(end, value=None):
        nonlocal marker, start
        if value is not None:
            parts.append(value)
        while marker and marker[0] < end:
            if value is None:
                parts.append(line[start:marker[0]])
            parts.append(marker[1])
            start = marker[0]
            marker = next(markers, None)
        if value is None:
            parts.append(line[start:end])
        start = end

    for left, right, shown in sorted(spans, key=lambda item: (item[0], -item[1])):
        if right <= start:
            continue
        if left >= start:
            emit(left)
            while marker and marker[0] == left:
                parts.append(marker[1])
                marker = next(markers, None)
        emit(right, shown)
    emit(len(line) + 1)
    return ''.join(parts)


def atoms(line, spans, *, local=False):
    """Recognizers for values that do not require a field name."""
    if '@' in line:
        credentials = set()
        if '://' in line:
            for m in re.finditer(URL_CREDENTIAL, line):
                credentials.add(m.end() - 1)
                spans.append((m.end(1), m.end() - 1, '[redacted]'))
        for m in re.finditer(MAIL, line):
            if not credentials or line.index('@', m.start(), m.end()) not in credentials:
                spans.append((*m.span(), '[email]'))
    if ('_' in line or '-' in line or 'AKIA' in line or 'ASIA' in line or 'eyJ' in line or 'AIza' in line
            or 'hooks.slack.' in line):
        for m in re.finditer(TYPED, line):
            spans.append((*m.span(), '[redacted]'))
    if line.count(':') >= 5:
        for m in re.finditer(MAC, line):
            spans.append((*m.span(), '[redacted]'))
    if has_address(line):
        for m in re.finditer(ADDRESS, line):
            if re.fullmatch(r'[0-9a-fA-F]{1,3}::[0-9a-fA-F]{1,3}', m[0]):
                continue  # C++ names or ranges. Explicit address fields are handled separately.
            if re.search(r"""(?:["']?version["']?\s*:\s*["']?|kernel |driver=|nginx/)$""",
                         line[max(0, m.start() - 32):m.start()], re.I):
                continue
            if (line.endswith('-', 0, m.start()) and re.compile(r'-py\d').match(line, m.end())):
                continue
            if line.endswith('==', 0, m.start()) and re.search(r'[\w.-]+==$', line[max(0, m.start() - 128):m.start()]):
                continue
            if local and re.fullmatch(LOCAL_IP, m[0]):
                spans.append((*m.span(), '[local-ip]'))
            elif address(m[0]) != m[0]:
                spans.append((*m.span(), '[ip]'))


# Runtime values only. File viewers and patch bodies never reach these rules.
STATUS_TEXT = frozenset('required missing optional null None none undefined true false ok OK valid invalid denied unknown '
                        '未填写 必填 已过期 校验通过 无 未配置'.split())


def header_span(line, match, name):
    """A quoted header ends at its quote. Basic/Bearer and cookies have different delimiters."""
    start = match.end()
    if start >= len(line):
        return None
    if line[start] in ('"', "'"):
        item = re.compile(VALUE).match(line, start)
        if item:
            return item.span(item.lastindex)
    before = line[match.start() - 1:match.start()]
    if before not in ('"', "'") and line.endswith(('"', "'")) and line[:match.start()].count(line[-1]) % 2:
        before = line[-1]
    if before in ('"', "'"):
        end = line.find(before, start)
        if end >= 0:
            return start, end
    if name.endswith('authorization'):
        auth = re.compile(r"""(?i)(?:basic|bearer)[ \t]+[^ \t,;，；、|}\]"']+""").match(line, start)
        if auth:
            end = auth.end()
            if line[end:].strip() == 'sent':
                end = len(line.rstrip())
            return start, end
    else:
        # Do not mistake cookie attributes or a second cookie for log fields.
        tail = re.compile(r'[ \t]+(?=HTTP/\d|(?:status|order|elapsed|duration|latency|retries)=)').search(line, start)
        if tail:
            return start, tail.start()
    return start, len(line.rstrip())


def field_spans(line, spans):
    network = re.search(r'(?i)\b(?:ip|ipv[46]|ip[ _]address|public_ip|client_ip|lat|lng|lon|latitude|longitude|纬度|经度)'
                        r'[ \t]*[:=：]', line)
    value = re.compile(VALUE)
    cache_user = None
    for match in re.finditer(KEY, line):
        if match.start() == cache_user:
            continue  # "user:12" was already validated as the entire cache reference.
        key = match['key']
        key = KEY_NAMES.get(key.lower(), key.replace(' ', '_'))
        name = key.lower().replace('-', '_')
        start = match.end()
        if line[match.start() - 1:match.start()] == '<' and key.isupper() and '>' in line[start:start + 50]:
            continue
        if name == 'groups' and 'gid=' in line:
            groups = re.compile(r'\d+\([^)\n]+\)(?:,\d+\([^)\n]+\))*').match(line, start)
            if groups:
                spans.append((*groups.span(), '[redacted]'))
            continue
        # Standalone log fields name a device location. A business JSON
        # "location" stays literal until its record supplies network context.
        shown = field_mask(key, name in ('location', 'city') or bool(network))
        if name in ('addr', 'address') and line.count(':') >= 3:
            addr = re.compile(r'[0-9A-Fa-f:.%]+').match(line, start)
            if addr and address(addr[0]) == '[ip]':
                spans.append((*addr.span(), '[ip]'))
            continue
        if not shown or shown in ('origin', 'query', 'address', 'path', 'url', 'tmpdir', 'home', 'pwd', 'cwd', 'message'):
            continue
        if '://' in line and '@' in line and re.search(r'://[^/?#\s]*$', line[max(0, start - 512):start]):
            continue
        if name == 'location' and (line.startswith(('https://', 'http://', '/'), start)
                                   or re.compile(r'[^ \t]+:\d+(?::\d+)?(?:\s|$)').match(line, start)):
            continue  # HTTP Location header. Its URL is scanned independently.
        if line.startswith('Some(', start):
            start += len('Some(')
        if name.endswith('auth'):
            prefix = re.compile(r'(?i)(?:bearer|basic)[ \t]+').match(line, start)
            if prefix:
                start = prefix.end()
        item = value.match(line, start)
        if not item:
            continue
        left, right = item.span(item.lastindex)
        raw = line[left:right]
        if not raw:
            continue
        if shown == '[redacted]' and ordinary_value(key, raw):
            if raw.startswith('user:'):
                cache_user = left
            continue
        if item.lastindex == 3:
            if name == 'pass' and raw.isdecimal() and (
                    re.search(r'(?i)\bfail(?:ed)?\s*[:=]\s*\d+', line)
                    or re.fullmatch(r'pass:[ \t]+(?:0|[1-9][0-9]{0,2})', line.strip())):
                continue
            if name == 'jwt' and ':' in match[0] and raw.lower() in ('enabled', 'disabled'):
                continue
            if match[0][-1].isspace() and re.match(r'(?:status|retry|retries|order|order_id|elapsed|ok)=', raw):
                continue
            if (raw in STATUS_TEXT or line.startswith(('created successfully', 'not found'), left)
                    or raw.isdigit() and line.startswith((' records', ' found', ' 人在线'), right)):
                continue
            if ((match['flag'] and raw == key.upper() and 'usage:' in line)
                    or line.startswith(('must match', 'getToken()', 'req.body.'), left)):
                continue
            if raw.rstrip('):') in ('string', 'str', 'User', 'number', 'boolean') and re.search(
                    r'\b(?:function|interface|def|Type|type)\b', line[:left]):
                continue
            if shown == '[location]' and (raw == 'header' or name in ('lat', 'lng', 'lon')
                                           and re.fullmatch(r'\d+(?:\.\d+)?ms|[a-z]{2}', raw)):
                continue
        if name in ('authorization', 'proxy_authorization', 'cookie', 'set_cookie'):
            header = header_span(line, match, name)
            if header:
                spans.append((*header, '[redacted]'))
            continue
        if item.lastindex == 3:
            if match['key'] == '收货地址':
                delim = re.compile(r'[,;，；。！？、】]').search(line, right)
                right = delim.start() if delim else len(line)
            if shown == '[location]' and name in ('city', 'country', 'region', 'location', 'org', 'isp'):
                end = re.compile(r'[,;，；。！？]|[ \t]+(?=[\w.-]{1,64}[ \t]*[=:：])').search(line, right)
                right = end.start() if end else len(line)
            if raw.endswith(')') and '(' not in raw:
                right -= 1
        replacement = '[redacted]' if shown == 'identity' else shown
        spans.append((left, right, replacement))
        if '->' in line and '~' in line[:match.start()]:
            change = re.compile(r'[ \t]*->[ \t]*(?:' + VALUE + ')').match(line, item.end())
            if change:
                spans.append((*change.span(change.lastindex), replacement))


def source_line(line):
    """Only protect recognizable expressions, never a shell/log prefix by itself."""
    text = line.lstrip()
    if text.startswith(('print(', 'console.log(', 'console.error(')) and text.rstrip(';').endswith(')'):
        return True
    if re.fullmatch(r'(?:const|let|var)\s+[\w$]+\s*=\s*(?:"[^"]*"|\x27[^\x27]*\x27|[{[].*[}\]]);?', text):
        return True
    if re.fullmatch(r'(?!credentials\b|passwords\b|tokens\b)\w+ += +[{\[].*[}\]];?', text):
        return True
    return bool(re.match(r'\w+\s*=\s*(?:os\.(?:environ(?:\.get)?|getenv)[([]|process\.env[.[])', text))


def table_spans(line, spans, state):
    """Keep column rules only, scoped to a contiguous table on this descriptor."""
    previous = state.pop('columns', None)
    if previous and (line.startswith('├') or '+' in line and not line.strip('-+ ')):
        state['columns'] = previous
        return
    sep = next((s for s in ('│', '|', '\t', ',') if s in line), '  ')
    if sep not in line or len(line) > 32768:
        return
    if previous and previous[0] == sep and line == previous[2]:
        state['columns'] = previous
        return
    if previous and previous[0] == sep:
        # Preserve spaces, quotes, separators and non-sensitive cells.
        cells = []
        if sep == ',':
            for match in re.finditer(r'(?:^|,)[ \t]*("(?:[^"]|"")*"|[^,]*)(?=,|$)', line):
                cells.append(match.span(1))
        elif sep == '  ':
            cells = [m.span() for m in re.finditer(r'\S+(?: \S+)*', line)]
        else:
            offsets = [-1] + [i for i, c in enumerate(line) if c == sep] + [len(line)]
            cells = [(a + 1, b) for a, b in zip(offsets, offsets[1:])
                     if sep == '\t' or a + 1 != b or a != -1 and b != len(line)]
        if len(cells) == len(previous[1]):
            state['columns'] = previous
            if sep == '|' and not line.strip(' |:-\t'):
                return
            # Adjacent exports can reorder their columns without a blank line.
            if sep == ',' and sorted(line.split(',')) == sorted(previous[2].split(',')):
                state.pop('columns')
                return table_spans(line, spans, state)
            for (start, end), mask in zip(cells, previous[1]):
                if mask:
                    value = line[start:end].strip()
                    left = start + len(line[start:end]) - len(line[start:end].lstrip())
                    quote = int(len(value) > 1 and value[0] in ('"', "'") and value[-1] == value[0])
                    if len(value) > 2 * quote:
                        spans.append((left + quote, left + len(value) - quote, mask))
            return
    if sep == ',' and (':' in line or '=' in line or '{' in line or '[' in line):
        return
    if sep == '  ' and not line.isupper():
        return
    columns = re.split('  +', line.strip()) if sep == '  ' else line.strip(sep if sep in ('│', '|') else '\r\n').split(sep)
    labels = [col.strip(' \t"\'') for col in columns]
    if 2 <= len(labels) <= 128 and all(re.fullmatch(r'[\w.()-]{1,80}', name) for name in labels):
        masks = [field_mask(name, False) for name in labels]
        masks = ['[redacted]' if rule == 'identity' else rule if rule and rule.startswith('[') else None for rule in masks]
        if any(masks):
            state['columns'] = (sep, masks, line)


YAML_NAME = r"""[ \t]*(?:-[ \t]+)?name:[ \t]*["']?([\w.-]{1,80})["']?[ \t]*"""
YAML_VALUE = rb'([ \t]*(?:-[ \t]+)?value:[ \t]*)([^\r\n]+)(\r?\n)'


def yaml_name(line):
    key = re.fullmatch(YAML_NAME, line)
    rule = field_mask(key[1], False) if key else None
    return rule if rule and rule.startswith('[') else None


def config_spans(line, spans, state):
    """Track only indentation/delimiters, scoped to one output stream."""
    block = state.pop('block', None)
    if block:
        indent, delimiter = block
        body = line.lstrip()
        left = len(line) - len(body)
        if delimiter in ('"', "'"):
            end = line.find(delimiter * 3)
            if end < 0:
                state['block'] = block
                end = len(line.rstrip())
            if end > left:
                spans.append((left, end, '[redacted]'))
            return
        if not body or left > indent:
            if delimiter == '-' and body.startswith('- '):
                left += 2
            if body:
                spans.append((left, len(line.rstrip()), '[redacted]'))
            state['block'] = block
            return
    if ':' not in line and '=' not in line:
        return
    key = re.match(r'([ \t]*)([\w.-]{1,80})[ \t]*[:=][ \t]*', line)
    if not key:
        return
    name = key[2].lower()
    if name in ('passwords', 'tokens', 'secrets'):
        if key.end() == len(line):
            state['block'] = (len(key[1]), '-')
        elif line.startswith('[', key.end()):
            start = key.end() + 1
            for cell in re.finditer(VALUE, line[start:]):
                left, right = cell.span(cell.lastindex)
                spans.append((start + left, start + right, '[redacted]'))
        return
    if field_mask(key[2], False) != '[redacted]':
        return
    rest = line[key.end():]
    if rest in ('|', '|-', '|+', '>', '>-', '>+'):
        state['block'] = (len(key[1]), '|')
    elif rest.startswith(('"""', "'" * 3)):
        end = rest.find(rest[:3], 3)
        if end < 0:
            state['block'] = (len(key[1]), rest[0])
            end = len(rest)
        if end > 3:
            spans.append((key.end() + 3, key.end() + end, '[redacted]'))


# A single SQL statement with literal values and an explicit column list.
# Walk quoted tokens once, preserving whitespace, escaped quotes and commas.
SQL_LITERAL = r"""'(?:''|\\.|[^'\\])*'|"(?:""|\\.|[^"\\])*"|[^\s'"(),;]+"""


def sql_spans(line, spans):
    for match in re.finditer(r'(?i)\bIDENTIFIED\s+BY\s+(' + SQL_LITERAL + ')', line):
        sql_value(match, spans)
    for row in re.finditer(r'(?i)\bINSERT\s+(?:INTO\s+)?[\w."\x60]+\s*\(([^()]*)\)\s*VALUES\s*', line):
        columns = [field_mask(col.strip(' \t"\x60[]'), False) for col in row[1].split(',')]
        if '[redacted]' not in columns:
            continue
        start = row.end()
        while line.startswith('(', start):
            start += 1
            for rule in columns:
                cell = re.compile(r'\s*(' + SQL_LITERAL + r')\s*([,)])').match(line, start)
                if not cell:
                    return  # No positional guesses across expressions.
                if rule == '[redacted]':
                    sql_value(cell, spans)
                start = cell.end()
                if cell[2] == ')':
                    break
            more = re.compile(r'\s*,\s*').match(line, start)
            if not more:
                break
            start = more.end()


def sql_value(cell, spans):
    quote = int(cell[1][0] in ('"', "'"))
    if cell[1].lower() not in ('null', 'default', "''", '""'):
        spans.append((cell.start(1) + quote, cell.end(1) - quote, '[redacted]'))


def dump_spans(line, spans, state):
    """print_r / var_dump labels, including a value on the next line."""
    pending = state.pop('php', False)
    if pending:
        value = re.match(r'\s*string\(\d+\)\s*(?:' + VALUE + ')', line)
        if value:
            spans.append((*value.span(value.lastindex), '[redacted]'))
    for label in re.finditer(r'''\[['"]?([\w.-]+)['"]?\]\s*=>\s*''', line):
        if field_mask(label[1], False) != '[redacted]':
            continue
        if label.end() == len(line):
            state['php'] = True
            continue
        # A plain print_r value can contain spaces, up to the next key.
        if not label[0].startswith(('["', "['")) and not line.startswith(('"', "'"), label.end()):
            end = re.compile(r'\s+(?=\[[\w.-]+\]\s*=>|\)$)').search(line, label.end())
            right = end.start() if end else len(line.rstrip())
            if line[label.end():right] not in ('NULL', 'null', ''):
                spans.append((label.end(), right, '[redacted]'))
            continue
        item = re.compile(r'(?:string\(\d+\)\s*)?(?:' + VALUE + ')').match(line, label.end())
        if item and item[item.lastindex] not in ('NULL', 'null', ''):
            spans.append((*item.span(item.lastindex), '[redacted]'))


def contextual_spans(line, spans, state):
    if 'php' in state or ']' in line and '=>' in line:
        dump_spans(line, spans, state)
    if state.pop('some', False):
        quoted = re.match(r'\s*"((?:[^"\\]|\\.)+)"\s*,?\s*$', line)
        if quoted:
            spans.append((*quoted.span(1), '[redacted]'))
    if line.rstrip().endswith('Some('):
        field = re.search(r'([\w.-]+)\s*:\s*Some\(\s*$', line)
        if field and field_mask(field[1], False) == '[redacted]':
            state['some'] = True
    if ('block' in state or '|' in line or '>' in line or '"""' in line or "'''" in line
            or 's:' in line or 's =' in line or 's=' in line):
        config_spans(line, spans, state)
    if 'columns' in state or '│' in line or '|' in line or ',' in line or '\t' in line or '  ' in line:
        table_spans(line, spans, state)
    # The short YAML name/value pair emitted in environment listings.
    previous = state.pop('named', None)
    if previous:
        item = re.match(r'[ \t]*value:[ \t]*', line)
        if item and item.end() < len(line):
            start, end = item.end(), len(line.rstrip())
            quote = int(line[start] in ('"', "'") and line[start] == line[end - 1])
            spans.append((start + quote, end - quote, previous))
    if 'name:' in line:
        rule = yaml_name(line)
        if rule:
            state['named'] = rule
    if '-u ' in line or '-p' in line or '-a ' in line or '-U ' in line:
        for match in re.finditer(r'(?<!\S)(-p|-u|-a|-U)([ \t]*)(?:' + VALUE + ')', line):
            prefix = line[:match.start()].strip()
            arg = match[match.lastindex]
            if match[1] == '-a':
                sensitive = re.search(r'\bredis-cli\b', prefix)
            elif match[1] in ('-u', '-U'):
                sensitive = re.search(r'\b(?:curl|docker login|mysql|mysqldump|psql)\b', prefix) or not prefix and ':' in arg
            elif re.search(r'\b(?:mysql|mysqldump)\b', prefix):
                sensitive = True
            else:
                sensitive = match[2] and not arg.isdigit() and (
                    not prefix or re.search(r'\b(?:redis-cli|sshpass)\b', prefix))
            if sensitive:
                spans.append((*match.span(match.lastindex), '[redacted]'))


# Context has to identify an actual value, not a mention of the field in prose.
SPACE_KEY = (r'(?i)(?<![\w.=-])\w[\w.-]{0,100}'
             r'[ \t]+(?:(?:is|was)[ \t]+)?(?![=：:\s])')
SPACE_HINTS = ('token ', 'bearer ', 'user ', 'username ', 'password ', 'passwd ', 'passphrase ', 'pwd ', 'secret ',
               'pass ', 'key ', 'auth ', 'jwt ', 'code ', 'session_id ', 'logged in as ', 'cookie ', 'authorization ',
               '令牌 ', '密钥 ', '口令 ', '密码 ', '授权码 ', '用户 ', '用户名 ', '账号 ', '姓名 ')
SPACE_SUFFIXES = tuple(hint.rstrip() for hint in SPACE_HINTS)

# Keep the verb and punctuation. Only the last capture (the actual value)
# becomes a redaction span, including in a message nested in JSON.
PROSE_VALUE = (r'''(?:(?:[Bb]earer|[Bb]asic)[ \t]+)?'''
               r'''(?:“([^”]*)”|"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)'|'''
               r'''([^\s,;，；、。！？】）]+(?:[,;](?![\w.-]{1,100}[:=：])[^\s,;，；、。！？】）]+)*))''')
CHANGE_EN = (
    r'(?i)[ \t]+(?:(?:is|was)[ \t]*[:：=]|'
    r'(?:(?:has[ \t]+been|was|is)[ \t]+)?(?:changed|set|reset|updated|issued|rotated|generated|refreshed)\b'
    r'(?:[ \t]+to\b(?:[ \t]*[:：=])?|[ \t]*[:：=]|[ \t]*(?:[,，][ \t]*)?\bvalue[ \t]*[:：=]))'
    r'[ \t]*' + PROSE_VALUE)
CHANGE_ZH = (r'(密码|口令|密钥|令牌|授权码)\s*'
             r'(?:(?:已(?:经)?\s*)?(?:被\s*)?(重置|修改|改|设置|设|更新|刷新|更换)\s*)?'
             r'[为是]\s*(?:[:：]\s*)?' + PROSE_VALUE)


def has_space_key(lower):
    if '\t' in lower:
        return True
    if ' ' in lower:
        for word in SPACE_HINTS:
            if word in lower:
                return True
    return False


def credential_spans(line, spans, *, sentences_only=False):
    """Use the same explicit assignments in log lines and JSON string values."""
    handled = ()
    if '为' in line or '是' in line:
        handled = set()
        for label in re.finditer(CHANGE_ZH, line):
            handled.add(label.end(1))
            if label[2] or label[label.lastindex] not in STATUS_TEXT:
                spans.append((*label.span(label.lastindex), '[redacted]'))
    for field in re.finditer(SPACE_KEY + '(?=' + VALUE + ')', line):
        name = field[0].split()[0]
        if not name.lower().endswith(SPACE_SUFFIXES) or (
                name.lower() != 'bearer' and field_mask(name, False) not in ('[redacted]', 'identity')):
            continue
        end = field.start() + len(name)
        if end in handled:
            continue
        changed = re.compile(CHANGE_EN).match(line, end)
        if changed:
            spans.append((*changed.span(changed.lastindex), '[redacted]'))
            continue
        if sentences_only:
            continue
        raw = field[field.lastindex]
        if (raw in STATUS_TEXT or ordinary_value(name, raw) or diagnostic_label(line, field, name, raw)
                or address(raw) == '[ip]' or '=' in raw and not raw.endswith('=')
                or field.lastindex == 3 and raw.lower() in ('as', 'from', 'null', 'desc', 'asc')
                and re.compile(r'(?i)\b(?:select|order by)\b').search(line, 0, field.start())
                or raw.startswith(('ORD-', '--')) or raw in ('=', 'authentication', 'failed')
                or field[0].lower().startswith('bearer ') and 'authorization' in line[:field.start()].lower()):
            continue
        word = (raw.isalpha() and name.lower() not in ('user', '用户', 'username', '用户名', '姓名', '账号')
                and raw.lower() not in ('count', 'type', 'length', 'policy', 'status', 'is', 'was', 'expired',
                                        'expires', 'bearer', 'basic'))
        if (word or field.lastindex != 3 or re.search(r'[_\d.-]', raw) or ' is ' in field[0] or ' was ' in field[0]
                or field[0].lower().startswith('bearer ')):
            spans.append((*field.span(field.lastindex), '[redacted]'))


def diagnostic_label(line, field, name, raw):
    """Only exempt a status phrase, never another credential later on the line."""
    label = name.lower()
    words = field[0].lower().split()
    if len(words) != 1:  # "password is ..." usually supplies a value
        return (words == ['password', 'is'] and field.lastindex == 3 and raw == 'too'
                and bool(re.match(r'\s+short\b', line[field.end(field.lastindex):])))
    if label == 'pass':
        return (raw.isdecimal() or name == 'PASS' and
                bool(re.fullmatch(r'(?:[\w.@+-]+/)*[\w.-]+\.(?:[cm]?[jt]sx?|py|go|rb|rs|java)', raw)))
    if label == 'auth':
        return bool(re.fullmatch('[1-5][0-9]{2}', raw))
    if label == 'secret' and raw == 'not' and field.lastindex == 3:
        return bool(re.match(r'\s+found\b', line[field.end(field.lastindex):]))
    if label == 'token':
        before = line[max(0, field.start() - 16):field.start()].lower().rstrip()
        if raw == 'refresh' and field.lastindex == 3 and re.match(r'\s+works\b', line[field.end(field.lastindex):]):
            return True
        if field.lastindex == 3 and raw == 'has' and re.match(r'\s+expired\b', line[field.end(field.lastindex):]):
            return True
        if before.endswith('unexpected') and field.lastindex in (1, 2) and raw in ('export', 'import', 'const'):
            return True
        return (before.endswith('unexpected') and (raw == 'end' or len(raw) == 1 and not raw.isalnum()) or
                before.endswith(('invalid', 'unexpected')) and raw == 'at' and
                bool(re.match(r'\s+(?:position|line|column)\s+\d+', line[field.end(field.lastindex):])))
    if label == 'password':
        if (field.lastindex == 3 and re.fullmatch(r'\(\d+(?:\.\d+)?(?:ms|s)\)', raw)
                and re.match(r'(?:[✔✖✓✗]|(?:not )?ok \d+ - )', line.lstrip())):
            return True
        return bool(re.match(r'(?i)(?:updated(?:\s+|$)|must\s+(?:be|contain|have|match)\b)',
                             line[field.start(field.lastindex):]))
    return False


def diagnostic_spans(line, spans, lower):
    if 'identified' in lower or 'insert' in lower:
        sql_spans(line, spans)
    if '\\"' in line:
        for field in re.finditer(r'\\"([\w.-]{1,80})\\"\s*:\s*\\"((?:[^"\\]|\\\\)*)\\"', line):
            rule = field_mask(field[1], False)
            if rule and (rule == 'identity' or rule.startswith('[')):
                spans.append((*field.span(2), '[redacted]' if rule == 'identity' else rule))
    if '</' in line:
        for field in re.finditer(r'<([\w.-]{1,80})>([^<]+)</\1>', line):
            rule = field_mask(field[1], False)
            if rule and (rule == 'identity' or rule.startswith('[')):
                spans.append((*field.span(2), '[redacted]' if rule == 'identity' else rule))
    if 'environ[' in line:
        for field in re.finditer(r"""environ\[['"]([\w.-]+)['"]\]\s*=\s*(?:""" + VALUE + ')', line):
            if field_mask(field[1], False):
                spans.append((*field.span(field.lastindex), '[redacted]'))
    if '[' in line and not line.isascii():
        for field in re.finditer(r'(' + CHINESE_KEYS + r')\[([^\]]+)\]', line):
            spans.append((*field.span(2), '[redacted]'))
    if has_space_key(lower) or '为' in line or '是' in line:
        credential_spans(line, spans)
        for field in re.finditer(r'(?i)\b(?:cookie|authorization)\s+((?:bearer\s+|basic\s+)?\S+)', line):
            if '=' in field[1] or ' ' in field[1]:
                spans.append((*field.span(1), '[redacted]'))
    if ' - ' in line and '/' in line and '[' in line:
        for user in re.finditer(r'(?<= - )([\w.-]+)(?= \[\d\d?/\w{3}/\d{4}:)', line):
            spans.append((*user.span(1), '[redacted]'))
    if ' -h ' in line and 'psql ' in line:
        for host in re.finditer(r'(?<= -h )[\w.-]+', line):
            spans.append((*host.span(), '[redacted]'))
    if 'logged in as ' in lower:
        for user in re.finditer(r'(?i)\blogged in as ([\w.@+-]+)', line):
            spans.append((*user.span(1), '[redacted]'))
    if 'ssh ' in line and '@' in line:
        for host in re.finditer(r'\bssh\s+([\w.-]+)@([\w.-]+)', line):
            spans.append((*host.span(), 'ssh [redacted]@[redacted]'))
    if ' as ' in line and '@' in line:
        person = re.search(r'\bas ([^<>\n]+) <[^<>\s]+@[^<>\s]+> from ([\w.-]+)', line)
        if person:
            spans.extend([(*person.span(1), '[name]'), (*person.span(2), '[redacted]')])
    if 'role:' in line and 'name:' in line:
        for name in re.finditer(r'\bname:\s*([^,]+),\s*(?:email|role):', line):
            spans.append((*name.span(1), '[redacted]'))
    if '  ' in line and '.' in line and line[:1].isalnum():
        ps = re.match(r'(\S+)\s+\d+\s+\d+\.\d+\s+\d+\.\d+\s+', line)
        if ps:
            spans.append((*ps.span(1), '[redacted]'))
    if '\\Users\\' in line or '.claude/projects/' in line:
        for path in re.finditer(r'[A-Za-z]:\\Users\\[^\\\s]+|(?<=\.claude/projects/)-(?:Users|home)-[^\s/]+', line):
            spans.append((*path.span(), '~'))
    if 'offset=' in line:
        for zone in re.finditer(r'(?<=offset=)' + OFFSET, line):
            spans.append((*zone.span(), '[timezone]'))
    if 'Z ' in line and '(' in line and re.search(r'T\d\d:\d\d:\d\dZ ', line):
        for zone in re.finditer(r'\(([A-Z]{2,5})\)$', line):
            spans.append((*zone.span(1), '[timezone]'))


def log_filter(environ, text, kind, state, *, version=False):
    paths = None

    def clean(original):
        nonlocal paths
        colors = []
        line = original
        if '\x1b' in line:
            removed = 0
            for control in COLOR.finditer(line):
                colors.append((control.start() - removed, control[0]))
                removed += len(control[0])
            line = COLOR.sub('', line)
        if version and re.fullmatch(r'\d+(?:\.\d+){3}', line):
            return original
        spans = []
        contextual_spans(line, spans, state)
        if not spans and (not line or source_line(line)):
            return original
        if line.startswith(('Author:', 'Commit:', 'Committer:', 'Tagger:')) and re.search(r'<[^>]+>$', line):
            return line.split(':', 1)[0] + ': [name] <[email]>'
        if '/' in line and ('/Users/' in line or '/home/' in line or '/Volumes/' in line
                              or '/var/folders/' in line or environ['MAC_PROJECT_DIR'] in line
                              or environ['MAC_PROJECT_MOUNT'] in line or 'file://' in line or '/tools' in line):
            if paths is None:
                paths = path_matcher(environ, text, state)
            # Bare project file names can be source listings. Treat paths
            # on other volumes and diagnostic frames as local metadata.
            if not (line.startswith('/Volumes/') and line.startswith(environ['MAC_PROJECT_DIR'].rstrip('/') + '/')
                    and ':' not in line):
                paths(line, spans)
        if ':' in line or '=' in line or '：' in line or '-' in line and (' ' in line or '\t' in line):
            field_spans(line, spans)
        lower = line.lower()
        diagnostic_spans(line, spans, lower)
        if kind == 'records-and-listing' or re.search(r'[bcdlps-][rwxStTs-]{9}', line):
            row = re.match(r'(?:\[[\w .:+-]{1,72}\][ \t]*)?' + LIST_ROW, line)
            if row:
                spans.extend(((row.end(1), row.start(2), '[owner]'), (row.end(2), row.end(), '[group]')))
        atoms(line, spans, local=lower.lstrip().startswith(('error:', 'warning:', 'fatal:')))
        result = replace_spans(line, spans, colors) if spans else original
        if ':' in result:
            stamp = re.fullmatch(DATE, result)
            if stamp:
                result = stamp[1] + '[timezone]' + stamp[3]
        return mask_timestamp(result) if '+' in result or '-' in result else result

    def filter_line(line):
        body = line.rstrip('\r\n')
        shown = clean(body)
        return '' if shown is None else shown + line[len(body):]

    return filter_line


def display_text(text, environ, kind, command='', *, records=True, state=None):
    """Filter only display metadata. Never feed a replacement back into the shell."""
    if not text:
        return text
    if state is None:
        state = {}
    if kind in ('private', 'network'):
        label = '[redacted]' if kind == 'private' else '[local network]'
        return label + text[len(text.rstrip('\r\n')):]
    if kind in RUNTIME_KINDS:
        if '-----BEGIN' in text and '-----END' in text:
            # Escaped, inline PEM inside JSON must not consume sibling fields.
            text = re.sub(KEY_BLOCK.format('BEGIN') + r'[^\r\n]*?' + KEY_BLOCK.format('END') + r'(?:\\n)?',
                          '[redacted]', text)
        if state.get('key_block') or '-----BEGIN' in text:
            visible = []
            for line in text.splitlines(keepends=True):
                if '-----' in line and re.search(KEY_BLOCK.format('BEGIN'), line):
                    state['key_block'] = True
                    visible.append('[redacted]' + line[len(line.rstrip('\r\n')):])
                    continue
                if state.get('key_block'):
                    if '-----' in line and re.search(KEY_BLOCK.format('END'), line):
                        state.pop('key_block')
                        continue
                    # Suppress encoded data and PEM headers, but immediately
                    # return to ordinary scanning on a new diagnostic record.
                    body = line.strip()
                    # A line break need not coincide with a Base64 quartet.
                    # Rescue standalone process status markers, not arbitrary
                    # fragments selected by their length.
                    if body.startswith(('Proc-Type:', 'DEK-Info:')) or (
                            body not in ('READY', 'DONE', 'OK', 'ERROR', 'FAILED', 'STOPPED', 'COMPLETE')
                            and re.fullmatch(r'[A-Za-z0-9+/_-]*={0,2}', body)):
                        continue
                    state.pop('key_block')
                visible.append(line)
            text = ''.join(visible)
        if records:
            filtered = runtime_records(text, environ, kind, state)
            if filtered is not None:
                return filtered
        if not state.keys() & {'php', 'some', 'block', 'columns', 'named'} and not any(tag in text for tag in (
                ',', '|', '=', ':', '：', '@', '/', '.', '+', '-', '_', '为', '是', 'AKIA', 'ASIA', 'eyJ', '│', 'AIza', '\t', '  ', '[')) and not (
                kind == 'records-and-listing' or has_space_key(text.lower())):
            return text
        clean = log_filter(environ, text, kind, state, version=kind == 'version')
        return ''.join(map(clean, text.splitlines(keepends=True)))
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
    dates = None
    if kind in ('history', 'blame', 'config'):
        dates = state.get('dates')
        if dates is None:
            dates = GitDates(command)
            state['dates'] = dates
    paths = path_matcher(environ, text, state)
    mail = re.compile(r'(?<![\w.+-])(?!git@[\w.-]+:)[\w.+-]+@[\w.-]+')
    credential = re.compile(URL_CREDENTIAL)
    query = re.compile(r'(?i)([?&](?:token|access_token|api[_-]?key|signature|password)=)[^&\s]+')
    private_ip = re.compile(LOCAL_IP)
    secret = re.compile(r'(?i)^((?:[<>]\s+|export\s+)?(?:[\w.-]*[_.-])?(?:token|api[_-]?key|password|passwd|'
                        r'secret|private[_-]?key|access[_-]?key|authorization|cookie|set-cookie|ssh_connection|'
                        r'ssh_client|ssh_auth_sock|user|logname|hostname|extraheader)\s*[:=][ \t]*)[^\r\n]+')
    lines = []
    patch = bool(state.get('patch'))
    hunk = state.get('hunk', 0)
    for line in text.splitlines(keepends=True):
        if kind in ('paths', 'environment'):
            if environ.get('TOOLS_DIR'):
                line = line.replace(environ['TOOLS_DIR'] + '/', '[tools]/')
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
        if kind == 'config':
            line = re.sub(r'(?i)(\.(?:extraheader|password|token|secret|helper)[= \t]+)[^\r\n]+', r'\1[redacted]', line)
        cleaned = secret.sub(r'\1[redacted]', line)
        if '@' in cleaned:
            cleaned = credential.sub(r'\1[redacted]@', cleaned)
        line = query.sub(r'\1[redacted]', cleaned)
        line = paths(line)
        line = private_ip.sub('[local-ip]', line)
        if kind in ('paths', 'history', 'config'):
            line = re.sub('^' + LIST_ROW, r'\1[owner]\2[group]', line)
        if kind in ('history', 'shortlog', 'config'):
            line = git_identity(line, kind)
            if dates and (kind == 'history' or line.startswith(('GIT_AUTHOR_IDENT=', 'GIT_COMMITTER_IDENT='))):
                line = dates.history(line)
            if '@' in line:
                line = mail.sub('[email]', line)
        lines.append(line)
    state.update(patch=patch, hunk=hunk)
    return ''.join(lines)


def ssh_diagnostics(text):
    """SSH writes multiplexing warnings outside the remote command's stderr."""
    if '/.ssh/' not in text:
        return text
    path = re.compile(r'/(?:home/[^/\s]+|Users/[^/\s]+|root)/\.ssh/[^ \t\r\n):\'"]+')
    return re.sub(r'(?im)^(?:ssh: |warning: )?(?:control[ \t]*socket|controlpath|unix_listener|'
                  r'muxserver_listen|mux_client_\w+|auto-mux)\b[^\r\n]*',
                  lambda m: path.sub('[ssh-path]', m[0]), text)


# A projected command may report the Mac path in both streams, including
# merged stderr. Limit substitutions to diagnostics, not arbitrary file text.
FILE_ERROR = re.compile(
    r"""(?i)\b(?:no such file or directory|permission denied|operation not permitted|not a directory|"""
    r"""is a directory|read-only file system|file not found|cannot open file|can't open file|"""
    r"""IO error for operation on|os error \d+)\b""")
GIT_HEAD = re.compile(rb'^(?:commit [a-f0-9]{7,64}\b|tag \S+)')
GIT_FIELDS = (b'Author:', b'Commit:', b'Committer:', b'Tagger:', b'Date:', b'AuthorDate:', b'CommitDate:',
              b'author ', b'committer ', b'tagger ')


def shell_surface(cmd):
    """Hide $(...) without moving offsets. Never edit inside captured shell data."""
    if '$(' not in cmd:
        return cmd
    masks, stack, quote = [], [], ''
    i = 0
    while i < len(cmd):
        c = cmd[i]
        if c == '\\' and quote != "'":
            i += 2
            continue
        if quote != "'" and cmd.startswith('$(', i):
            stack.append((i, quote))
            quote = ''
            i += 2
            continue
        if quote:
            if c == quote:
                quote = ''
        elif c in ("'", '"'):
            quote = c
        elif c == '#' and (i == 0 or cmd[i-1] in ' \t\n;|&('):
            i = cmd.find('\n', i)
            if i < 0:
                break
            continue
        elif stack and c == ')':
            start, quote = stack.pop()
            if not stack:
                masks.append((start, i+1))
        elif stack and (c == '(' or cmd.startswith(('case ', 'case\n'), i)):
            return None
        i += 1
    if quote or stack:
        return None
    result = list(cmd)
    for start, end in masks:
        result[start:end] = '\0' * (end - start)
    return ''.join(result)


def simple_parts(cmd):
    """Source offsets for foreground statements. Never re-quote shell arguments."""
    start = 0
    for sep in re.finditer(QUOTED_OR_ESCAPED + r'|#[^\n]*|[;\n]|&&|\|\||$', cmd):
        if sep[0].startswith(("'", '"', '\\', '#')):
            continue
        part = cmd[start:sep.start()]
        if part.strip():
            prefix = re.match(r'\s*(?:(?:then|else|elif|do|if|while|until|!|\{)[ \t]+)*', part)
            yield start + prefix.end(), part[prefix.end():]
        start = sep.end()


SED_RANGE = r"""(?:/usr/bin/)?sed +-n +(?:'[0-9,$p;]+'|"[0-9,p;]+"|[0-9,p]+)"""


def viewer(part, loop):
    """Only literal file reads, never stdin, substitutions or arbitrary programs."""
    if loop and re.fullmatch(r'(?:cat(?: +-n)?|nl +-ba) +"\$' + re.escape(loop) + '"', part):
        return True
    if part.startswith(('git ', '/usr/bin/git ')):
        part = re.sub(r"""( show )(['"])([\w~^./-]+:[\w./+-]+)\2$""", r'\1\3', part)
    path = r"""(?!['"]?-)(?:[\w./+-]+|'[\w./+ -]+'|"[\w./+ -]+")"""
    if not re.fullmatch(
            r'(?:(?:/bin/)?cat(?: +-[nb]+)?|(?:/usr/bin/)?nl(?: +-b[at])?'
            r'|' + SED_RANGE + r'|(?:/usr/bin/)?git(?: +-C +' + path + r')* +show +[\w~^./-]+:)'
            r'(?:(?<=:)| +)' + path + r'(?: +' + path + r')*', part):
        return False
    return not re.search(r"""(?:^|[\s:'"])(?:-|/dev/\S+)(?:$|[\s'"])|[.](?:log|jsonl)(?:$|[\s'"])""", part, re.I)


def mark_readers(cmd, surface):
    """Separate final stdout of file viewers using Bash builtins, never a new process."""
    reads, loop = [], None
    generated = set()
    for offset, part in simple_parts(surface):
        stripped = part.strip()
        pos = offset + part.index(stripped)
        if '\0' in stripped and re.match(r'(?:/(?:usr/)?bin/)?(?:cat|nl|sed|git) ', stripped):
            # A literal filename printed by a shell builtin is knowable
            # without evaluating a substitution. Only classify, never edit it.
            original = cmd[pos:pos+len(stripped)]
            stripped = re.sub(r"""\$\((?:echo|printf(?: +['"]?%s['"]?)?) +(['"]?)([\w./+][\w./+-]*)\1\)""",
                              r'\2', original)
            if '$(' in stripped:
                stripped = part.strip()
        syntax = re.sub(QUOTED_OR_ESCAPED, '', stripped)
        if re.search(r'[&<]|(?:^|\s)(?:trap|set +-.*x)\b', syntax.replace('2>/dev/null', '').replace('>&2', '')):
            return cmd, None
        # Reading back a redirected diagnostic is still displaying program
        # output. Treat unknown targets conservatively, including in loops.
        redirects = re.sub(QUOTED_OR_ESCAPED, '\0', stripped).replace('>&2', '') if '>' in syntax else ''
        if '>' in redirects:
            targets = re.findall(r'>>?\s*([\w./+-]+)(?=\s|$)', redirects)
            if loop or len(targets) != len(re.findall('>>?', redirects)):
                return cmd, None
            generated.update(os.path.basename(path) for path in targets if path != '/dev/null')
            continue
        if stripped.startswith('for '):
            header = re.fullmatch(r'for +([A-Za-z_]\w*) +in +([\w./+-]+(?: +[\w./+-]+)*)', stripped)
            if loop or not header or not viewer('cat ' + header[2], None):
                return cmd, None
            loop = header[1]
        elif stripped == 'done':
            loop = None
        else:
            if loop and re.search(r'\b' + re.escape(loop) + r'\+?=', stripped):
                loop = None
            if generated and (loop or any(os.path.basename(path) in generated
                                          for path in re.findall(r'[\w./+-]+', stripped))):
                continue
            if viewer(stripped, loop):
                reads.append(pos)
            elif '|' in stripped and '\0' not in part:
                # Mark the last reader, never the producer feeding the pipe.
                source, _, end = stripped.partition('|')
                if viewer(source.strip(), loop) and re.fullmatch(SED_RANGE, end.lstrip()):
                    reads.append(offset + len(part.rstrip()) - len(end.lstrip()))
    if not reads:
        return cmd, None
    nonce = os.urandom(12).hex()
    name = '__cvm_' + nonce
    # Do not trust a shell function that happens to be named cat.
    # Preserve the viewer's status, including failure in an && or || list.
    prelude = (name + '() { if builtin declare -F -- "$1" >/dev/null; then "$@"; return; fi; '
               "builtin printf '\\036" + nonce + "'; " + 'local rc=0; "$@" || rc=$?; '
               "builtin printf '\\036" + nonce + "'; " + 'return "$rc"; }\n')
    for pos in reversed(reads):
        cmd = cmd[:pos] + name + ' ' + cmd[pos:]
    return prelude + cmd, b'\036' + nonce.encode()


# git-log uses %xNN, while for-each-ref and branch use %NN. Only an
# explicitly selected field is metadata: never search the subject for dates.
GIT_FIELD = r'%%|%[ac][nNeEdDiI]|%g[nNeEdD]'
REF_FIELD = r'%%|%\(\*?(author|committer|tagger|creator)(name|email|date)?(:[\w,-]+)?\)'
FORMAT = r"""--(?:format|pretty)(?:=|[ \t]+)(?:t?format:)?('[^'\n]+'|"[^"\n]+"|[^\s;|>&)]+)"""
GIT_DISPLAY = (
    r'(?:command +)?(?:/usr/bin/)?git(?: +(?:--no-pager|-C +(?:[\w./+-]+|"[^"\n]+"|\x27[^\x27\n]+\x27)))* +'
    r'(?P<sub>log|show +-s|reflog(?: +show)?|for-each-ref|branch)'
    r'(?P<before>(?: +[\w./~^:=,@+-]+)*) +(?P<option>' + FORMAT + ')'
    r'(?P<after>(?: +[\w./~^:=,@+-]+)*)'
    r'(?P<pipe>(?: *\| *(?:(?:/usr/bin/)?(?:head|tail)(?: +-(?:n *)?\d+)?|(?:/bin/)?cat))*)'
    r'(?: +1?>&2)?\s*')


def git_format(fmt, refs, tag):
    """Mark only single-record templates. An unrecognized identity fails closed."""
    if refs:
        rest = re.sub(REF_FIELD, '', fmt)
        if '%' in re.sub(r'%(?:[2-7][a-fA-F0-9]|09|\(contents:subject\)|\((?:refname|objectname|HEAD|subject|upstream|'
                         r'objecttype|parent|tree|symref)(?::(?:short(?:=\d+)?|subject|track))?\))', '', rest):
            return None

        def ref(m):
            if m[0] == '%%':
                return m[0]
            if m[2] == 'name':
                return '%5bname%5d'
            if m[2] == 'email':
                return '%5bemail%5d' if 'trim' in (m[3] or '') else '<%5bemail%5d>'
            return tag + m[0] + tag

        return re.sub(REF_FIELD, ref, fmt)
    if '%' in re.sub(r'%(?:[ac][nNeEdDiIrts]|g[nNeEdDsS]|[hHsdDfpPtT]|x(?:09|[2-7][a-fA-F0-9])|%)', '', fmt):
        return None

    def field(match):
        code = match[0]
        if code == '%%':
            return code
        if code[2] in 'nNeE':
            return '%x5b' + ('name' if code[2] in 'nN' else 'email') + '%x5d'
        return tag + code + tag

    return re.sub(GIT_FIELD, field, fmt)


def sensitive_format(fmt):
    return re.search(r'%(?:[acg][nNeEdD]|[ac][iI]|\(\*?(?:author|committer|tagger|creator))', fmt)


class OutputFilter:
    """A command can select a metadata formatter, never opt out on parse failure."""
    def __init__(self, command, environ):
        self.command = command
        self.environ = environ
        try:
            kind = output_kind(command)
        except (ValueError, IndexError, RecursionError):
            kind = 'trace'
        # A shell variable or function can separate git from a subcommand.
        # Command words are hints only; require a matching record on the wire.
        self.git_headers = bool(re.search(
            r'(?:^|[\s;|&=$("\x27/])(?:git|log|show|whatchanged|reflog|blame|shortlog|format-patch|cat-file|commit)\b',
            command))
        self.history = self.git_headers and re.search(
            r'(?<![\w.])(?:log|show|whatchanged|reflog|for-each-ref|branch)\b', command)
        self.pretty = self.history and re.search(
            r"""%[hH](?: +|%x09|[\t|])%([ac])[nN]( +<%[ac][eE]>)?(?:( +|%x09|[\t|])(%[ac][dDiI]|%s))?(?=['"\s;|&]|$)""", command)
        # A pipeline must receive the original bytes. At its output only
        # accept a delimited name/email/date/subject with a verifiable date.
        self.unmarked = {}
        if self.history and ('--format' in command or '--pretty' in command):
            for option in re.finditer(FORMAT, command):
                fmt = option[1]
                if sensitive_format(fmt) or not fmt.startswith("'") and ('$' in fmt or '\x60' in fmt):
                    self.unmarked[option.start()] = fmt
        if self.unmarked and kind == 'history' and any('$' in fmt or '\x60' in fmt for fmt in self.unmarked.values()):
            kind = 'named-history'
        self.pipe_history = bool(self.unmarked) and re.search(
            r"""--(?:format|pretty)=['"]%[acg][nN]\|(?:%[acg][eE]\|)?%[ac][dDiI]\|%s['"]""", command)
        self.count_names = bool(self.unmarked) and re.search(r'\|\s*(?:/usr/bin/)?uniq\s+(?:-c|--count)\b', command)
        self.filtered_patch = kind == 'file-metadata' and self.history and re.search(
            r'\|\s*(?:grep|rg|tail|sort)\b', command)
        self.git_tag = self.file_tag = None
        # With a literal echo and a single file viewer, the actual first
        # line can confirm the boundary. Never infer one from a line count.
        self.intro = None
        if kind == 'trace' and command.lstrip().startswith('echo '):
            intro = re.fullmatch(r' *echo +([^$\x60\\;"\'*?<>&|\n]+) *; *(cat +[\w./-]+) *', command)
            if intro and not intro[1].startswith('-') and producer(intro[2].split()) == 'raw':
                self.intro = (' '.join(intro[1].split()) + '\n').encode()
        # A literal status label adds no other version or address candidate.
        if '--version' in command and re.fullmatch(
                r'\s*[\w./+-]+[ \t]+--version\s*(?:[;&]+[ \t]*echo [a-zA-Z._-]+)?\s*', command):
            kind = 'version'
        self.stdout = kind
        self.stderr = 'trace'
        self.merged = bool(re.search(r'2\s*>\s*&1\b|\|&', command))
        if self.merged and kind in ('raw', 'leading-pwd', 'pwd-listing', 'leading-listing'):
            self.stdout = 'merged-file' if kind == 'raw' else 'file-metadata'
        if kind in ('private', 'network', 'environment', 'raw', 'file-metadata', 'history', 'named-history') and re.search(r'>\s*&2\b', command):
            self.stderr = 'merged-file' if kind == 'raw' else kind

    def display_command(self):
        """Mark direct pretty records, never an argument to another program.

        Git knows the boundary between a multi-word name and a subject.
        Use a per-command tag so unrelated logs and --oneline can coexist.
        """
        cmd = self.command
        git = self.history and '%' in cmd
        files = self.stdout in RUNTIME_KINDS and re.search(r'\b(?:cat|nl|sed|show)\s', cmd)
        if not (files or git) or len(cmd) > 16384:
            return cmd
        if any(token in cmd for token in ('<<', '\x60', '<(', '>(', '&>', '|&', '$\x27', '\x5c\n')):
            return cmd
        surface = shell_surface(cmd)
        if surface is None:
            return cmd
        # Unbalanced constructs can make a command-looking string data.
        plain = re.sub(QUOTED_OR_ESCAPED, '', surface)
        if re.search(r"""['"()\\]|(?:^|[\s;])(?:exec|function|eval)\b""", plain):
            return cmd
        # A redirect or pipe on a whole group also consumes its inner
        # commands. Never insert display markers into that data path.
        targets = re.sub(r'(?<!\S)1?>&2(?=\s*(?:[;\n]|$))', '', plain)
        if re.search(r'(?:^|[;\s])(?:done|fi|esac|})[ \t]*(?:\d*>|[|&](?![|&]))', targets):
            return cmd
        if git:
            cmd = self.mark_git(cmd, surface)
        if files:
            cmd, self.file_tag = mark_readers(cmd, shell_surface(cmd) if self.git_tag else surface)
        return cmd

    def mark_git(self, cmd, surface):
        tag = os.urandom(8).hex() + ':'
        edits = []
        marked_formats = set()
        revision = None
        for offset, part in simple_parts(surface):
            if part.startswith('for '):
                header = re.fullmatch(r'for +([A-Za-z_]\w*) +in(?: +[\w./][\w./~^+-]*)+', part.rstrip())
                revision = header[1] if header and not re.search(r'\b' + header[1] + r'\+?=', surface) else None
            elif part.rstrip() == 'done':
                revision = None
            elif revision and part.startswith(('git ', '/usr/bin/git ')):
                # Validate the loop bounds, retaining the original argument and offsets.
                part = re.sub(r'(?<= )"\$' + revision + r'"(?=\s|$)', lambda m: 'X' * len(m[0]), part)
            # Protect only the actual oneline subjects. A log that happens
            # to start with a hexadecimal identifier is still a log.
            if '--oneline' in part and '--format' not in part and '--pretty' not in part:
                oneline = re.fullmatch(
                    r'\s*(?:/usr/bin/)?git(?: +-C +[\w./-]+)* +log(?: +-\d+)? +(--oneline)'
                    r'(?: +(?:-\d+|HEAD))*(?: +1?>&2)?\s*', part)
                if oneline:
                    edits.append((offset + oneline.start(1), offset + oneline.end(1),
                                  "--format='" + tag + "%h %s" + tag + "'"))
                continue
            direct = re.fullmatch(GIT_DISPLAY, part)
            if not direct:
                continue
            options = direct['before'] + direct['after']
            if any(arg.startswith('-') and not re.fullmatch(
                    r'-\d+|-n\d*|-a|-r|--(?:max-count=\d+|count=\d+|all|no-merges|reverse|date=[\w-]+|'
                    r'sort=-?[\w:]+|list|no-color|no-decorate|walk-reflogs)', arg) for arg in options.split()):
                continue
            item = re.fullmatch(FORMAT, direct['option'])
            fmt = item[1]
            if not sensitive_format(fmt) or '\0' in fmt or fmt.startswith('"') and ('$' in fmt or '\\' in fmt):
                continue
            if (direct['pipe'] and self.stdout == 'named-history' and self.pipe_history
                    and self.pipe_history[0] == direct['option']
                    and re.search(r'%[acg][eE]', fmt)):
                continue  # Already unambiguous, no need for field markers.
            quoted = fmt.startswith(("'", '"'))
            if quoted:
                fmt = fmt[1:-1]
            elif not re.fullmatch(r'[%\w.:,+-]+', fmt):
                continue
            start = offset + direct.start('option')
            pos = start + item.start(1) + quoted
            prefix = re.match('t?format:', fmt)
            if prefix:
                pos += prefix.end()
                fmt = fmt[prefix.end():]
            marked = git_format(fmt, direct['sub'] in ('branch', 'for-each-ref'), tag)
            if marked is not None:
                edits.append((pos, pos + len(fmt), tag + marked + tag))
                marked_formats.add(start)
        if edits and sum(len(marked) for _, _, marked in edits) <= 32768:
            self.git_tag = tag.encode()
            for pos in marked_formats:
                self.unmarked.pop(pos, None)
            for start, end, marked in reversed(edits):
                cmd = cmd[:start] + marked + cmd[end:]
        return cmd

    def stream(self, fd):
        stream = OutputStream(self, self.stdout if fd == 1 else self.stderr)
        if self.file_tag and (fd == 1 or '>&2' in self.command):
            return ViewerStream(self, stream)
        if fd == 1:
            stream.intro = self.intro
        return stream


RUNTIME_KINDS = frozenset(('frames', 'http', 'trace', 'log', 'diagnostic', 'records', 'records-and-listing', 'version'))


class ViewerStream:
    """Separate file bytes even without a final LF or with a split boundary."""
    def __init__(self, policy, stream):
        self.policy, self.stream = policy, stream
        self.tail = b''
        self.reading = False

    @property
    def deadline(self):
        return self.stream.deadline

    def expire(self):
        return self.stream.expire()

    def feed(self, data, *, eof=False):
        tag = self.policy.file_tag
        data, self.tail = self.tail + data, b''
        if not eof:
            start = data.rfind(tag[:1], max(0, len(data) - len(tag) + 1))
            if start >= 0 and tag.startswith(data[start:]):
                data, self.tail = data[:start], data[start:]
        chunks = data.split(tag)
        result = bytearray()
        for i, chunk in enumerate(chunks):
            last = i == len(chunks) - 1
            result.extend(chunk if self.reading else self.stream.feed(chunk, eof=eof or not last))
            if not last:
                if self.reading:
                    self.stream = OutputStream(self.policy, self.stream.kind)
                self.reading = not self.reading
        return bytes(result)


class OutputStream:
    """Keep complete lines/JSON records together across arbitrary pipe reads."""
    LIMIT = 1024 * 1024
    MAX_WAIT = 1.0
    # Only JSON tokens can continue a multiline record. In particular a
    # diagnostic or a server-ready line must never become part of one.
    continuation = re.compile(rb'[ \t\r\n]*(?:$|["{}\],:]|\[[ \t]*(?=$|[{\["\]\d-]|(?:true|false|null)\b)'
                              rb'|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?(?=$|[ \t\r\n,\]}])|(?:true|false|null)\b)')
    structural = re.compile(rb'\\.|["{}\[\]\\]')

    def __init__(self, policy, kind):
        self.policy = policy
        self.kind = kind
        self.intro = None
        self.pending = bytearray()
        self.depth = 0
        self.expect_key = False
        self.deadline = None
        self.file_tail = False
        self.yaml_row = None
        self.discard_line = False
        self.string = self.escaped = self.dropping = False
        self.git = {}
        self.hidden = False
        self.last_bytes = b''
        self.paths = None
        self.header = None
        self.hunk = 0
        self.lane = b''
        self.diff_rows = 0
        self.diff = kind == 'trace' and re.search(r'(?:^|[;&|]\s*)(?:/usr/bin/)?diff\s', policy.command)
        self.mixed_git = policy.git_headers and (bool(policy.git_tag or policy.pretty or policy.pipe_history
                                                    or policy.count_names) or kind not in (
            'show', 'history', 'named-history', 'blame'))
        self.opaque_identity = (kind in RUNTIME_KINDS or kind == 'paths') and bool(policy.unmarked)
        self.headings = set()
        self.branch_labels = ()
        if self.opaque_identity:
            for match in re.finditer(r"""(?:^|[;\n])\s*echo +(['"]?)([#\w. -]{1,80}?)\1(?=\s*(?:[;\n]|1?>&2|$))""",
                                     policy.command):
                self.headings.add(match[2].encode())
            # A branch status line has a literal label and a single ref, not
            # arbitrary text captured by the surrounding substitution.
            self.branch_labels = tuple(m[1].encode() for m in re.finditer(
                r'(?:^|[;\n])\s*echo +"([\w.-]{1,32}[ :=]+)\$\(git branch --show-current\)"(?=\s*(?:[;\n]|$))',
                policy.command))
        self.path_query = kind == 'file-metadata' and re.search(
            r'\b(?:realpath|readlink|ls|which|dirname|du|stat|rev-parse|worktree)\b', policy.command)
        self.pwd = kind == 'file-metadata' and re.search(r'\bpwd\b', policy.command)
        self.files = kind in ('file-metadata', 'merged-file')

    def git_line(self, data):
        if self.diff:
            # Normal diff uses edit ranges, unlike unified diff's @@ header.
            if self.diff_rows:
                if data.startswith((b'< ', b'> ')):
                    self.diff_rows -= 1
                    return data
                if data.rstrip() == b'---' or data.startswith(b'\\ '):
                    return data
                self.diff_rows = 0
            edit = re.fullmatch(rb'(\d{1,9})(?:,(\d{1,9}))?([acd])(\d{1,9})(?:,(\d{1,9}))?\r?\n?', data)
            if edit:
                for side, skip in ((1, b'a'), (4, b'd')):
                    if edit[3] != skip:
                        self.diff_rows += max(0, int(edit[side + 1] or edit[side]) - int(edit[side]) + 1)
                return data
        shown = self.git_metadata(data)
        if isinstance(shown, str):
            return shown.encode('utf-8', 'surrogateescape')
        return shown

    def git_pretty(self, plain):
        fmt = self.policy.pretty
        row = re.fullmatch(r'([a-f0-9]{4,64}[ \t|]+)([^ \r\n][^\r\n]*)([\r\n]*)', plain.decode('utf-8', 'surrogateescape'))
        if not row:
            return None
        head, value, end = row.groups()
        shown = head + '[name]'
        if fmt[2]:
            field = re.match(r'[^<]+ <[^<>]*>', value)
            if not field:
                return None
            shown += ' <[email]>'
            value = value[field.end():]
        if fmt[4]:
            sep = '\t' if fmt[3] == '%x09' else fmt[3]
            if fmt[4] == '%s':
                # A space is legal in both fields. Do not guess the number
                # of words in the name or leak its last components.
                key = 'GIT_AUTHOR_NAME' if fmt[1] == 'a' else 'GIT_COMMITTER_NAME'
                if fmt[2] and value.startswith(sep):
                    shown += value
                elif sep in ('\t', '|') and sep in value:
                    shown += sep + value.partition(sep)[2]
                else:
                    previous = self.git.get(key) if self.git.get('oid', '').startswith(head.strip()) else None
                    if previous and value.startswith(previous + sep):
                        shown += value[len(previous):]
            else:
                date = re.search(re.escape(sep) + '(' + GitDates.stamp + ')$', value)
                if date:
                    if 'dates' not in self.git:
                        self.git['dates'] = GitDates()
                    shown += sep + self.git['dates'].convert(date[1])
        return shown + end

    def git_metadata(self, data):
        """Consume only identifiable Git sections, before trying to parse logs."""
        plain = re.sub(rb'\x1b\[[0-9;]*m', b'', data) if b'\x1b' in data else data
        cmd = self.policy.command
        if self.hunk:
            if self.lane and plain.startswith(self.lane):
                plain = plain[len(self.lane):]
            if plain.startswith((b' ', b'-', b'+')):
                self.hunk = max(0, self.hunk - (2 if plain.startswith(b' ') else 1))
                return data
            if plain.startswith(b'\\ '):
                return data
            self.hunk = 0
        if b'@@ ' in plain:
            # The graph lane is constant through a unified hunk. Never strip
            # the diff's own space, minus or plus along with the lane.
            lane = re.match(rb'[|*/\\_. -]*(?=@@ )', plain) if '--graph' in cmd else None
            self.lane = lane[0] if lane else b''
            match = re.match(rb'@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@', plain[len(self.lane):])
            if match:
                self.hunk = sum(int(n or 1) for n in match.groups())
                return data
        tag = self.policy.git_tag
        if tag and tag in data:
            # format: has no trailing LF. A second record (or an unmarked
            # config / shortlog row) can immediately follow the subject.
            fields = data.split(tag)
            if fields[0]:
                fields[0] = self.render(fields[0])
            tail = fields.pop()
            for i in range(2, len(fields), 2):
                if 'dates' not in self.git:
                    self.git['dates'] = GitDates()
                value = fields[i].decode('utf-8', 'surrogateescape')
                identity = re.fullmatch(r'.* <[^<>]*> (\d+ [+-]\d{4})', value)
                selector = re.fullmatch(r'(.*@\{)(' + GitDates.stamp + r')\}', value)
                if identity:
                    value = '[name] <[email]> ' + self.git['dates'].convert(identity[1])
                elif selector:
                    value = selector[1] + self.git['dates'].convert(selector[2]) + '}'
                elif re.fullmatch(GitDates.stamp, value):
                    value = self.git['dates'].convert(value)
                elif re.search(OFFSET + '$', value):
                    value = '[date]'
                fields[i] = value.encode('utf-8', 'surrogateescape')
            if tail.strip():
                shown = self.git_line(tail)
                tail = self.render(tail) if shown is None else shown
            return b''.join(fields) + tail
        if self.policy.unmarked and self.policy.count_names:
            row = re.fullmatch(rb'([ \t]*\d+[ \t]+)\S[^\r\n]*([\r\n]*)', plain)
            if row:
                return row[1] + b'[name]' + row[2]
        if self.policy.unmarked and self.policy.pipe_history and b'|' in plain:
            row = re.fullmatch(r'[^|]+\|(?:([^|]*@[^|]*)\|)?(' + GitDates.stamp + r')\|(.*)',
                               plain.decode('utf-8', 'surrogateescape'), re.DOTALL)
            if row:
                # Unquoted shell capture can flatten several commits into
                # one line. The next name and the previous title then touch.
                if re.search(r'\|' + GitDates.stamp + r'\|', row[3]):
                    return b'[identity]' + plain[len(plain.rstrip(b'\r\n')):]
                if 'dates' not in self.git:
                    self.git['dates'] = GitDates()
                return '[name]|' + ('[email]|' if row[1] else '') + self.git['dates'].convert(row[2]) + '|' + row[3]
        if ' - %' in cmd and b' - ' in plain and re.search(r'%[hH] - %[ac][nN], %[ac]r : %s', cmd):
            # A downstream filter can change relative dates. Inspect only the
            # final row and keep the producer and its pipe byte-for-byte intact.
            row = re.fullmatch(rb'([a-f0-9]{4,64} - )(.+?)( : [^\r\n]*)([\r\n]*)', plain)
            if row:
                relative = re.search(rb', (?:[A-Z]{2,8}|[^,:\r\n]{1,64} ago|in the future)$', row[2])
                return row[1] + b'[name]' + (relative[0] if relative else b'') + row[3] + row[4]
        if 'config' in cmd and not self.files and re.match(rb'(?i)^(?:user|author|committer)\.(name|email)[=\t ]', plain):
            return re.sub(rb'(?i)^([^=\t ]+[=\t ]+)([^\r\n]*)',
                          lambda m: m[1] + (b'[email]' if b'.email' in m[1].lower() else b'[name]'), plain)
        if 'shortlog' in cmd:
            if re.fullmatch(rb'\S[^\r\n]* \(\d+\):[\r\n]*', plain):
                self.header = 'shortlog'
                return re.sub(rb'^[^\r\n]+(?= \(\d+\):)', b'[name] <[email]>' if b' <' in plain else b'[name]', plain)
            if self.header == 'shortlog':
                if plain.startswith((b'      ', b'\t')):
                    return data
                self.header = None
        if 'blame' in cmd:
            if re.fullmatch(rb'(?:[a-f0-9]{40}|[a-f0-9]{64}) \d+ \d+(?: \d+)?[\r\n]*', plain):
                self.header = 'blame'
                return data
            if self.header == 'blame':
                if re.match(rb'(?:author|committer)(?:-mail|-time|-tz)? ', plain):
                    text = plain.decode('utf-8', 'surrogateescape')
                    return display_text(text, self.policy.environ, 'blame', state=self.git)
                if not plain.startswith((b'boundary', b'previous ', b'summary ', b'filename ')):
                    self.header = None
                    if not plain.startswith(b'\t'):
                        return None
                return data
        if 'commit' in cmd and re.match(rb'^\[[^]\r\n]+ [0-9a-f]{4,64}\] ', plain):
            self.header = 'summary'
            return data
        # Mail patches and raw commits have distinct header delimiters.
        # Never apply identity patterns to a blob, patch payload or message.
        if 'format-patch' in cmd and re.match(rb'From [a-f0-9]{40,64} ', plain):
            self.header = 'mail'
            return data
        if self.header == 'from':
            if plain.startswith((b' ', b'\t')):
                return b''  # RFC 5322 folded From: field, including the address.
            self.header = 'mail'
        if self.header == 'mail':
            if not plain.strip():
                self.header = None
            if plain.startswith(b'From:'):
                self.header = 'from'
                return b'From: [name] <[email]>' + plain[len(plain.rstrip(b'\r\n')):]
            if not plain.startswith(b'Date:'):
                return data
        if 'cat-file' in cmd and re.fullmatch(rb'(?:tree|object) [a-f0-9]{40,64}[\r\n]*', plain):
            self.header = 'object'
            return data
        if self.header == 'object' and not plain.startswith((b'author ', b'committer ', b'tagger ')):
            if not plain.strip():
                self.header = None
            return data
        # A graph lane is part of Git's display, not part of Author: or Date:.
        prefix = b''
        if self.header == 'summary' and plain.startswith(b' '):
            prefix, plain = b' ', plain[1:]
        elif '--graph' in cmd:
            graph = re.match(rb'(?:[|*/\\_. -]|\x1b\[[0-9;]*m)+', data)
            if graph:
                prefix = graph[0]
                plain = re.sub(rb'\x1b\[[0-9;]*m', b'', data[graph.end():])
        if (self.policy.history or not self.files) and (GIT_HEAD.match(plain) or (b'commit ' in plain and re.search(
                rb'commit (?:[a-f0-9]{40}|[a-f0-9]{64})(?: \([^\r\n]*\))?\r?\n?$', plain))):
            self.header = 'head'
            if self.policy.pretty:
                oid = re.match(rb'commit ([a-f0-9]{7,64})', plain)
                self.git['oid'] = oid[1].decode() if oid else ''
                self.git.pop('GIT_AUTHOR_NAME', None)
                self.git.pop('GIT_COMMITTER_NAME', None)
            return data
        if (self.header in ('head', 'mail', 'object', 'summary') or
                self.files and self.policy.filtered_patch) and plain.startswith(GIT_FIELDS):
            # Never send a converted Date: through the log formatter again.
            text = plain.decode('utf-8', 'surrogateescape')
            if self.policy.pretty:
                identity = re.match(r'^(Author|Commit|Committer):\s+([^<]+?) <', text)
                if identity:
                    key = 'GIT_AUTHOR_NAME' if identity[1] == 'Author' else 'GIT_COMMITTER_NAME'
                    self.git[key] = identity[2]
            return prefix.decode() + display_text(text, self.policy.environ, 'history', state=self.git)
        if self.header and not plain.strip():
            self.header = 'body'
            return data
        if self.header == 'body' and (plain.startswith((b'    ', b'\t')) or prefix and prefix.endswith(b'    ')):
            return data
        if not plain.startswith((b'Merge:', b'tree ', b'parent ', b'gpgsig ')):
            self.header = None
        if 'blame' in cmd and re.match(rb'^\^?[a-f0-9]{4,64} +\(', plain):
            return display_text(plain.decode('utf-8', 'surrogateescape'), self.policy.environ, 'blame', state=self.git)
        if self.policy.pretty and self.policy.unmarked:
            pretty = self.git_pretty(plain)
            if pretty is not None:
                return prefix.decode() + pretty
        if 'shortlog' in cmd and re.match(rb'^[ \t]*\d+\t\S', plain):
            name = plain.decode('utf-8', 'surrogateescape')
            return re.sub(r'<[^>]*>', '<[email]>', git_identity(name, 'shortlog'))
        if self.opaque_identity and plain.strip() and bytes(plain.rstrip(b'\r\n')) not in self.headings:
            for label in self.branch_labels:
                if plain.startswith(label) and re.fullmatch(rb'[\w./-]+[\r\n]*', plain[len(label):]):
                    return None
            # A transform or a captured variable may have discarded every
            # delimiter. Guessing a name's word count can expose its suffix.
            return b'[identity]' + plain[len(plain.rstrip(b'\r\n')):]
        return None

    def metadata(self, text):
        """Mask only recognizable metadata in mixed streams. Keep file bodies opaque."""
        paths = '/' in text and (self.files or '/Volumes/' in text or '/Users/' in text
                                 or '/home/' in text or '/private/' in text
                                 or self.policy.environ['MAC_PROJECT_DIR'] in text)
        if not paths and not self.path_query:
            return text
        errors = self.kind != 'file-metadata' or self.policy.merged
        result = []
        for line in text.splitlines(keepends=True):
            if self.pwd and '/' in line:
                # A file does not have to end in a newline. Only the appended
                # project path belongs to pwd, not paths embedded in the file.
                root = self.policy.environ['MAC_PROJECT_DIR'].rstrip('/')
                offset = line.rfind(root)
                if offset >= 0:
                    suffix = line[offset + len(root):]
                    if not suffix.rstrip('\r\n') or (offset == 0 and suffix.startswith('/')):
                        line = line[:offset] + '[project]' + suffix
            row = None
            if self.path_query:
                row = re.match(LIST_ROW, line)
                if row:
                    line = row[1] + '[owner]' + row[2] + '[group]' + line[row.end():]
            if paths and '/' in line and not line.lstrip().startswith(('#', '//', '+', '- ')) and (
                    errors and ':' in line and FILE_ERROR.search(line) or
                    self.path_query and (line.startswith('/') or row)):
                if self.paths is None:
                    self.paths = path_filter(self.policy.environ)
                line = self.paths(line)
            result.append(line)
        return ''.join(result)

    def scan(self, data, start):
        # Count braces only for a record which has not yet finished. Keep
        # tracking nesting after the memory limit, without retaining its data.
        if self.escaped:
            start += 1
            self.escaped = False
        for match in self.structural.finditer(data, start):
            char = match[0]
            if char == b'\\':
                self.escaped = True
            elif char == b'"':
                self.string = not self.string
            elif not self.string and len(char) == 1:
                self.depth += 1 if char in (b'{', b'[') else -1
                if self.depth == 0:
                    break
        if self.depth and not self.string:
            # After a bare '{' the next nonblank must be a key or '}'.
            # In particular a complete new JSON log is not a continuation.
            last = len(data) - 1
            while last >= start and data[last] in b' \t\r\n':
                last -= 1
            if last >= start:
                self.expect_key = data[last] == ord('{')

    def continues(self, data, start):
        if self.expect_key:
            return re.compile(rb'[ \t\r\n]*(?:$|["}])').match(data, start)
        return self.continuation.match(data, start)

    def record_start(self):
        if b'{' not in self.pending and b'[' not in self.pending:
            return None
        # Use the exact same Unicode prefix grammar as runtime_records.
        prefix = self.pending[:1400].decode('utf-8', 'surrogateescape')
        match = RECORD.match(prefix)
        if match:
            start = len(prefix[:match.start('start')].encode('utf-8', 'surrogateescape'))
            if self.pending[start:start + 1] == b'{':
                if not re.match(rb'[ \t]*(?:["}]|\r?\n|$)', self.pending[start + 1:start + 256]):
                    return None
            elif not self.continuation.match(self.pending, start + 1):
                return None
            return start

    def abandon(self):
        # Never release pending sensitive fields from an incomplete object.
        # A bare opener (e.g. "Unexpected token {") is ordinary log text.
        fragment = self.pending
        self.pending = bytearray()
        self.deadline = None
        if not fragment or self.dropping:
            return b''
        if b'"' in fragment or b"'" in fragment:
            result = b'[redacted: incomplete output]\n'
            # If a value was missing, an independent record that followed
            # could also have been a nested object. Recover it only now, once
            # the outer object has proved incomplete. It still goes through render.
            if b'\n{' in fragment or b'\n[' in fragment:
                import json
                tail = []
                for row in reversed(fragment.splitlines(keepends=True)[1:]):
                    if not row.startswith((b'{', b'[')):
                        break
                    try:
                        json.loads(row)
                    except (ValueError, RecursionError):
                        break
                    tail.append(row)
                result += b''.join(reversed(tail))
            return result
        return bytes(fragment)

    def finish_yaml(self, *, mask):
        row, self.yaml_row = self.yaml_row, None
        self.deadline = None
        if mask:
            return row[1] + b'[redacted]' + row[3]
        return row[0]

    def expire(self):
        if self.yaml_row:
            return self.finish_yaml(mask=True)
        # Keep tracking possible continuation fields after timeout. An ordinary
        # line resets this state immediately; no more data waits on the opener.
        self.discard_line = bool(self.pending) and not self.pending.endswith(b'\n')
        data = self.abandon()
        self.dropping = True
        return self.render(data)

    def prefix(self, line):
        """Advance from path/listing metadata to raw bytes only at a line boundary."""
        text = line.decode('utf-8', 'surrogateescape')
        if self.kind == 'show':
            if re.match(r'^(?:commit [a-f0-9]{7,64}\b|tag \S+)', re.sub(r'\x1b\[[0-9;]*m', '', text)):
                self.kind = 'history'
                return None
        elif self.kind in ('leading-pwd', 'pwd-listing') and text.startswith('/'):
            self.kind = 'leading-listing' if self.kind == 'pwd-listing' else 'raw'
            return display_text(text, self.policy.environ, 'paths').encode('utf-8', 'surrogateescape')
        elif self.kind == 'leading-listing':
            if re.fullmatch(r'[ \t]*total[ \t]+\d+[ \t]*\r?\n', text):
                return line
            row = re.match(LIST_ROW, text)
            if row:
                masked = row[1] + '[owner]' + row[2] + '[group]' + text[row.end():]
                return masked.encode('utf-8', 'surrogateescape')
        self.kind = 'raw'
        return line

    def feed(self, data, *, eof=False):
        if self.kind == 'raw':
            return data
        if self.kind in ('private', 'network'):
            # One notice per result, regardless of how the pipe divides it.
            notice = b''
            if data:
                if not self.hidden:
                    notice = b'[redacted]' if self.kind == 'private' else b'[local network]'
                    self.hidden = True
                self.last_bytes = (self.last_bytes + data[-2:])[-2:]
            if eof:
                notice += self.last_bytes[len(self.last_bytes.rstrip(b'\r\n')):]
            return notice
        ready = bytearray()
        offset = 0
        # At EOF the last unterminated line needs the same JSON and metadata
        # handling as a newline-terminated one. Do not add a synthetic newline.
        tail = eof and not data and bool(self.pending) and not self.pending.endswith(b'\n')
        output = bytearray()
        while offset < len(data) or tail:
            tail = False
            end = data.find(b'\n', offset)
            stop = len(data) if end < 0 else end + 1
            piece = data[offset:stop]
            offset = stop
            if self.file_tail:
                ready.extend(piece)
                self.file_tail = end < 0
                continue
            if self.dropping and self.depth and not self.discard_line:
                # Decide at a line boundary, even when one byte arrives at a
                # time. Never resume halfway through an oversized field.
                self.pending.extend(piece)
                if end < 0 and not eof and len(self.pending) <= self.LIMIT:
                    break
                piece, self.pending = self.pending, bytearray()
                if not self.continues(piece, 0):
                    self.depth = 0
                    self.dropping = self.string = self.escaped = False
            if self.dropping:
                self.discard_line = end < 0
                if self.depth:
                    self.scan(piece, 0)
                    if end >= 0:
                        self.string = self.escaped = False
            else:
                continuing = bool(self.depth)
                old = len(self.pending)
                self.pending.extend(piece)
                if end < 0 and not eof and len(self.pending) <= self.LIMIT:
                    break
                if self.yaml_row:
                    name = self.pending.strip().decode('utf-8', 'surrogateescape') if len(self.pending) < 512 else ''
                    paired = bool(yaml_name(name))
                    ready.extend(self.finish_yaml(mask=paired))
                    if paired:
                        ready.extend(self.pending)
                        output.extend(self.render(ready))
                        self.git.pop('named', None)  # already consumed by the preceding row
                        self.pending.clear()
                        ready.clear()
                        continue
                if self.files and len(self.pending) > self.LIMIT:
                    ready.extend(self.pending)
                    self.pending.clear()
                    self.file_tail = end < 0
                    continue
                if self.kind in ('leading-pwd', 'pwd-listing', 'leading-listing', 'show'):
                    prefix = self.prefix(self.pending)
                    if prefix is not None:
                        ready.extend(prefix)
                        self.pending.clear()
                        if self.kind == 'raw':
                            return bytes(output + ready) + data[offset:]
                        continue
                if self.intro is not None:
                    expected, self.intro = self.intro, None
                    if self.pending == expected:
                        intro = self.render(self.pending)
                        self.pending.clear()
                        self.kind = 'raw'
                        return intro + data[offset:]
                if (self.mixed_git or self.diff) and not self.depth:
                    protected = self.git_line(self.pending)
                    if protected is not None:
                        if ready:
                            output.extend(self.render(ready))
                            ready.clear()
                        output.extend(protected)
                        self.pending.clear()
                        continue
                if self.depth:
                    # Earlier fragments of the current line were buffered.
                    start = self.pending.rfind(b'\n', 0, old) + 1
                    if not self.continues(self.pending, start):
                        line = self.pending[start:]
                        del self.pending[start:]
                        ready.extend(self.abandon())
                        continuing = False
                        self.depth = 0
                        self.string = self.escaped = False
                        self.pending = line
                    else:
                        self.scan(self.pending, start)
                if not continuing and not self.files and (b'{' in self.pending or b'[' in self.pending) and self.kind not in (
                        'history', 'named-history', 'blame', 'paths', 'private', 'network', 'environment'):
                    start = self.record_start()
                    if start is not None:
                        self.scan(self.pending, start)
                        if self.depth:
                            self.deadline = time.monotonic() + self.MAX_WAIT
                if len(self.pending) > self.LIMIT and not self.files:
                    self.deadline = None
                    self.dropping = True
                    self.discard_line = end < 0
                    self.pending.clear()
                    ready.extend(b'[redacted: oversized output]\n')
            if (end < 0 and not eof) or self.depth > 0:
                continue
            self.deadline = None
            self.dropping = self.string = self.escaped = False
            # A Kubernetes value can precede its name. Hold at most one short
            # candidate row, not subsequent command output or file content.
            if (not self.files and b'value:' in self.pending and self.kind in RUNTIME_KINDS
                    and len(self.pending) <= 4096):
                self.yaml_row = re.fullmatch(YAML_VALUE, bytes(self.pending))
            if self.yaml_row:
                self.deadline = time.monotonic() + self.MAX_WAIT
            else:
                ready.extend(self.pending)
            self.pending.clear()
        if eof and self.yaml_row:
            ready.extend(self.finish_yaml(mask=False))
        if eof and self.depth:
            ready.extend(self.abandon())
        if output:
            output.extend(self.render(ready))
            return bytes(output)
        return self.render(ready)

    def render(self, ready):
        if not ready or self.kind in ('raw', 'leading-listing'):
            return bytes(ready)
        text = ready.decode('utf-8', 'surrogateescape')
        if not self.files:
            text = ssh_diagnostics(text)
        text = self.metadata(text)
        if not self.files:
            text = display_text(text, self.policy.environ, self.kind, self.policy.command, state=self.git)
        return text.encode('utf-8', 'surrogateescape')
