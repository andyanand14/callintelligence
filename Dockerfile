FROM python:3.11-slim@sha256:61e01f72680f86a5279ad510818ab7b2ee9f049822589d4e34e33e044360356c

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.lock ./
RUN pip install --no-cache-dir -r requirements.lock

COPY pyproject.toml ./
COPY src/ ./src/
RUN pip install --no-cache-dir --no-deps .

# Wildcard next to a file that always exists: a plain `docker build .` without BUILD_INFO must
# still succeed (footer: dev+unknown), including with the legacy builder.
COPY app.py BUILD_INFO* /app/

# Build Progress data (git-ignored, copied into the context when present). Same wildcard trick:
# pyproject.toml always exists, so a missing progress.json does not fail the build. The wildcard sits in
# the first segment (doc[s]) because BuildKit rejects a missing fixed folder (clean clone: docs/ is ignored).
COPY pyproject.toml doc[s]/progress/progress.json* /app/docs/progress/

ENV GRADIO_SERVER_NAME=0.0.0.0 \
    GRADIO_SERVER_PORT=7860

EXPOSE 7860
CMD ["python", "app.py"]
