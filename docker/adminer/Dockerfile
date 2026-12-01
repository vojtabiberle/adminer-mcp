# Adminer pinned to the version that runs on the real server (see docs/development.md).
# Two targets: `native` (pgsql + mysqli, what Adminer prefers) and `pdo` (only PDO, so that
# Adminer has to use PDO_PgSQL and PDO_MySQL). The canary workflow overrides the version and
# the checksum (RFC-0003).
FROM php:8.4-apache AS base

ARG ADMINER_VERSION=6.3.1
ARG ADMINER_SHA256=a9aed04e4e68c4e46283804a69ee70cad4fbf23203b46470b760868b2fd9bd76

RUN test -n "${ADMINER_SHA256}" \
    && curl -fsSL -o /var/www/html/adminer.php \
        "https://github.com/vrana/adminer/releases/download/v${ADMINER_VERSION}/adminer-${ADMINER_VERSION}.php" \
    && echo "${ADMINER_SHA256}  /var/www/html/adminer.php" | sha256sum -c - \
    && chown www-data:www-data /var/www/html/adminer.php

FROM base AS native
RUN apt-get update \
    && apt-get install -y --no-install-recommends libpq-dev \
    && docker-php-ext-install pgsql mysqli \
    && rm -rf /var/lib/apt/lists/*

FROM base AS pdo
RUN apt-get update \
    && apt-get install -y --no-install-recommends libpq-dev \
    && docker-php-ext-install pdo_pgsql pdo_mysql \
    && rm -rf /var/lib/apt/lists/*
