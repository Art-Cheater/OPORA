FROM python:3.12-slim

WORKDIR /app

ARG WITH_LIBREOFFICE=0
# Зеркало пакетов Debian: с сервера в РФ deb.debian.org качает очень медленно.
# Подлинность пакетов проверяет apt по подписям Debian, от зеркала не зависит.
# Пустое значение — оставить deb.debian.org: --build-arg DEBIAN_MIRROR=
ARG DEBIAN_MIRROR=mirror.yandex.ru

# LibreOffice — конвертация .doc/.rtf в .docx и Print Hub: DOCX/XLSX/PPTX → PDF
# (сайдкар print-worker работает на этом же образе opora-web).
# Tesseract — OCR сканов PDF (личные договоры без текстового слоя).
# LibreOffice по умолчанию выкл.: docker compose build --build-arg WITH_LIBREOFFICE=1

RUN if [ -n "$DEBIAN_MIRROR" ] && [ -f /etc/apt/sources.list.d/debian.sources ]; then \
        sed -i "s|deb.debian.org|$DEBIAN_MIRROR|g" /etc/apt/sources.list.d/debian.sources; \
    fi \
    && printf 'Acquire::Retries "5";\nAcquire::http::Timeout "30";\n' > /etc/apt/apt.conf.d/80-opora-net \
    && apt-get update && apt-get install -y --no-install-recommends \
        libpq-dev \
        tesseract-ocr \
        tesseract-ocr-rus \
    && if [ "$WITH_LIBREOFFICE" = "1" ]; then \
        apt-get install -y --no-install-recommends \
            libreoffice-writer libreoffice-calc libreoffice-impress \
            fonts-liberation fonts-dejavu-core; \
    fi \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV FLASK_APP=run.py
ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1

EXPOSE 5000

COPY docker/entrypoint.sh /entrypoint.sh
RUN sed -i 's/\r$//' /entrypoint.sh && chmod +x /entrypoint.sh

ENTRYPOINT ["/entrypoint.sh"]
CMD ["gunicorn"]
