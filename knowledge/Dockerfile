FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
# Tesseract for OCR of images and screenshots attached to notes.
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install . && useradd --create-home --uid 10001 wakari \
    && mkdir -p /data/blobs && chown wakari /data/blobs
USER wakari

# Inside the container services listen on all interfaces; compose publishes them on 127.0.0.1 only.
ENV WAKARI_GATEWAY_HOST=0.0.0.0 WAKARI_WEB_HOST=0.0.0.0 WAKARI_BLOB_DIR=/data/blobs
CMD ["wakari-core"]
