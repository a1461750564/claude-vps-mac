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
                raise SystemExit('mac-run: 嵌套 shell 请使用相对路径或 "$MAC_PROJECT_DIR"，未执行命令。')


def map_paths(command, mount, project):
    """Quote a literal mount prefix for the Bash context where it occurs."""
    if mount not in command:
        return command
    prefix = re.compile(r'''(?<![^\s=;|&<>()'":])''' + re.escape(mount) + r'''(?=$|[/\s;|&<>()'":])''')
    if not prefix.search(command):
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
            raise SystemExit('mac-run: 复杂 Bash 语法中的挂载路径无法安全替换，请使用相对路径或 "$MAC_PROJECT_DIR"。')
        elif char in ("'", '"') and quote in ('', char):
            quote = '' if quote else char
        elif char == '/' and prefix.match(command, index):
            result.extend((command[start:index], paths[quote]))
            index += len(mount)
            start = index
            continue
        index += 1
    if quote:
        raise SystemExit('mac-run: 命令中的引号未闭合，未替换挂载路径。')
    return ''.join(result) + command[start:]


def plan(project, mount, cwd, command):
    """Return the Mac directory and command for a Bash call made from cwd."""
    rel = os.path.relpath(cwd, mount)
    if rel == '..' or rel.startswith('../'):
        raise SystemExit('mac-run: 当前目录不在 Mac 项目挂载内，命令未执行（没有回落到 VPS）。'
                         '先 cd 回项目目录；确需在 VPS 本地执行时在命令末尾加 #vps。')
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
        raise SystemExit('mac-run: 当前不是 Mac 项目会话，命令未执行。')
    target, command = plan(project, mount, os.getcwd(), sys.argv[1])
    os.execv('/usr/local/bin/mac-project', ['/usr/local/bin/mac-project', 'exec', target, command])


if __name__ == '__main__':
    main()
