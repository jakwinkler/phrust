#!/usr/bin/env bash
# Run from the repository root with a standalone Linux build of Phrust.
set -euo pipefail
bin=$(realpath "${1:-target/verified/candidate/phrust}")
test -x "$bin"
image=$(docker build -q - <<'DOCKER'
FROM debian:bookworm-slim
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends nginx apache2 h2o curl openssl
DOCKER
)

# Give each proxy its own loopback network. No listeners leave the container.
for proxy in nginx apache h2o; do
    docker run --rm --init -i --network none -e PROXY="$proxy" \
        -v "$bin:/usr/local/bin/phrust:ro" \
        --mount "type=bind,src=$PWD/website/public/examples/proxies,dst=/examples,readonly" \
        "$image" bash -eu <<'TEST'
mkdir -p /etc/ssl/phrust /app
cert=/etc/ssl/phrust/example.com
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=example.com \
    -addext subjectAltName=DNS:example.com -keyout "$cert.key" -out "$cert.crt" 2>/dev/null
cat > /app/index.php <<'PHP'
<?php
echo implode('|', [$_SERVER['HTTP_HOST'], $_SERVER['HTTP_X_FORWARDED_PROTO'],
    $_SERVER['HTTP_X_FORWARDED_FOR'], $_SERVER['REQUEST_METHOD'],
    $_SERVER['REQUEST_URI'], file_get_contents('php://input')]);
PHP
echo 'Phrust asset' > /app/example.txt
RUST_LOG=warn phrust serve --docroot /app --children 1 --listen 127.0.0.1:8080 --status-listen 127.0.0.1:9090 &
pid=$!
trap 'kill -TERM "$pid" 2>/dev/null || true' EXIT
curl -fsS --retry 5 --retry-connrefused --retry-delay 1 http://127.0.0.1:9090/ready -o /dev/null

case "$PROXY" in
    nginx)
        ln -s /examples/nginx.conf /etc/nginx/conf.d/phrust.conf
        nginx -t
        nginx
        ;;
    apache)
        a2enmod ssl headers proxy proxy_http >/dev/null
        echo 'ServerName localhost' > /etc/apache2/conf-enabled/hostname.conf
        ln -s /examples/apache.conf /etc/apache2/sites-enabled/phrust.conf
        apache2ctl configtest
        apache2ctl start
        ;;
    h2o)
        # A self-signed test certificate has no OCSP responder.
        h2o -t -c /examples/h2o.conf
        h2o -c /examples/h2o.conf &
        ;;
esac

# Give the client a different loopback address from the proxy itself.
proxy_request() {
    curl -fsS --retry 5 --retry-connrefused --retry-delay 1 --max-time 10 \
    --interface 127.0.0.2 --resolve example.com:443:127.0.0.1 --cacert "$cert.crt" \
    "$@"
}
actual=$(proxy_request --data 'item=book' 'https://example.com/cart/add?store=en')
expected='example.com|https|127.0.0.2|POST|/cart/add?store=en|item=book'
if [[ "$actual" != "$expected" ]]; then
    printf '%s received %s, expected %s\n' "$PROXY" "$actual" "$expected" >&2
    exit 1
fi
test "$(proxy_request https://example.com/example.txt)" = 'Phrust asset'
# Even a public /ready goes to the application, never to the status listener.
test "$(proxy_request https://example.com/ready)" = 'example.com|https|127.0.0.2|GET|/ready|'
echo "$PROXY HTTPS forwarding passed"
TEST
done
