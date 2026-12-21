"""One owner for environment-only boolean flags (src/config/settings_spec.py).

The pure declarations and parsing helpers live in settings_spec so startup
modules can import them before Flask or the database exists. Consumers keep
their module constants from the shared parser, runtime readers call it again,
and system_settings re-exports the helpers it moved.
"""

import ast
import subprocess
import sys
from pathlib import Path

import pytest

from src.config import settings_spec
from src.utils import system_settings

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
SPEC = SRC / "config" / "settings_spec.py"
FLAG_NAMES = ("ENABLE_INQUIRE_MODE", "ENABLE_CHUNKING")


def _modules():
    modules = []
    for path in sorted(SRC.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        rel = path.relative_to(ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        modules.append((rel, tree))
    return modules


def _module(rel):
    for path_rel, tree in _modules():
        if path_rel == rel:
            return tree
    raise AssertionError(f"missing module {rel}")


def _literal(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _reads_spec(node, flag, method="read"):
    """True for ``settings_spec.<flag>.<method>()``."""
    if not isinstance(node, ast.Call) or node.args or node.keywords:
        return False
    func = node.func
    if not isinstance(func, ast.Attribute) or func.attr != method:
        return False
    flag_attr = func.value
    return (
        isinstance(flag_attr, ast.Attribute)
        and flag_attr.attr == flag
        and isinstance(flag_attr.value, ast.Name)
        and flag_attr.value.id == "settings_spec"
    )


@pytest.mark.parametrize("raw, expected", [
    (None, False),
    ("", False),
    ("true", True),
    ("TRUE", True),
    ("True", True),
    ("false", False),
    ("FALSE", False),
    (" true ", False),
    ("true ", False),
    ("1", False),
    ("yes", False),
])
def test_inquire_mode_flag_parsing(raw, expected):
    assert settings_spec.ENABLE_INQUIRE_MODE.default is False
    assert settings_spec.ENABLE_INQUIRE_MODE.parse(raw) is expected
    assert settings_spec.parse_env_bool(raw, False) is expected


@pytest.mark.parametrize("raw, expected", [
    (None, True),
    ("", False),
    ("true", True),
    ("TRUE", True),
    ("True", True),
    ("false", False),
    ("FALSE", False),
    (" true ", False),
    ("true ", False),
    ("0", False),
    ("1", False),
    ("yes", False),
])
def test_chunking_flag_parsing(raw, expected):
    assert settings_spec.ENABLE_CHUNKING.default is True
    assert settings_spec.ENABLE_CHUNKING.parse(raw) is expected
    assert settings_spec.parse_env_bool(raw, True) is expected


def test_flag_read_uses_the_given_environment():
    assert settings_spec.ENABLE_INQUIRE_MODE.read({}) is False
    assert settings_spec.ENABLE_INQUIRE_MODE.read({"ENABLE_INQUIRE_MODE": "true"}) is True
    assert settings_spec.ENABLE_CHUNKING.read({}) is True
    assert settings_spec.ENABLE_CHUNKING.read({"ENABLE_CHUNKING": "false"}) is False
    assert settings_spec.ENABLE_CHUNKING.read({"ENABLE_CHUNKING": ""}) is False


def test_chunking_switched_off_only_for_false():
    flag = settings_spec.ENABLE_CHUNKING
    assert flag.switched_off({}) is False
    assert flag.switched_off({"ENABLE_CHUNKING": ""}) is False
    assert flag.switched_off({"ENABLE_CHUNKING": "0"}) is False
    assert flag.switched_off({"ENABLE_CHUNKING": "true"}) is False
    assert flag.switched_off({"ENABLE_CHUNKING": "false"}) is True
    assert flag.switched_off({"ENABLE_CHUNKING": "False"}) is True


def test_env_flags_are_declared_once():
    assert set(settings_spec.ENV_FLAGS) == set(FLAG_NAMES)
    assert settings_spec.env_flag("ENABLE_INQUIRE_MODE") is settings_spec.ENABLE_INQUIRE_MODE
    assert settings_spec.env_flag("ENABLE_CHUNKING") is settings_spec.ENABLE_CHUNKING


def test_settings_spec_imports_only_the_standard_library():
    tree = ast.parse(SPEC.read_text(encoding="utf-8"), filename=str(SPEC))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported <= {"os", "re", "dataclasses", "types", "typing"}


def test_settings_spec_imports_without_flask_or_database():
    code = (
        "import sys\n"
        "import src.config.settings_spec as spec\n"
        "loaded = {'flask', 'sqlalchemy', 'src.database', 'src.models'} & set(sys.modules)\n"
        "assert not loaded, f'imported {sorted(loaded)}'\n"
        "assert spec.ENABLE_CHUNKING.read({}) is True\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], check=False, cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_no_module_reads_a_flag_environment_variable_directly():
    offenders = []
    for rel, tree in _modules():
        if rel == "src/config/settings_spec.py":
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and node.args:
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else None
                value = _literal(node.args[0])
                if name in {"get", "getenv", "setdefault", "pop"} and value in FLAG_NAMES:
                    offenders.append(f"{rel}:{node.lineno} reads {value!r}")
            elif isinstance(node, ast.Subscript):
                value = _literal(node.slice)
                if value in FLAG_NAMES:
                    offenders.append(f"{rel}:{node.lineno} indexes {value!r}")
    assert not offenders, (
        "Read the flag through src/config/settings_spec.py:\n" + "\n".join(offenders))


def test_module_flag_constants_come_from_the_shared_parser():
    expected = {
        "src/config/app_config.py": {"ENABLE_CHUNKING": "ENABLE_CHUNKING"},
        "src/api/system.py": {"ENABLE_CHUNKING": "ENABLE_CHUNKING"},
        "src/api/recordings.py": {"ENABLE_INQUIRE_MODE": "ENABLE_INQUIRE_MODE"},
        "src/api/inquire.py": {"ENABLE_INQUIRE_MODE": "ENABLE_INQUIRE_MODE"},
        "src/api/admin.py": {"ENABLE_INQUIRE_MODE": "ENABLE_INQUIRE_MODE"},
        "src/app.py": {"ENABLE_INQUIRE_MODE": "ENABLE_INQUIRE_MODE"},
        "src/tasks/processing.py": {"ENABLE_INQUIRE_MODE": "ENABLE_INQUIRE_MODE"},
        "src/init_db.py": {"ENABLE_INQUIRE_MODE": "ENABLE_INQUIRE_MODE"},
    }
    for rel, constants in expected.items():
        tree = _module(rel)
        assignments = {}
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        assignments[target.id] = node.value
        for name, flag in constants.items():
            assert name in assignments, f"{rel} lost {name}"
            assert _reads_spec(assignments[name], flag), (
                f"{rel}:{name} must be settings_spec.{flag}.read()")
    recordings = _module("src/api/recordings.py")
    assigned = {
        target.id
        for node in recordings.body if isinstance(node, ast.Assign)
        for target in node.targets if isinstance(target, ast.Name)
    }
    assert "ENABLE_CHUNKING" not in assigned


def test_runtime_readers_call_the_shared_parser():
    for rel, flag, method in [
        ("src/audio_chunking.py", "ENABLE_CHUNKING", "switched_off"),
        ("src/services/search_v1.py", "ENABLE_INQUIRE_MODE", "read"),
        ("src/api/api_v1.py", "ENABLE_INQUIRE_MODE", "read"),
    ]:
        tree = _module(rel)
        assert any(_reads_spec(node, flag, method) for node in ast.walk(tree)
                   if isinstance(node, ast.Call)), f"{rel} no longer reads {flag} at run time"


def test_audio_chunking_reads_enable_chunking_at_call_time(monkeypatch):
    from src.audio_chunking import get_effective_chunking_config

    for key in ("CHUNK_OVERLAP_SECONDS", "ENABLE_CHUNKING", "CHUNK_LIMIT", "CHUNK_SIZE_MB"):
        monkeypatch.delenv(key, raising=False)
    assert get_effective_chunking_config(None).enabled is True
    monkeypatch.setenv("ENABLE_CHUNKING", "false")
    cfg = get_effective_chunking_config(None)
    assert cfg.enabled is False
    assert cfg.source == "disabled"
    monkeypatch.setenv("ENABLE_CHUNKING", "TRUE")
    assert get_effective_chunking_config(None).enabled is True
    for raw in ("", " false", "0", "1", "yes", "no", "off"):
        monkeypatch.setenv("ENABLE_CHUNKING", raw)
        assert get_effective_chunking_config(None).enabled is True, repr(raw)
    monkeypatch.setenv("ENABLE_CHUNKING", "FALSE")
    cfg = get_effective_chunking_config(None)
    assert cfg.enabled is False
    assert cfg.source == "disabled"


def test_semantic_available_reads_inquire_mode_at_call_time(monkeypatch):
    from src.services import embeddings, search_v1

    monkeypatch.setattr(embeddings, "EMBEDDINGS_AVAILABLE", True)
    monkeypatch.delenv("ENABLE_INQUIRE_MODE", raising=False)
    assert search_v1.semantic_available() is False
    monkeypatch.setenv("ENABLE_INQUIRE_MODE", "TRUE")
    assert search_v1.semantic_available() is True
    monkeypatch.setenv("ENABLE_INQUIRE_MODE", " false ")
    assert search_v1.semantic_available() is False
    monkeypatch.setenv("ENABLE_INQUIRE_MODE", "")
    assert search_v1.semantic_available() is False


def test_system_settings_reexports_the_shared_helpers():
    for name in (
        "SETTINGS", "BY_KEY", "BY_ATTRIBUTE", "ENV_BACKED_SETTINGS",
        "MANAGED_ELSEWHERE", "SECRET_KEYS", "module_attributes", "get", "save",
        "explicit", "source", "setting", "is_hot", "env_value", "saved_value",
        "display_value", "exposed_values", "clean", "admin_listed", "managed_error",
        "seed_rows", "clear_seeded_values", "warn_unreadable_env",
        "attachment_extensions_for_client", "STRING", "INTEGER", "BOOLEAN",
        "FLOAT", "TYPES", "TRUE_WORDS", "FALSE_WORDS",
    ):
        assert hasattr(system_settings, name), name
    for name in (
        "HotSetting", "SettingValueError", "AttachmentExtensionList",
        "parse_bool", "parse_env", "parse_saved", "as_text",
        "interpret_attachment_extensions",
    ):
        assert getattr(system_settings, name) is getattr(settings_spec, name), name

    boolean_setting = next(
        s for s in system_settings.SETTINGS if s.type == system_settings.BOOLEAN)
    assert system_settings.parse_env(boolean_setting, "TRUE") is True
    assert system_settings.clean(boolean_setting.key, "yes") == "true"
    assert system_settings.interpret_attachment_extensions("PDF, .docx").normalized == "pdf,docx"
