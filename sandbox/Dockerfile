ARG UBUNTU_VERSION=24.04
FROM ubuntu:${UBUNTU_VERSION}

RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      python3 python3-aiohttp squid-openssl ca-certificates curl \
 && rm -rf /var/lib/apt/lists/*

COPY ralf_proxy.py /opt/ralf/ralf_proxy.py
COPY entrypoint.sh /opt/ralf/entrypoint.sh
ENV SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt \
    SSL_CERT_DIR=/etc/ssl/certs \
    REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt
RUN chmod +x /opt/ralf/entrypoint.sh && mkdir -p /data

EXPOSE 4000 3128
HEALTHCHECK --interval=10s --timeout=3s --retries=3 CMD curl -fs http://127.0.0.1:${RALF_PROXY_PORT:-4000}/health || exit 1
ENTRYPOINT ["/opt/ralf/entrypoint.sh"]
