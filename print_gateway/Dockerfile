# Шлюз печати «Опоры» в Docker — для сетевых принтеров (IPP) и CUPS хоста.
#   docker build -t opora-print-gateway print_gateway/
#   docker run --rm -v opora-print-gateway:/var/lib/opora-print-gateway opora-print-gateway \
#       register --server https://opora.truthqwark.ru --token oprreg_…
#   docker run -d --restart unless-stopped --name opora-print-gateway \
#       -v opora-print-gateway:/var/lib/opora-print-gateway opora-print-gateway
# Для USB-принтеров удобнее systemd-сервис на самом компьютере (см. README).
# Чтобы печатать через CUPS хоста, пробросьте его сокет:
#   -v /run/cups/cups.sock:/run/cups/cups.sock
FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends cups-client \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --home /var/lib/opora-print-gateway opora-print \
    && mkdir -p /var/lib/opora-print-gateway \
    && chown opora-print /var/lib/opora-print-gateway \
    && chmod 700 /var/lib/opora-print-gateway

COPY opora_print_gateway.py /opt/opora-print-gateway/opora_print_gateway.py

USER opora-print
VOLUME ["/var/lib/opora-print-gateway"]
ENV OPORA_GATEWAY_STATE=/var/lib/opora-print-gateway PYTHONUNBUFFERED=1
ENTRYPOINT ["python3", "/opt/opora-print-gateway/opora_print_gateway.py"]
CMD ["run"]
