FROM python:3.12-slim AS builder
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY pyproject.toml README.md ./
COPY rpg_codex ./rpg_codex
RUN python -m pip wheel --wheel-dir /wheels .

FROM python:3.12-slim AS runtime
ARG CODEX_UID=10001
ARG CODEX_GID=10001
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    CODEX_DATA_DIR=/var/lib/rpg-codex
COPY --from=builder /wheels /wheels
# rpg-kit: vendored wheel pinned by sha256, installed by exact path (never resolved by name).
COPY vendor/rpg_kit-0.1.0-py3-none-any.whl /vendor/
RUN echo "f61960b7f0393721087d67074f41002c3f7770ec6dee3490384002ec7b16dfc9  /vendor/rpg_kit-0.1.0-py3-none-any.whl" | sha256sum -c - \
    && python -m pip install --no-index --find-links=/wheels rpg-codex \
    && python -m pip install --no-index --no-deps --force-reinstall /vendor/rpg_kit-0.1.0-py3-none-any.whl \
    && python -c "import shutil; shutil.rmtree('/wheels'); shutil.rmtree('/vendor')" \
    && groupadd --gid "$CODEX_GID" codex \
    && useradd --uid "$CODEX_UID" --gid codex --create-home codex \
    && install -d -m 0700 -o codex -g codex /var/lib/rpg-codex
WORKDIR /home/codex
USER codex
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).close()"]
ENTRYPOINT ["rpg-codex"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8000"]
