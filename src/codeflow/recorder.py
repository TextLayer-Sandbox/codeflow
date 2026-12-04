"""Call recording for one scenario, driven by `sys.setprofile` on a single thread."""

import dis
import hashlib
import inspect
import os
import sys
from collections import Counter
from enum import Enum
from pathlib import Path
from types import BuiltinFunctionType, CodeType, FrameType, FunctionType, MethodType
from typing import Any

_ENVIRONMENT_DIRECTORY_NAMES = frozenset(
    {".venv", "venv", ".env", ".tox", ".nox", "site-packages", "dist-packages", "__pypackages__"}
)
_TEST_DIRECTORY_NAMES = frozenset({"tests", "test"})
_COMPREHENSION_NAMES = frozenset({"<listcomp>", "<setcomp>", "<dictcomp>", "<genexpr>"})
_RESUMABLE_FLAGS = (
    inspect.CO_GENERATOR | inspect.CO_COROUTINE | inspect.CO_ITERABLE_COROUTINE | inspect.CO_ASYNC_GENERATOR
)
_IMPORT_MACHINERY_FILE_PREFIX = "<frozen importlib"
_PYTEST_PACKAGE_NAMES = ("_pytest", "pytest", "pluggy")
_GENERATED_FILE_PREFIX = "<"


class SourceRoots:
    """Decides whether a file counts as repo code: under a root and not in an excluded directory."""

    def __init__(self, roots: list[Path], excluded_directory_names: frozenset[str]) -> None:
        self._roots = [root.resolve() for root in roots]
        self._excluded_directory_names = excluded_directory_names
        self._cache: dict[str, bool] = {}

    @classmethod
    def resolve(cls, rootdir: Path, explicit_roots: list[str]) -> "SourceRoots":
        """Pick source roots: the explicit ones, else `<rootdir>/src`, else rootdir without test folders."""
        if explicit_roots:
            return cls([rootdir / root for root in explicit_roots], _ENVIRONMENT_DIRECTORY_NAMES)
        if (rootdir / "src").is_dir():
            return cls([rootdir / "src"], _ENVIRONMENT_DIRECTORY_NAMES)
        return cls([rootdir], _ENVIRONMENT_DIRECTORY_NAMES | _TEST_DIRECTORY_NAMES)

    def contains(self, filename: str) -> bool:
        cached = self._cache.get(filename)
        if cached is None:
            cached = self._cache[filename] = self._compute(filename)
        return cached

    def _compute(self, filename: str) -> bool:
        resolved = Path(os.path.realpath(filename))
        for root in self._roots:
            if resolved.is_relative_to(root):
                relative_parts = resolved.relative_to(root).parts[:-1]
                return not self._excluded_directory_names.intersection(relative_parts)
        return False


class _Context(Enum):
    """What calls made from a stack level are attributed to."""

    REPO = "repo"
    LIBRARY = "library"
    SUPPRESSED = "suppressed"


class _Level:
    """One entry of the call stack: the frame (None for C calls), its context and its graph node."""

    __slots__ = ("frame", "context", "node")

    def __init__(self, frame: FrameType | None, context: _Context, node: str | None) -> None:
        self.frame = frame
        self.context = context
        self.node = node


def node_name(frame: FrameType) -> str:
    """The node name `module:qualname` of a frame, with a `[target module:target qualname]` suffix for some nested functions.

    A function defined inside another function (qualname contains `.<locals>.`)
    whose free variables hold exactly one function, bound method or builtin
    function is named after that target as well, so wrappers made by different
    decorator applications get different nodes. With zero or several such free
    variables the plain name is kept.
    """
    name = f"{frame.f_globals.get('__name__', '?')}:{frame.f_code.co_qualname}"
    target = _closure_target(frame)
    if target is None:
        return name
    return f"{name}[{target}]"


def _closure_target(frame: FrameType) -> str | None:
    """`module:qualname` of the only function held in a nested function's free variables, else None."""
    code = frame.f_code
    if ".<locals>." not in code.co_qualname or not code.co_freevars:
        return None
    local_values = frame.f_locals
    targets = []
    for variable_name in code.co_freevars:
        value = local_values.get(variable_name)
        if isinstance(value, MethodType):
            value = value.__func__
        if isinstance(value, (FunctionType, BuiltinFunctionType)):
            targets.append(value)
    if len(targets) != 1:
        return None
    target = targets[0]
    module = getattr(target, "__module__", None) or "builtins"
    return f"{module}:{target.__qualname__}"


def _stable_repr(value: Any) -> str:
    """A repr of a code constant that is identical across runs and covers nested code objects."""
    if isinstance(value, CodeType):
        return _code_payload(value)
    if isinstance(value, (tuple, list)):
        return f"{type(value).__name__}({','.join(_stable_repr(item) for item in value)})"
    if isinstance(value, (set, frozenset)):
        return f"{type(value).__name__}({','.join(sorted(_stable_repr(item) for item in value))})"
    return repr(value)


def _code_payload(code: CodeType) -> str:
    return "|".join(
        [
            code.co_code.hex(),
            _stable_repr(code.co_consts),
            _stable_repr(code.co_names),
            _stable_repr(code.co_varnames),
        ]
    )


def code_fingerprint(code: CodeType) -> str:
    """sha256 over a code object's bytecode, constants, names and variable names."""
    return hashlib.sha256(_code_payload(code).encode()).hexdigest()


def _is_pytest_module(module_name: Any) -> bool:
    """Whether a module name is one of pytest's own packages or a submodule of one."""
    if not isinstance(module_name, str):
        return False
    return any(module_name == package or module_name.startswith(f"{package}.") for package in _PYTEST_PACKAGE_NAMES)


class CallRecorder:
    """Profile callback that records the calls observed under one scenario's test function.

    Recording starts when the test function's code is first called. Repo code
    gets full edges; library functions are recorded one level deep, plus calls
    they make back into repo code. Comprehension frames are folded into their
    enclosing function, and C calls from `builtins` or with no module are
    transparent. Module and class bodies, the import machinery and code from
    pytest's own packages (`_pytest`, `pytest`, `pluggy`) are not recorded,
    nor is anything called beneath them. Any internal error disables recording and is kept in `error`.

    A nested function is named `module:qualname[target module:target qualname]`
    when exactly one of its free variables holds a function (see `node_name`).

    Functions Python generates from text (code whose file name starts with `<`)
    are repo code when they are attached to a class defined in a repo module,
    or when their globals belong to a repo module. An attached one is named
    `module:ClassQualname.attribute_name` after the class it is found on, and
    gets an entry in `generated_nodes` of kind "method". An unattached one keeps
    its Python name and gets kind "generated". Every entry carries a fingerprint
    of the code object. Generated code that is neither is a library function.
    """

    def __init__(self, root_code: CodeType, source_roots: SourceRoots) -> None:
        self.edges: Counter[tuple[str, str]] = Counter()
        self.locations: dict[str, tuple[str, int | None]] = {}
        self.generated_nodes: dict[str, dict[str, Any]] = {}
        self.error: str | None = None
        self.root_seen = False
        self._root_code = root_code
        self._source_roots = source_roots
        self._levels: list[_Level] = []
        self._finished = False
        self._disabled = False
        self._first_resume_offsets: dict[CodeType, int] = {}
        self._fingerprints: dict[CodeType, str] = {}

    def __call__(self, frame: FrameType, event: str, arg: Any) -> None:
        if self._disabled:
            return
        try:
            if event == "call":
                self._on_python_call(frame)
            elif event == "c_call":
                self._on_c_call(arg)
            elif event == "return":
                self._on_python_return(frame)
            elif event in ("c_return", "c_exception"):
                self._on_c_return()
        except Exception as error:
            self._disabled = True
            self.error = f"{type(error).__name__}: {error}"
            sys.setprofile(None)

    def _on_python_call(self, frame: FrameType) -> None:
        code = frame.f_code
        if not self._levels:
            if not self._finished and code is self._root_code:
                self.root_seen = True
                name = node_name(frame)
                self._register_location(name, code.co_filename, code.co_firstlineno)
                self._levels.append(_Level(frame, _Context.REPO, name))
            return
        caller = self._levels[-1]
        if (
            caller.context is _Context.SUPPRESSED
            or self._is_unrecorded_code(code)
            or _is_pytest_module(frame.f_globals.get("__name__"))
        ):
            self._levels.append(_Level(frame, _Context.SUPPRESSED, None))
        elif code.co_filename.startswith(_GENERATED_FILE_PREFIX):
            self._enter_generated_frame(frame, caller)
        elif self._source_roots.contains(code.co_filename):
            self._enter_repo_frame(frame, caller)
        else:
            self._enter_library_frame(frame, caller)

    def _enter_repo_frame(self, frame: FrameType, caller: _Level) -> None:
        code = frame.f_code
        if code.co_name in _COMPREHENSION_NAMES:
            enclosing = self._enclosing_function_name(frame)
            if enclosing is not None:
                enclosing = self._active_node_for(enclosing)
            if enclosing is None:
                self._levels.append(_Level(frame, _Context.SUPPRESSED, None))
                return
            self._register_location(enclosing, code.co_filename, None)
            self._levels.append(_Level(frame, _Context.REPO, enclosing))
            return
        name = node_name(frame)
        self._register_location(name, code.co_filename, code.co_firstlineno)
        if self._starts_new_call(frame):
            self.edges[(caller.node, name)] += 1
        self._levels.append(_Level(frame, _Context.REPO, name))

    def _enter_generated_frame(self, frame: FrameType, caller: _Level) -> None:
        code = frame.f_code
        attachment = self._find_attached_class(frame)
        if attachment is not None:
            owner, attribute_name, class_file = attachment
            parent = f"{owner.__module__}:{owner.__qualname__}"
            name = f"{parent}.{attribute_name}"
            node = {"kind": "method", "parent": parent, "class_file": class_file}
        elif self._globals_belong_to_repo(frame):
            name = node_name(frame)
            node = {"kind": "generated", "parent": frame.f_globals.get("__name__", "?"), "class_file": None}
        else:
            self._enter_library_frame(frame, caller)
            return
        if name not in self.generated_nodes:
            fingerprint = self._fingerprints.get(code)
            if fingerprint is None:
                fingerprint = self._fingerprints[code] = code_fingerprint(code)
            self.generated_nodes[name] = {**node, "fingerprint": fingerprint}
        if self._starts_new_call(frame):
            self.edges[(caller.node, name)] += 1
        self._levels.append(_Level(frame, _Context.REPO, name))

    def _globals_belong_to_repo(self, frame: FrameType) -> bool:
        module_file = frame.f_globals.get("__file__")
        return isinstance(module_file, str) and self._source_roots.contains(module_file)

    def _find_attached_class(self, frame: FrameType) -> tuple[type, str, str] | None:
        """The repo class whose dict holds the frame's function, found through the frame's first argument.

        Returns the class, the attribute name the function is stored under and
        the class's source file, or None when no repo class holds it.
        """
        code = frame.f_code
        if code.co_argcount == 0:
            return None
        first_argument = frame.f_locals.get(code.co_varnames[0])
        starting_class = first_argument if isinstance(first_argument, type) else type(first_argument)
        for candidate in starting_class.__mro__:
            for attribute_name, value in vars(candidate).items():
                function = getattr(value, "__func__", value)
                if getattr(function, "__code__", None) is not code:
                    continue
                module = sys.modules.get(candidate.__module__)
                class_file = getattr(module, "__file__", None)
                if isinstance(class_file, str) and self._source_roots.contains(class_file):
                    return candidate, attribute_name, class_file
                return None
        return None

    def _enter_library_frame(self, frame: FrameType, caller: _Level) -> None:
        if caller.context is _Context.LIBRARY:
            self._levels.append(_Level(frame, _Context.LIBRARY, caller.node))
            return
        name = node_name(frame)
        if self._starts_new_call(frame):
            self.edges[(caller.node, name)] += 1
        self._levels.append(_Level(frame, _Context.LIBRARY, name))

    def _on_c_call(self, function: Any) -> None:
        if not self._levels:
            return
        caller = self._levels[-1]
        if caller.context is not _Context.REPO:
            self._levels.append(_Level(None, caller.context, caller.node))
            return
        module = getattr(function, "__module__", None)
        if module is None or module == "builtins":
            self._levels.append(_Level(None, _Context.REPO, caller.node))
            return
        if _is_pytest_module(module):
            self._levels.append(_Level(None, _Context.SUPPRESSED, None))
            return
        name = f"{module}:{getattr(function, '__qualname__', None) or function.__name__}"
        self.edges[(caller.node, name)] += 1
        self._levels.append(_Level(None, _Context.LIBRARY, name))

    def _on_python_return(self, frame: FrameType) -> None:
        for position in range(len(self._levels) - 1, -1, -1):
            if self._levels[position].frame is frame:
                del self._levels[position:]
                if not self._levels:
                    self._finished = True
                return

    def _on_c_return(self) -> None:
        if self._levels and self._levels[-1].frame is None:
            self._levels.pop()

    def _active_node_for(self, plain_name: str) -> str:
        """The node of the innermost active function with this plain name, which may carry a closure-target suffix."""
        for level in reversed(self._levels):
            if level.node is not None and (level.node == plain_name or level.node.startswith(f"{plain_name}[")):
                return level.node
        return plain_name

    def _register_location(self, name: str, file: str, first_line: int | None) -> None:
        known = self.locations.get(name)
        if known is None or (known[1] is None and first_line is not None):
            self.locations[name] = (file, first_line)

    @staticmethod
    def _is_unrecorded_code(code: CodeType) -> bool:
        is_scope_body = not code.co_flags & inspect.CO_OPTIMIZED
        return is_scope_body or code.co_filename.startswith(_IMPORT_MACHINERY_FILE_PREFIX)

    @staticmethod
    def _enclosing_function_name(frame: FrameType) -> str | None:
        qualname = frame.f_code.co_qualname
        while qualname.rsplit(".", 1)[-1] in _COMPREHENSION_NAMES:
            if ".<locals>." not in qualname:
                return None
            qualname = qualname.rsplit(".<locals>.", 1)[0]
        return f"{frame.f_globals.get('__name__', '?')}:{qualname}"

    def _starts_new_call(self, frame: FrameType) -> bool:
        """Whether this call event is a real call rather than a generator or coroutine resuming."""
        code = frame.f_code
        if not code.co_flags & _RESUMABLE_FLAGS:
            return True
        return frame.f_lasti <= self._first_resume_offset(code)

    def _first_resume_offset(self, code: CodeType) -> int:
        offset = self._first_resume_offsets.get(code)
        if offset is None:
            resume_offsets = [
                instruction.offset for instruction in dis.get_instructions(code) if instruction.opname == "RESUME"
            ]
            offset = self._first_resume_offsets[code] = resume_offsets[0] if resume_offsets else sys.maxsize
        return offset
