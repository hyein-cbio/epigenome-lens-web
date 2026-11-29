FROM python:3.13-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    WORK0_PYTHON=/opt/work0/bin/python

RUN python -m pip install --no-cache-dir numpy==2.2.6 scipy==1.15.3 \
    && mkdir -p /app/data /cache \
    && chown 65534:65534 /cache

COPY epigenome_lens/*.py ./epigenome_lens/

USER 65534:65534
CMD ["python", "-m", "epigenome_lens.query_server", "--host", "127.0.0.1", "--port", "8780", "--cache-dir", "/cache"]
