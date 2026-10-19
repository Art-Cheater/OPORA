FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends util-linux openssl ca-certificates tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt
COPY requirements.txt /opt/watch/requirements.txt
RUN pip install --no-cache-dir -r /opt/watch/requirements.txt
COPY . /opt/watch

ENV PYTHONUNBUFFERED=1
CMD ["python", "-m", "watch.main"]
