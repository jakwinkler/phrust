# PHP benchmarks

## Phrust 1.1.0 behind nginx

**22 December 2026 · Phrust 1.1.0-dev · nginx 1.30.8 · PHP 8.5.13 NTS.**
Medians of four six-second runs with 64 connections. The first three
paths shared the same four PHP-FPM children. The slot count limits how
many requests Phrust can forward at once.

| After nginx | Tiny PHP req/s | Symfony req/s | Laravel req/s |
|---|---:|---:|---:|
| Direct PHP-FPM | 145,363 | 4,786 | 3,542 |
| Phrust → FPM, 4 slots | 75,508 | 4,896 | 3,654 |
| Phrust → FPM, 64 slots | 76,579 | 4,842 | 3,546 |
| Phrust workers | 107,900 | 26,733 | 12,419 |

With four slots, forwarding nearly halved throughput for a two-byte
response. Symfony and Laravel stayed within a few percent of direct
FPM, with an extra 27.5 and 20.4 µs of server CPU per request respectively
in the paired comparison. Four resident workers reused the application.
On these anonymous user checks, their throughput reached **5.6×** that
of direct FPM on Symfony and **3.5×** on Laravel.

[Explore the interactive chart](assets/1.1.0-gateway.html) or
[review latency, CPU, all 96 samples and the reproduction steps](gateway-benchmark.md).

## Process isolation in Phrust 1.1.0

[Compare 32 resident workers with 32 single-use children](1.1.0-benchmarks.md)
on Magento with emCube, Symfony and Laravel. The `1.1.0-dev` study also measures
request-cycle and nginx with PHP-FPM. It separates under-load memory,
post-load PSS and whole-container peaks. These runs use separate PHP
processes and different routes from the four-thread comparison below.

The [synthetic checkout test](1.1.0-benchmarks.md#how-much-ram-did-1024-checkout-processes-use)
tracks 1,024 distinct PHP processes through 32 checkout slots alongside
32 resident catalog workers. The checkout pool measured 35.6 MiB of PSS
while occupied and 24.3 MiB one second after the last response.

## Earlier releases and experiments

**Phrust 1.0.1 vs 1.0.0** · On matching PHP 8.5.13 packages, the median
of twelve 60-second runs fell from 37,488 to 37,392 req/s on Symfony
(−0.25%) and from 26,526 to 26,462 on Laravel (−0.24%). Shorter runs
favored 1.0.1. See the [release checks](1.0.1.md#release-checks) for CPU,
memory, the shorter comparison and individual measurements.

For RC2, see [Magento, Symfony and Laravel by mode](rc2-modes.md),
the [native worker comparison](rc2-workers.md) and
[experimental AMPHP results](rc2-multi.md). The AMPHP study uses different
routes and includes a deliberate HTTP wait. Compare configurations within each study.

## Phrust vs FrankenPHP

**In RC1, Phrust served 4.1% more requests per second on Symfony and 3.1% more on
Laravel.** It used 12.7% and 10.5% fewer CPU cycles per request, respectively.
The Laravel throughput ranges overlapped.

### 2026-12-13 RC1 worker performance

Phrust 1.0.0-rc1 **in-process** vs FrankenPHP 1.12.7 **worker**. Each server
ran four PHP 8.5.9 ZTS workers in one process with 64 persistent connections.
Each value is the median of five 10-second runs after warmup.

| Route | Server | Req/s | p95 ms | PSS MiB | Cycles/req | CPU µs/req |
|---|---|---:|---:|---:|---:|---:|
| Symfony 7.4 `/whoami` | Phrust | 37,663 | 1.909 | 69.8 | 607,885 | 118.0 |
| Symfony 7.4 `/whoami` | FrankenPHP | 36,172 | 2.100 | 154.9 | 696,506 | 135.6 |
| Laravel 13 `/up` | Phrust | 25,458 | 2.786 | 59.1 | 873,667 | 169.3 |
| Laravel 13 `/up` | FrankenPHP | 24,699 | 2.970 | 143.9 | 975,650 | 189.7 |

PSS measures the server’s share of resident memory after each run.
**Phrust loaded 36 PHP extensions and FrankenPHP loaded 78.** This can
affect both memory and CPU cost. Neither route used sessions or shared storage.

## What isolation do you get?

| Phrust mode | Request lifecycle | Trade-off |
|---|---|---|
| **In-process worker (measured)** | Warm app per PHP thread | A native crash can stop the whole server. |
| Process worker | Warm app per child process | A crashed child restarts independently. Default dispatch adds a socket hop. |
| Request-cycle (default) | Fresh PHP request in a reused process | The app boots each time, as in FrankenPHP classic. |
| Fork-per-request | Fresh child from a preloaded parent | Forking and copy-on-write have a cost. |

In both worker modes Phrust [resets PHP session state](shared-store.md).
Your app must [reset its own services](worker-mode.md#what-it-asks-of-your-application).

[Reproduce the results](benchmark-method.md) · [All 20 runs](https://phrust.dev/benchmarks.json) ·
[CSV](https://phrust.dev/benchmarks.csv)

<a name="2026-08-21--magento-against-the-stack-people-actually-run"></a>
<a name="2026-12-13-production-hardening"></a>

The [benchmark history](benchmark-history.md) includes earlier [Magento](benchmark-history.md#2026-08-21--magento-against-the-stack-people-actually-run)
and [storage](benchmark-history.md#2026-12-13-production-hardening) experiments.
