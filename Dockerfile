# Hedefler: app (yalnızca uygulama; docker-compose.yml) ve full (varsayılan: gömülü PostgreSQL'li tek imaj)
FROM python:3.12-slim-trixie AS app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Yerleşik dil tespiti: fastText dil tanıma modeli (lid.176.ftz, 176 dil, ~0,9 MB, CC BY-SA 3.0); app/lang.py
ADD --checksum=sha256:8f3472cfe8738a7b6099e8e999c3cbfae0dcd15696aac7d7738a8039db603e83 \
    https://dl.fbaipublicfiles.com/fasttext/supervised-models/lid.176.ftz /opt/models/lid.176.ftz
RUN chmod 0644 /opt/models/lid.176.ftz
ENV LANGID_MODEL=/opt/models/lid.176.ftz

COPY app/ .

# Ayarlar (API anahtarı, e-posta) ve tam metin dosyaları kalıcı volume'lerde tutulur
ENV DATA_DIR=/data \
    FULLTEXT_DIR=/fulltext
RUN useradd --create-home appuser && mkdir /data /fulltext \
    && chown appuser:appuser /data /fulltext
USER appuser

EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]


FROM app AS full
USER root
ENV PG_MAJOR=17
# Sabit kullanıcı numarası: volume'deki dosyaların sahibi imaj güncellenince değişmesin
RUN groupadd -r -g 999 postgres && useradd -r -u 999 -g postgres -d /var/lib/postgresql -s /bin/bash postgres \
    && apt-get update \
    && apt-get install -y --no-install-recommends postgresql-common \
    && sed -ri 's/#?(create_main_cluster) .*$/\1 = false/' /etc/postgresql-common/createcluster.conf \
    && apt-get install -y --no-install-recommends postgresql-$PG_MAJOR tini \
    && rm -rf /var/lib/apt/lists/* /var/lib/postgresql/*
COPY docker/entrypoint.sh /usr/local/bin/kasghar
COPY LICENSE /LICENSE
ENV DATA_DIR=/data/app \
    FULLTEXT_DIR=/data/fulltext
LABEL org.opencontainers.image.title="Kasghar" \
      org.opencontainers.image.description="Literature search and record management for systematic reviews (local, single image)" \
      org.opencontainers.image.source="https://github.com/sadettindmr/Kasghar" \
      org.opencontainers.image.url="https://github.com/sadettindmr/Kasghar" \
      org.opencontainers.image.licenses="MIT"
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=5 \
    CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/api/about', timeout=8)"]
ENTRYPOINT ["tini", "--", "kasghar"]
CMD []
