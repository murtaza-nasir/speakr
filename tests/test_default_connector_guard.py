"""No code outside the connector registry and asr_config asks for the
environment connector (#809).

The connector of a recording without a chosen model is the default model
saved in System settings, else the environment, else none:
asr_config.resolve_default() and default_connector(). A caller that asks the
registry for its active connector reads the environment alone. It then
ignores a saved default, and it raises on an instance that is configured in
System settings only. This test fails when such a call is added.
"""

import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE = os.path.join(ROOT, 'src')

CALLS = re.compile(r'\b(get_active_connector|get_active_connector_name|initialize_from_env)\(')

# The two modules that own the environment connector.
OWNERS = {
    'src/services/transcription/registry.py',
    'src/services/asr_config.py',
}

# Every other call, by file: {function name: number of calls}. The start of
# the app builds the environment connector once and logs its name.
ALLOWED = {
    'src/config/app_config.py': {'initialize_from_env': 1, 'get_active_connector_name': 1},
}


def _calls():
    found = {}
    for folder, _, names in os.walk(SOURCE):
        for name in names:
            if not name.endswith('.py'):
                continue
            path = os.path.join(folder, name)
            relative = os.path.relpath(path, ROOT).replace(os.sep, '/')
            if relative in OWNERS:
                continue
            with open(path, encoding='utf-8') as handle:
                for number, line in enumerate(handle, 1):
                    for match in CALLS.finditer(line):
                        found.setdefault(relative, []).append((number, match.group(1)))
    return found


def test_only_the_registry_and_asr_config_ask_for_the_environment_connector():
    unexpected = []
    for relative, calls in sorted(_calls().items()):
        allowed = dict(ALLOWED.get(relative, {}))
        for number, function in calls:
            if allowed.get(function, 0) > 0:
                allowed[function] -= 1
            else:
                unexpected.append(f'{relative}:{number} calls {function}()')
    assert not unexpected, (
        'Use asr_config.default_connector() or resolve_default(): they return the default '
        'model saved in System settings, else the environment connector, else None.\n'
        + '\n'.join(unexpected))


def test_the_allowed_calls_still_exist():
    """An entry that no longer matches a call is removed from ALLOWED."""
    found = _calls()
    for relative, allowed in ALLOWED.items():
        counts = {}
        for _, function in found.get(relative, []):
            counts[function] = counts.get(function, 0) + 1
        assert counts == allowed, relative


def test_the_pattern_finds_a_call():
    assert CALLS.search('connector = get_registry().get_active_connector()')
    assert CALLS.search('name = registry.get_active_connector_name()')
    assert CALLS.search('registry.initialize_from_env(log_failure=False)')
    assert not CALLS.search('registry._initialize_from_env(repeated)')
    assert not CALLS.search('connector = asr_config.default_connector()')
