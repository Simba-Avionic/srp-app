# The web bundle is the same on every platform, so build it once on the build host instead of under QEMU.
FROM --platform=$BUILDPLATFORM debian:trixie-slim AS build

# Keep in step with FLUTTER_VERSION in .github/workflows/ci.yml, which tests this SDK and resolved pubspec.lock.
ARG FLUTTER_VERSION=3.47.2

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    git \
    unzip \
    xz-utils \
    && rm -rf /var/lib/apt/lists/*

RUN git clone --depth 1 --branch "${FLUTTER_VERSION}" https://github.com/flutter/flutter.git /opt/flutter
ENV PATH="/opt/flutter/bin:${PATH}"
RUN flutter config --no-analytics && flutter --version

WORKDIR /app/desktop

COPY desktop/pubspec.yaml desktop/pubspec.lock ./
RUN flutter pub get --enforce-lockfile

COPY desktop/ ./
RUN flutter build web --release \
    --dart-define=BASE_URL= \
    --no-wasm-dry-run \
    --no-web-resources-cdn

FROM nginx:alpine

ENV PROXY_UPSTREAM=host.docker.internal:5000
ENV ADMIN_PASSWORD=srp-admin

COPY desktop/nginx/nginx.conf.template /etc/nginx/templates/default.conf.template
COPY desktop/docker-entrypoint.sh /docker-entrypoint.sh
RUN chmod +x /docker-entrypoint.sh
COPY --from=build /app/desktop/build/web /usr/share/nginx/html

EXPOSE 80

ENTRYPOINT ["/docker-entrypoint.sh"]
CMD ["nginx", "-g", "daemon off;"]
