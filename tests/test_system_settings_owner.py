"""The hot System Settings have one owner: src/utils/system_settings.py.

A hot setting is a System Setting an administrator changes at run time that
falls back to a .env variable. Their keys, variables, defaults and parsing
were declared in some twenty places: a ``_SYSTEM_SETTING_MAP`` in each module
that read one, ``get_setting(key, os.environ.get(...))`` fallbacks with their
own defaults and boolean rules, the list of logged values in the audit log,
the seeds of init_db and the LLM runtime map. The copies drifted (an
asr_timeout_seconds that .env overrode while every other setting overrides
.env, ALLOW_REGISTRATION and the user defaults reading booleans in different
ways). This test reads every module under src/ and fails when another module
reads one of the variables, declares a setting again, keeps its own list of
hot keys or reads a hot setting from the SystemSetting table directly, and
when the consumers declared for a setting are not the modules that read it.
"""
import ast
import functools
import os

from src.utils import system_settings

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
OWNER = os.path.join("src", "utils", "system_settings.py")
SKIP_DIRS = {"migrations", "__pycache__"}

HOT_KEYS = set(system_settings.BY_KEY)
ENV_NAMES = {name for s in system_settings.SETTINGS for name in (s.env,) + s.env_aliases} - HOT_KEYS
RETIRED = {"_SYSTEM_SETTING_MAP", "apply_hot_settings", "make_module_getattr", "env_fallback",
           "env_backed_display_value", "ENV_BACKED_SETTINGS", "_env_backed", "_runtime_raw"}
# Collections of hot keys that are not declarations: the fields of
# llm_config.RuntimeSettings named by their keys.
KEY_LISTS = {(os.path.join("src", "services", "llm_config.py"), "RUNTIME_SETTINGS")}
OWNER_READS = {"get", "saved_value", "env_value", "explicit", "source"}


@functools.lru_cache(maxsize=None)
def _modules():
    """(path, tree) of every module under src/, parsed once for the tests of this file."""
    found = []
    for dirpath, dirs, files in os.walk(SRC):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            if name.endswith(".py"):
                path = os.path.join(dirpath, name)
                rel = os.path.relpath(path, ROOT)
                with open(path, encoding="utf-8") as fh:
                    found.append((rel, ast.parse(fh.read(), filename=rel)))
    return tuple(found)


def _others():
    return [(rel, tree) for rel, tree in _modules() if rel != OWNER]


def _dotted(rel):
    return rel[:-3].replace(os.sep, ".")


def _name(func):
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _str(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _attribute_calls(tree):
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call) and _name(n.func) == "module_attributes"]


def _assigned_names(tree):
    """id(collection node) -> the name it is assigned to."""
    names = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            names[id(node.value)] = node.targets[0].id
    return names


def test_no_other_module_names_a_hot_env_variable():
    """os.environ.get('ENABLE_PUBLIC_SHARING') and the like, and every map that
    pairs a key with its variable. module_attributes takes the names as the
    attributes it serves."""
    offenders = []
    for rel, tree in _others():
        allowed = {id(arg) for call in _attribute_calls(tree) for arg in call.args}
        offenders += [f"{rel}:{n.lineno} names {n.value}" for n in ast.walk(tree)
                      if _str(n) in ENV_NAMES and id(n) not in allowed]
    assert not offenders, "Read the setting through src/utils/system_settings.py:\n" + "\n".join(offenders)


def _declaration_like(node):
    """A constant other than a hot key, or a tuple of constants: what a map
    pairs with a key (a variable, a default, a type)."""
    if isinstance(node, ast.Constant):
        return _str(node) not in HOT_KEYS
    return isinstance(node, (ast.Tuple, ast.List)) and any(isinstance(e, ast.Constant) for e in node.elts)


def test_no_other_module_declares_or_lists_hot_settings():
    """A list of several hot keys (which are editable, which are sent to the
    browser, which are logged), a tuple that pairs a key with a default or a
    type, or a dict that maps a key to such values is a second declaration.
    A response that names a setting next to its value read through the owner
    is not."""
    offenders = []
    for rel, tree in _others():
        names = _assigned_names(tree)
        for node in ast.walk(tree):
            if (rel, names.get(id(node))) in KEY_LISTS:
                continue
            if isinstance(node, ast.Dict):
                pairs = [(k, v) for k, v in zip(node.keys, node.values) if k is not None]
                keys = [_str(a) for a, b in pairs for a, b in ((a, b), (b, a))
                        if _str(a) in HOT_KEYS and _declaration_like(b)]
            elif isinstance(node, (ast.Tuple, ast.List, ast.Set)):
                keys = [_str(e) for e in node.elts if _str(e) in HOT_KEYS]
                plain = [e for e in node.elts if isinstance(e, ast.Constant) and not isinstance(e.value, str)]
                if len(keys) < 2 and not plain:
                    keys = []
            else:
                continue
            if keys:
                offenders.append(f"{rel}:{node.lineno} lists {', '.join(keys)}")
    assert not offenders, "Declare hot settings in src/utils/system_settings.py only:\n" + "\n".join(offenders)


def test_no_other_module_reads_or_writes_a_hot_row_directly():
    """SystemSetting.get_setting('enable_public_sharing', ...) skips the .env
    fallback and the declared type; set_setting skips the save rules."""
    offenders = []
    for rel, tree in _others():
        for call in ast.walk(tree):
            if not isinstance(call, ast.Call):
                continue
            name = _name(call.func)
            if name in ("get_setting", "set_setting") and call.args and _str(call.args[0]) in HOT_KEYS:
                offenders.append(f"{rel}:{call.lineno} {name}({_str(call.args[0])!r})")
            if name in ("get_setting", "set_setting", "filter_by"):
                offenders += [f"{rel}:{call.lineno} {name}(key={_str(kw.value)!r})" for kw in call.keywords
                              if kw.arg == "key" and _str(kw.value) in HOT_KEYS]
    assert not offenders, "Use system_settings.get or system_settings.save:\n" + "\n".join(offenders)


def test_the_retired_helpers_do_not_come_back():
    offenders = []
    for rel, tree in _others():
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id in RETIRED:
                offenders.append(f"{rel}:{node.lineno} {node.id}")
            elif isinstance(node, ast.Attribute) and node.attr in RETIRED:
                offenders.append(f"{rel}:{node.lineno} .{node.attr}")
            elif isinstance(node, ast.alias) and node.name in RETIRED:
                offenders.append(f"{rel}:imports {node.name}")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in RETIRED:
                offenders.append(f"{rel}:{node.lineno} defines {node.name}")
    assert not offenders, "\n".join(offenders)


def _readers():
    """key -> the modules that read it: by module_attributes, by a call with
    the key as its first argument (system_settings.get('key'), a user default
    named by its key) or by a name the key is assigned to."""
    readers = {key: set() for key in HOT_KEYS}
    for rel, tree in _others():
        module = _dotted(rel)
        for call in _attribute_calls(tree):
            for arg in call.args[1:]:
                readers[system_settings.BY_ATTRIBUTE[_str(arg)].key].add(module)
        for call in ast.walk(tree):
            if isinstance(call, ast.Call) and _name(call.func) != "module_attributes":
                for arg in call.args[:1]:
                    if _str(arg) in HOT_KEYS:
                        readers[_str(arg)].add(module)
        if any(_name(c.func) == "exposed_values" for c in ast.walk(tree) if isinstance(c, ast.Call)):
            for s in system_settings.SETTINGS:
                if s.exposed:
                    readers[s.key].add(module)  # GET /api/config
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and _str(node.value) in HOT_KEYS:
                readers[_str(node.value)].add(module)  # SETTING_KEY = 'user_search_scope'
        names = _assigned_names(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Dict) and (rel, names.get(id(node))) in KEY_LISTS:
                for value in node.values:
                    if _str(value) in HOT_KEYS:
                        readers[_str(value)].add(module)
    return readers


def test_the_declared_consumers_are_the_modules_that_read_each_setting():
    readers = _readers()
    wrong = []
    for s in system_settings.SETTINGS:
        declared = set(s.consumers)
        if declared != readers[s.key]:
            wrong.append(f"{s.key}: declared {sorted(declared)}, read by {sorted(readers[s.key])}")
    assert not wrong, "Update consumers in src/utils/system_settings.py:\n" + "\n".join(wrong)


def test_every_setting_is_declared_once_and_completely():
    assert len(system_settings.SETTINGS) == len(HOT_KEYS)
    assert len({s.env for s in system_settings.SETTINGS}) == len(HOT_KEYS)
    for s in system_settings.SETTINGS:
        assert s.type in system_settings.TYPES, s.key
        assert s.description.strip(), s.key
        assert s.consumers, f"{s.key} has no consumer"
        if s.type == system_settings.BOOLEAN:
            assert isinstance(s.default, bool), s.key
        elif s.type == system_settings.INTEGER:
            assert isinstance(s.default, int) and not isinstance(s.default, bool), s.key
        elif s.type == system_settings.FLOAT:
            assert isinstance(s.default, float), s.key
        else:
            assert isinstance(s.default, str), s.key
        if s.choices:
            assert s.default in s.choices or s.default == "", s.key
        if s.choice_error:
            assert s.choices, s.key


def test_the_managed_keys_are_the_keys_of_their_own_apis():
    from src.services import asr_config, llm_config
    assert set(system_settings.MANAGED_ELSEWHERE) == {llm_config.SETTING_KEY, asr_config.SETTING_KEY}
    assert system_settings.SECRET_KEYS >= set(system_settings.MANAGED_ELSEWHERE)
