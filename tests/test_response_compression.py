"""Response compression: gzip for text bodies, skipped for media and streams."""

import gzip
import sys
import os

import pytest
from flask import Flask, Response

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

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
