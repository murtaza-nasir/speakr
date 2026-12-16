#!/usr/bin/env python3
"""
Download the vendored JavaScript, CSS and fonts for offline deployment.

Every file is pinned to an exact version and checked against its SHA-256
checksum, and the build fails when a download fails or a checksum does not
match. A CDN serving a changed file, or a new release published under the
same name, therefore never reaches an image unnoticed.

To update a library: change the version in its URL, download the file, check
it, and replace the checksum (sha256sum <file>).
"""

import hashlib
import os
import sys
import urllib.request
from pathlib import Path

# Base directory for vendor files
VENDOR_DIR = Path(__file__).parent.parent / "static" / "vendor"

# Dependencies to download: file name -> (URL, SHA-256)
DEPENDENCIES = {
    "css": {
        "fontawesome.min.css": (
            "https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.0.0/css/all.min.css",
            "8d321d88cb97fdedc3189506c25de9292c6e73a60ebaab496243346c6404480e",
        ),
        "easymde.min.css": (
            "https://cdn.jsdelivr.net/npm/easymde@2.21.0/dist/easymde.min.css",
            "6eee36340432776d682e7372ec4a7eb29be4fdb3ffada32c0bfa5e31a5ef34a2",
        ),
        "swagger-ui.css": (
            "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.17.14/swagger-ui.css",
            "40170f0ee859d17f92131ba707329a88a070e4f66874d11365e9a77d232f6117",
        ),
    },
    "js": {
        "vue.global.js": (
            "https://cdn.jsdelivr.net/npm/vue@3.5.43/dist/vue.global.js",
            "b191cf809aa83452971804f9df2d8c67de65de34caa40f0fcf828c508c7099e2",
        ),
        "marked.min.js": (
            "https://cdn.jsdelivr.net/npm/marked@15.0.12/marked.min.js",
            "3e7e7d7feb3e5d58cb6c804f68ab5c24cc7e5eb6270fd6e5cbb9124739217d0c",
        ),
        "easymde.min.js": (
            "https://cdn.jsdelivr.net/npm/easymde@2.21.0/dist/easymde.min.js",
            "2c06bddfd0c89176db08ccf9d42e2beaa9b4f1a4ff8fb2ec0bf1bed25ce08e05",
        ),
        "chart.umd.min.js": (
            "https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js",
            "d2af8974e95271638772e9e9524db5b9a6f58d6ec2d5d781400447b4a31c681e",
        ),
        "purify.min.js": (
            "https://cdn.jsdelivr.net/npm/dompurify@3.1.7/dist/purify.min.js",
            "6407576993a5aa1303eaf9fefb95e5cfc1c0c80645bd3717db671727e6b55b91",
        ),
        "swagger-ui-bundle.js": (
            "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.17.14/swagger-ui-bundle.js",
            "c2e4a9ef08144839ff47c14202063ecfe4e59e70a4e7154a26bd50d880c88ba1",
        ),
    },
}

# Production build of Vue, used in place of the development build
VUE_PRODUCTION = (
    "https://cdn.jsdelivr.net/npm/vue@3.5.43/dist/vue.global.prod.js",
    "b72394052eef1eeda1752db3758ce1be6f88016903f22e5241cc732ea307478e",
)

# Font Awesome webfonts: file name -> (URL, SHA-256)
FONTAWESOME_FONTS = {
    "fa-brands-400.ttf": (
        "https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.0.0/webfonts/fa-brands-400.ttf",
        "9e122861bc5f7d6190d580b22acc5b1c3f8cdba9f495593cccd3b47d2cbfa2fd",
    ),
    "fa-brands-400.woff2": (
        "https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.0.0/webfonts/fa-brands-400.woff2",
        "29bc44694c394921d1f00271128a2e4cd8293516216e24eac07a73fa821fc1f5",
    ),
    "fa-regular-400.ttf": (
        "https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.0.0/webfonts/fa-regular-400.ttf",
        "709034805d10429d24862ad685d561808328329debdbca4f70487b508320a3ff",
    ),
    "fa-regular-400.woff2": (
        "https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.0.0/webfonts/fa-regular-400.woff2",
        "fa79fc4f2559112ff3dd27cf5be216d9b5f88066ceef728264f5a3a1a195fc1e",
    ),
    "fa-solid-900.ttf": (
        "https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.0.0/webfonts/fa-solid-900.ttf",
        "1782156bfa2054db429277b42f143298a1ce03437c05e2779ca7875112b19d3c",
    ),
    "fa-solid-900.woff2": (
        "https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.0.0/webfonts/fa-solid-900.woff2",
        "1b099f88c06ed0869872561c157f0ec9cbe133a0939d9ece4ee1e1f54bd4683d",
    ),
    "fa-v4compatibility.ttf": (
        "https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.0.0/webfonts/fa-v4compatibility.ttf",
        "fde941c0964fab984f6af0697b3fec92e7df384eec9941babfd3e4cbbd6211c2",
    ),
    "fa-v4compatibility.woff2": (
        "https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.0.0/webfonts/fa-v4compatibility.woff2",
        "b3abfccce275536beaaeba990e900a0c08ed2fefbabf4a8bcbb2e2ffe3f2431f",
    ),
}

# Source Serif 4 (Adobe, SIL Open Font License 1.1), the reading face of the Focus UI theme.
# Release 4.005R, woff2 files of the official repository
# (https://github.com/adobe-fonts/source-serif); only the weights the theme uses.
# static/css/themes/focus.css loads them, so they are fetched only while that theme is active.
SOURCE_SERIF_TAG = "4.005R"
SOURCE_SERIF_BASE = f"https://raw.githubusercontent.com/adobe-fonts/source-serif/{SOURCE_SERIF_TAG}/"
SOURCE_SERIF_FONTS = {
    "SourceSerif4-Regular.otf.woff2": (
        SOURCE_SERIF_BASE + "WOFF2/OTF/SourceSerif4-Regular.otf.woff2",
        "42aa010dbb82d90764a28f6cc7d809a9395999b7390eb3b212028c6975e97402",
    ),
    "SourceSerif4-It.otf.woff2": (
        SOURCE_SERIF_BASE + "WOFF2/OTF/SourceSerif4-It.otf.woff2",
        "e65464583be3cb56b9fee2bff0f2f7d11706aba31435144f87f393e62ed316c8",
    ),
    "SourceSerif4-Semibold.otf.woff2": (
        SOURCE_SERIF_BASE + "WOFF2/OTF/SourceSerif4-Semibold.otf.woff2",
        "7eff2d2fde32c42992e723eb24dcc6dc5b640ef0da97ce373cd38e0604202e30",
    ),
    "OFL.txt": (
        SOURCE_SERIF_BASE + "LICENSE.md",
        "75784a295293a8992f5a8d99210566e0064a012e6dab6731305e3787f15896c7",
    ),
}


# License files of the libraries above: file name -> (URL, SHA-256). Each is the
# file of the same release as the library, and it is placed in
# static/vendor/licenses/, so the license text is distributed with the files.
# When the version of a library changes, the version in its URL here changes
# with it (tests/test_third_party_notices_contract.py compares them).
# Source Serif 4 has its license beside the font files (OFL.txt above).
VENDOR_LICENSES = {
    "vue.LICENSE": (
        "https://cdn.jsdelivr.net/npm/vue@3.5.43/LICENSE",
        "1bb85cc9b13b81ef41c81c51866172fc345e0503c86726a6755b796590b70175",
    ),
    "marked.LICENSE": (
        "https://cdn.jsdelivr.net/npm/marked@15.0.12/LICENSE.md",
        "8e3a3f82f59a60958f56ca08f445647c32a4733dc7ca6c2c46f6eb898471ab9c",
    ),
    "easymde.LICENSE": (
        "https://cdn.jsdelivr.net/npm/easymde@2.21.0/LICENSE",
        "98eee44a1cdad5ad0bb0ea976791ab57b5eef7ac4cafeb162f30e3808564a564",
    ),
    "chart.js.LICENSE": (
        "https://cdn.jsdelivr.net/npm/chart.js@4.4.1/LICENSE.md",
        "5a0877ad6d818529be4f33009d0942cdf7e2ed7656156f4aba7308459a546030",
    ),
    "dompurify.LICENSE": (
        "https://cdn.jsdelivr.net/npm/dompurify@3.1.7/LICENSE",
        "7de658e2401fe36e2a3965a5a11a560d2fffe768194849718a4b58c75bf84bda",
    ),
    "swagger-ui-dist.LICENSE": (
        "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.17.14/LICENSE",
        "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30",
    ),
    "swagger-ui-dist.NOTICE": (
        "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.17.14/NOTICE",
        "0d20d1adef18aee3f40dd258172155521ce702ac445cb5f7b7d60ed32dad2fb2",
    ),
    # Font Awesome Free: icons CC BY 4.0, fonts SIL OFL 1.1, code MIT
    "font-awesome.LICENSE": (
        "https://raw.githubusercontent.com/FortAwesome/Font-Awesome/6.0.0/LICENSE.txt",
        "e779748dfe75e84f974df3c7bc07f842011a100159158b0f1f49b2f2a5a515cb",
    ),
}


def download_file(url, sha256, filepath):
    """Download url to filepath; raise when it fails or the checksum differs."""
    print(f"Downloading {url} to {filepath}")
    with urllib.request.urlopen(url, timeout=30) as response:
        data = response.read()
    digest = hashlib.sha256(data).hexdigest()
    if digest != sha256:
        raise RuntimeError(f"checksum mismatch for {url}: expected {sha256}, got {digest}")
    filepath.parent.mkdir(parents=True, exist_ok=True)
    filepath.write_bytes(data)
    print(f"  ✓ Downloaded and verified {filepath.name}")


def main():
    print("Downloading offline dependencies...")
    print(f"Vendor directory: {VENDOR_DIR}")

    # Check if we're in production mode
    is_production = os.environ.get('FLASK_ENV') == 'production' or os.environ.get('PRODUCTION') == '1'

    if is_production:
        print("⚙️  PRODUCTION MODE: Using production builds")
        # Replace Vue.js development build with production build
        DEPENDENCIES['js']['vue.global.js'] = VUE_PRODUCTION
    else:
        print("⚙️  DEVELOPMENT MODE: Using development builds")

    try:
        # Download CSS and JS files
        for file_type, files in DEPENDENCIES.items():
            print(f"\n{file_type.upper()} Files:")
            for filename, (url, sha256) in files.items():
                download_file(url, sha256, VENDOR_DIR / file_type / filename)

        # Download Font Awesome fonts
        print("\nFont Awesome Webfonts:")
        for filename, (url, sha256) in FONTAWESOME_FONTS.items():
            download_file(url, sha256, VENDOR_DIR / "fonts" / "webfonts" / filename)

        # Source Serif 4 fonts and their licence
        print("\nSource Serif 4 (Focus theme):")
        for filename, (url, sha256) in SOURCE_SERIF_FONTS.items():
            download_file(url, sha256, VENDOR_DIR / "fonts" / "source-serif-4" / filename)

        # License files of the libraries
        print("\nLicense files:")
        for filename, (url, sha256) in VENDOR_LICENSES.items():
            download_file(url, sha256, VENDOR_DIR / "licenses" / filename)
    except Exception as e:
        print(f"  ✗ {e}", file=sys.stderr)
        sys.exit(1)

    # Update Font Awesome CSS to use local fonts
    fa_css_path = VENDOR_DIR / "css" / "fontawesome.min.css"
    if fa_css_path.exists():
        print("\nUpdating Font Awesome CSS to use local fonts...")
        with open(fa_css_path, 'r') as f:
            content = f.read()

        # Replace CDN URLs with local paths - handle both relative and absolute URLs
        content = content.replace(
            "https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.0.0/webfonts/",
            "../fonts/webfonts/"
        )
        # Also replace any relative URLs that might be in the minified CSS
        content = content.replace(
            "../webfonts/",
            "../fonts/webfonts/"
        )
        content = content.replace(
            "./webfonts/",
            "../fonts/webfonts/"
        )

        with open(fa_css_path, 'w') as f:
            f.write(content)
        print("  ✓ Updated Font Awesome CSS paths")

    print("\n✅ All dependencies downloaded successfully!")

if __name__ == "__main__":
    main()
