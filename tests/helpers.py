"""Load repository scripts as modules; several have no .py suffix."""
import importlib.machinery
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent


def require_private_fixture():
    """Only the outer test runner can seed protected files for sandbox tests."""
    if sys.platform == 'darwin':
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / '.env.example').touch()
            try:
                (root / '.env').touch(exist_ok=False)
            except PermissionError:
                raise unittest.SkipTest('当前环境禁止创建 .env 测试样本，请在普通 Mac 终端运行此项。')


def load(relative, name):
    loader = importlib.machinery.SourceFileLoader(name, str(ROOT / relative))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class Exec(Exception):
    """Raised by patched os.exec* so tests can inspect the final argv."""
