"""Response compression: gzip for text bodies, skipped for media and streams."""

import gzip
import sys
import os

import pytest
from flask import Flask, Response, send_file

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.utils import response_compression as rc
from src.utils.response_compression import accepts_gzip, init_app


@pytest.mark.parametrize("header, expected", [
    (None, False),
    ("", False),
    ("gzip", True),
    ("gzip, deflate, br", True),
    ("br, gzip;q=0.5", True),
    ("gzip;q=0", False),
    ("gzip; q=0.0, *;q=1", False),
    ("*", True),
    ("*;q=0", False),
    ("deflate, br", False),
    ("identity", False),
    ("x-gzip", True),
    ("GZIP", True),
])
def test_accepts_gzip(header, expected):
    assert accepts_gzip(header) is expected


@pytest.fixture
def text_app():
    app = Flask(__name__)
    init_app(app)

    @app.route("/big")
    def big():
        response = Response("x" * 4000, mimetype="text/html")
        response.set_etag("abc")
        return response

    @app.route("/small")
    def small():
        return Response("x" * 100, mimetype="application/json")

    @app.route("/css")
    def css():
        return Response("body { color: red; }" * 100, mimetype="text/css")

    @app.route("/media")
    def media():
        return Response(b"\x00" * 4000, mimetype="audio/mpeg")

    @app.route("/stream")
    def stream():
        return Response((chunk for chunk in ["x" * 4000]), mimetype="text/html")

    @app.route("/vary")
    def vary():
        return Response("x" * 4000, mimetype="text/html", headers={"Vary": "Origin"})

    @app.route("/already")
    def already():
        return Response("x" * 4000, mimetype="text/html",
                        headers={"Content-Encoding": "br"})

    @app.route("/empty")
    def empty():
        return Response(b"", status=304, mimetype="text/html")
    return app


def test_big_text_is_gzipped_with_vary_and_a_weak_etag(text_app):
    client = text_app.test_client()
    plain = client.get("/big").get_data()
    response = client.get("/big", headers={"Accept-Encoding": "gzip, deflate, br"})
    assert response.status_code == 200
    assert response.headers["Content-Encoding"] == "gzip"
    assert "Accept-Encoding" in response.headers["Vary"]
    assert gzip.decompress(response.get_data()) == plain
    assert response.headers["Content-Length"] == str(len(response.get_data()))
    assert response.headers["ETag"] == 'W/"abc"'


def test_without_accept_encoding_the_body_is_unchanged_but_varies(text_app):
    response = text_app.test_client().get("/big")
    assert "Content-Encoding" not in response.headers
    assert response.headers["Vary"] == "Accept-Encoding"
    assert response.get_data() == b"x" * 4000


@pytest.mark.parametrize("header", ["gzip;q=0", "identity", "deflate"])
def test_refused_or_absent_gzip_is_not_applied(text_app, header):
    response = text_app.test_client().get("/big", headers={"Accept-Encoding": header})
    assert "Content-Encoding" not in response.headers
    assert response.headers["Vary"] == "Accept-Encoding"


def test_small_bodies_are_not_compressed(text_app):
    response = text_app.test_client().get("/small", headers={"Accept-Encoding": "gzip"})
    assert "Content-Encoding" not in response.headers
    assert response.headers["Vary"] == "Accept-Encoding"


def test_media_is_not_compressed_or_varied(text_app):
    response = text_app.test_client().get("/media", headers={"Accept-Encoding": "gzip"})
    assert "Content-Encoding" not in response.headers
    assert "Vary" not in response.headers


def test_streams_are_not_buffered_or_compressed(text_app):
    response = text_app.test_client().get("/stream", headers={"Accept-Encoding": "gzip"})
    assert "Content-Encoding" not in response.headers


def test_existing_vary_values_are_kept(text_app):
    response = text_app.test_client().get("/vary", headers={"Accept-Encoding": "gzip"})
    tokens = [token.strip() for token in response.headers["Vary"].split(",")]
    assert tokens == ["Origin", "Accept-Encoding"]


def test_already_encoded_responses_are_left_alone(text_app):
    response = text_app.test_client().get("/already", headers={"Accept-Encoding": "gzip"})
    assert response.headers["Content-Encoding"] == "br"
    assert response.get_data() == b"x" * 4000


def test_not_modified_has_no_body_and_is_not_compressed(text_app):
    response = text_app.test_client().get("/empty", headers={"Accept-Encoding": "gzip"})
    assert response.status_code == 304
    assert "Content-Encoding" not in response.headers


def test_real_app_compresses_a_page_and_a_static_asset():
    from src.app import app

    client = app.test_client()
    identity = client.get("/login")
    assert identity.status_code == 200
    response = client.get("/login", headers={"Accept-Encoding": "gzip"})
    assert response.status_code == 200
    assert response.headers["Content-Encoding"] == "gzip"
    assert gzip.decompress(response.get_data()) == identity.get_data()
    assert "Accept-Encoding" in response.headers["Vary"]

    asset = client.get("/static/js/i18n.js", headers={"Accept-Encoding": "gzip"})
    assert asset.status_code == 200
    assert asset.headers["Content-Encoding"] == "gzip"
    assert asset.headers["ETag"].startswith("W/")
    assert gzip.decompress(asset.get_data()) == client.get("/static/js/i18n.js").get_data()

    again = client.get("/static/js/i18n.js",
                       headers={"Accept-Encoding": "gzip", "If-None-Match": asset.headers["ETag"]})
    assert again.status_code == 304 and again.get_data() == b""
    assert again.headers["ETag"] == asset.headers["ETag"]

    head = client.head("/static/js/i18n.js", headers={"Accept-Encoding": "gzip"})
    assert head.status_code == 200 and head.get_data() == b""
    assert head.headers["Content-Encoding"] == "gzip"
    assert head.headers["Content-Length"] == asset.headers["Content-Length"]


# --- RESPONSE_COMPRESSION, no-transform, the size bound, streams and ranges ---


def _file_app(tmp_path, register=True):
    """A small app with an in-memory route and a send_file route."""
    path = tmp_path / "data.json"
    if not path.exists():
        path.write_text('{"k": "' + "v" * 4000 + '"}', encoding="utf-8")
    app = Flask(__name__)
    enabled = init_app(app) if register else None

    @app.route("/big")
    def big():
        response = Response("x" * 4000, mimetype="text/html")
        response.set_etag("abc")
        return response

    @app.route("/file")
    def file():
        return send_file(str(path), mimetype="application/json")

    @app.route("/no-transform")
    def no_transform():
        response = Response("x" * 4000, mimetype="text/html",
                            headers={"Cache-Control": "public, max-age=60, No-Transform"})
        response.set_etag("abc")
        return response

    @app.route("/cached")
    def cached():
        return Response("x" * 4000, mimetype="text/html",
                        headers={"Cache-Control": "public, max-age=60"})
    return app, enabled


@pytest.mark.parametrize("value, enabled", [
    (None, True), ("true", True), ("1", True), ("YES", True), (" True ", True),
    ("false", False), ("0", False), ("no", False), ("off", False), ("", False),
])
def test_the_switch_is_read_with_the_boolean_rule_of_the_app(monkeypatch, tmp_path, value, enabled):
    if value is None:
        monkeypatch.delenv(rc.ENV_SWITCH, raising=False)
    else:
        monkeypatch.setenv(rc.ENV_SWITCH, value)
    assert rc.ENV_SWITCH == "RESPONSE_COMPRESSION"
    app, result = _file_app(tmp_path)
    assert result is enabled
    hooks = app.after_request_funcs.get(None, [])
    assert (rc.compress_response in hooks) is enabled


def test_switched_off_the_hook_is_absent_and_the_responses_are_those_without_the_module(monkeypatch, tmp_path):
    monkeypatch.setenv("RESPONSE_COMPRESSION", "false")
    off, _ = _file_app(tmp_path)
    bare, _ = _file_app(tmp_path, register=False)
    assert off.after_request_funcs.get(None, []) == []
    for path in ("/big", "/file", "/no-transform"):
        for method in ("get", "head"):
            ours = getattr(off.test_client(), method)(path, headers={"Accept-Encoding": "gzip"})
            theirs = getattr(bare.test_client(), method)(path, headers={"Accept-Encoding": "gzip"})
            assert ours.status_code == theirs.status_code == 200
            assert ours.get_data() == theirs.get_data()
            headers = {k: v for k, v in ours.headers.items() if k != "Date"}
            assert headers == {k: v for k, v in theirs.headers.items() if k != "Date"}
            assert "Vary" not in ours.headers and "Content-Encoding" not in ours.headers
            if "ETag" in ours.headers:
                assert not ours.headers["ETag"].startswith("W/")
    # The switch is read at startup only: a later change does not add the hook.
    monkeypatch.setenv("RESPONSE_COMPRESSION", "true")
    assert "Content-Encoding" not in off.test_client().get("/big", headers={"Accept-Encoding": "gzip"}).headers


def test_the_real_app_registers_the_hook_between_the_bundle_hook_and_the_header_hooks():
    """After-request hooks run in reverse registration order (the comment in src/app.py)."""
    from src.app import app
    from src.utils import js_bundle

    names = [hook.__name__ for hook in app.after_request_funcs[None]]
    assert rc.compress_response in app.after_request_funcs[None]
    position = names.index("compress_response")
    # Registered later, so they run before the compression and it sees their headers.
    for earlier_to_run in ("add_no_crawl_headers", "add_static_release_header",
                           "add_query_token_deprecation_header", "add_security_headers"):
        assert names.index(earlier_to_run) > position, earlier_to_run
    # Registered earlier, so it runs after the compression.
    assert names.index(js_bundle.immutable_bundle_headers.__name__) < position


def test_no_transform_is_honored(tmp_path):
    app, _ = _file_app(tmp_path)
    client = app.test_client()
    response = client.get("/no-transform", headers={"Accept-Encoding": "gzip"})
    assert response.status_code == 200
    assert "Content-Encoding" not in response.headers
    assert response.get_data() == b"x" * 4000
    # One representation for every client: no Vary, and the ETag stays strong.
    assert "Vary" not in response.headers
    assert response.headers["ETag"] == '"abc"'
    again = client.get("/no-transform", headers={"Accept-Encoding": "gzip", "If-None-Match": '"abc"'})
    assert again.headers.get("ETag", '"abc"') == '"abc"'
    # Another Cache-Control value does not stop the compression.
    cached = client.get("/cached", headers={"Accept-Encoding": "gzip"})
    assert cached.headers["Content-Encoding"] == "gzip"
    assert cached.headers["Cache-Control"] == "public, max-age=60"


def test_the_upper_bound_is_eight_megabytes():
    assert rc.COMPRESS_MAX_BYTES == 8 * 1024 * 1024
    assert rc.COMPRESS_MIN_BYTES < rc.COMPRESS_MAX_BYTES


def test_a_body_above_the_bound_is_passed_through(monkeypatch, tmp_path):
    app, _ = _file_app(tmp_path)
    size = (tmp_path / "data.json").stat().st_size
    client = app.test_client()
    assert client.get("/file", headers={"Accept-Encoding": "gzip"}).headers["Content-Encoding"] == "gzip"
    assert client.get("/big", headers={"Accept-Encoding": "gzip"}).headers["Content-Encoding"] == "gzip"

    # A file of exactly the bound is still compressed; one byte more is not.
    monkeypatch.setattr(rc, "COMPRESS_MAX_BYTES", size)
    assert client.get("/file", headers={"Accept-Encoding": "gzip"}).headers["Content-Encoding"] == "gzip"
    monkeypatch.setattr(rc, "COMPRESS_MAX_BYTES", size - 1)
    plain = client.get("/file")
    response = client.get("/file", headers={"Accept-Encoding": "gzip"})
    assert response.status_code == 200
    assert "Content-Encoding" not in response.headers
    assert response.get_data() == plain.get_data()
    assert response.headers["Content-Length"] == str(size)
    assert response.headers["Vary"] == "Accept-Encoding"
    assert not response.headers["ETag"].startswith("W/")
    # An in-memory body above the bound is not compressed either.
    monkeypatch.setattr(rc, "COMPRESS_MAX_BYTES", 3999)
    big = client.get("/big", headers={"Accept-Encoding": "gzip"})
    assert "Content-Encoding" not in big.headers and big.get_data() == b"x" * 4000


def test_a_large_or_unsized_file_is_not_read_into_memory(monkeypatch, tmp_path):
    """The file stays a passthrough response: the hook never calls get_data on it."""
    app, _ = _file_app(tmp_path)
    path = tmp_path / "data.json"
    monkeypatch.setattr(rc, "COMPRESS_MAX_BYTES", path.stat().st_size - 1)
    with app.test_request_context("/file", headers={"Accept-Encoding": "gzip"}):
        response = send_file(str(path), mimetype="application/json")
        monkeypatch.setattr(response, "get_data", lambda *a, **k: pytest.fail("the file was read"))
        assert rc.compress_response(response) is response
        assert response.direct_passthrough is True
        response.close()

        unsized = send_file(str(path), mimetype="application/json")
        unsized.headers.pop("Content-Length")
        monkeypatch.setattr(unsized, "get_data", lambda *a, **k: pytest.fail("the file was read"))
        assert rc.compress_response(unsized).direct_passthrough is True
        unsized.close()

    # A small file is not read either.
    small = tmp_path / "small.json"
    small.write_text("{}", encoding="utf-8")
    with app.test_request_context("/file", headers={"Accept-Encoding": "gzip"}):
        response = send_file(str(small), mimetype="application/json")
        monkeypatch.setattr(response, "get_data", lambda *a, **k: pytest.fail("the file was read"))
        assert rc.compress_response(response).direct_passthrough is True
        response.close()


def test_server_sent_events_pass_every_hook_of_the_real_app_unbuffered():
    """The SSE routes answer Response(generator, mimetype='text/event-stream')."""
    from src.app import app

    pulled = []

    def events():
        for index in range(3):
            pulled.append(index)
            yield f"data: {'x' * 2000} {index}\n\n"

    with app.test_request_context("/chat", method="POST", headers={"Accept-Encoding": "gzip"}):
        response = Response(events(), mimetype="text/event-stream")
        processed = app.process_response(response)
        # Nothing was read from the generator by any after_request hook.
        assert pulled == []
        assert processed.is_streamed
        assert processed.mimetype == "text/event-stream"
        assert "Content-Encoding" not in processed.headers
        assert "Content-Length" not in processed.headers
        assert "Accept-Encoding" not in processed.headers.get("Vary", "")
        chunks = list(processed.response)
    assert pulled == [0, 1, 2]
    assert len(chunks) == 3 and chunks[0].startswith("data: x")


def test_a_json_stream_is_not_buffered_either():
    from src.app import app

    pulled = []

    def rows():
        pulled.append(1)
        yield '{"rows": [' + "1," * 2000 + "1]}"

    with app.test_request_context("/export", headers={"Accept-Encoding": "gzip"}):
        processed = app.process_response(Response(rows(), mimetype="application/json"))
        assert pulled == [] and processed.is_streamed
        assert "Content-Encoding" not in processed.headers


def test_a_range_request_for_a_static_text_file_is_answered_uncompressed():
    from src.app import app

    client = app.test_client()
    whole = client.get("/static/js/i18n.js").get_data()
    assert len(whole) > 1000
    response = client.get("/static/js/i18n.js",
                          headers={"Range": "bytes=100-599", "Accept-Encoding": "gzip"})
    assert response.status_code == 206
    assert "Content-Encoding" not in response.headers
    assert response.headers["Content-Range"] == f"bytes 100-599/{len(whole)}"
    assert response.headers["Content-Length"] == "500"
    assert response.get_data() == whole[100:600]
    assert response.headers.get("Accept-Ranges") == "bytes"
    # The partial answer keeps the strong ETag of the file.
    assert not response.headers["ETag"].startswith("W/")
