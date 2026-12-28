FROM python:3.12.13-bookworm
WORKDIR /app
RUN sed -i "s|http://deb.debian.org|https://deb.debian.org|g" /etc/apt/sources.list.d/debian.sources && apt-get update -qq && apt-get install -y --no-install-recommends ffmpeg espeak-ng && rm -rf /var/lib/apt/lists/*
ENV HF_HOME=/data/models
ENV PYTHONDONTWRITEBYTECODE=1 UV_NO_PROGRESS=1 PATH=/app/.venv/bin:$PATH
COPY pyproject.toml uv.lock ./
RUN pip install --no-cache-dir uv==0.9.22 && uv sync --no-dev --frozen --no-cache --no-install-project
COPY morrow morrow
COPY tests tests
COPY deploy/control.py deploy/control.py
COPY prompts prompts
COPY LICENSE ./LICENSE
COPY docs/upstream/LICENSE docs/upstream/LICENSE
RUN mkdir -p /data /work /run/lab && chown 10001:10001 /data /work /run/lab
USER 10001:10001
CMD ["python","/app/deploy/control.py"]
