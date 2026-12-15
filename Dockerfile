# --- frontend ---------------------------------------------------------------
FROM node:22-alpine AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# --- HDR tools (quietvoid, MIT): Dolby Vision and HDR10+ metadata ---------------
FROM alpine:3.20 AS hdrtools
ARG DOVI_TOOL_VERSION=2.3.3
ARG HDR10PLUS_TOOL_VERSION=1.7.1
RUN apk add --no-cache curl tar \
 && mkdir /out && cd /out \
 && curl -fsSL "https://github.com/quietvoid/dovi_tool/releases/download/${DOVI_TOOL_VERSION}/dovi_tool-${DOVI_TOOL_VERSION}-x86_64-unknown-linux-musl.tar.gz" | tar xz \
 && curl -fsSL "https://github.com/quietvoid/hdr10plus_tool/releases/download/${HDR10PLUS_TOOL_VERSION}/hdr10plus_tool-${HDR10PLUS_TOOL_VERSION}-x86_64-unknown-linux-musl.tar.gz" | tar xz \
 && chmod 755 dovi_tool hdr10plus_tool && ./dovi_tool --version && ./hdr10plus_tool --version

# --- ab-av1 (alexheretic, MIT): AV1 encoding with VMAF sample search ----------
FROM alpine:3.20 AS abav1
ARG AB_AV1_VERSION=v0.12.0
RUN apk add --no-cache curl tar zstd \
 && mkdir /out && cd /out \
 && curl -fsSL "https://github.com/alexheretic/ab-av1/releases/download/${AB_AV1_VERSION}/ab-av1-${AB_AV1_VERSION}-x86_64-unknown-linux-musl.tar.zst" \
    | zstd -dc | tar x \
 && chmod 755 ab-av1 && ./ab-av1 --version

# --- ffmpeg (BtbN/FFmpeg-Builds, GPL, release branch 8.1): with libvmaf, which ab-av1 needs ----------
# The same source ab-av1's own Dockerfile uses. Static apart from glibc.
FROM alpine:3.20 AS ffmpeg
ARG FFMPEG_BRANCH=8.1
RUN apk add --no-cache curl tar xz \
 && mkdir /out && cd /tmp \
 && curl -fsSL "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-n${FFMPEG_BRANCH}-latest-linux64-gpl-${FFMPEG_BRANCH}.tar.xz" \
    | tar xJ \
 && mv ffmpeg-n${FFMPEG_BRANCH}-latest-linux64-gpl-${FFMPEG_BRANCH}/bin/ffmpeg ffmpeg-n${FFMPEG_BRANCH}-latest-linux64-gpl-${FFMPEG_BRANCH}/bin/ffprobe /out/

# --- app --------------------------------------------------------------------
FROM python:3.13-slim
COPY docker/build_dicts.sh /tmp/build_dicts.sh
# Intel GPUs (Arc and newer): AV1 encoding through Quick Sync needs the full Intel media driver (non-free;
# the free build has no AV1 encoder) and Intel's VPL GPU runtime.
RUN sed -i 's/^Components: main$/Components: main non-free non-free-firmware/' /etc/apt/sources.list.d/debian.sources \
 && apt-get update \
 && apt-get install -y --no-install-recommends mkvtoolnix tini tzdata \
 && apt-get install -y --no-install-recommends intel-media-va-driver-non-free libmfx-gen1.2 \
 && apt-get install -y --no-install-recommends hunspell-tools hunspell-sv hunspell-en-us hunspell-en-gb \
 && sh /tmp/build_dicts.sh /usr/share/curatarr/dict \
 && apt-get purge -y hunspell-tools hunspell-sv hunspell-en-us hunspell-en-gb && apt-get autoremove -y \
 && rm -rf /var/lib/apt/lists/* /tmp/build_dicts.sh
WORKDIR /app
COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/curatarr ./curatarr
COPY --from=web /web/dist ./static
COPY --from=hdrtools /out/dovi_tool /out/hdr10plus_tool /usr/local/bin/
COPY --from=abav1 /out/ab-av1 /usr/local/bin/
COPY --from=ffmpeg /out/ffmpeg /out/ffprobe /usr/local/bin/
# Fail the build rather than ship an ffmpeg without what Curatarr and ab-av1 rely on.
RUN ffmpeg -hide_banner -filters | grep -q " libvmaf " \
 && ffmpeg -hide_banner -encoders | grep -q " libsvtav1 " \
 && ffmpeg -hide_banner -encoders | grep -q " libx265 " \
 && ffmpeg -hide_banner -encoders | grep -q " av1_qsv " \
 && test -f /usr/lib/x86_64-linux-gnu/dri/iHD_drv_video.so \
 && ffprobe -hide_banner -version | head -1 && ab-av1 --version

ENV CURATARR_CONFIG=/config \
    LIBVA_DRIVER_NAME=iHD \
    LIBVA_DRIVERS_PATH=/usr/lib/x86_64-linux-gnu/dri \
    CURATARR_STATIC=/app/static \
    PYTHONUNBUFFERED=1 \
    PUID=99 PGID=100
VOLUME ["/config"]
EXPOSE 8611

COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh
ENTRYPOINT ["/usr/bin/tini", "--", "/entrypoint.sh"]
CMD ["uvicorn", "curatarr.main:app", "--host", "0.0.0.0", "--port", "8611", "--no-access-log"]
