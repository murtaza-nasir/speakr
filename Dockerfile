###############################################################################
# Stage 1: Builder — install Python deps and download vendor assets
###############################################################################
# The base image is pinned by digest, so a changed image under the same tag is
# never used unnoticed; Dependabot proposes the update when the tag moves.
FROM python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34 AS builder

ARG PRODUCTION=0
ARG LIGHTWEIGHT=0

WORKDIR /app

# gcc is needed to compile C extensions during pip install
RUN apt-get update && apt-get install -y --no-install-recommends gcc \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies from the lock files: every package, including
# the dependencies of dependencies, at an exact version and checked against
# its hash, so a new or changed release on PyPI never reaches an image
# unnoticed. Regenerate them with scripts/lock-requirements.sh.
COPY requirements.lock requirements-embeddings.lock ./
RUN if [ "$LIGHTWEIGHT" = "0" ]; then LOCK=requirements-embeddings.lock; else LOCK=requirements.lock; fi && \
    pip install --no-cache-dir --no-compile --prefix=/install --require-hashes --no-deps -r "$LOCK"

# The speaker model package (sherpa-onnx, CPU only) for the local speaker
# embeddings, in both image variants. The feature is off until an
# administrator turns on local_speaker_embeddings in System settings.
COPY requirements-voice.lock ./
RUN pip install --no-cache-dir --no-compile --prefix=/install --require-hashes --no-deps -r requirements-voice.lock

# Download vendor assets (JS/CSS/fonts)
RUN mkdir -p /app/static/vendor
COPY scripts/download_offline_deps.py scripts/
RUN PRODUCTION=${PRODUCTION} python scripts/download_offline_deps.py && \
    echo "✓ Vendor dependencies downloaded successfully"

# The installs above run with --no-compile, so pip never writes bytecode
# caches under /install (~67 MB measured on the lite lock); imports
# recompile the bytecode on first use at runtime.
###############################################################################
# Stage 2: FFmpeg — download static binaries (much smaller than apt ffmpeg)
#
# Source: BtbN/FFmpeg-Builds. We moved off the johnvansickle static builds
# because that mirror is frozen at 7.0.2 (2024) and therefore ships the MagicYUV
# decoder flaw CVE-2026-8461 ("PixelSmash", heap out-of-bounds write, RCE via
# crafted media), fixed upstream in 8.1.2.
#
# Supply-chain hardening: we pin a dated release (not BtbN's rolling `latest`
# tag) and verify each arch tarball's SHA-256, so a swapped or tampered binary
# fails the build. NOTE: BtbN deletes daily autobuilds after roughly two weeks
# but keeps the last build of each month, so pin a month-end tag
# (autobuild-YYYY-MM-<last day>-*); a daily tag fails with a wget 404 once it is
# removed. To refresh, bump BTBN_TAG, FFMPEG_VER and BOTH checksums together
# (read the new values from the release's checksums.sha256). BtbN binaries nest
# under bin/, hence the adjusted move paths.
#
# License: the "gpl" variant is under the GNU GPL version 3 or later. The
# license text (licenses/ffmpeg.LICENSE) and the notice with the links to the
# corresponding source (licenses/ffmpeg.NOTICE) are in the image as
# /app/licenses/. The notice names the release, the version and the FFmpeg
# commit, so it is updated together with BTBN_TAG and FFMPEG_VER
# (tests/test_third_party_notices_contract.py compares them).
###############################################################################
FROM python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34 AS ffmpeg-stage

ARG BTBN_TAG=autobuild-2026-10-31-12-59
ARG FFMPEG_VER=n8.1.3-27-g8dca1586f4
ARG FFMPEG_SHA256_amd64=41e9c565594c390622cf968d82fa4135d9e9a11d06c1515644288cbc844e3380
ARG FFMPEG_SHA256_arm64=a08c0ee6e1c4e02139344b303002dcc7c37cf125d639f1fbd15dabee40fcb525

RUN apt-get update && apt-get install -y --no-install-recommends wget xz-utils \
    && rm -rf /var/lib/apt/lists/* \
    && case "$(dpkg --print-architecture)" in \
         amd64) BTBN_ARCH=linux64;    SHA256="${FFMPEG_SHA256_amd64}" ;; \
         arm64) BTBN_ARCH=linuxarm64; SHA256="${FFMPEG_SHA256_arm64}" ;; \
         *) echo "Unsupported architecture: $(dpkg --print-architecture)" >&2; exit 1 ;; \
       esac \
    && ASSET="ffmpeg-${FFMPEG_VER}-${BTBN_ARCH}-gpl-8.1.tar.xz" \
    && wget -q "https://github.com/BtbN/FFmpeg-Builds/releases/download/${BTBN_TAG}/${ASSET}" -O /tmp/ff.tar.xz \
    && echo "${SHA256}  /tmp/ff.tar.xz" | sha256sum -c - \
    && mkdir -p /tmp/ffmpeg-dir \
    && tar xf /tmp/ff.tar.xz -C /tmp/ffmpeg-dir --strip-components=1 \
    && mv /tmp/ffmpeg-dir/bin/ffmpeg /usr/local/bin/ffmpeg \
    && mv /tmp/ffmpeg-dir/bin/ffprobe /usr/local/bin/ffprobe \
    && chmod +x /usr/local/bin/ffmpeg /usr/local/bin/ffprobe \
    && rm -rf /tmp/ff.tar.xz /tmp/ffmpeg-dir

###############################################################################
# Stage 3: CSS - compile static/css/tailwind.css with the standalone Tailwind
# CLI (no Node.js). Only the class names found in templates, static/js and src
# are compiled (tailwind.config.js). The CLI release is pinned and each arch
# binary's SHA-256 is verified; scripts/build_css.sh holds the same pin for
# local builds, and both are updated together.
###############################################################################
FROM python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34 AS css-stage

ARG TAILWIND_VERSION=v3.4.19
ARG TAILWIND_SHA256_amd64=4af3198c015616ea7d6617974ec3d70d987ecc00c1ca8463b0a30fd65cc7c06e
ARG TAILWIND_SHA256_arm64=e5b2d27694daa80cc52ec29553ba2c6bd43d86bd51a9d633ed24058b9c05a676

RUN apt-get update && apt-get install -y --no-install-recommends wget \
    && rm -rf /var/lib/apt/lists/* \
    && case "$(dpkg --print-architecture)" in \
         amd64) TW_ARCH=x64;   SHA256="${TAILWIND_SHA256_amd64}" ;; \
         arm64) TW_ARCH=arm64; SHA256="${TAILWIND_SHA256_arm64}" ;; \
         *) echo "Unsupported architecture: $(dpkg --print-architecture)" >&2; exit 1 ;; \
       esac \
    && wget -q "https://github.com/tailwindlabs/tailwindcss/releases/download/${TAILWIND_VERSION}/tailwindcss-linux-${TW_ARCH}" -O /usr/local/bin/tailwindcss \
    && echo "${SHA256}  /usr/local/bin/tailwindcss" | sha256sum -c - \
    && chmod +x /usr/local/bin/tailwindcss

WORKDIR /build
COPY tailwind.config.js ./
COPY static/css/tailwind.input.css static/css/
COPY templates templates
COPY static/js static/js
COPY src src
RUN tailwindcss -c tailwind.config.js -i static/css/tailwind.input.css -o static/css/tailwind.css --minify

###############################################################################
# Stage 4: JS and CSS - minify the stylesheets, and bundle the module entries of the pages into static/dist with
# the standalone esbuild binary (no Node.js): ES modules with code splitting,
# content-hashed names, source maps and the manifest the templates read
# (src/utils/js_bundle.py). The binary comes from the npm registry package
# @esbuild/linux-<arch>; the release is pinned and each arch package's
# SHA-256 is verified. scripts/build_js.sh holds the same pin for local
# builds, and both are updated together. The build itself is the one of
# scripts/build_js.sh, so the entries and options are kept in one place.
###############################################################################
FROM python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34 AS js-stage

ARG ESBUILD_VERSION=0.28.2
ARG ESBUILD_SHA256_amd64=9573bb2233aab0f9ea7647d5cca9726113cc1768de61d66b17267f4db84488f6
ARG ESBUILD_SHA256_arm64=a96dbfa41d3ef5dbd1ef22b1c10d5187be9267e86093a870f06402a7ec931596

RUN apt-get update && apt-get install -y --no-install-recommends wget \
    && rm -rf /var/lib/apt/lists/* \
    && case "$(dpkg --print-architecture)" in \
         amd64) PKG=linux-x64;   SHA256="${ESBUILD_SHA256_amd64}" ;; \
         arm64) PKG=linux-arm64; SHA256="${ESBUILD_SHA256_arm64}" ;; \
         *) echo "Unsupported architecture: $(dpkg --print-architecture)" >&2; exit 1 ;; \
       esac \
    && wget -q "https://registry.npmjs.org/@esbuild/${PKG}/-/${PKG}-${ESBUILD_VERSION}.tgz" -O /tmp/esbuild.tgz \
    && echo "${SHA256}  /tmp/esbuild.tgz" | sha256sum -c - \
    && tar -xzf /tmp/esbuild.tgz -C /tmp package/bin/esbuild \
    && mv /tmp/package/bin/esbuild /usr/local/bin/esbuild \
    && chmod +x /usr/local/bin/esbuild \
    && rm -rf /tmp/esbuild.tgz /tmp/package

WORKDIR /build
COPY scripts/build_js.sh scripts/
COPY static/js static/js
RUN ESBUILD_BIN=/usr/local/bin/esbuild scripts/build_js.sh

# The stylesheets, minified. Their font URLs get the ?v= of the release, with
# which the browser keeps a file (src/utils/static_cache.py).
COPY VERSION ./
COPY static/css static/css
COPY --from=builder /app/static/vendor/css/fontawesome.min.css static/vendor/css/
RUN rm static/css/tailwind.input.css && \
    esbuild static/css/*.css static/css/themes/*.css --minify --charset=utf8 --log-level=warning \
        --outdir=static/css --outbase=static/css --allow-overwrite && \
    sed -i "s/\.woff2/&?v=$(cat VERSION)/g" static/css/themes/*.css static/vendor/css/fontawesome.min.css

###############################################################################
# Stage 5: Speaker model - the CAM++ model of the local speaker embeddings
# (src/services/local_voice_embeddings.py). One ONNX file for every
# architecture, from the model release of sherpa-onnx; the file is an export
# of the 3D-Speaker model speech_campplus_sv_zh_en_16k-common_advanced
# (Apache License 2.0, https://www.modelscope.cn/models/iic/speech_campplus_sv_zh_en_16k-common_advanced).
# The release tag is fixed and the SHA-256 is verified. MODEL_SHA256 and
# BUNDLED_MODEL_PATH of local_voice_embeddings.py hold the same digest and
# path, and all are updated together. The notice and the license text are
# placed beside the file.
###############################################################################
FROM python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34 AS speaker-model-stage

ARG SPEAKER_MODEL_TAG=speaker-recongition-models
ARG SPEAKER_MODEL_FILE=3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx
ARG SPEAKER_MODEL_SHA256=53cab20ba8f2eb2f6e2d89ecc18e88ef3222169b61b4419cbc13666744a4574b

COPY licenses/speaker-model.NOTICE /tmp/speaker-model.NOTICE
RUN apt-get update && apt-get install -y --no-install-recommends wget ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /opt/speakr/models \
    && wget -q "https://github.com/k2-fsa/sherpa-onnx/releases/download/${SPEAKER_MODEL_TAG}/${SPEAKER_MODEL_FILE}" -O "/opt/speakr/models/${SPEAKER_MODEL_FILE}" \
    && echo "${SPEAKER_MODEL_SHA256}  /opt/speakr/models/${SPEAKER_MODEL_FILE}" | sha256sum -c - \
    && cp /tmp/speaker-model.NOTICE /opt/speakr/models/NOTICE \
    && cp /usr/share/common-licenses/Apache-2.0 /opt/speakr/models/LICENSE \
    && chmod -R a+rX /opt/speakr/models

###############################################################################
# Stage 6: Runtime — lean final image with only what's needed
#
# Same pinned python base as the other stages. bash, the apt front-end
# and pip are removed below (dash stays as /bin/sh for the entrypoint;
# dpkg stays for package inventory), so nothing can be installed from
# inside the running container.
###############################################################################
FROM python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34

WORKDIR /app

# Copy static ffmpeg binaries (~150MB vs ~450MB from apt)
COPY --from=ffmpeg-stage /usr/local/bin/ffmpeg /usr/local/bin/ffmpeg
COPY --from=ffmpeg-stage /usr/local/bin/ffprobe /usr/local/bin/ffprobe

# The base image's setuptools is only needed to install packages, and its
# vendored copies of wheel and jaraco.context carry advisories. It is removed
# before the locked packages are copied in, so the lite image has none (pytz
# falls back when pkg_resources is missing) and the full image keeps only the
# version its lock pins for torch.
RUN pip uninstall -y -q setuptools

# Copy installed Python packages from builder
COPY --from=builder /install /usr/local

# The model of the local speaker embeddings, with its notice and license
COPY --from=speaker-model-stage /opt/speakr/models /opt/speakr/models

# Copy downloaded vendor assets from builder
COPY --from=builder /app/static/vendor /app/static/vendor

# Copy application code. LICENSE, THIRD-PARTY-NOTICES.md and licenses/ are
# part of it: the license of Speakr, the list of the third-party components
# and the license texts and notices that are not installed with a component.
COPY . .

# Minified stylesheets (see the js-stage above)
COPY --from=js-stage /build/static/css /app/static/css
COPY --from=js-stage /build/static/vendor/css /app/static/vendor/css

# Compiled Tailwind stylesheet (not in git; see the css-stage above)
COPY --from=css-stage /build/static/css/tailwind.css /app/static/css/tailwind.css

# JavaScript bundle (not in git; see the js-stage above)
COPY --from=js-stage /build/static/dist /app/static/dist

# Create necessary directories, and take bash, the apt front-end and pip
# out of the runtime filesystem (dash stays as /bin/sh for the
# entrypoint; the setuptools removal above ran before /install was
# copied in, so the full image keeps only the setuptools its lock pins).
# The find removes the bytecode caches the base image ships under
# /usr/local and any the build context carried into /app despite
# .dockerignore, so the shipped tree is source-only.
RUN rm -f /usr/bin/bash /usr/bin/apt /usr/bin/apt-get /usr/bin/apt-cache \
        /usr/bin/apt-config /usr/bin/apt-mark /usr/bin/apt-key \
        /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.11 \
    && rm -rf /usr/lib/apt /var/lib/apt /etc/apt \
        /usr/local/lib/python3.11/site-packages/pip* \
        /usr/local/lib/python3.11/ensurepip \
    && find /usr/local /app -name __pycache__ -type d -prune -exec rm -rf {} + \
    && mkdir -p /data/uploads /data/instance && chmod 755 /data/uploads /data/instance

# Set environment variables
ENV FLASK_APP=src/app.py
ENV SQLALCHEMY_DATABASE_URI=sqlite:////data/instance/transcriptions.db
ENV UPLOAD_FOLDER=/data/uploads
ENV PYTHONPATH=/app
ENV HF_HOME=/data/instance/huggingface

# Add entrypoint script
COPY scripts/docker-entrypoint.sh /usr/local/bin/
RUN chmod +x /usr/local/bin/docker-entrypoint.sh

EXPOSE 8899

ENTRYPOINT ["docker-entrypoint.sh"]
# Threaded workers: streaming responses (chat/Inquire SSE, audio/video range
# requests) hold a request slot for their duration; with sync workers 3 such
# streams made the whole app unresponsive (#374). gthread gives 3x8 = 24
# concurrent requests; the app is thread-tolerant (background job threads,
# SQLite WAL) and streams are I/O-bound. The control socket of gunicorn 25.1+
# (runtime worker management through gunicornc) is not used, so it is off.
CMD ["gunicorn", "--workers", "3", "--worker-class", "gthread", "--threads", "8", "--bind", "0.0.0.0:8899", "--timeout", "600", "--no-control-socket", "src.app:app"]
