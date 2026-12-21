# KI-Gateway: ein Image für Web-Oberfläche, kisync, Steuerung (Updater) und Abholung (SSH).
# Welcher Teil läuft, bestimmt der Befehl (siehe app/start.sh und docker-compose.yml).
FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0 AS app
ARG VERSION=0.0.0-dev
# upgrade: Sicherheitskorrekturen von Debian, auch wenn das Basis-Image noch nicht neu gebaut ist
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && apt-get install -y --no-install-recommends \
      python3 python3-flask python3-waitress python3-ldap3 python3-requests python3-psycopg2 \
      openssh-server openssh-client rsync openssl ca-certificates tzdata tini iproute2 \
      docker-cli docker-compose \
 && rm -rf /var/lib/apt/lists/* /etc/ssh/ssh_host_* \
 && groupadd -g 10000 kigw && groupadd -g 10003 abholen \
 && useradd -u 10001 -U -G kigw -M -d /nonexistent -s /usr/sbin/nologin kiweb \
 && useradd -u 10002 -U -G kigw -M -d /nonexistent -s /usr/sbin/nologin kisync \
 && useradd -u 10003 -g abholen -M -d /srv/kisync -s /bin/sh -p '*' abholen
COPY app /app
COPY docker-compose.yml /app/docker-compose.yml
RUN echo "$VERSION" > /app/VERSION && chmod 755 /app/start.sh && python3 -m compileall -q /app
LABEL org.opencontainers.image.source="https://github.com/ahe-wara/ki-gateway" \
      org.opencontainers.image.title="KI-Gateway" \
      org.opencontainers.image.licenses="EUPL-1.2" \
      org.opencontainers.image.version="$VERSION"
ENV PYTHONUNBUFFERED=1
ENTRYPOINT ["/usr/bin/tini", "--", "/app/start.sh"]
CMD ["web"]

# Unit-Tests laufen im selben Image (docker build --target test .)
FROM app AS test
RUN apt-get update && apt-get install -y --no-install-recommends python3-pytest shellcheck \
 && rm -rf /var/lib/apt/lists/*
COPY tests /app-tests/tests
COPY demo /app-tests/demo
COPY install.sh ki-gateway /app-tests/
ENV KIGW_APP=/app
RUN cd /app-tests && python3 -m pytest -q -p no:cacheprovider tests && touch /app-tests/ok

FROM app
