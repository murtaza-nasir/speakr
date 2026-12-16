"""The third-party notices name what the project downloads and distributes.

THIRD-PARTY-NOTICES.md is the one list of the third-party components. A
front-end library of scripts/download_offline_deps.py, or a component the
Dockerfile fetches by URL, that is missing from it fails here, and so does a
changed pin that the license files or the notices in licenses/ do not follow.
The Python packages are not checked: the license of each is installed with
the package.
"""

import importlib.util
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NOTICES = "THIRD-PARTY-NOTICES.md"

# Download hosts of the Dockerfile other than github.com: the start of the URL
# and the upstream link the notices have for the component.
OTHER_HOSTS = {
    "https://registry.npmjs.org/@esbuild/": "https://github.com/evanw/esbuild",
}

_PACKAGE = (
    re.compile(r"cdn\.jsdelivr\.net/npm/([^@/]+)@([^/]+)/"),
    re.compile(r"cdnjs\.cloudflare\.com/ajax/libs/([^/]+)/([^/]+)/"),
    re.compile(r"raw\.githubusercontent\.com/[^/]+/([^/]+)/([^/]+)/"),
)


def _read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as f:
        return f.read()


def _manifest():
    spec = importlib.util.spec_from_file_location(
        "deps", os.path.join(ROOT, "scripts", "download_offline_deps.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _package(url):
    """(name, version) of the library a download URL belongs to."""
    for pattern in _PACKAGE:
        match = pattern.search(url)
        if match:
            return match.group(1).lower(), match.group(2)
    raise AssertionError(f"download URL of an unknown form: {url}")


def _is_license(name):
    return name.endswith((".LICENSE", ".NOTICE")) or name == "OFL.txt"


def _assets_and_licenses():
    """The packages of the downloaded library files, and of the license files."""
    mod = _manifest()
    entries = [mod.VUE_PRODUCTION]
    named = {}
    for group in list(mod.DEPENDENCIES.values()) + [mod.FONTAWESOME_FONTS, mod.SOURCE_SERIF_FONTS,
                                                    mod.VENDOR_LICENSES]:
        named.update(group)
    assets = {_package(url) for url, _ in entries}
    licenses = set()
    for name, (url, _) in named.items():
        (licenses if _is_license(name) else assets).add(_package(url))
    return assets, licenses, mod


def _dockerfile_args():
    return dict(re.findall(r"^ARG ([A-Z0-9_a-z]+)=(\S+)$", _read("Dockerfile"), re.M))


def _dockerfile_urls():
    """The URLs of the Dockerfile's instructions (comment lines left out)."""
    lines = [line for line in _read("Dockerfile").splitlines() if not line.lstrip().startswith("#")]
    return re.findall(r"https://[^\s\"']+", "\n".join(lines))


def test_every_front_end_library_is_in_the_notices():
    notices = _read(NOTICES)
    assets, _, _ = _assets_and_licenses()
    missing = sorted(name for name, _ in assets if f"`{name}`" not in notices)
    assert not missing, f"libraries of download_offline_deps.py that {NOTICES} does not name: {missing}"


def test_every_front_end_library_has_its_license_file_at_the_same_version():
    assets, licenses, _ = _assets_and_licenses()
    without = sorted(assets - licenses)
    assert not without, f"libraries without a license file of the same version: {without}"
    stale = sorted(licenses - assets)
    assert not stale, f"license files of a library or version that is not downloaded: {stale}"


def test_the_license_files_of_the_front_end_are_named_in_the_notices():
    notices = _read(NOTICES)
    _, _, mod = _assets_and_licenses()
    missing = sorted(name for name in mod.VENDOR_LICENSES if f"`{name}`" not in notices)
    assert not missing, f"license files that {NOTICES} does not name: {missing}"


def test_every_download_of_the_dockerfile_is_in_the_notices():
    notices = _read(NOTICES)
    urls = _dockerfile_urls()
    assert urls, "no download URL was found in the Dockerfile"
    missing = []
    for url in urls:
        github = re.match(r"https://github\.com/[^/]+/[^/]+", url)
        if github:
            link = github.group(0)
        else:
            link = next((upstream for start, upstream in OTHER_HOSTS.items() if url.startswith(start)), None)
            assert link, f"{url}: add the component to {NOTICES} and its host to OTHER_HOSTS"
        if link not in notices:
            missing.append(link)
    assert not missing, f"components the Dockerfile downloads that {NOTICES} does not name: {sorted(set(missing))}"


def test_the_base_image_is_in_the_notices():
    notices = _read(NOTICES)
    images = set(re.findall(r"^FROM ([^\s@]+)", _read("Dockerfile"), re.M))
    assert images
    missing = sorted(image for image in images if f"`{image}`" not in notices)
    assert not missing, f"base images that {NOTICES} does not name: {missing}"


def test_the_ffmpeg_notice_follows_the_pin_of_the_dockerfile():
    """The notice has the links to the corresponding source of the binary in
    the image, so the release, the version and the commit are those of the
    Dockerfile."""
    args = _dockerfile_args()
    notice = _read("licenses/ffmpeg.NOTICE")
    commit = re.search(r"-g([0-9a-f]{7,})$", args["FFMPEG_VER"]).group(1)
    for value in (args["BTBN_TAG"], args["FFMPEG_VER"]):
        assert value in notice, f"licenses/ffmpeg.NOTICE does not name {value}"
    assert re.search(rf"commit {commit}[0-9a-f]*", notice), \
        f"licenses/ffmpeg.NOTICE does not name the FFmpeg commit {commit}"
    assert "GNU GENERAL PUBLIC LICENSE" in _read("licenses/ffmpeg.LICENSE")


def test_the_speaker_model_notice_follows_the_pin_of_the_dockerfile():
    args = _dockerfile_args()
    notice = _read("licenses/speaker-model.NOTICE")
    for name in ("SPEAKER_MODEL_TAG", "SPEAKER_MODEL_FILE", "SPEAKER_MODEL_SHA256"):
        assert args[name] in notice, f"licenses/speaker-model.NOTICE does not name {args[name]}"
    assert "COPY licenses/speaker-model.NOTICE" in _read("Dockerfile")


def test_the_files_of_the_licenses_folder_and_the_notices_agree():
    notices = _read(NOTICES)
    files = set(os.listdir(os.path.join(ROOT, "licenses")))
    named = set(re.findall(r"`licenses/([A-Za-z0-9_.\-]+)`", notices))
    assert files == named, f"licenses/ has {sorted(files)}, {NOTICES} names {sorted(named)}"


def test_the_notices_and_the_licenses_are_not_left_out_of_the_image():
    """*.md is excluded from the build context, with an exception for the
    notices; LICENSE and licenses/ are not excluded."""
    lines = [line.strip() for line in _read(".dockerignore").splitlines()]
    assert f"!{NOTICES}" in lines
    assert lines.index(f"!{NOTICES}") > lines.index("*.md"), "the exception must follow the *.md rule"
    excluded = {line.rstrip("/") for line in lines if line and not line.startswith(("#", "!"))}
    assert not excluded & {"LICENSE", "licenses", NOTICES}


def test_the_notices_are_one_file_with_links_from_the_readme_the_docs_and_the_app():
    assert f"]({NOTICES})" in _read("README.md")
    assert f'--8<-- "{NOTICES}"' in _read("docs/third-party-software.md")
    assert "third-party-software.md" in _read("mkdocs.yml")
    # The file is included in a docs page, where a relative link would point
    # into the docs folder.
    targets = re.findall(r"\]\(([^)]+)\)", _read(NOTICES)) + re.findall(r"^\[[^\]]+\]: (\S+)", _read(NOTICES), re.M)
    relative = [target for target in targets if not target.startswith("https://")]
    assert not relative, f"links of {NOTICES} that are not absolute: {relative}"
    assert "url_for('third_party_notices')" in _read("templates/account.html")


def test_the_app_shows_the_notices_file_to_a_signed_in_user():
    from tests.audit_log_support import anonymous_client, app, client_for, make_user, remove_users

    created = []
    with app.app_context():
        user = make_user(created, prefix='notices')
        try:
            response = client_for(user).get('/third-party-notices')
            assert response.status_code == 200
            assert response.mimetype == 'text/plain'
            assert response.get_data(as_text=True) == _read(NOTICES)
            assert anonymous_client().get('/third-party-notices').status_code in (302, 401)
        finally:
            remove_users(created)
