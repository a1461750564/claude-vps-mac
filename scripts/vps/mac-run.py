#!/usr/bin/python3
"""Run one Claude Bash command on the Mac, in the directory matching the VPS cwd.

Installed as ~/.local/bin/mac-run for the claude user; called by route-bash-hook.py.
"""
import os
import re
import shlex
import sys


def check_nested_shell(command, mount):
    """A second shell would consume the quotes protecting the path here."""
    if not re.search(r'\b(?:ba|da|z|k)?sh\b|\beval\b', command):
        return
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        words = list(lexer)
    except ValueError as error:
        raise SystemExit('mac-run: 命令引号或转义不完整，未替换挂载路径。') from error
    for i, word in enumerate(words):
        program = os.path.basename(word)
        if program not in ('sh', 'bash', 'dash', 'zsh', 'ksh', 'eval'):
            continue
        args = iter(words[i + 1:])
        for arg in args:
            if arg and set(arg) <= set('();&|'):
                break
            if program == 'eval':
                unsafe = mount in arg
            elif arg in ('-o', '+o', '-O', '+O', '--rcfile', '--init-file'):
                next(args, None)
                continue
            elif re.fullmatch(r'-[a-zA-Z]*c[a-zA-Z]*', arg):
                unsafe = mount in next(args, '')
                if not unsafe:
                    break
            elif arg.startswith('-') and arg != '--':
                continue
            else:
                break  # A script filename, not a string of commands.
            if unsafe:
                raise SystemExit('嵌套 shell 请使用项目相对路径，命令未执行。')


def commit_message_spans(command):
    """Protect only literal message arguments of an actual Git subcommand."""
    if 'commit' not in command or 'git' not in command:
        return []
    # Tokenize without unquoting the payload. Never split on punctuation in
    # quoted words, or interpret text inside a script heredoc as shell commands.
    word = re.compile(r"""(?:[^\s;&|()<>'"\\`]|'[^']*'|`(?:[^`\\]|\\.)*`|"(?:[^"\\]|\\.)*"|\\.)+""", re.S)
    note = re.compile(r"""\x22\$\(cat[ \t]+<<[ \t]*(['"])(\w+)\1[ \t]*\n""")
    fields, spans = [], []

    def collect():
        i = 0
        while i < len(fields) and re.match(r'(?:[A-Za-z_]\w*=|(?:env|command|exec|if|then|else|do|\{)$)', fields[i][0]):
            i += 1
        if i == len(fields) or os.path.basename(fields[i][0]) != 'git':
            return
        i += 1
        while i < len(fields) and fields[i][0].startswith('-'):
            i += 2 if fields[i][0] in ('-c', '-C', '--git-dir', '--work-tree', '--namespace') else 1
        if i >= len(fields) or fields[i][0] != 'commit':
            return
        message = False
        for value, left, right in fields[i+1:]:
            if not message and value == '--':
                break
            flag = re.match(r'^-[aipqsvno]*m', value)
            if not message and (value == '--message' or flag and flag.end() == len(value)):
                message = True
                continue
            if message or flag or value.startswith('--message='):
                # Executable substitutions still need their real input paths.
                if note.match(value) or not re.search(r"\$\(|\x60", re.sub(r"'[^']*'", '', value)):
                    spans.append((left, right))
                message = False

    pos = 0
    while pos < len(command):
        char = command[pos]
        if char in ' \t':
            pos += 1
        elif command.startswith('\\\n', pos):
            pos += 2
        elif command.startswith(('>&', '<&', '&>'), pos):
            # A file descriptor redirection is not a new command.
            pos += 2
        elif char in ';&|()\n':
            collect()
            fields.clear()
            pos += 1
        elif char == '#':
            pos = command.find('\n', pos)
            if pos < 0:
                break
        elif command.startswith('<<', pos):
            # Preserve mapping inside executable heredocs. A quoted cat used
            # as a message is consumed as a single argument below.
            collect()
            fields.clear()
            here = re.match(r"""<<-?\s*(['"]?)(\w+)\1""", command[pos:])
            end = here and re.search(r'(?m)^\t*' + re.escape(here[2]) + r'$', command[pos:])
            if not end:
                break
            pos += end.end()
        elif char in '<>':
            pos += 1
        else:
            start = pos
            literal = note.match(command, pos)
            if literal:
                end = command.find('\n' + literal[2] + '\n', literal.end() - 1)
                pos = end + len(literal[2]) + 2
                if end < 0 or not re.match(r'\)"(?=\s|$|[;&|])', command[pos:]):
                    break
                pos += 2
            else:
                token = word.match(command, pos)
                if not token:
                    break
                pos = token.end()
            fields.append((command[start:pos], start, pos))
    collect()
    return spans


def map_paths(command, mount, project):
    """Quote a literal mount prefix for the Bash context where it occurs."""
    if mount not in command:
        return command
    prefix = re.compile(r'''(?<![^\s=;|&<>()'":])''' + re.escape(mount) + r'''(?=$|[/\s;|&<>()'":])''')
    if not prefix.search(command):
        return command
    messages = commit_message_spans(command)
    if messages:
        result, start = [], 0
        for left, right in messages:
            result.extend((map_arguments(command[start:left], mount, project, prefix), command[left:right]))
            start = right
        return ''.join(result) + map_arguments(command[start:], mount, project, prefix)
    return map_arguments(command, mount, project, prefix)


def map_arguments(command, mount, project, prefix):
    if mount not in command:
        return command
    if re.fullmatch(r'[\w./-]+', project):
        return prefix.sub(lambda _: project, command)
    check_nested_shell(command, mount)

    # Quoting an already quoted path again changes the filename. Escape
    # according to the surrounding quotes and preserve the rest of the word.
    paths = {'': shlex.quote(project), "'": project.replace("'", "'\\''"),
             '"': re.sub(r'(["$\\`])', r'\\\1', project)}
    result, quote, start = [], '', 0
    index = 0
    while index < len(command):
        char = command[index]
        if not quote and char == '#' and (not index or command[index - 1] in ' \t\n;&|()'):
            index = command.find('\n', index)
            if index < 0:
                break
        elif quote != "'" and char == '\\':
            index += 2
            continue
        elif quote != "'" and (char == '`' or command.startswith(('$(', '${'), index)
                               or not quote and command.startswith(('<<', "$'", '$"'), index)):
            # Nested shells, expansions and here-documents have separate
            # quoting rules. Never guess where a redirected write will land.
            raise SystemExit('无法安全解析这条命令中的绝对路径，请使用项目相对路径。')
        elif char in ("'", '"') and quote in ('', char):
            quote = '' if quote else char
        elif char == '/' and prefix.match(command, index):
            result.extend((command[start:index], paths[quote]))
            index += len(mount)
            start = index
            continue
        index += 1
    if quote:
        raise SystemExit('命令中的引号未闭合，请检查路径。')
    return ''.join(result) + command[start:]


def plan(project, mount, cwd, command):
    """Return the Mac directory and command for a Bash call made from cwd."""
    rel = os.path.relpath(cwd, mount)
    if rel == '..' or rel.startswith('../'):
        raise SystemExit('当前目录在项目外，命令未执行。请先回到项目目录。')
    target = project if rel == '.' else project + '/' + rel
    # Absolute paths the model sees are mount paths; they do not exist on the Mac.
    # Both variables follow the same mapping, so "$MAC_PROJECT_DIR" works there too.
    return target, ('export MAC_PROJECT_DIR=' + shlex.quote(project)
                    + ' MAC_PROJECT_MOUNT=' + shlex.quote(project) + '\n'
                    + map_paths(command, mount, project))


def main():
    project = os.environ.get('MAC_PROJECT_DIR', '')
    mount = os.environ.get('MAC_PROJECT_MOUNT', '')
    if not project.startswith('/') or not mount.startswith('/') or len(sys.argv) != 2:
        raise SystemExit('请先打开项目，命令未执行。')
    target, command = plan(project, mount, os.getcwd(), sys.argv[1])
    # Pure dump/search commands get the same file policy as native Grep.
    # Do not impose it on a build, an interpreter, or a mixed shell script.
    read = re.match(r'^\s*(?:/[\w./-]*/)?(?:rg|grep|cat|head|tail|bat|less|more|sed|awk|jq)(?:\s|$)', sys.argv[1])
    action = 'search' if read and not re.search(r'[;&|()\n]+', sys.argv[1]) else 'exec'
    os.execv('/usr/local/bin/mac-project', ['/usr/local/bin/mac-project', action, target, command])


if __name__ == '__main__':
    main()
