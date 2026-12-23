#!/usr/bin/env python3
"""The SDK's packages depend on each other in one direction only, and the platform's sharp edges stay where they belong.

Every module under sdk/python/*/src/theseed/ is read as source (AST, nothing is imported) and checked against the package
graph:

    core ◄── fs ◄── pack ◄── world ◄── session ◄── probe
      ▲                 ▲                 ▲  ▲
      ├── llm ──────────┼─────────────────┘  │
      ├── memory ──(fs)─┼────────────────────┘
      ├── nexus ──(pack)┤
      └── mcp ──────────┴── (pack, nexus)
    cli (the-seed) → every package

A package may import what it depends on, directly or through the packages it depends on, and nothing else; a relative
import is resolved against the module it is in, as Python resolves it, so `from ..session import x` in `core` is a
reverse import like any other. `core` does no IO at all, and only `theseed.fs` opens, reads or writes a file: nowhere
else is the builtin `open()` called, nor a path's `open(mode)`, `read_text()`, `read_bytes()`, `write_text()` or
`write_bytes()` (a root's bounded `read_bytes(rel, limit=...)` is `theseed.fs` at work). Descriptor-relative file access (`dir_fd`, `O_NOFOLLOW`, `O_DIRECTORY`, `os.open`, `fstat`) and the
operating system's own interfaces (`ctypes`, `msvcrt`, `_winapi`, `winreg`, `fcntl`: the windows backend's handles) are
`theseed.fs`'s alone, and process signals are named only by the command line's helper and the MCP stdio transport.
Each distribution's pyproject.toml declares the siblings it imports, and none outside the graph. The server
(server/seed-server, `theseed_server`) stands outside the SDK: no SDK module imports it or anything the server depends on,
and the server declares the SDK packages it imports.

    python sdk/python/tests/test_import_direction.py
"""

from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path

SDK = Path(__file__).resolve().parents[1]
SERVER = SDK.parents[1] / "server" / "seed-server"

#: The direct edges of the graph above.
GRAPH: dict[str, set[str]] = {
    "core": set(),
    "fs": {"core"},
    "pack": {"fs"},
    "world": {"pack"},
    "llm": {"core"},
    "memory": {"core", "fs"},
    "session": {"world", "llm", "memory"},
    "probe": {"session"},
    "nexus": {"core", "pack"},
    "mcp": {"core", "pack", "nexus"},
}
GRAPH["cli"] = set(GRAPH)
DISTRIBUTIONS = {name: f"theseed-{name}" for name in GRAPH if name != "cli"} | {"cli": "the-seed"}

#: Modules whose import means input or output; `core` may import none of them (nor call the builtin `open`).
IO_MODULES = {"os", "pathlib", "io", "yaml", "socket", "urllib", "http", "shutil", "tempfile", "subprocess", "sqlite3",
              "ssl", "select", "signal", "fcntl", "mmap", "glob", "fileinput"}
DESCRIPTOR_NAMES = {"O_NOFOLLOW", "O_DIRECTORY"}
#: The operating system's own interfaces: the windows backend reaches the file system through them.
SYSTEM_MODULES = {"ctypes", "msvcrt", "_winapi", "winreg", "fcntl"}
SIGNAL_MODULES = {"theseed.cli.signals", "theseed.mcp.stdio", "theseed.mcp.awake"}


def closure(package: str) -> set[str]:
    """Everything `package` depends on, directly or not."""
    seen: set[str] = set()
    pending = list(GRAPH[package])
    while pending:
        name = pending.pop()
        if name not in seen:
            seen.add(name)
            pending.extend(GRAPH[name])
    return seen


def modules() -> list[tuple[str, str, Path]]:
    """(package, dotted module name, path) for every module of every distribution."""
    found = []
    for path in sorted(SDK.glob("*/src/theseed/*/**/*.py")) + sorted(SDK.glob("*/src/theseed/*/*.py")):
        if "__pycache__" in path.parts or path in {f for _, _, f in found}:
            continue
        rel = path.relative_to(path.parents[len(path.relative_to(SDK).parts) - 3])
        parts = list(rel.with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        found.append((parts[1], ".".join(parts), path))
    return sorted(set(found))


#: What `theseed_imports` gives for a relative import that climbs above the top-level package: no package may import it.
BEYOND = "(beyond the top-level package)"


def theseed_imports(tree: ast.AST, module: str, *, package: bool = False) -> set[str]:
    """The theseed packages a module imports. A relative import is resolved against `module` as Python resolves it:
    from the package the module is in, or from the module itself when it is a package (`package`, an __init__.py);
    one that climbs above the top-level package is BEYOND."""
    here = module.split(".") if package else module.split(".")[:-1]
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                if node.level - 1 >= len(here):
                    out.add(BEYOND)
                    continue
                base = here[:len(here) - (node.level - 1)] + (node.module.split(".") if node.module else [])
            else:
                base = (node.module or "").split(".")
            target = ".".join(base)
            names = [target] + ([f"{target}.{a.name}" for a in node.names] if base == ["theseed"] else [])
        else:
            continue
        for name in names:
            parts = name.split(".")
            if parts[0] == "theseed" and len(parts) > 1:
                out.add(parts[1])
    return out


def is_package(path: Path) -> bool:
    return path.name == "__init__.py"


#: Path methods that open a file whole; a root's `read_bytes(rel, limit=...)` and `read_text(rel, limit=...)` are
#: `theseed.fs` reading below a root it holds open, told apart by their `limit`.
PATH_READS = {"read_text", "read_bytes"}
PATH_WRITES = {"write_text", "write_bytes"}
FILE_MODE_RE = re.compile(r"\A[rwxabt+U]+\Z")
#: Other calls that open, make, copy, move or remove files by path (module -> names).
FILE_MODULE_CALLS = {"codecs": {"open"},
                     "tempfile": {"TemporaryFile", "NamedTemporaryFile", "SpooledTemporaryFile", "mkstemp", "mkdtemp",
                                  "TemporaryDirectory"},
                     "shutil": {"copy", "copy2", "copyfile", "copytree", "copymode", "copystat", "move", "rmtree",
                                "make_archive", "unpack_archive", "chown"}}


def file_access_uses(tree: ast.AST) -> list[str]:
    """What only theseed.fs may do: call the builtin `open` (or `io.open`, `codecs.open`), make a file object of a
    descriptor (`os.fdopen`), make, copy, move or remove files by path (`tempfile`, `shutil`: FILE_MODULE_CALLS), call a
    path's `read_text()` or `read_bytes()` without a `limit`, its `write_text()` or `write_bytes()`, or its `open()` with
    a file mode or with no argument at all (a path opened for reading by default; `os.open` is the descriptor
    rule's)."""
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        keywords = {k.arg for k in node.keywords}
        if isinstance(func, ast.Name) and func.id == "open":
            found.append(f"open() (line {node.lineno})")
        elif isinstance(func, ast.Attribute):
            owner = func.value.id if isinstance(func.value, ast.Name) else None
            if func.attr == "open" and owner == "io":
                found.append(f"io.open() (line {node.lineno})")
            elif func.attr == "fdopen" and owner == "os":
                found.append(f"os.fdopen() (line {node.lineno})")
            elif func.attr in FILE_MODULE_CALLS.get(owner, ()):
                found.append(f"{owner}.{func.attr}() (line {node.lineno})")
            elif func.attr in PATH_READS and "limit" not in keywords:
                found.append(f".{func.attr}() without a limit (line {node.lineno})")
            elif func.attr in PATH_WRITES:
                found.append(f".{func.attr}() (line {node.lineno})")
            elif func.attr == "open" and owner != "os" and (
                    "mode" in keywords or not node.args or (isinstance(node.args[0], ast.Constant)
                                                            and isinstance(node.args[0].value, str)
                                                            and FILE_MODE_RE.match(node.args[0].value))):
                found.append(f".open() (line {node.lineno})")
    return found


def top_level_imports(tree: ast.AST) -> set[str]:
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            out.add(node.module.split(".")[0])
    return out


def descriptor_uses(tree: ast.AST) -> list[str]:
    """What only theseed.fs may use: `dir_fd=`, `O_NOFOLLOW`, `O_DIRECTORY`, `os.open(`, `fstat`."""
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg in ("dir_fd", "src_dir_fd", "dst_dir_fd"):
            found.append(f"{node.arg}= (line {node.value.lineno})")
        elif isinstance(node, ast.Attribute) and node.attr in DESCRIPTOR_NAMES | {"fstat"}:
            found.append(f"{node.attr} (line {node.lineno})")
        elif isinstance(node, ast.Name) and node.id in DESCRIPTOR_NAMES | {"fstat"}:
            found.append(f"{node.id} (line {node.lineno})")
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "open"
              and isinstance(node.func.value, ast.Name) and node.func.value.id == "os"):
            found.append(f"os.open (line {node.lineno})")
        elif isinstance(node, ast.ImportFrom) and node.module == "os":
            found.extend(f"from os import {a.name} (line {node.lineno})" for a in node.names
                         if a.name in DESCRIPTOR_NAMES | {"open", "fstat"})
    return found


def io_uses(tree: ast.AST) -> list[str]:
    """What `core` may not do: import an IO module or call the builtin `open`."""
    found = [f"import {name}" for name in sorted(top_level_imports(tree) & IO_MODULES)]
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "open":
            found.append(f"open() (line {node.lineno})")
    return found


def declared(distribution: str) -> tuple[set[str], list[str]]:
    """(sibling packages, other requirements) a distribution's pyproject.toml declares."""
    text = (SDK / distribution / "pyproject.toml").read_text(encoding="utf-8")
    block = re.search(r"^dependencies = \[(.*?)\]", text, re.S | re.M)
    requirements = re.findall(r'"([^"]+)"', block.group(1)) if block else []
    siblings, others = set(), []
    for requirement in requirements:
        name = re.split(r"[<>=!~ ;\[]", requirement, maxsplit=1)[0]
        owner = next((p for p, d in DISTRIBUTIONS.items() if d == name), None)
        if owner is not None:
            siblings.add(owner)
        else:
            others.append(name)
    return siblings, others


class ImportDirectionTests(unittest.TestCase):
    def setUp(self):
        self.modules = modules()

    def test_every_distribution_and_package_is_there(self):
        self.assertEqual({p for p, _, _ in self.modules}, set(GRAPH))
        for package, distribution in DISTRIBUTIONS.items():
            self.assertTrue((SDK / distribution / "src" / "theseed" / package / "__init__.py").is_file(), package)
            self.assertFalse((SDK / distribution / "src" / "theseed" / "__init__.py").exists(),
                             f"{distribution}: theseed/ is a namespace package (PEP 420) and has no __init__.py")
        self.assertGreater(len(self.modules), 30)

    def test_imports_follow_the_graph(self):
        problems = []
        for package, module, path in self.modules:
            allowed = closure(package) | {package}
            imports = theseed_imports(ast.parse(path.read_text(encoding="utf-8")), module, package=is_package(path))
            for imported in sorted(imports - allowed):
                problems.append(f"{module} imports theseed.{imported}: {package} does not depend on it")
        self.assertEqual(problems, [])

    def test_llm_uses_core_alone_and_memory_core_and_fs(self):
        """The design's two narrow packages: the model contracts lean on core only; memory reaches its files through fs
        (the one edge the design added for it) and nothing else."""
        self.assertEqual((GRAPH["llm"], GRAPH["memory"]), ({"core"}, {"core", "fs"}))
        used: dict[str, set[str]] = {p: set() for p in GRAPH}
        for package, module, path in self.modules:
            used[package] |= theseed_imports(ast.parse(path.read_text(encoding="utf-8")), module,
                                             package=is_package(path)) - {package}
        self.assertEqual((used["llm"], used["memory"]), ({"core"}, {"core", "fs"}))

    def test_core_does_no_io(self):
        problems = []
        for package, module, path in self.modules:
            if package == "core":
                problems += [f"{module}: {use}" for use in io_uses(ast.parse(path.read_text(encoding="utf-8")))]
        self.assertEqual(problems, [])

    def test_descriptor_relative_access_is_theseed_fs_alone(self):
        problems, inside = [], 0
        for package, module, path in self.modules:
            uses = descriptor_uses(ast.parse(path.read_text(encoding="utf-8")))
            if package == "fs":
                inside += len(uses)
            else:
                problems += [f"{module}: {use}" for use in uses]
        self.assertEqual(problems, [])
        self.assertGreater(inside, 20)                     # the check really sees them where they are

    def test_files_are_opened_read_and_written_by_theseed_fs_alone(self):
        problems, inside = [], 0
        for package, module, path in self.modules:
            uses = file_access_uses(ast.parse(path.read_text(encoding="utf-8")))
            if package == "fs":
                inside += len(uses)
            else:
                problems += [f"{module}: {use}" for use in uses]
        self.assertEqual(problems, [])
        self.assertGreater(inside, 0)                      # the check really sees them where they are

    def test_the_operating_systems_own_interfaces_are_theseed_fs_alone(self):
        users = {package for package, _, path in self.modules
                 if top_level_imports(ast.parse(path.read_text(encoding="utf-8"))) & SYSTEM_MODULES}
        self.assertEqual(users, {"fs"})

    def test_signals_are_the_command_line_helpers_and_the_mcp_transports_only(self):
        users = sorted(module for _, module, path in self.modules
                       if "signal" in top_level_imports(ast.parse(path.read_text(encoding="utf-8"))))
        self.assertEqual(users, sorted(SIGNAL_MODULES))

    def test_each_pyproject_declares_what_it_imports_and_nothing_outside_the_graph(self):
        imported: dict[str, set[str]] = {p: set() for p in GRAPH}
        for package, module, path in self.modules:
            imported[package] |= theseed_imports(ast.parse(path.read_text(encoding="utf-8")), module,
                                                 package=is_package(path)) - {package}
        for package, distribution in DISTRIBUTIONS.items():
            with self.subTest(distribution):
                siblings, others = declared(distribution)
                self.assertLessEqual(siblings, closure(package), "a dependency outside the graph")
                self.assertLessEqual(GRAPH[package], siblings, "an edge of the graph is not declared")
                self.assertLessEqual(imported[package], siblings, "an imported sibling is not declared")
                self.assertEqual(others, ["PyYAML", "markdown-it-py"] if package == "pack" else [], "stdlib, PyYAML and markdown-it-py only")

    def test_every_version_is_the_same_and_the_meta_package_pins_it(self):
        versions = {d: re.search(r'^version = "([^"]+)"', (SDK / d / "pyproject.toml").read_text(encoding="utf-8"), re.M).group(1)
                    for d in DISTRIBUTIONS.values()}
        self.assertEqual(set(versions.values()), {"0.2.0"})
        text = (SDK / "the-seed" / "pyproject.toml").read_text(encoding="utf-8")
        for distribution in DISTRIBUTIONS.values():
            if distribution != "the-seed":
                self.assertIn(f'"{distribution}==0.2.0"', text)
        for distribution in DISTRIBUTIONS.values():
            self.assertIn('requires-python = ">=3.11"', (SDK / distribution / "pyproject.toml").read_text(encoding="utf-8"))


class ServerOutsideTheSdkTests(unittest.TestCase):
    """The server may depend on the SDK; the SDK never depends on the server, nor on what the server depends on."""

    def server_requirements(self) -> list[str]:
        text = (SERVER / "pyproject.toml").read_text(encoding="utf-8")
        block = re.search(r"^dependencies = \[(.*?)\]", text, re.S | re.M)
        return [re.split(r"[<>=!~ ;\[]", r, maxsplit=1)[0] for r in re.findall(r'"([^"]+)"', block.group(1))]

    def test_no_sdk_module_imports_the_server_or_its_dependencies(self):
        others = {name.lower().replace("-", "_") for name in self.server_requirements()
                  if name not in DISTRIBUTIONS.values()}
        problems = []
        for _, module, path in modules():
            imported = {name.lower() for name in top_level_imports(ast.parse(path.read_text(encoding="utf-8")))}
            problems += [f"{module} imports {name}" for name in sorted(imported & (others | {"theseed_server"}))]
        self.assertEqual(problems, [])

    def test_the_server_declares_the_sdk_packages_it_imports(self):
        declared = {name for name in self.server_requirements() if name in DISTRIBUTIONS.values()}
        used = set()
        for path in sorted((SERVER / "src" / "theseed_server").glob("*.py")):
            module = "theseed_server" if is_package(path) else f"theseed_server.{path.stem}"
            imported = theseed_imports(ast.parse(path.read_text(encoding="utf-8")), module, package=is_package(path))
            used |= {DISTRIBUTIONS[p] for p in imported}             # its own relative imports are not theseed's
        self.assertTrue(used)
        self.assertLessEqual(used, declared)
        self.assertNotIn("the-seed", declared)                  # not the command line: the packages it serves


class TheChecksCatchWhatTheyAreForTests(unittest.TestCase):
    """Each rule above, on a source that breaks it: a check that cannot fail proves nothing."""

    def test_a_reverse_or_sideways_import_is_seen(self):
        for source, package in (("from theseed.fs import PackRoot\n", "core"), ("import theseed.session\n", "pack"),
                                ("from theseed import world\n", "llm"), ("from theseed.world import World\n", "nexus")):
            with self.subTest(source):
                imported = theseed_imports(ast.parse(source), f"theseed.{package}.x")
                self.assertTrue(imported - closure(package) - {package}, source)
        self.assertEqual(theseed_imports(ast.parse("from .loader import x\n"), "theseed.pack.y"), {"pack"})

    def test_a_relative_import_is_resolved_against_its_module(self):
        """A relative import names a package by where it is written: from `core`, `..session` is the session package,
        a reverse import the graph refuses; one that climbs above `theseed` is refused everywhere."""
        for source, module, package, expected in (
                ("from ..session import Session\n", "theseed.core.text", False, {"session"}),
                ("from .. import session\n", "theseed.core.text", False, {"session"}),
                ("from ..session.engine import Session\n", "theseed.core.text", False, {"session"}),
                ("from ..fs import PackRoot\n", "theseed.core", True, {"fs"}),        # in core/__init__.py
                ("from . import limits\n", "theseed.core", True, {"core"}),
                ("from ... import x\n", "theseed.core.text", False, {BEYOND}),
                ("from .... import x\n", "theseed.core", True, {BEYOND})):
            with self.subTest(source=source, module=module):
                imported = theseed_imports(ast.parse(source), module, package=package)
                self.assertEqual(imported, expected)
                if expected != {"core"}:
                    self.assertTrue(imported - closure("core") - {"core"}, "core may not import it")

    def test_file_access_outside_theseed_fs_is_seen(self):
        for source in ("x = open('f')\n", "with open(p, 'rb') as f: pass\n", "x = io.open('f')\n",
                       "x = Path('f').read_text()\n", "x = p.read_text(encoding='utf-8')\n", "x = p.read_bytes()\n",
                       "p.write_text('x')\n", "p.write_bytes(b'x')\n", "f = p.open('rb')\n",
                       "f = Path(x).open(mode='w')\n", "f = os.fdopen(fd, 'rb')\n",
                       "f = Path('f').open()\n", "with p.open() as f: pass\n", "f = p.open(encoding='utf-8')\n",
                       "f = p.open(newline='')\n", "f = codecs.open('f')\n", "d = tempfile.mkdtemp()\n",
                       "f = tempfile.NamedTemporaryFile()\n", "f = tempfile.TemporaryFile()\n", "shutil.rmtree(p)\n",
                       "shutil.copy(a, b)\n", "shutil.move(a, b)\n", "shutil.copytree(a, b)\n"):
            with self.subTest(source):
                self.assertTrue(file_access_uses(ast.parse(source)), source)
        for source in ("x = root.read_bytes('a/b', limit=10)\n", "x = save.read_text('a', limit=10)\n",
                       "w = wave.open(buffer, 'wb')\n", "r = opener.open(request, timeout=3)\n",
                       "root = PackRoot.open(path)\n", "x = 'open'\n", "fd = os.open('x', 0)\n",
                       "shutil.which('docker')\n", "shutil.copyfileobj(a, b)\n", "t = tempfile.gettempdir()\n"):
            with self.subTest(source):
                self.assertEqual(file_access_uses(ast.parse(source)), [], source)

    def test_io_in_core_is_seen(self):
        for source in ("import os\n", "from pathlib import Path\n", "import yaml\n", "import urllib.request\n",
                       "import http.client\n", "import socket\n", "x = open('f')\n"):
            with self.subTest(source):
                self.assertTrue(io_uses(ast.parse(source)), source)
        self.assertEqual(io_uses(ast.parse("import json\nimport re\nx = 'open'\n")), [])

    def test_a_system_interface_is_seen(self):
        for source in ("import ctypes\n", "from ctypes import wintypes\n", "import msvcrt\n", "import _winapi\n"):
            with self.subTest(source):
                self.assertTrue(top_level_imports(ast.parse(source)) & SYSTEM_MODULES, source)

    def test_descriptor_access_is_seen(self):
        for source in ("os.open('x', 0)\n", "os.stat('x', dir_fd=3)\n", "f = os.O_NOFOLLOW\n", "f = O_DIRECTORY\n",
                       "os.fstat(3)\n", "from os import open\n", "os.replace('a', 'b', src_dir_fd=3)\n"):
            with self.subTest(source):
                self.assertTrue(descriptor_uses(ast.parse(source)), source)
        self.assertEqual(descriptor_uses(ast.parse('"""O_NOFOLLOW and fstat() in prose."""\nopen("x")\n')), [])


if __name__ == "__main__":
    unittest.main()
