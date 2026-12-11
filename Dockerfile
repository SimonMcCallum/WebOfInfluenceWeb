# Web of Influence — multi-stage build
# Stage 1: build the React app with Node
# Stage 2: package nginx + php-fpm with the pre-built assets

# ─── Stage 1: React build ────────────────────────────────────────
FROM node:20-alpine AS web-build
WORKDIR /src
COPY deploy/package.json deploy/package-lock.json* ./
RUN npm install --no-audit --no-fund
COPY deploy/ ./
RUN npm run build

# ─── Stage 2: runtime image ──────────────────────────────────────
FROM php:8.3-fpm-alpine

RUN apk add --no-cache nginx supervisor curl ca-certificates \
 && docker-php-ext-install pdo_mysql mysqli \
 && mkdir -p /run/nginx /var/log/supervisor /var/www/html

WORKDIR /var/www/html

# React assets built in stage 1
COPY --from=web-build /src/dist/ /var/www/html/
COPY deploy/app-config.js /var/www/html/app-config.js

# PHP API (config.php returns [] — secrets come from env at runtime)
COPY deploy/php-api/      /var/www/html/php-api/

# CSV data exposed as /data for the Admin UI's server-side imports
COPY csv_data/            /var/www/html/data/

# nginx and supervisord
COPY docker/nginx.conf       /etc/nginx/nginx.conf
COPY docker/supervisord.conf /etc/supervisord.conf

RUN chown -R www-data:www-data /var/www/html

EXPOSE 80
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD curl -fsS http://localhost/ >/dev/null || exit 1

CMD ["/usr/bin/supervisord", "-c", "/etc/supervisord.conf"]
