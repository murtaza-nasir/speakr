"""Searching with a regular expression that a user wrote, within a time limit.

Some expressions take exponential time on some texts ("(a+)+$"), and Python's
re cannot be interrupted: it holds the interpreter lock, so one search would
stop every request of the process. The search therefore runs in a short-lived
Python process of its own, which is ended at the limit. An expression that did
not finish counts as one without a match.
"""

import json
import logging
import subprocess
import sys

logger = logging.getLogger(__name__)

TIME_LIMIT_SECONDS = 1.0

# One line of output per pattern, so that the results before a slow pattern
# are kept. RLIMIT_CPU ends the process even when its parent is gone.
_WORKER = """
import json, re, sys
try:
    import resource
    resource.setrlimit(resource.RLIMIT_CPU, (5, 5))
except Exception:
    pass
patterns, text = json.load(sys.stdin)
for pattern in patterns:
    try:
        m = re.search(pattern, text)
    except Exception:
        m = None
    print(json.dumps(m and {'end': m.end(), 'match': m.group(0), 'groups': m.groups(), 'named': m.groupdict()}), flush=True)
"""


def search_all(patterns, text):
    """The first match of each pattern in text: a list with, per pattern, None
    or {'end', 'match', 'groups', 'named'}. Never raises."""
    patterns = list(patterns)
    if not patterns:
        return []
    output = b''
    try:
        output = subprocess.run(
            [sys.executable, '-I', '-S', '-c', _WORKER],
            input=json.dumps([patterns, text]).encode('ascii'),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=TIME_LIMIT_SECONDS,
        ).stdout
    except subprocess.TimeoutExpired as e:
        output = e.stdout or b''
        logger.warning("A regular expression from the settings of a user ran past %g s and was stopped",
                       TIME_LIMIT_SECONDS)
    except (OSError, ValueError, TypeError) as e:
        logger.error("Regular expressions of a user could not be run: %s", type(e).__name__)
    results = []
    for line in output.splitlines()[:len(patterns)]:
        try:
            results.append(json.loads(line))
        except ValueError:
            break
    return results + [None] * (len(patterns) - len(results))
