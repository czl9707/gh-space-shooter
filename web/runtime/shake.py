"""Remove the Python code that the web app can never run.

Starts from the entry points and follows every reference. A module-level name is
kept when reachable code refers to it. A method is kept when its class is kept
and reachable code uses an attribute (or a string) with its name, whatever the
object, because the type of an object is not known here. Names that are put
together at run time cannot be seen this way: see DYNAMIC_NAMES in bundle.py.

Dataclasses and named tuples normally write and compile their methods at import.
They are expanded here instead, so the browser needs no Python compiler.
"""

from __future__ import annotations

import ast
import re
import re._compiler
import re._constants
import re._parser
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Iterator

FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
SCOPES = (*FUNCTIONS, ast.Lambda)


# Special methods for pickling, copying, sharing memory and debugging displays.
UNUSED_SPECIAL_METHODS = {
    "__array_interface__",
    "__arrow_c_array__",
    "__arrow_c_schema__",
    "__copy__",
    "__deepcopy__",
    "__getnewargs__",
    "__getstate__",
    "__reduce__",
    "__reduce_ex__",
    "__repr__",
    "__setstate__",
    "__sizeof__",
}


def is_dunder(name: str) -> bool:
    return name.startswith("__") and name.endswith("__")


def parse_statements(source: str) -> list[ast.stmt]:
    return ast.parse(source).body


class Simplify(ast.NodeTransformer):
    """Drop type information and docstrings, and expand generated classes."""

    def visit_FunctionDef(self, node):
        self.generic_visit(node)
        node.returns = None
        node.type_params = []
        arguments = node.args
        for argument in [
            *arguments.posonlyargs,
            *arguments.args,
            *arguments.kwonlyargs,
            arguments.vararg,
            arguments.kwarg,
        ]:
            if argument:
                argument.annotation = None
        drop_docstring(node)
        # Signatures written only for type checkers.
        if any(ast.unparse(d).split(".")[-1] == "overload" for d in node.decorator_list):
            return None
        return node

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node):
        bases = {ast.unparse(base).split(".")[-1] for base in node.bases}
        dataclass_call = next(
            (d for d in node.decorator_list if ast.unparse(d).split("(")[0] == "dataclass"),
            None,
        )
        fields = [
            (item.target.id, item.value)
            for item in node.body
            if isinstance(item, ast.AnnAssign) and "ClassVar" not in ast.unparse(item.annotation)
        ]
        if dataclass_call or "NamedTuple" in bases:
            node.body = [item for item in node.body if not isinstance(item, ast.AnnAssign)]
        if dataclass_call:
            node.decorator_list.remove(dataclass_call)
            node.body += dataclass_methods(node, fields, "frozen=True" in ast.unparse(dataclass_call))
        if "NamedTuple" in bases:
            node.bases = [ast.Name("tuple", ast.Load())]
            node.body += named_tuple_methods(fields)
        # Type parameters, and bases that only mean something to type checkers.
        bases = [base.value if isinstance(base, ast.Subscript) else base for base in node.bases]
        node.bases = [
            ast.Name("dict", ast.Load()) if ast.unparse(base) == "TypedDict" else base
            for base in bases
            if ast.unparse(base) not in ("Generic", "Protocol")
        ]
        self.generic_visit(node)
        node.type_params = []
        drop_docstring(node)
        node.body = node.body or [ast.Pass()]
        return node

    def visit_Assign(self, node):
        self.generic_visit(node)
        call = node.value
        if isinstance(call, ast.Call) and ast.unparse(call.func).split(".")[-1] == "namedtuple":
            try:
                names = ast.literal_eval(call.args[1])
            except ValueError:
                return node  # Not a plain list of names.
            names = names.replace(",", " ").split() if isinstance(names, str) else names
            (target,) = node.targets
            tuple_class = parse_statements(f"class {target.id}(tuple):\n    pass")[0]
            tuple_class.body = named_tuple_methods([(name, None) for name in names])
            return tuple_class
        return node

    def visit_AnnAssign(self, node):
        self.generic_visit(node)
        if node.value is None:
            return None
        return ast.copy_location(ast.Assign([node.target], node.value), node)

    def visit_If(self, node):
        value = known_value(node.test)
        if value is None:
            self.generic_visit(node)
            return node
        node.body = node.body if value else node.orelse
        node.orelse = []
        if not node.body:
            return None
        node.test = ast.Constant(True)  # The compiler drops the test.
        self.generic_visit(node)
        return node

    def visit_IfExp(self, node):
        value = known_value(node.test)
        if value is not None:
            return self.visit(node.body if value else node.orelse)
        self.generic_visit(node)
        return node

    def visit_Call(self, node):
        self.generic_visit(node)
        if ast.unparse(node.func) in ("cast", "typing.cast") and len(node.args) == 2:
            return node.args[1]
        return node

    def visit_Expr(self, node):
        self.generic_visit(node)
        return None if isinstance(node.value, ast.Constant) else node

    def visit_Assert(self, node):
        return None


# Conditions with one possible outcome in the browser.
KNOWN_CONDITIONS = {
    "TYPE_CHECKING": False,
    "typing.TYPE_CHECKING": False,
    "__name__ == '__main__'": False,
    "'posix' in _names": True,
    "'nt' in _names": False,
    "hasattr(_os, 'fork')": False,
}


def known_value(test: ast.expr) -> bool | None:
    """The outcome of a condition, or None if it depends on the running program."""
    text = ast.unparse(test)
    if text in KNOWN_CONDITIONS:
        return KNOWN_CONDITIONS[text]
    match test:
        case ast.Compare(left=left, ops=[op], comparators=[ast.Constant(str(other))]):
            value = {"sys.platform": "emscripten", "os.name": "posix"}.get(ast.unparse(left))
            if value and isinstance(op, (ast.Eq, ast.NotEq)):
                return (value == other) == isinstance(op, ast.Eq)
        case ast.UnaryOp(op=ast.Not(), operand=operand):
            value = known_value(operand)
            return None if value is None else not value
        case ast.BoolOp(op=op, values=values):
            decisive = isinstance(op, ast.Or)
            outcomes = [known_value(value) for value in values]
            if decisive in outcomes:
                return decisive
            if None not in outcomes:
                return not decisive
    return None


def drop_docstring(node) -> None:
    if ast.get_docstring(node, clean=False) is not None:
        node.body = node.body[1:] or [ast.Pass()]


def dataclass_methods(node, fields, frozen: bool) -> list[ast.stmt]:
    parameters, assignments = ["self"], []
    for name, value in fields:
        default = ast.unparse(value) if value else None
        if default and default.startswith("field("):
            (keyword,) = value.keywords
            assert keyword.arg == "default_factory", default
            parameters.append(f"{name}=None")
            default = f"{ast.unparse(keyword.value)}() if {name} is None else {name}"
            assignments.append((name, default))
        else:
            parameters.append(f"{name}={default}" if default else name)
            assignments.append((name, name))
    store = "object.__setattr__(self, {0!r}, {1})" if frozen else "self.{0} = {1}"
    body = "\n    ".join(store.format(*item) for item in assignments)
    values = ", ".join(f"self.{name}" for name, _ in fields)
    others = ", ".join(f"other.{name}" for name, _ in fields)
    source = (
        f"def __init__({', '.join(parameters)}):\n    {body}\n"
        "def __eq__(self, other):\n"
        "    if other.__class__ is not self.__class__:\n        return NotImplemented\n"
        f"    return ({values},) == ({others},)\n"
    )
    source += f"def __hash__(self):\n    return hash(({values},))\n" if frozen else "__hash__ = None\n"
    present = {item.name for item in node.body if isinstance(item, FUNCTIONS)}
    return [item for item in parse_statements(source) if getattr(item, "name", "") not in present]


def named_tuple_methods(fields) -> list[ast.stmt]:
    parameters = [f"{name}={ast.unparse(value)}" if value else name for name, value in fields]
    names = [name for name, _ in fields]
    source = (
        "__slots__ = ()\n"
        f"_fields = {tuple(names)!r}\n"
        f"def __new__(cls, {', '.join(parameters)}):\n"
        f"    return tuple.__new__(cls, ({', '.join(names)},))\n"
        "def _replace(self, **changes):\n"
        "    return self.__class__(**{**dict(zip(self._fields, self)), **changes})\n"
    )
    # The accessor type that collections.namedtuple uses itself.
    source += "from _collections import _tuplegetter\n"
    source += "".join(f"{name} = _tuplegetter({i}, None)\n" for i, name in enumerate(names))
    return parse_statements(source)


@dataclass
class Module:
    name: str
    is_package: bool
    tree: ast.Module
    # The statements that define each module-level name.
    scope: dict[str, list[ast.stmt]] = field(default_factory=lambda: defaultdict(list))
    always: list[ast.stmt] = field(default_factory=list)
    stars: list[str] = field(default_factory=list)


def bound_names(target: ast.expr) -> list[str] | None:
    """Names bound by an assignment target, or None if it changes an object."""
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        groups = [bound_names(item) for item in target.elts]
        return None if None in groups else [name for group in groups for name in group]
    return None


class Modules(dict[str, Module]):
    """Modules by name, parsed when first used."""

    def __init__(self, sources: dict[str, str], packages: set[str], cuts: dict[str, dict[str, str]], c_modules: dict[str, set[str]]):
        super().__init__()
        self.sources = sources
        self.packages = packages
        self.cuts = cuts
        self.c_modules = c_modules

    def __contains__(self, name: object) -> bool:
        return name in self.sources

    def get(self, name, default=None):
        return self[name] if name in self else default

    def __missing__(self, name: str) -> Module:
        tree = Simplify().visit(ast.parse(self.sources[name]))
        if ast.get_docstring(tree, clean=False) is not None:
            tree.body = tree.body[1:]
        for node in ast.walk(tree):
            if getattr(node, "body", None) == [] and node is not tree:
                node.body = [ast.Pass()]
        resolve_c_modules(tree, self.c_modules)
        CompilePatterns().apply(tree)
        if name in self.cuts:
            cut(tree, name, self.cuts[name])
        module = self[name] = Module(name, name in self.packages, split_imports(tree))
        index(module, module.tree.body)
        return module


def subject(item: ast.stmt) -> str | None:
    """The name that a statement such as ``del X`` or ``X.register(Y)`` is about.

    It matters only if the name itself is kept.
    """
    match item:
        case ast.Delete(targets=[ast.Name(id=name)]):
            return name
        case ast.Expr(value=ast.Call(func=ast.Attribute(value=ast.Name(id=name), attr="register"))):
            return name
    return None


def index(module: Module, body: list[ast.stmt]) -> None:
    for item in body:
        if isinstance(item, (*FUNCTIONS, ast.ClassDef)):
            module.scope[item.name].append(item)
        elif isinstance(item, (ast.Import, ast.ImportFrom)):
            (alias,) = item.names
            if alias.name == "*":
                module.stars.append(absolute_name(module, item))
                module.always.append(item)
            elif item_module(item) != "__future__":
                module.scope[(alias.asname or alias.name).split(".")[0]].append(item)
        elif isinstance(item, ast.Assign):
            groups = [bound_names(target) for target in item.targets]
            if None in groups:
                module.always.append(item)
            for name in (name for group in groups for name in group or []):
                module.scope[name].append(item)
        elif isinstance(item, ast.AugAssign) and isinstance(item.target, ast.Name):
            module.scope[item.target.id].append(item)
        elif name := subject(item):
            module.scope[name].append(item)
        elif isinstance(item, (ast.If, ast.Try)):
            module.always.append(item)
            for block in blocks(item):
                index(module, block)
        else:
            module.always.append(item)


class CompilePatterns(ast.NodeTransformer):
    """Compile the regular expressions now, so the browser needs no ``re`` module.

    ``re.sub("a+", x, y)`` becomes ``_pattern_0.sub(x, y)``.
    """

    def __init__(self):
        self.patterns: list[ast.stmt] = []

    def visit_Call(self, node):
        self.generic_visit(node)
        function = ast.unparse(node.func)
        if not (function.startswith("re.") and node.args):
            return node
        pattern = node.args[0]
        if not (isinstance(pattern, ast.Constant) and function[3:] in dir(re.Pattern) + ["compile"]):
            return node  # Fails in the browser unless it is cut.
        assert not any(keyword.arg == "flags" for keyword in node.keywords)
        name = f"_pattern_{len(self.patterns)}"
        code = compile_pattern(pattern.value)
        self.patterns += parse_statements(f"{name} = _sre_compile({code})")
        if function == "re.compile":
            return ast.Name(name, ast.Load())
        return ast.Call(
            ast.Attribute(ast.Name(name, ast.Load()), function[3:], ast.Load()),
            node.args[1:],
            node.keywords,
        )

    def apply(self, tree: ast.Module) -> None:
        self.visit(tree)
        if self.patterns:
            imports = parse_statements("from _sre import compile as _sre_compile")
            start = next(
                (i for i, item in enumerate(tree.body) if ast.unparse(item) == "import re"), 0
            )
            tree.body[start:start] = imports + self.patterns


def compile_pattern(pattern: str | bytes) -> str:
    """The arguments that rebuild a pattern, as source text for a 32-bit runtime."""
    for module in (re._constants, re._parser, re._compiler):
        module.MAXREPEAT = 2**31 - 1
    parsed = re._parser.parse(pattern, 0)
    code = [int(item) for item in re._compiler._code(parsed, 0)]
    names = parsed.state.groupdict
    index = [None] * parsed.state.groups
    for name, number in names.items():
        index[number] = name
    flags = int(parsed.state.flags)
    return f"{pattern!r}, {flags}, {code}, {parsed.state.groups - 1}, {names}, {tuple(index)}"


def cut(tree: ast.Module, module: str, cuts: dict[str, str]) -> None:
    """Delete functions and classes, or replace the body of a function.

    ``cuts`` maps a qualified name, or ``Class.*`` for all methods, to the new
    body. Code that did use a deleted name stops with an error that names it.
    """
    unused = set(cuts)

    def visit(node: ast.AST, prefix: str) -> None:
        kept = []
        for item in node.body:
            if isinstance(item, (*FUNCTIONS, ast.ClassDef)):
                name = prefix + item.name
                key = name if name in cuts else f"{prefix}*"
                if key in cuts:
                    unused.discard(key)
                    if not cuts[key]:
                        continue
                    item.body = parse_statements(cuts[key])
                elif isinstance(item, ast.ClassDef):
                    visit(item, f"{name}.")
            kept.append(item)
        node.body = kept if kept or not prefix else [ast.Pass()]

    visit(tree, "")
    if unused:
        raise SystemExit(f"{module}: nothing to cut named {', '.join(sorted(unused))}")


def resolve_c_modules(tree: ast.Module, c_modules: dict[str, set[str]]) -> None:
    """Settle ``try: from _c_module import x`` / ``except ImportError``.

    The outcome is known, so only the C version or only the Python version stays.
    """

    def outcome(item: ast.Try) -> bool | None:
        """Whether the imports work, or None if this is another kind of block."""
        catches = [ast.unparse(handler.type or ast.Constant(None)) for handler in item.handlers]
        if item.finalbody or not all("ImportError" in text for text in catches):
            return None
        for node in item.body:
            if isinstance(node, ast.Import):
                if not all(is_available(alias.name) for alias in node.names):
                    return False if all(alias.name in ABSENT for alias in node.names) else None
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                if node.module in ABSENT:
                    return False
                if node.module not in c_modules:
                    return None
                present = c_modules[node.module]
                if any(alias.name != "*" and alias.name not in present for alias in node.names):
                    return False
            else:
                return None
        return True

    def is_available(name: str) -> bool:
        return name in c_modules

    def settle(body: list[ast.stmt]) -> list[ast.stmt]:
        settled = []
        for item in body:
            if isinstance(item, ast.Try) and (works := outcome(item)) is not None:
                settled += settle(item.body + item.orelse if works else item.handlers[0].body)
            else:
                settled.append(item)
        return [item for item in settled if not isinstance(item, ast.Pass)]

    tree.body = settle(tree.body)
    for node in ast.walk(tree):
        if node is not tree and isinstance(getattr(node, "body", None), list):
            node.body = settle(node.body) or [ast.Pass()]

    # A definition is dead if a C version replaces it before anything uses it.
    used_since: set[str] = set()
    replaced: set[str] = set()
    kept = []
    for item in reversed(tree.body):
        if isinstance(item, (*FUNCTIONS, ast.ClassDef)):
            if item.name in replaced and item.name not in used_since:
                continue
        elif isinstance(item, ast.ImportFrom) and item.module in c_modules:
            for alias in item.names:
                names = c_modules[item.module] if alias.name == "*" else {alias.asname or alias.name}
                replaced |= names
                used_since -= names
        used_since |= names_used_at_import(item)
        kept.append(item)
    tree.body = kept[::-1]


# Modules that exist elsewhere but not in this runtime.
ABSENT = {"_sha2", "threading", "nt", "_winapi"}


def names_used_at_import(item: ast.stmt) -> set[str]:
    """Names that a module-level statement reads while the module loads."""
    names = set()
    stack: list[ast.AST] = [item]
    while stack:
        node = stack.pop()
        if isinstance(node, ast.Name):
            names.add(node.id)
        if isinstance(node, SCOPES):
            stack += [*node.args.defaults, *(d for d in node.args.kw_defaults if d)]
            stack += getattr(node, "decorator_list", [])
        else:
            stack += ast.iter_child_nodes(node)
    return names


def absolute_name(module: Module, item: ast.ImportFrom) -> str:
    """The full name of the module that an import statement names."""
    if not item.level:
        return item.module or ""
    parts = module.name.split(".")
    parts = parts[: len(parts) - item.level + module.is_package]
    return ".".join([*parts, *([item.module] if item.module else [])])


# Modules that others register under a second name.
MODULE_ALIASES = {"collections.abc": "_collections_abc", "os.path": "posixpath"}


class Shaker:
    """
    Args:
        sources: Python source by module name
        packages: names of the modules that are packages
        cuts: new bodies for functions known not to run, by module and qualified name
        c_modules: names defined by each module built into the interpreter
    """

    def __init__(self, sources, packages, cuts, c_modules):
        self.modules = Modules(sources, packages, cuts, c_modules)
        self.live: set[int] = set()  # ids of the kept statements
        self.live_modules: set[str] = set()
        self.reasons: dict[str, str] = {}  # what first needed each module
        self.current = "start"
        self.attributes: set[str] = set()
        # Methods waiting for someone to use their name.
        self.waiting: dict[str, list] = defaultdict(list)
        self.queue: list = []
        self.missing: set[str] = set()  # imports of modules that are not in sources

    # Finding what is reachable

    def run(self, roots: list[tuple[str, str]], attributes: set[str]) -> None:
        for name in attributes:
            self.use_attribute(name)
        for module, name in roots:
            self.use_module(module)
            if name:
                self.use_name(self.modules[module], name)
        while self.queue:
            node, module, local = self.queue.pop()
            self.current = f"{module.name}.{getattr(node, 'name', '')}:{getattr(node, 'lineno', '')}"
            self._visit(node, module, local)

    def use_module(self, name: str) -> None:
        name = MODULE_ALIASES.get(name, name)
        parent = name.rpartition(".")[0]
        if parent:
            self.use_module(parent)
        if name in self.live_modules:
            return
        module = self.modules.get(name)
        if module is None:
            self.missing.add(name)
            self.reasons.setdefault(name, self.current)
            return
        self.live_modules.add(name)
        self.reasons[name] = self.current
        for item in module.always:
            self._keep(item, module)

    def use_name(self, module: Module, name: str) -> None:
        self.use_module(module.name)
        for item in module.scope.get(name, []):
            self._keep(item, module)
        if name not in module.scope:
            for star in module.stars:
                if star in self.modules:
                    self.use_name(self.modules[star], name)

    def use_attribute(self, name: str) -> None:
        if name in self.attributes:
            return
        self.attributes.add(name)
        for item, module in self.waiting.pop(name, []):
            self._keep(item, module)

    def _keep(self, item: ast.stmt, module: Module) -> None:
        if id(item) not in self.live:
            self.live.add(id(item))
            self.queue.append((item, module, {}))

    def _visit(self, node: ast.AST, module: Module, local: dict[str, str | None]) -> None:
        """Follow the references in ``node``. ``local`` maps the names of the
        enclosing functions to the module they stand for, or to None."""
        if isinstance(node, (ast.If, ast.Try)) and node in module.always:
            # Statements in the branches are kept or dropped one by one.
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.ExceptHandler):
                    if child.type:
                        self._visit(child.type, module, local)
                elif isinstance(child, ast.expr):
                    self._visit(child, module, local)
            return
        if isinstance(node, ast.ClassDef):
            self._visit_class(node, module, local)
            return
        if isinstance(node, SCOPES):
            self._visit_function(node, module, local)
            return
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            self._visit_import(node, module)
            return
        if isinstance(node, ast.Name):
            if node.id not in local:
                self.use_name(module, node.id)
        elif isinstance(node, ast.Global):
            for name in node.names:
                self.use_name(module, name)
        elif isinstance(node, ast.Attribute):
            target = self._module_of(node.value, module, local)
            if target is None:
                self.use_attribute(node.attr)
            elif target in self.modules:
                self.use_name(self.modules[target], node.attr)
                if f"{target}.{node.attr}" in self.modules:
                    self.use_module(f"{target}.{node.attr}")
                self.use_module(target)
            else:
                self.use_attribute(node.attr)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value.isidentifier():
                self.use_attribute(node.value)
        elif isinstance(node, ast.keyword) and node.arg:
            self.use_attribute(node.arg)
        elif isinstance(node, ast.MatchClass):
            for name in node.kwd_attrs:
                self.use_attribute(name)
        for child in ast.iter_child_nodes(node):
            self._visit(child, module, local)

    def _module_of(self, node: ast.expr, module: Module, local) -> str | None:
        """The module that an expression certainly stands for, if any."""
        if isinstance(node, ast.Name):
            if node.id in local:
                return local[node.id]
            return self._imported_module(module, node.id)
        if isinstance(node, ast.Attribute):
            parent = self._module_of(node.value, module, local)
            if parent in self.modules:
                # Such as ``path`` in ``os``, which is really ``posixpath``.
                if target := self._imported_module(self.modules[parent], node.attr):
                    return target
            if parent and f"{parent}.{node.attr}" in self.modules:
                return f"{parent}.{node.attr}"
        return None

    def _imported_module(self, module: Module, name: str) -> str | None:
        """The module that a name at the top of ``module`` always stands for."""
        items = [item for item in module.scope.get(name, []) if not subject(item)]
        targets = {
            self._import_target(item, module)
            for item in items
            if isinstance(item, (ast.Import, ast.ImportFrom))
        }
        return targets.pop() if len(items) == len(targets) == 1 else None

    def _import_target(self, item, module: Module) -> str | None:
        (alias,) = item.names
        if isinstance(item, ast.Import):
            return alias.name if alias.asname else alias.name.split(".")[0]
        full = f"{absolute_name(module, item)}.{alias.name}"
        return full if full in self.modules else None

    def _visit_import(self, item, module: Module) -> None:
        (alias,) = item.names
        if isinstance(item, ast.Import):
            self.use_module(alias.name)
            return
        source = absolute_name(module, item)
        source = MODULE_ALIASES.get(source, source)
        self.use_module(source)
        if alias.name == "*":
            return
        if f"{source}.{alias.name}" in self.modules:
            self.use_module(f"{source}.{alias.name}")
        elif source in self.modules:
            self.use_name(self.modules[source], alias.name)
        else:
            self.use_attribute(alias.name)

    def _visit_class(self, node: ast.ClassDef, module: Module, local) -> None:
        for item in [*node.decorator_list, *node.bases, *node.keywords]:
            self._visit(item, module, local)
        for item in node.body:
            if isinstance(item, (*FUNCTIONS, ast.ClassDef)):
                if item.name in UNUSED_SPECIAL_METHODS:
                    continue
                if is_dunder(item.name) or item.name in self.attributes:
                    self._keep(item, module)
                else:
                    self.waiting[item.name].append((item, module))
            else:
                self._visit(item, module, local)
                self.live.add(id(item))
                # Such as ``size = property(_get_size)``.
                for part in ast.walk(item):
                    if isinstance(part, ast.Name):
                        self.use_attribute(part.id)

    def _visit_function(self, node, module: Module, local) -> None:
        arguments = node.args
        for item in [*arguments.defaults, *arguments.kw_defaults]:
            if item:
                self._visit(item, module, local)
        for item in getattr(node, "decorator_list", []):
            self._visit(item, module, local)
        inner = dict(local)
        for argument in ast.walk(arguments):
            if isinstance(argument, ast.arg):
                inner[argument.arg] = None
        shared: set[str] = set()
        imported: dict[str, str | None] = {}
        body = node.body if isinstance(node.body, list) else [node.body]
        for item in own_nodes(body):
            if isinstance(item, ast.Global):
                shared.update(item.names)
            elif isinstance(item, ast.Name) and isinstance(item.ctx, ast.Store):
                inner[item.id] = None
            elif isinstance(item, (*FUNCTIONS, ast.ClassDef)):
                inner[item.name] = None
            elif isinstance(item, ast.ExceptHandler) and item.name:
                inner[item.name] = None
            elif isinstance(item, (ast.Import, ast.ImportFrom)):
                (alias,) = item.names
                bound = (alias.asname or alias.name).split(".")[0]
                imported[bound] = self._import_target(item, module)
        for name in shared:
            inner.pop(name, None)
        inner.update(imported)
        for item in body:
            self._visit(item, module, inner)

    # Writing the result

    def result(self, name: str) -> ast.Module:
        """The reachable part of a module."""
        tree = self.modules[name].tree
        tree.body = self._filter(tree.body)
        return ast.fix_missing_locations(tree)

    def _filter(self, body: list[ast.stmt]) -> list[ast.stmt]:
        kept = []
        for item in body:
            if isinstance(item, ast.ImportFrom) and item.module == "__future__":
                continue
            if isinstance(item, (ast.If, ast.Try)):
                for block in blocks(item):
                    block[:] = self._filter(block)
                if not any(blocks(item)):
                    continue
                for block in blocks(item):
                    if not block and block is not item.orelse:
                        if block is not getattr(item, "finalbody", None):
                            block.append(ast.Pass())
                kept.append(item)
            elif id(item) in self.live:
                for part in ast.walk(item):
                    if isinstance(part, ast.ClassDef):
                        part.body = [
                            member
                            for member in part.body
                            if id(member) in self.live
                            or not isinstance(member, (*FUNCTIONS, ast.ClassDef))
                        ] or [ast.Pass()]
                    elif isinstance(part, FUNCTIONS) and not part.body:
                        part.body = [ast.Pass()]
                kept.append(item)
        return kept


def item_module(item) -> str:
    return getattr(item, "module", None) or ""


def blocks(item: ast.If | ast.Try) -> list[list[ast.stmt]]:
    if isinstance(item, ast.If):
        return [item.body, item.orelse]
    return [item.body, *(handler.body for handler in item.handlers), item.orelse, item.finalbody]


def own_nodes(body: list) -> Iterator[ast.AST]:
    """All nodes of a function body, without going into nested functions."""
    stack = list(body)
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, (*SCOPES, ast.ClassDef)):
            stack.extend(ast.iter_child_nodes(node))


def split_imports(tree: ast.Module) -> ast.Module:
    """Give every imported name its own statement."""

    class Split(ast.NodeTransformer):
        def visit_Import(self, node):
            return [ast.Import([alias]) for alias in node.names]

        def visit_ImportFrom(self, node):
            return [ast.ImportFrom(node.module, [alias], node.level) for alias in node.names]

    return Split().visit(tree)
