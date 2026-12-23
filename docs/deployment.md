# Deploying Phrust

## Reverse proxy setup

Choose **one** HTTPS proxy on the same host as Phrust. Jump to
[nginx](#nginx), [Apache](#apache) or [H2O](#h2o). Each example accepts
HTTPS on port 443 and sends HTTP/1.1 to Phrust on port 8080. The proxy
handles the certificate and any browser-facing HTTP/2 or HTTP/3 support.

Merge these settings into your existing `phrust.toml`. Keep the status
listener on loopback. Only the application port belongs in the proxy.

```toml
[server]
listen = "127.0.0.1:8080"
status_listen = "127.0.0.1:9090"
```

```sh
phrust serve --config phrust.toml
```

Forward the whole site so Phrust can serve static files and
[choose a pool by URL and method](1.1.0.md#http-method-isolation).
Remove competing PHP handlers and front-controller rewrites from this
virtual host. If you also use [PHP-FPM routes](fastcgi.md), Phrust
connects to the FPM socket after selecting a route.

Replace `example.com` and both certificate paths below. Use the certificate
chain and matching private key for your host. These examples listen on 443
only. The commands assume Debian 12 and a running proxy service.

### nginx

Save [nginx.conf](https://phrust.dev/examples/proxies/nginx.conf) as
`/etc/nginx/conf.d/phrust.conf`. Leaving the URI off
[`proxy_pass`](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_pass)
preserves the original request URI for Phrust.

```nginx
server {
    listen 443 ssl;
    server_name example.com;
    ssl_certificate     /etc/ssl/phrust/example.com.crt;
    ssl_certificate_key /etc/ssl/phrust/example.com.key;

    client_max_body_size 32m;

    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_read_timeout 90s;
    }
}
```

```sh
sudo nginx -t && sudo systemctl reload nginx
```

### Apache

Save [apache.conf](https://phrust.dev/examples/proxies/apache.conf) as
`/etc/apache2/sites-available/phrust.conf`.
[Apache mod_proxy](https://httpd.apache.org/docs/2.4/mod/mod_proxy.html)
preserves the public host with `ProxyPreserveHost On` and adds the
client address. Move any required `.htaccess` rules into the virtual host
or your Phrust routing configuration.

```apache
<VirtualHost *:443>
    ServerName example.com
    SSLEngine on
    SSLCertificateFile /etc/ssl/phrust/example.com.crt
    SSLCertificateKeyFile /etc/ssl/phrust/example.com.key

    LimitRequestBody 33554432
    ProxyRequests Off
    ProxyPreserveHost On
    RequestHeader set X-Forwarded-Proto "https"
    RequestHeader unset X-Forwarded-For
    ProxyAddHeaders On
    ProxyPass        "/" "http://127.0.0.1:8080/" timeout=90
    ProxyPassReverse "/" "http://127.0.0.1:8080/"
</VirtualHost>
```

```sh
sudo a2enmod ssl headers proxy proxy_http
sudo a2ensite phrust.conf
sudo apache2ctl configtest && sudo systemctl reload apache2
```

### H2O

Use [h2o.conf](https://phrust.dev/examples/proxies/h2o.conf) as a standalone
`/etc/h2o/h2o.conf`. On an existing multi-site installation, keep the current
listeners and merge the new host into `hosts`.
[H2O](https://h2o.examp1e.net/configure/proxy_directives.html) adds the
forwarded scheme and client address by default. Its I/O timeout uses
milliseconds.

```yaml
listen:
  port: 443
  ssl:
    certificate-file: /etc/ssl/phrust/example.com.crt
    key-file: /etc/ssl/phrust/example.com.key

limit-request-body: 33554432
hosts:
  "example.com":
    paths:
      "/":
        proxy.preserve-host: ON
        proxy.timeout.io: 90000
        proxy.reverse.url: http://127.0.0.1:8080/
```

```sh
sudo h2o -t -c /etc/h2o/h2o.conf && sudo systemctl reload h2o
```

### Verify HTTPS

In a second terminal on the proxy host, replace `example.com` with the
certificate hostname. The final request reaches your local proxy before
you change DNS.

```sh
curl -fsS http://127.0.0.1:9090/ready
curl -i -H 'Host: example.com' http://127.0.0.1:8080/
curl -i --resolve example.com:443:127.0.0.1 https://example.com/
```

Expect `ready` and the application page or intended redirect. If only
the HTTPS request gives a 502, first check that the proxy can reach
`127.0.0.1:8080`. Verify a real dynamic route and a static file as well.

- **Repeated HTTPS redirects** can mean that the application sees the
  internal HTTP hop. PHP receives `HTTP_X_FORWARDED_PROTO` and
  `HTTP_X_FORWARDED_FOR` as headers. `REMOTE_ADDR` identifies the proxy,
  and the forwarded scheme does not set PHP's `HTTPS` variable. Configure
  your framework to trust these headers from the known proxy. For Magento,
  check the HTTPS offload header and secure base URL. Account for extra
  hops if you put a CDN in front.
- **Upload limits and timeouts** apply at each hop. The examples match
  Phrust's 32 MiB request body limit and use 90-second proxy I/O timeouts.
  Check PHP upload limits and allow time for queueing as well as execution
  when changing [request deadlines](configuration.md#request-limits).

We tested Phrust 1.1.0 with nginx 1.22.1, Apache 2.4.72 and H2O 2.2.5
on Debian 12. To repeat the checks with a standalone Linux build, run
`bash tests/ci/proxies.sh /absolute/path/to/phrust` from the repository root.
It starts each proxy in a disposable Docker container, creates a temporary
certificate and checks the host, scheme, client address, method, URI and
body that reach PHP.

## Choose a mode before anything else

| | use when | costs |
|---|---|---|
| `request-cycle` | you want it to work with no changes | the application's bootstrap, every request |
| `worker` | the bootstrap is expensive *and* the application resets its own state | a worker script, and state discipline |
| [`single-use`](1.1.0.md#what-single-use-isolation-guarantees) | each PHP request should run in a fresh child | application startup and process replacement per request |
| [`fastcgi`](fastcgi.md) (routes only) | an existing PHP-FPM pool handles selected URLs | an extra hop and a separately managed FPM service |
| `fork-per-request` | a standalone application can safely inherit a booted PHP process | fork and copy-on-write costs per request |

Start with `request-cycle`, the default, for an existing PHP application.
It follows PHP-FPM's request lifecycle. Keep Magento and WordPress on
request-cycle until you can verify a [worker reset strategy](worker-mode.md).

With [mixed pools](1.1.0.md#mixed-configuration), the HTTP master can
select a worker, request-cycle, single-use or FastCGI route on each
request. Size each native pool separately and account for external
FPM capacity. See the [nginx comparison](gateway-benchmark.md).

## Stopping, and why the grace matters

```toml
[server]
shutdown_grace = 30
```

On `SIGTERM` phrust stops accepting, lets in-flight requests finish, and exits.
Set the grace above your slowest legitimate request and below your deployment's
patience.

Two rules the orchestrator has to agree with:

- **Its kill timeout must exceed `shutdown_grace`**, or it will `SIGKILL`
  phrust mid-drain and you get the abrupt shutdown you configured against.
  Kubernetes: `terminationGracePeriodSeconds` greater than `shutdown_grace`.
  systemd: `TimeoutStopSec`.
- **Take the instance out of the load balancer before signalling it.** Draining
  handles requests already in flight; it does not stop new ones arriving at a
  socket that is still in the pool.

If the grace expires with work outstanding, phrust logs how many requests it
abandoned and how long it allowed. Those are the two numbers that say whether to
raise the grace or fix the slow path.

**`pool.direct` has no drain.** The drain lives in the master's accept loop,
and direct mode takes the master out of the request path — in-flight requests
live in the children, where the master cannot see them. On a stop signal the
master ends the tree deliberately, in-flight requests included; a non-default
`shutdown_grace` is warned about at startup rather than silently ignored.
Deploying direct mode gracefully means draining at the layer that has the
connections: take the instance out of the balancer, wait, then signal.

### systemd

```ini
[Service]
ExecStart=/usr/local/bin/phrust serve --config /etc/phrust/site.toml
Restart=always
KillSignal=SIGTERM
TimeoutStopSec=45
```

### Kubernetes

```yaml
terminationGracePeriodSeconds: 45
readinessProbe:
  httpGet: { path: /ready, port: 9090 }
livenessProbe:
  httpGet: { path: /health, port: 9090 }
lifecycle:
  preStop:
    exec: { command: ["sleep", "5"] }   # let the endpoint removal propagate
```

## What to watch

```toml
[server]
status_listen = "127.0.0.1:9090"
```

`/metrics` is Prometheus text. **It is not authenticated** — bind it where only
the operator and the scraper can reach it.

| watch | because |
|---|---|
| `phrust_pool_policy_info` | In a mixed deployment, check the configured mode for each pool. |
| `phrust_pool_live` | Native children that have entered their accept loop. A required native pool at zero fails readiness. [Monitor PHP-FPM separately](fastcgi.md#monitoring). |
| `phrust_pool_busy` / `phrust_pool_children` | equal means saturated and requests are queueing. Nothing else can see this: by the time PHP runs, the waiting is over, so a request that queued four seconds looks instantaneous from inside the application. |
| `phrust_zygote_restarts_total` | above zero means the application crashed and was replaced. An alert, not a dashboard. |
| `phrust_request_failures_total` | dispatches that produced no response |

Pools are labelled, so a fallback or route pool saturating is distinguishable
from the default one. Restarts are labelled the same way — every zygote has its
own supervisor, and any of them can crash-loop — and the unlabelled
`phrust_zygote_restarts_total` is the **sum** across all of them, so an alert
on it fires whichever pool's application is the one crashing.

**Alert on saturation before latency.** A saturated pool is the earliest signal
that the site is running out of capacity, and it appears before response times
move, because queueing is invisible to the application.

## Sizing

Each pool serves one PHP request per child. PHP's `memory_limit` covers
only part of the footprint. Allow for the master, all zygotes and children,
extension allocations, socket buffers and temporary copies during IPC encoding
and decoding. Measure whole-tree PSS and container peak memory with the
uploads, dynamic downloads and slow readers your application expects.

The master reserves up to 128 MiB of upload payload across the site, counting
an unknown body length as 32 MiB. It reserves output capacity per pool of
32 MiB per child plus 128 MiB for outstanding writes. These are payload
budgets. Allocator overhead and temporary copies consume additional memory.
Static downloads stream from disk. See [request limits](configuration.md#request-limits).

On the [Magento category test](1.1.0-benchmarks.md), 32 emCube workers
used 2,310.8 MiB under load. A single-use pool with 32 slots used
399.8 MiB under load. Both exceeded 2.4 GiB during startup or warmup.
Check both steady use and startup peaks on your own application.

## Constraints worth knowing before you commit

These are real and documented rather than hidden. Each has a full explanation
where it belongs.

- **`pool.direct` is not for a public address.** It takes the master out of the
  request path for a ~1.85× gain, and gives up the master's ability to absorb a
  slow client. Total-time budgets bound the exposure — 5 s idle, 10 s request
  head — but N hostile connections can still occupy N children for 10 s at a
  time. Behind a connection-buffering proxy only. Mixed routing rejects
  direct mode. In legacy worker configurations, setting it alongside
  fallback or route pools produces a warning and skips those pools. A stop signal ends
  the children without a drain — see the shutdown section above.
- **`pool.preboot` refuses to start if the worker script opened a socket.** Every
  child would inherit it and their protocol streams would interleave. That is
  not a limitation to work around: it is the check working. mcube's Magento
  worker connects to Redis at boot, so preboot cannot be used with it as
  written.
- **`.user.ini` is read but not cached.** PHP caches for `user_ini.cache_ttl`;
  phrust re-reads per request, a `stat` and a small read on the hot path.
- **One worker script per pool.** An application binding an area for the life of
  a process needs `[[pool.route]]` per area — see
  [worker mode](worker-mode.md#one-worker-per-area).
- **Name the directories your application writes to.** Every `.php` under a
  document root is executable, exactly as under php-fpm, and `.htaccess` is
  never read — dotfiles are invisible by design — so the `php_flag engine off`
  that Apache deployments of Magento and WordPress rely on does not reach
  phrust. Say it in `[routing] no_execute` instead. `phrust init` writes it for
  Magento and WordPress; if you configured phrust by hand and your application
  accepts uploads, add it, because without it an upload that lands a `.php` in
  a writable directory is remote code execution.
- **PHP fatals retire the child in native modes.** The next request can
  incur a cold boot. See [the failure model](internals/failure-model.md#php-errors-and-worker-retirement).
- **[PHP-FPM routes](fastcgi.md) depend on a separate service.**
  Check shared controller paths and socket permissions before switching
  traffic. An unreachable FPM socket makes the whole service fail
  `/ready`. Coordinate PHP-FPM restarts and capacity separately.
- **Linux only.** The design depends on `fork()` semantics.

## Release and rollback

When [upgrading from 1.0.x](1.1.0.md#install-or-upgrade), update the binary
before enabling mixed routes. Restore the previous configuration with
the old binary on rollback. A 1.0.x server rejects the new fields.

1. Build both binaries from a reviewed revision with `cargo build --locked
   --release -p phrust` in the matching PHP images. Record the revision,
   PHP version, extension set, INI files and the checksum of each artifact.
   `bash tests/source_release.sh` packages the committed revision under
   `target/releases/`. For local verification, `--snapshot` also includes
   working changes and new project source files. Review the manifest with
   `tar tzf` before sharing a snapshot.
2. Run `python3 tests/rollback.py PREVIOUS_ZTS CANDIDATE_ZTS` with two
   compatible binaries. It uses a fresh temporary LMDB directory and
   checks session continuity across two restarts, including a downgrade.
   An in-memory store starts empty on a process restart. Plan for that
   when routing users between instances.
3. Start the candidate on a separate private address. Confirm `/ready`,
   exercise dynamic pages, check errors, deadlines, memory and queueing,
   and gradually increase traffic. Keep the previous binary and its own
   configuration available until the observation period ends.
4. If the checks fail, stop sending new traffic to the candidate, route
   traffic to the healthy previous version and drain the candidate with
   SIGTERM. Confirm readiness and application behavior again. Rehearse
   schema and session serialization changes separately. The rollback
   test covers Phrust's storage format only.

## Before you put a customer on it

Run a multi-hour soak with your own traffic mix before deployment.
[`bench/soak.sh`](../bench/soak.sh) uses the MCube workload and its diagnostic
headers by default. To exercise a different worker, set `DOCROOT` and
`WORKER_SCRIPT`. Choose a stable page for `PAGE_PATH`. This profile checks
status, title, minimum size and whole-tree memory. Check application-specific
state separately.

```bash
DOCROOT=/srv/app/public WORKER_SCRIPT=/srv/app/public/phrust-worker.php \
  PAGE_PATH=/ PREBOOT=false MIN_BYTES=100 HOURS=4 bash bench/soak.sh
```

- Check the application's own log during the soak, not only response codes. A
  resident application fails by degrading quietly: WordPress under worker mode
  returned HTTP 200 with the correct page title and silently missing
  stylesheets.
- Confirm the pages are byte-identical to what your current stack serves. Every
  benchmark in this repository does that first, and it has caught more problems
  than any performance measurement.
