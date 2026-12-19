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

# --- ffmpeg (BtbN/FFmpeg-Builds, GPL, release branch 8.1) --------------------------------
# A current ffmpeg/ffprobe, static apart from glibc.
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
RUN apt-get update \
 && apt-get install -y --no-install-recommends mkvtoolnix tini tzdata \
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
COPY --from=ffmpeg /out/ffmpeg /out/ffprobe /usr/local/bin/
# Fail the build rather than ship an ffmpeg without the bitstream filters Curatarr's colour fixes use.
RUN ffmpeg -hide_banner -bsfs | grep -qx "hevc_metadata" \
 && ffmpeg -hide_banner -bsfs | grep -qx "h264_metadata" \
 && ffprobe -hide_banner -version | head -1

ENV CURATARR_CONFIG=/config \
    CURATARR_STATIC=/app/static \
    PYTHONUNBUFFERED=1 \
    PUID=99 PGID=100
VOLUME ["/config"]
EXPOSE 8611

COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh
ENTRYPOINT ["/usr/bin/tini", "--", "/entrypoint.sh"]
CMD ["uvicorn", "curatarr.main:app", "--host", "0.0.0.0", "--port", "8611", "--no-access-log"]
