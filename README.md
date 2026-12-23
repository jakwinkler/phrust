# Phrust

Phrust embeds PHP in a Rust HTTP/1.1 server. Run an existing PHP application
with a fresh request cycle or boot it once per worker.

**[Phrust 1.1.0](https://github.com/jakwinkler/phrust/releases/tag/v1.1.0)**
lets you [choose a process pool by URL and HTTP method](docs/1.1.0.md).
One listener can keep catalog workers warm, give each checkout request
a fresh PHP child and send admin requests to
[an existing PHP-FPM pool](docs/fastcgi.md) over a Unix socket.
[Try the mixed-pool example](docs/1.1.0.md#try-it-locally).

Workers support [CGI and native input](docs/native-request.md) and an
optional [PSR-7 adapter](php/psr7/README.md).
The optional [worker lifecycle](php/core/README.md),
[Symfony 7.4](php/symfony/README.md) and [Laravel 13](php/laravel/README.md)
packages support request cleanup and application-defined settings refresh.

Compare [nginx, PHP-FPM and resident workers](docs/gateway-benchmark.md)
on tiny PHP, Symfony and Laravel routes. See the
[32-worker memory and throughput comparison](docs/1.1.0-benchmarks.md)
for Magento with emCube, Symfony and Laravel. Inspect the
[trial measurements](bench/results/2026-12-18-isolation.csv) and
[memory samples](bench/results/2026-12-18-isolation-samples.csv).

## Install

The Linux x86-64 binary includes PHP 8.5.13 ZTS and needs glibc 2.35+ and libgcc.

```sh
curl -fsSL https://phrust.dev/install.sh | sh
```

The installer checks the archive's SHA-256 digest and installs to
`$HOME/.local/bin` or `/usr/local/bin` for root. See the [installation guide](https://phrust.dev/docs)
for PATH, upgrades and Docker, or [inspect the installer](website/public/install.sh).

To upgrade an existing installation, save the old binary and configuration
together. Install the new binary before enabling mixed routes. Restore both
files together if you roll back to 1.0.x.

```sh
curl -fsSL https://phrust.dev/install.sh | PHRUST_REPLACE=1 sh
phrust --version
```

From your PHP project, generate a configuration once and start the server.

```sh
phrust init .
phrust serve --config phrust.toml
```

[Configuration reference](https://phrust.dev/docs/configuration) ·
[Worker benchmarks](https://phrust.dev/benchmarks) · [AI agent guides](https://phrust.dev/llms.txt)

## Execution modes

| mode | isolation by | needs from the application |
|---|---|---|
| `request-cycle` (default) | PHP's request shutdown, as php-fpm does | nothing |
| [`single-use`](docs/1.1.0.md#http-method-isolation) | one fresh child per HTTP request to PHP | a public controller under `php.docroot` |
| [`fastcgi`](docs/fastcgi.md) (routes only) | PHP-FPM controls process reuse | a public controller and a local PHP-FPM socket |
| `worker` | the application, between requests | a worker script |
| `fork-per-request` | a fresh process forked from a warm zygote | an entry script that runs once |

Mixed routes use the HTTP master and separate PHP processes.
For a single worker pool, Phrust also supports [in-process PHP threads](docs/worker-mode.md#in-process-workers).
Build with ZTS PHP and add `--in-process` to run the HTTP server and PHP
workers in one process. The default keeps separate worker processes.

**[AMPHP (Experimental)](docs/amphp.md)** is an opt-in driver for
stateless, asynchronous handlers. Try the two-request PHP example, learn
what to reset between requests and see the [RC2 measurements](docs/rc2-multi.md).
The local ZTS build needs `--features amphp`. Sessions are disabled in this driver.

In [the RC1 comparison](docs/benchmarks.md#phrust-vs-frankenphp), Phrust's in-process workers
served 4.1% more requests per second on Symfony `/whoami` and 3.1% more on
Laravel `/up` than FrankenPHP workers. The PHP extension sets differed.
These results apply to the two tested routes and the shared-process model.
For independent crash recovery, benchmark the default process workers on
your own application.

See [the design](docs/superpowers/specs/2026-08-21-phrust-v2.md).

## Tested against

CI installs Symfony 7.4 and Laravel 13 and runs their adapter tests.
Magento requires a separate installation and an explicit test run. WordPress
compatibility has been checked manually. Neither has a supported worker recipe.
See [testing real applications](docs/testing-real-applications.md).

## Development

```bash
docker compose build dev
docker compose run --rm dev cargo test --workspace -- --test-threads=1
```

## Documentation

- [Development](docs/development.md) — how to build and test
- [Demo](docs/demo.md) — see a warm bootstrap with your own eyes
- [Phrust 1.1.0](docs/1.1.0.md) — route and method isolation, mixed pools and upgrades
- [PHP-FPM routes](docs/fastcgi.md) — FastCGI parameters, timeouts and controller paths
- [Benchmarks](docs/benchmarks.md) — throughput, memory, CPU and worker isolation
- [Benchmark history](docs/benchmark-history.md) — earlier experiments and corrections
- [Shared cache and sessions](docs/shared-store.md) — memory, LMDB and framework adapters
- [Testing real applications](docs/testing-real-applications.md) — Symfony, session isolation, security
- [Deployment](docs/deployment.md) — HTTPS examples for [nginx](docs/deployment.md#nginx), [Apache](docs/deployment.md#apache) and [H2O](docs/deployment.md#h2o), plus shutdown and monitoring
- [Getting started](docs/getting-started.md) — `phrust init`, and running any PHP app
- [Running Symfony](docs/running-symfony.md) — quick start, worker mode, troubleshooting
- [Running Laravel](docs/running-laravel.md) — quick start, worker mode, troubleshooting
- [Worker mode](docs/worker-mode.md) — the application boots once and serves
- [Warm boot](docs/warm-boot.md) — what it is worth, measured
- [Configuration](docs/configuration.md) — `phrust.toml`, routing, pool
- [Serving applications](docs/serving-applications.md) — document root, routing, security rules
- [Troubleshooting](docs/troubleshooting.md)
- [Design spec v2](docs/superpowers/specs/2026-08-21-phrust-v2.md) — current
- [Design spec v1](docs/superpowers/specs/2026-08-19-phrust-design.md) — superseded
- [Implementation plan](docs/superpowers/plans/2026-08-19-phrust-v1.md)
- Internals: [warm request mechanism](docs/internals/warm-request-mechanism.md) ·
  [fork model](docs/internals/fork-model.md) ·
  [superglobals](docs/internals/superglobals.md) ·
  [failure model](docs/internals/failure-model.md) ·
  [differential testing](docs/internals/differential-testing.md) ·
  [memory](docs/internals/memory.md) ·
  [SAPI lifecycle](docs/internals/sapi-lifecycle.md) ·
  [protocol](docs/internals/protocol.md)

## Licence

[MIT](LICENSE)
