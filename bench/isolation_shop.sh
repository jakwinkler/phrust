#!/usr/bin/env bash
# Only for an already sanitized, trusted local fixture. See isolation_shop.md.
set -euo pipefail
umask 077
name=phrust-isolation-shop-services
volume=phrust-isolation-shop-code
user="$(id -u):$(id -g)"
label='{{index .Labels "phrust.bench-shop"}}'
container_label='{{index .Config.Labels "phrust.bench-shop"}}'

case "${1:-}" in
    up)
        cd "${BENCH_SHOP_LAB:?Set the path to the disposable fixture}"
        runtime=${BENCH_SHOP_RUNTIME:?Set the local services image}
        for file in bin/bash bin/env lab/store.sql lab/scripts/boot_compare.py lab/shop/phrust-worker.php; do
            test -f "$file" || { echo "Missing fixture input $file" >&2; exit 1; }
        done
        test ! -e lab/shop/app/etc/env.php
        test ! -e lab/shop/auth.json
        if docker volume inspect "$volume" &>/dev/null || docker container inspect "$name" &>/dev/null; then
            echo 'Refusing to overwrite an existing shop fixture.' >&2
            exit 1
        fi
        docker image inspect "$runtime" phrust-dev:latest >/dev/null
        docker volume create --label phrust.bench-shop=disposable "$volume"
        docker run --rm --pull=never --network none -v "$volume:/fixture" phrust-dev:latest chown "$user" /fixture
        docker run -d --pull=never --init --network none --hostname localhost \
            --name "$name" --label phrust.bench-shop=disposable --user "$user" \
            --read-only --memory=5g --cpus=4 --cpuset-cpus="${BENCH_SHOP_CPUS:-12-15}" \
            --tmpfs /tmp:rw,exec,size=3g,mode=1777 -e HOME=/tmp -e ICU_DATA=/lab \
            -e PATH=/opt/php-zts/bin:/usr/bin:/usr/sbin -e LD_LIBRARY_PATH=/opt/php-zts/lib \
            -e SSL_CERT_FILE=/etc/pki/tls/certs/ca-bundle.crt \
            -v /etc/ssl/certs/ca-certificates.crt:/etc/pki/tls/certs/ca-bundle.crt:ro \
            -v "$PWD/lab:/lab:ro" -v "$PWD/bin/env:/usr/bin/env:ro" -v "$PWD/bin/bash:/usr/bin/bash:ro" \
            -v "$volume:/tmp/shop" "$runtime" /usr/sbin/python3 -B -u -c '
import pathlib, signal, sys, time
sys.path.insert(0, "/lab/scripts")
import boot_compare as boot
sys.argv.append("--modes")
boot.init()
pathlib.Path("/tmp/ready").touch()
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
try:
    while True:
        boot.assert_active()
        time.sleep(2)
finally:
    boot.shutdown()
'
        for _ in {1..300}; do
            test "$(docker inspect -f '{{.State.Running}}' "$name")" = true
            if docker exec "$name" /usr/sbin/python3 -c 'import os, sys; sys.exit(not os.path.isfile("/tmp/ready"))'; then
                exit 0
            fi
            sleep 1
        done
        echo 'Shop setup timed out.' >&2
        exit 1
        ;;
    check)
        test "$(docker inspect -f "$container_label" "$name")" = disposable
        test "$(docker volume inspect -f "$label" "$volume")" = disposable
        docker run --rm --pull=never --network "container:$name" -u "$user" \
            -v "$volume:/tmp/shop" -w /tmp/shop phrust-dev:latest \
            php -d memory_limit=1024M bin/magento cache:status --no-ansi \
            | grep -E '^[[:space:]]*full_page:[[:space:]]*0[[:space:]]*$'
        ;;
    down)
        if docker container inspect "$name" &>/dev/null; then
            test "$(docker inspect -f "$container_label" "$name")" = disposable
            docker stop -t 45 "$name"
            docker rm "$name"
        fi
        test "$(docker volume inspect -f "$label" "$volume")" = disposable
        docker volume rm "$volume"
        ;;
    *)
        echo 'Usage: bash bench/isolation_shop.sh up|check|down' >&2
        exit 2
        ;;
esac
