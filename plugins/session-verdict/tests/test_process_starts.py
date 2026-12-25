"""Every place under src/ that starts a process, listed. A new one turns this red until it is looked at and added.

A default check starts git, by its trusted path, and the exceptions named here. The re-run's starts need --rerun."""
import ast
from collections import Counter
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parent.parent / "src"

KNOWN = {
    # a default check
    ("gitrepo.py", "_run", "subprocess.Popen"): 1,                 # git, by git_exe
    ("gitrepo.py", "_kill", "subprocess.run"): 1,                  # Windows' own taskkill, to stop a hung git
    ("attribution.py", "_run_child", "subprocess.run"): 1,         # this Python on our own compare script, -I -S
    ("weaken_native.py", "_go_minor", "subprocess.run"): 1,        # the installed go, outside the project: its version
    # only under --rerun
    ("rerun.py", "_run_started", "subprocess.Popen"): 1,
    ("rerun.py", "startup_state", "subprocess.run"): 1,
    ("winfs.py", "start_in_job", "subprocess.Popen"): 1,
}

_SUBPROCESS = {"run", "Popen", "call", "check_call", "check_output", "getoutput", "getstatusoutput"}
_OS = ("system", "popen", "exec", "spawn", "posix_spawn", "startfile", "fork")
# platform asks some of these of a shell or another program
_PLATFORM = {"machine", "uname", "system", "release", "version", "platform", "processor", "architecture", "win32_ver",
             "node"}
_MODULES = {"subprocess", "os", "platform", "pty", "asyncio", "multiprocessing"}


def _starts(name: str) -> bool:
    module, _, rest = name.partition(".")
    last = rest.rpartition(".")[2]
    return ((module == "subprocess" and rest in _SUBPROCESS)
            or (module == "os" and rest.startswith(_OS))
            or (module == "platform" and rest in _PLATFORM)
            or (module == "pty" and last in ("spawn", "fork"))
            or (module == "asyncio" and last.startswith("create_subprocess"))
            or module == "multiprocessing" or last == "ProcessPoolExecutor")


def starts(source: str) -> list[tuple[str, str]]:
    """(function, name) of each use of a name that starts a process: a call, or the function passed on."""
    tree = ast.parse(source)
    names = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update({a.asname or a.name: a.name for a in node.names if a.name.partition(".")[0] in _MODULES})
        elif isinstance(node, ast.ImportFrom) and node.module and node.module.partition(".")[0] in _MODULES | {"concurrent"}:
            names.update({a.asname or a.name: f"{node.module}.{a.name}" for a in node.names})
    found = []

    def visit(node, function):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = node.name
        parts, inner = [], node
        while isinstance(inner, ast.Attribute):
            parts.append(inner.attr)
            inner = inner.value
        if isinstance(inner, ast.Name) and inner.id in names and isinstance(node, (ast.Name, ast.Attribute)):
            name = ".".join([names[inner.id], *reversed(parts)])
            if _starts(name):
                found.append((function, name))
            return
        if isinstance(node, (ast.arg, ast.AnnAssign)):  # a type such as subprocess.Popen starts nothing
            if getattr(node, "value", None) is not None:
                visit(node.value, function)
            return
        for field, child in ast.iter_fields(node):
            if field == "returns":
                continue
            for item in child if isinstance(child, list) else [child]:
                if isinstance(item, ast.AST):
                    visit(item, function)

    visit(tree, "")
    return found


def test_every_process_start_under_src_is_listed():
    found = Counter((path.name, function, name) for path in SRC.rglob("*.py")
                    for function, name in starts(path.read_text(encoding="utf-8")))
    assert dict(found) == KNOWN


@pytest.mark.parametrize("source", [
    "import subprocess\ndef f():\n    subprocess.run(['x'])",
    "import subprocess as sp\nsp.check_output('x')",
    "from subprocess import Popen as P\nP(['x'])",
    "import subprocess\ngo = subprocess.run",
    "import os\nos.system('x')",
    "import os\nos.execvp('x', [])",
    "import platform\nplatform.machine()",
    "import asyncio\nasyncio.create_subprocess_exec('x')",
    "from concurrent.futures import ProcessPoolExecutor\nProcessPoolExecutor()",
])
def test_a_start_is_seen(source):
    assert len(starts(source)) == 1


def test_what_starts_nothing_is_not_listed():
    assert starts("import subprocess, os\ndef f(p: subprocess.Popen) -> subprocess.CompletedProcess:\n"
                  "    os.path.join('a')\n    return subprocess.PIPE, subprocess.SubprocessError") == []
