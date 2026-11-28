"""The audio.cpp browser test waits for its own default request (#719).

The status line already shows the message of the model save when the default
radio is checked, so a wait on that line returns before the
POST /admin/asr-config/default answers. These guards read the test source.
"""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _default_window():
    lines = (ROOT / "tests" / "e2e" / "test_audiocpp_ui.py").read_text().splitlines()
    check = next(i for i, line in enumerate(lines)
                 if "[data-asr-default]" in line and ".check()" in line)
    end = next(i for i in range(check, len(lines))
               if 'admin.api("GET", "/admin/asr-config")' in lines[i])
    return "\n".join(lines[max(0, check - 6):end + 1])


def test_audiocpp_default_change_waits_for_the_default_post():
    window = _default_window()
    assert "expect_response" in window
    assert '"POST"' in window
    assert "/admin/asr-config/default" in window


def test_audiocpp_default_change_does_not_sync_on_a_fixed_sleep():
    window = _default_window()
    assert "wait_for_timeout" not in window
    assert "time.sleep" not in window
