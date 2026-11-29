FROM python:3.13-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

ARG INSTALL_BYOK_SDK=0
RUN python -m pip install --no-cache-dir numpy==2.2.6 \
    && if [ "$INSTALL_BYOK_SDK" = "1" ]; then python -m pip install --no-cache-dir numpy==2.2.6 alphagenome==2.0.0; fi \
    && mkdir -p /app/data /cache

COPY epigenome_lens/*.py ./epigenome_lens/

USER 65534:65534
CMD ["python", "-m", "epigenome_lens.query_server", "--host", "127.0.0.1", "--port", "8780", "--cache-dir", "/cache"]
