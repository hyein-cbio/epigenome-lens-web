FROM python:3.13-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN python -m pip install --no-cache-dir numpy==2.2.6 \
    && mkdir -p /app/data /cache

COPY epigenome_lens/*.py ./epigenome_lens/

USER 65534:65534
CMD ["python", "-m", "epigenome_lens.query_server", "--host", "127.0.0.1", "--port", "8780", "--cache-dir", "/cache"]
