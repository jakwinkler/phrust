# What does Phrust add between nginx and PHP-FPM?

**Phrust 1.1.0-dev · 22 December 2026 · Linux x86-64**

**Forwarding increased CPU time on all three workloads.** With four slots,
the whole server used an extra 24.5 µs per tiny PHP request, 27.5 µs on
Symfony and 20.4 µs on Laravel. At 64 clients the tiny response lost
47.4% of its throughput. Both framework routes stayed within a few
percent of direct FPM on the median paired comparison.

**Resident workers** delivered 5.6 times the Symfony throughput and 3.5
times the Laravel throughput of direct PHP-FPM, comparing medians. Use
workers on routes that can reset application state reliably. For an
FPM-only service, the direct nginx path had lower single-client latency
and used less CPU.
Forwarding makes sense when [one listener needs several execution
modes](1.1.0.md#mixed-configuration).

[Compare throughput, latency and CPU in the offline chart](assets/1.1.0-gateway.html).

## Which paths did we compare?

| Path | Who executes the PHP code? | Where can requests wait? |
|---|---|---|
| nginx → PHP-FPM | Four PHP-FPM children run the front controller. | The FPM socket queue. |
| nginx → Phrust → PHP-FPM | The same four children run the same controller. | Phrust limits concurrent FastCGI exchanges to 4 or 64. FPM can also queue connections. |
| nginx → Phrust workers | Four resident PHP processes reuse the application. | Phrust dispatches to the worker pool. |

Compare the first two paths to measure the cost of forwarding. That
difference includes nginx's HTTP proxy work, local TCP, Phrust's routing
and FastCGI translation, and any change in queueing. The worker path
also changes application startup and reset behavior.

## Cost of forwarding

Each row compares a [FastCGI route](fastcgi.md) with direct FPM **in the
same round**. The four-slot setting is the Phrust default. Increasing the
limit to 64 allows more requests to reach the socket while PHP is busy.
The FPM pool stays at four children throughout.

| Application | Slots | Req/s change | Range across rounds | p50 change (1 client, µs) | Server CPU change (µs/req) | Phrust CPU (µs/req) |
|---|---:|---:|---:|---:|---:|---:|
| Tiny PHP | 4 | -47.4% | -51.2% to -30.3% | +17.0 | +24.5 | 25.9 |
| Tiny PHP | 64 | -47.3% | -50.6% to -27.4% | +17.0 | +22.5 | 25.4 |
| Symfony | 4 | +2.1% | -5.4% to +3.9% | +79.5 | +27.5 | 39.8 |
| Symfony | 64 | +1.2% | -2.8% to +2.1% | +96.0 | +37.2 | 42.6 |
| Laravel | 4 | +3.2% | +1.9% to +4.5% | +250.5 | +20.4 | 46.6 |
| Laravel | 64 | +1.3% | -0.6% to +2.7% | +199.0 | +34.2 | 48.5 |

Changes are medians of four paired differences. The range shows the
lowest and highest throughput change. A range crossing zero means the
faster path varied by round. **Server CPU change** includes nginx,
Phrust and FPM. **Phrust CPU** measures just the forwarding process
tree. They differ because nginx switches upstream protocols and the
CPU time spent in FPM also varies.

For example, the default Symfony route spent 39.8 µs per request in
Phrust. Median nginx CPU fell from 26.6 to 17.9 µs per request when
nginx switched from FastCGI to HTTP. Across the whole server the median
paired increase was 27.5 µs. A busy FPM pool can keep processing
requests while Phrust handles other connections, so extra CPU work can
coexist with similar throughput.

Laravel shows the trade-off most clearly. The four-slot route handled
1.9% to 4.5% more requests per second across the four busy rounds.
With one client it added a median 250.5 µs to the round trip. This
includes scheduling and PHP execution. Raising the limit to 64 slots
did little for throughput and Laravel p95 rose from 18.569 to 21.544 ms.
Start with four slots for this pool size and measure your own traffic.

## All measured paths

11,889,679 validated requests in 96 samples.

Each number is the median of four samples except the throughput range,
which includes the slowest and fastest samples. **p50 uses one client**
to show round-trip time with minimal queueing. All other columns use
**64 concurrent clients**. p95 and p99 include time spent waiting. CPU
is the total server CPU time per completed request. The chart compares
the medians below, so its percentages can differ from the paired changes
above.

| Application | Path | Req/s | Range (req/s) | p50 (1 client, µs) | p95 (ms) | p99 (ms) | CPU (µs/req) |
|---|---|---:|---:|---:|---:|---:|---:|
| Tiny PHP | Direct FPM | 145,363 | 106,656–153,244 | 32.0 | 0.526 | 0.649 | 28.0 |
| Tiny PHP | Via Phrust, 4 slots | 75,508 | 74,347–76,686 | 48.5 | 0.913 | 0.986 | 52.4 |
| Tiny PHP | Via Phrust, 64 slots | 76,579 | 75,701–77,417 | 49.0 | 0.943 | 1.077 | 50.5 |
| Tiny PHP | Resident workers | 107,900 | 107,017–110,113 | 37.5 | 0.674 | 0.811 | 34.1 |
| Symfony | Direct FPM | 4,786 | 4,773–4,796 | 1,073.0 | 14.212 | 14.940 | 834.9 |
| Symfony | Via Phrust, 4 slots | 4,896 | 4,515–4,966 | 1,158.5 | 14.124 | 16.232 | 860.2 |
| Symfony | Via Phrust, 64 slots | 4,842 | 4,639–4,898 | 1,123.0 | 14.697 | 16.707 | 869.8 |
| Symfony | Resident workers | 26,733 | 25,821–27,678 | 172.0 | 2.899 | 3.314 | 165.5 |
| Laravel | Direct FPM | 3,542 | 3,437–3,585 | 1,276.5 | 19.718 | 21.222 | 1,127.0 |
| Laravel | Via Phrust, 4 slots | 3,654 | 3,593–3,655 | 1,503.5 | 18.569 | 20.526 | 1,147.9 |
| Laravel | Via Phrust, 64 slots | 3,546 | 3,500–3,680 | 1,480.0 | 21.544 | 24.875 | 1,169.8 |
| Laravel | Resident workers | 12,419 | 11,788–12,797 | 418.0 | 6.561 | 7.845 | 340.8 |

The direct tiny response varied from 106,656 to 153,244 req/s. Even its
slowest sample exceeded both forwarding paths. The two-byte body makes
request handling a large fraction of total work. A framework request
spends much more time in PHP.

## What was measured?

- Two nginx 1.30.8 workers handled all four listeners. nginx reused
  HTTP/1.1 connections to Phrust over loopback. Both FastCGI clients
  opened a new connection to the same Unix socket per request. No TLS,
  full-page cache or upstream retries.
- PHP 8.5.13 NTS ran with OPcache enabled and JIT disabled. The harness
  compared PHP settings and extensions on FPM and all four resident
  workers. Only the server-specific modules differed (`cgi-fcgi` and
  `phrust`). Each Phrust instance used two Tokio threads. The forwarding
  instances each had one idle native child. The harness checked that the
  default pool never handled a request.
- All requests were anonymous `GET /bench-whoami` calls. Tiny PHP
  returned `ok`. Symfony 7.4.27 resolved the firewall user. Laravel
  13.48.0 checked the session in web middleware with the array driver.
  Both frameworks returned `user=anonymous` followed by a newline.
  Their worker scripts ran the fixture reset logic and added two
  diagnostic headers. These tests cover neither database-backed
  requests nor checkout or login traffic.
- All paths for one application ran in one network-isolated container.
  On an Intel Core Ultra 7 265K, the servers shared CPUs 0–7 and the
  load client ran on CPUs 8–15. The host was a development workstation.
  Client and server CPU sets were disjoint. Other host activity and
  clock changes can still affect timings.
- Each path received an initial half-second warmup. Each measured sample
  followed another second of warmup and ran for two seconds at one
  client or six seconds at 64. Each path occupied every position once
  across four rounds. The Go client kept one outstanding request per
  connection and checked HTTP 200 and the exact body of every response.
- The runner verified Phrust dispatch counts and the sum of FPM's
  per-child request counters, excluding the status poll. It rejected
  unexpected process changes during a sample, failed dispatches,
  timeouts, queue rejections and zygote restarts.
- CPU uses Linux process-tree tick deltas for nginx and the active
  backends, excluding the client. At 100 ticks per second, short
  samples have limited precision. The JSON includes post-run proportional
  set size (PSS). Idle comparison processes share pages, so these
  snapshots cannot predict peak or standalone memory requirements.

## Verify the numbers

The raw file includes the settings, binary and fixture hashes, request
counts, per-component CPU and memory measurements and latency percentiles.
From the repository root, recompute both tables and check the guide and
offline chart with Python 3.11 or later.

```sh
python3 -B bench/gateway_report.py bench/results/2026-12-22-gateway.json
python3 -B tests/gateway_results.py
```

## Repeat the experiment

Use a disposable Linux checkout, Docker and Go. The setup script creates
fresh applications under `apps/` and refuses to overwrite an existing
installation. Fresh builds may resolve newer packages. Compare versions
and Composer lock hashes with the archived JSON. Adjust both CPU lists
to fit your host, keeping client and server cores separate.

```sh
docker build -t phrust-dev:latest -f docker/Dockerfile docker
mkdir -p target/gateway
docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp/user \
  -v "$PWD:/work" -w /work phrust-dev:latest bash tests/setup-apps.sh
docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp/user \
  -v "$PWD:/work" -w /work phrust-dev:latest cargo build --locked --release -p phrust
CGO_ENABLED=0 go build -trimpath -o target/gateway/load bench/isolation_load.go

docker run --rm --init --network none -u "$(id -u):$(id -g)" -e HOME=/tmp \
  -e BENCH_IMAGE="$(docker image inspect phrust-dev:latest --format '{{.Id}}')" \
  -v "$PWD:/work:ro" -w /work \
  -v "$PWD/target/release/phrust:/phrust:ro" \
  -v "$PWD/target/gateway/load:/load:ro" \
  -v "$PWD/apps:/fixtures:ro" -v "$PWD/target/gateway:/results" \
  phrust-dev:latest python3 -B bench/gateway.py \
    --servers 0-7 --client 8-15 --out /results/run.json
python3 -B bench/gateway_report.py target/gateway/run.json
```

The runner writes each validated sample to the output file and refuses
to overwrite a previous experiment. Use a fresh output name for each
run. Pass `--apps tiny` to skip both frameworks or `--blocks 2` to
double the number of rounds. The reporter rejects incomplete runs.

For a separate study with 32 PHP processes, including a Magento category
page, see [the process isolation benchmark](1.1.0-benchmarks.md).
