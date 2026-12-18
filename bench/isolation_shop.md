# Reproducing the shop isolation benchmark

The shop trial renders one real Magento category page with full-page
caching disabled. All four modes use the **same emCube application tree**,
theme, plugins and catalog. The results cover one anonymous catalog URL. A separate
stock Magento installation could behave differently.

| Mode | Entry point under `/tmp/shop` | PHP lifetime |
|---|---|---|
| Phrust worker | `phrust-worker.php` forwards to `emcube/worker.php` with `pub/emcube.php` as public script metadata | emCube boots the frontend once per worker and resets between requests |
| Phrust single-use | `pub/index.php` | One PHP request per child, then the child exits |
| Phrust request-cycle | `pub/index.php` | Full PHP request startup and shutdown in reusable children |
| nginx + PHP-FPM | `pub/index.php` | Static pool of reusable FPM children |

The regular public controller loads `app/bootstrap.php`, calls
`Magento\Framework\App\Bootstrap::create()` and runs
`Magento\Framework\App\Http`. The benchmark required no edits to the shop's
Admin, plugins or controllers. The resident route uses an existing bridge
that delegates the worker callback to `phrust_handle_request()`.

## Fixture

The private application, dependencies, service image and database are
excluded from this repository. An exact replay requires that fixture.
For an independent run, use your own licensed, sanitized test shop and
document any differences. Never mount a live shop or its database volume.

- Magento 2.4.9 with emCube, production mode, compiled dependency injection
  and frontend manifest. The test fetches HTML only. Static assets and
  product media downloads are outside the workload.
- A catalog-only MySQL 8.0.46 export restored into MySQL **8.0.43**, with
  436 products, 11 CMS pages, zero customers, zero orders and zero quotes.
- Two Redis 7.4.11 processes for sessions and cache, plus OpenSearch 2.19.4
  with a 448 MiB JVM heap. The fixture shares these services across trials.
  Their memory and CPU are outside the measured server cgroup.
- `phrust-dev:latest` with PHP 8.5.13 NTS for **all measured servers**,
  nginx 1.30.8 for FPM. The fixture's bootstrap PHP is separate. The runner
  records the Docker image ID, PHP settings and Phrust executable hash.

## Prepare an isolated copy

The [optional launcher](isolation_shop.sh) accepts the local fixture format
used by this experiment. It does not download the application or services.
Use it only with trusted, already sanitized inputs. The fixture directory
contains `lab/shop/` without `app/etc/env.php` or `auth.json`, `lab/store.sql`,
the fixture's service scripts under `lab/scripts/`, and local `bin/bash` and
`bin/env` for its minimal image. The launcher imports the fixture's
`boot_compare.py`. Its `init()` with `--modes` starts the services, restores
the catalog, prepares the app and returns before starting any web server.
`assert_active()` and `shutdown()` monitor and stop those services.

An equivalent setup can provide the following Docker resources directly.

1. Run a service container named `phrust-isolation-shop-services` with
   `--network none`, no published ports, four CPUs on cores 12–15, a 5 GiB
   memory limit and disposable storage. Bind MySQL, session Redis, cache
   Redis and OpenSearch on loopback ports 3306, 6379, 6380 and 9200.
2. Copy the application into the Docker volume
   `phrust-isolation-shop-code`, mounted at `/tmp/shop` and writable by the
   runner's UID and GID. Keep the fixture source read-only. Generate a
   test-only deployment configuration for those local services, disable
   outgoing mail and the `full_page` cache, and leave the other application
   caches enabled. Set both base URLs to `https://mcube.test:9443/`.
3. Import the app configuration and rebuild `catalogsearch_fulltext` against
   the isolated search service. Check the restored counts and FPC state.
   The helper's `check` and `down` commands require the label
   `phrust.bench-shop=disposable` on both resources.

## Run

With the local fixture format, use a fresh output directory and an existing
Linux build of Phrust 1.1.0. Pick disjoint CPU sets appropriate to your host.
The recorded configuration used server CPUs 0–7, client CPUs 8–11 and
service CPUs 12–15.

```sh
export BENCH_SHOP_LAB=/path/to/sanitized-fixture
export BENCH_SHOP_RUNTIME=your-local-service-image
export BENCH_SHOP_CPUS=12-15
bash bench/isolation_shop.sh up
bash bench/isolation_shop.sh check
mkdir -p target/bench-110
CGO_ENABLED=0 go build -trimpath -o target/bench-110/load bench/isolation_load.go
python3 -B bench/isolation.py --apps shop --phrust target/release/phrust \
  --warm 5 --seconds 15 --rounds 4 \
  --children 32 --clients 64 --server-cpus 0-7 --client-cpus 8-11 \
  --out target/bench-110/shop
bash bench/isolation_shop.sh check
bash bench/isolation_shop.sh down
```

Both checks must print `full_page: 0`. The runner independently verifies this
before and after the trials and writes `fpc.log` in the output directory.
It creates a new application container per trial, sharing only the services'
network namespace and the disposable app volume. It sets `EMCUBE_ROOT=/tmp/shop`,
`EMCUBE_AREA=frontend` and `EMCUBE_DIAGNOSTICS=1`. The HTTP listener uses
`127.0.0.1:8080`, Phrust metrics use port 9080 and FPM uses port 9000.

## Response checks

The [client](isolation_load.go) sends HTTP/1.1 GET requests to
`/consumer-electronics/computers-displays/laptops.html` with
`Host: mcube.test:9443` and `X-Forwarded-Proto: https`. The connection is
local HTTP. Each response must have status 200, at least 50,000 bytes,
`Laptops`, `Vantori`, `stylesheet` and at least eight `data-product-id`
markers. The initial smoke checks found 12 markers in every mode.

Worker responses also require `X-Emcube-Canary: clean`,
`X-Emcube-Unreset: 0`, `X-Emcube-Session-Lock-Timeouts: 0` and
`X-Emcube-Session-Backend: redis`. The client does not retain cookies,
follow redirects or retry a failed request. This measures anonymous
category rendering. It does not establish checkout or session isolation.
