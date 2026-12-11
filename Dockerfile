# MRI safety pipeline + dashboard. Multi-arch: linux/amd64 (PC, Synology x86) and linux/arm64 (Raspberry Pi 4/5,
# Synology ARM). Build:  docker build -t mri-safety .      (add --build-arg INSTALL_CLAUDE=1 for the Claude pathway)
# Multi-arch:            docker buildx build --platform linux/amd64,linux/arm64 -t <registry>/mri-safety --push .
FROM python:3.12-slim

ARG INSTALL_CLAUDE=0
# curl: Swissmedic and PMDA are fetched with the curl program (their firewalls reject Python HTTP clients)
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates tzdata \
    && rm -rf /var/lib/apt/lists/*
# Optional: Claude Code CLI for the Claude pathway (uses your Claude subscription, no API key)
RUN if [ "$INSTALL_CLAUDE" = "1" ]; then curl -fsSL https://claude.ai/install.sh | bash; fi
ENV PATH="/root/.local/bin:${PATH}"

WORKDIR /app
COPY pipeline/requirements.txt pipeline/requirements.txt
RUN pip install --no-cache-dir -r pipeline/requirements.txt
COPY pipeline/ pipeline/
COPY export/ export/
COPY site/ site/
RUN pip install --no-cache-dir --no-deps -e pipeline

ENV MRI_REPO_ROOT=/app \
    MRI_DATA_DIR=/data \
    MRI_ENV_FILE=/data/.env \
    PYTHONUNBUFFERED=1
VOLUME /data
WORKDIR /data
EXPOSE 8000
ENTRYPOINT ["mri"]
CMD ["--help"]
