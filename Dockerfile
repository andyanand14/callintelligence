FROM python:3.11-slim@sha256:61e01f72680f86a5279ad510818ab7b2ee9f049822589d4e34e33e044360356c

# ffmpeg is pinned to the major.minor (7.1.x, Debian 13) with an apt wildcard: exact Debian revisions leave the
# archive after security updates and would break builds. Re-check the pin when the base image digest changes.
RUN apt-get update \
    && apt-get install -y --no-install-recommends "ffmpeg=7:7.1.*" \
    && rm -rf /var/lib/apt/lists/*

# Non-root user, Hugging Face Spaces convention (uid 1000). Code stays root-owned (read-only to the
# app user); only /app/data (SQLite) and $HOME (model cache) are writable by it.
RUN useradd -m -u 1000 user
ENV HOME=/home/user \
    HF_HOME=/home/user/.cache/huggingface
WORKDIR /app
# SQLite lives in /app/data (DB_PATH default data/calls.db). Created here, owned by uid 1000, so a named
# volume mounted on it inherits that ownership; a volume on a missing path would be root-owned.
RUN mkdir -p /app/data && chown user:user /app/data

# Dependencies stay root-owned in system site-packages.
COPY requirements.lock ./
RUN pip install --no-cache-dir --require-hashes -r requirements.lock

USER user

# Bake Whisper tiny into $HF_HOME/hub at build time (owned by uid 1000), before app source is copied so
# source edits do not re-download it. No revision pin: "tiny" must still resolve via refs/main at runtime.
RUN python -c "from faster_whisper import download_model; print(download_model('tiny'))"

# Baked: from here on the Hub is never contacted at runtime (works with --network none).
ENV HF_HUB_OFFLINE=1

# Application code is copied and installed as root: no --chown, so the runtime user cannot rewrite it.
USER root
COPY pyproject.toml ./
COPY src/ ./src/
RUN pip install --no-cache-dir --no-deps . && rm -rf build *.egg-info

# Wildcard next to a file that always exists: a plain `docker build .` without BUILD_INFO must
# still succeed (footer: dev+unknown), including with the legacy builder.
COPY app.py BUILD_INFO* /app/

# The six sample calls: the Space seeds History from them at startup (SPEC §13), and the Analyze
# dropdown lists them. Only the .mp3 files; root-owned like the code. Wildcard in the first segment, as below.
COPY dat[a]/samples/*.mp3 /app/data/samples/

# Build Progress data (git-ignored, copied into the context when present). Same wildcard trick:
# pyproject.toml always exists, so a missing progress.json does not fail the build. The wildcard sits in
# the first segment (doc[s]) because BuildKit rejects a missing fixed folder (clean clone: docs/ is ignored).
COPY pyproject.toml doc[s]/progress/progress.json* /app/docs/progress/

USER user

ENV GRADIO_SERVER_NAME=0.0.0.0 \
    GRADIO_SERVER_PORT=7860

EXPOSE 7860

HEALTHCHECK --interval=30s --timeout=12s --start-period=60s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:7860/', timeout=10).status==200 else 1)"

CMD ["python", "app.py"]
