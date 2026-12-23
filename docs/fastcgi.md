# Route requests to PHP-FPM

**Requires [Phrust 1.1.0 or later](1.1.0.md#install-or-upgrade)** and a
local PHP-FPM service. Phrust connects to the pool you configure.

Use an existing PHP-FPM pool for one area of a site while Phrust handles
the rest. For example, a store can keep catalog workers warm, give each
checkout request a fresh PHP process and run the admin area with FPM's
own extensions, memory limit and Unix account.

For the browser-facing HTTPS connection, use the [nginx, Apache or H2O
reverse proxy examples](deployment.md#reverse-proxy-setup). That proxy
speaks HTTP to Phrust. Only the hop from Phrust to PHP-FPM uses FastCGI.

If you already have a [mixed configuration](1.1.0.md#mixed-configuration)
and a local PHP-FPM socket, add one route to `phrust.toml`.

```toml
[[pool.route]]
prefix = "/admin"
mode = "fastcgi"
socket = "/run/php/magento-admin.sock"
```

**You do not pass a user or group to Phrust.** Phrust connects to this
Unix socket and sends one FastCGI request. PHP-FPM starts, reuses and
retires its own processes. A new connection can reach a previously used
FPM child. Choose `single-use` when Phrust must enforce one request per
process.

For an existing Magento site, see [translating nginx FastCGI rules](#magento-and-nginx)
and the [parameter reference](#fastcgi-parameters).
For the cost of forwarding through Phrust, see the
[nginx and PHP-FPM benchmark](gateway-benchmark.md). It compares two
concurrency limits against the same four PHP-FPM children.

## Try it locally

From the root of the [1.1.0 checkout](https://github.com/jakwinkler/phrust/tree/v1.1.0),
run the integration test against a private PHP-FPM pool. It uses temporary files, a Unix
socket and a loopback HTTP listener. It needs no system PHP-FPM service
or shop installation.

```sh
docker compose build dev
docker compose run --rm --no-deps dev bash -ec '
  cargo build --locked --release -p phrust
  python3 -B tests/fastcgi.py target/release/phrust
'
```

The [test fixture](https://github.com/jakwinkler/phrust/blob/v1.1.0/tests/fastcgi.py)
checks controller metadata, cookies, binary uploads, HTTP status and
process reuse. It also stops and restarts its private FPM service to
verify that native routes stay available and FPM recovers.

### Verify sessions across backends

For an application-level check, use a disposable checkout with the
Symfony and Laravel fixtures installed by `bash tests/setup-apps.sh`.
Run this in the development container as the unprivileged user that
owns the fixtures. Both backends need write access to session files.

```sh
python3 -B tests/fastcgi.py target/release/phrust --frameworks
```

In this test PHP-FPM handles login, logout and the Symfony admin page.
A resident Phrust worker handles `/whoami`. The clients alternate two
signed-in users and a guest. The Symfony test checks that only the admin
user sees the protected page. The Laravel test logs out one user and
checks the other user's session still works. Each test checks the
per-pool dispatch counters as well as the application response.

## Configure PHP-FPM

Keep an existing pool if it already serves the correct application.
Otherwise, place a pool definition in the directory your FPM service
includes. This Linux example assumes the `magento-admin` user and group,
the `phrust` service group and the `/run/php` directory already exist.

```ini
[magento-admin]
user = magento-admin
group = magento-admin

listen = /run/php/magento-admin.sock
listen.owner = magento-admin
listen.group = phrust
listen.mode = 0660

pm = dynamic
pm.max_children = 8
pm.start_servers = 2
pm.min_spare_servers = 1
pm.max_spare_servers = 4
pm.max_requests = 500
```

- `user` and `group` select the account that executes PHP. `listen.*`
  controls the socket. The Phrust service needs permission to traverse
  its parent directories and connect to the socket. Check any configured
  FPM ACLs because they can override the owner and group settings.
- `pm.max_children` caps the number of FPM children. In this example a
  child can handle up to 500 requests. The FPM default for `pm.max_requests`
  is zero, allowing unlimited reuse. Setting it to one asks FPM to
  replace the child after each request. Phrust cannot verify that setting.
  See the [PHP-FPM pool directive reference](https://www.php.net/manual/en/install.fpm.configuration.php).
- Keep socket access private. Any code running with the same socket
  permissions as Phrust may also be able to connect. A separate FPM
  account alone cannot isolate mutually untrusted applications.

Check the configuration with `php-fpm -t`, using your service's binary
and configuration path. Reload the PHP-FPM service, then confirm the
socket exists with `ls -l /run/php/magento-admin.sock`.

## Configure Phrust

This example assumes the store's public controller is
`/srv/shop/pub/index.php`, the catalog has a tested worker script and
an upstream proxy handles assets. Replace the paths with your own,
including the store's actual admin prefix.

```toml
[server]
listen = "127.0.0.1:8080"
status_listen = "127.0.0.1:9080"
request_timeout = 60

[php]
docroot = "/srv/shop/pub"
index = "index.php"

[routing]
discover = false

[pool]
mode = "single-use"
children = 4

[[pool.route]]
prefix = "/catalog"
mode = "worker"
worker = "/srv/shop/phrust-worker.php"
methods = ["GET", "HEAD"]
children = 16

[[pool.route]]
prefix = "/checkout"
mode = "single-use"
children = 8

[[pool.route]]
name = "admin"
prefix = "/admin"
mode = "fastcgi"
socket = "/run/php/magento-admin.sock"
children = 4
```

| Request | Where PHP runs |
|---|---|
| `GET /catalog/shoes` or `HEAD /catalog` | Resident catalog worker |
| `POST /catalog/shoes` | Fresh child in the default pool |
| `GET /checkout` or `POST /checkout/address` | Fresh child in the checkout pool |
| `GET /admin` or `POST /admin/orders` | External PHP-FPM pool |
| `GET /administrator` | Default pool because the prefix ends at a path segment |

**Every method on a matching FastCGI route goes to FPM.** This includes
POST. To keep every dynamic POST on a fresh native process, follow the
[method isolation example](1.1.0.md#http-method-isolation) without
reusable routes that accept POST.

### Route settings and limits

- Use `fastcgi` only in `[[pool.route]]`. The default `[pool]` must use a
  native mode. Mixed plans require master dispatch, a document root
  and explicit modes on every route. Use an absolute Unix socket path.
  Phrust 1.1.0 supports neither TCP nor remote path mapping.
- Choose a segment `prefix` or a `name` and
  [list of selectors](1.1.0.md#several-paths-one-pool). When rules
  overlap, `single-use` wins over `request-cycle`, which wins over
  `fastcgi`, which wins over `worker`. This precedence applies before
  path specificity. Phrust uses the default pool only when no explicit rule
  matches or a worker's method allowlist excludes the request.
- Optional `children` limits concurrent FastCGI exchanges per route in
  this Phrust instance. It defaults to four. Two instances with four
  slots each can together occupy eight FPM children. Include other
  callers and routes sharing the same socket when sizing capacity.
- Omit `methods`, `worker`, `request_format`, `requests_per_child` and
  `env` on FastCGI routes. Set the PHP version, extensions, process
  environment and base INI values in the FPM service. To supply additional
  FastCGI parameters, use [`[pool.route.fastcgi.params]`](#fastcgi-parameters)
  on the route. Embedded PHP settings and worker lifecycle callbacks stay
  local to Phrust.

### Controller and application state

By default Phrust resolves the public controller under `php.docroot` and
sends its absolute path as `SCRIPT_FILENAME`. The optional route `index` overrides
`php.index`. Phrust sends the canonical document root, so both processes
need to see the same application at the resolved path, including inside
containers or an FPM chroot. Check file access for both accounts.

For `GET /admin/orders?sort=date` in the example, `$_SERVER` includes
the following values.

| Key | Value |
|---|---|
| `DOCUMENT_ROOT` | `/srv/shop/pub` |
| `SCRIPT_FILENAME` | `/srv/shop/pub/index.php` |
| `SCRIPT_NAME` | `/index.php` |
| `PATH_INFO` | `/admin/orders` |
| `REQUEST_URI` | `/admin/orders?sort=date` |
| `QUERY_STRING` | `sort=date` |

Phrust supplies the decoded body length in `CONTENT_LENGTH`, including
for chunked uploads. It joins incoming `Cookie` fields with a semicolon
and a space. Each `Set-Cookie` response header remains separate. Request headers
with underscores or punctuation other than hyphens, hop-by-hop fields
and `Proxy` are omitted. Phrust handles HTTP framing itself.

With [discovery](configuration.md#discover) enabled, Phrust still serves
eligible static files and keeps configured generated assets in the
dedicated fallback pool. A different PHP script discovered under a
FastCGI prefix receives a 404. Only the selected controller reaches FPM.

Use a session backend both PHP installations can access if users move
between them. Match cookie settings, session serialization and locking,
and verify a round trip through both pools. PHP-FPM does not load the
embedded [Phrust store](shared-store.md) automatically. Phrust buffers
requests and responses, so check both its [request limits](configuration.md#request-limits)
and FPM's PHP limits for uploads and large responses.

## Magento and nginx

Start with the `nginx.conf.sample` from the exact version you deploy.
Magento's [upstream sample](https://github.com/magento/magento2/blob/011a4d0a5ad75945b2573ad01cd5815b1e4f6c52/nginx.conf.sample)
uses `pub/` for the storefront and describes separate setup and update
entry points. Check which scripts are actually present. The Magento
`2.4-develop` checkout reviewed here (`011a4d0a`) has `setup/index.php`
and no `update/index.php`. The sample denies access to setup by default.
**Leave both maintenance routes disabled on a public storefront.**

### Public controller

Keep `php.docroot = "/srv/shop/pub"`. To apply the sample's main PHP
settings to the admin route in the [mixed example](#configure-phrust),
put these tables directly after that route, before the next
`[[pool.route]]`. The settings belong to that one route.

```toml
[pool.route.fastcgi]
connect_timeout = 600
read_timeout = 600

[pool.route.fastcgi.params]
SCRIPT_FILENAME = "$document_root$fastcgi_script_name"
DOCUMENT_URI = "$fastcgi_script_name"
PATH_INFO = ""
PHP_FLAG = "session.auto_start=off\nsuhosin.session.cryptua=off"
PHP_VALUE = "memory_limit=756M\nmax_execution_time=18000"
MAGE_MODE = "production"
```

These are sample values. Size the memory limit and execution time for
your own pool. Omit `MAGE_MODE` when Magento manages deployment mode
itself. The explicit `SCRIPT_FILENAME` line restates Phrust's default.

The two optional URI mappings reproduce the CGI values after nginx
internally rewrites a public URL to the front controller. They change
the metadata passed to PHP after Phrust has selected a route. For
`GET /admin/orders?sort=date`, the application receives these values.

| Parameter | Default | With the two mappings |
|---|---|---|
| `REQUEST_URI` | `/admin/orders?sort=date` | `/admin/orders?sort=date` |
| `DOCUMENT_URI` | `/admin/orders` | `/index.php` |
| `PATH_INFO` | `/admin/orders` | Absent |
| `QUERY_STRING` | `sort=date` | `sort=date` |

Omit `DOCUMENT_URI` and `PATH_INFO` to retain the defaults. Phrust
rejects `PATH_INFO = ""` when `split_path_info` is set.

Remove `suhosin.session.cryptua=off` if Suhosin is absent. In the
PHP-FPM 8.5.13 development image, the unrecognized setting appeared
in the forwarded parameters but `ini_get('suhosin.session.cryptua')`
returned `false`. PHP still applied the memory and execution limits.

| nginx setting | Phrust equivalent |
|---|---|
| `fastcgi_pass` | `socket` on the route points directly to a Unix socket. |
| `root` and `fastcgi_index` | `php.docroot` and a fixed route `index`. A separate FastCGI `docroot` can select an existing controller outside the public tree. |
| `include fastcgi_params` | Phrust builds [CGI parameters](#fastcgi-parameters) automatically. No nginx include file is needed. |
| `fastcgi_param` | Add string values to `[pool.route.fastcgi.params]`. |
| `fastcgi_split_path_info` | Use [`split_path_info`](#a-controller-outside-pub) to validate a script path and suffix. |
| `fastcgi_connect_timeout` and `fastcgi_read_timeout` | Set [`connect_timeout` and `read_timeout`](#fastcgi-timeouts) in seconds. Write `600` for `600s`. |
| `fastcgi_buffer_size` and `fastcgi_buffers` | Phrust uses its own [buffer limits](configuration.md#request-limits). These nginx knobs have no direct equivalent. |

The sample's main PHP rule also names `get.php`, `static.php`,
`errors/report.php`, `errors/404.php`, `errors/503.php` and
`health_check.php`. Each FastCGI route executes one fixed script.
Give an additional entry point its own route and `index` only if you
intend to expose it. Existing [generated asset rules](configuration.md#routingfallback)
still require `pool.fallback_children` in a mixed plan. Keep nginx's
media restrictions, maintenance access controls, redirects and caching
rules at the appropriate layer. A FastCGI route does not import them.

### A controller outside pub

For a **private compatibility test only**, suppose the installation
already has `/srv/shop/update/index.php`. The following example combines
the update path split with the PHP limits from the sample's setup
section. Those limits are optional. Omit this entire route if the script
is absent. Phrust checks the configured script at startup.

```toml
[[pool.route]]
prefix = "/update/index.php"
mode = "fastcgi"
socket = "/run/php/magento-update.sock"
index = "update/index.php"

[pool.route.fastcgi]
docroot = "/srv/shop"
split_path_info = '^(/update/index\.php)(/.+)$'
connect_timeout = 600
read_timeout = 600

[pool.route.fastcgi.params]
SCRIPT_FILENAME = "$document_root$fastcgi_script_name"
PATH_INFO = "$fastcgi_path_info"
PHP_FLAG = "session.auto_start=off\nsuhosin.session.cryptua=off"
PHP_VALUE = "memory_limit=756M\nmax_execution_time=600"
MAGE_MODE = "production"
```

The route's absolute `docroot` changes the base for its fixed controller.
It leaves the public root, static file lookup and configured asset
fallbacks in place. It never makes the rest of `/srv/shop` a public
file tree. Keep the script and socket accessible to the correct accounts.

The [nginx split directive](https://nginx.org/en/docs/http/ngx_http_fastcgi_module.html#fastcgi_split_path_info)
uses two captures. Phrust checks the entire decoded request path, without
the query string. The first capture must be `/` followed by the configured
`index` and the second must be the remaining suffix beginning with `/`.
A bare controller URL is valid without a suffix. A mismatch on this
selected route returns 404 before contacting FPM.
Use [Rust regular expression syntax](1.1.0.md#several-paths-one-pool)
and a TOML literal string to preserve the backslash in `\.php`.
Phrust rejects invalid expressions, patterns over 4,096 bytes and
patterns with a capture count other than two at startup.

| Request path | `SCRIPT_NAME` | `PATH_INFO` |
|---|---|---|
| `/update/index.php` | `/update/index.php` | Absent |
| `/update/index.php/jobs/42?dry=1` | `/update/index.php` | `/jobs/42` |
| `/update/index.php/` | 404 because `/.+` requires a character after the slash | No dispatch |

For the second request, FPM runs `/srv/shop/update/index.php` with
`DOCUMENT_ROOT=/srv/shop` and `QUERY_STRING=dry=1`. The suffix affects
`PATH_INFO` while the selected script stays fixed. A URL outside the
prefix goes through normal route selection.

### FastCGI parameters

Phrust supplies script, request and connection metadata automatically.
In addition to the [controller values](#controller-and-application-state),
the defaults include the decoded `DOCUMENT_URI`, `REDIRECT_STATUS=200`,
`REQUEST_SCHEME=http`, the peer's `REMOTE_ADDR` and `REMOTE_PORT`, and
the listener's `SERVER_ADDR` and `SERVER_PORT`. `SERVER_NAME` comes from
the Host header without its port. The plain HTTP listener leaves `HTTPS`
unset.

For a listener reached **only** through a trusted TLS terminator serving
one hostname, add these literal settings to the existing parameter table.

```toml
[pool.route.fastcgi.params]
HTTPS = "on"
REQUEST_SCHEME = "https"
SERVER_NAME = "shop.example.com"
SERVER_PORT = "443"
MAGE_RUN_CODE = "default"
MAGE_RUN_TYPE = "store"
```

Define each TOML table once per route. `HTTPS` and `REQUEST_SCHEME` must
agree if both are set. Use a numeric string for `SERVER_PORT` between
1 and 65535. Automatic parameters are protected except for these four
static overrides, the [public controller mappings](#public-controller)
and equivalent expressions such as `PATH_INFO = "$fastcgi_path_info"`.
The request cannot select a script filename.

Custom names must start with an uppercase ASCII letter and contain only
uppercase ASCII letters, digits and underscores. The prefixes `HTTP_`
and `FCGI_` are reserved, as are `GATEWAY_INTERFACE`, `SERVER_SOFTWARE`,
`PATH_TRANSLATED`, `PHP_ADMIN_VALUE` and `PHP_ADMIN_FLAG`. Keep the table
within 128 entries and 128 KiB of names and values. Expanded custom
parameters share a 128 KiB budget per request.

Use `$name` or `${name}` in custom string values. Write `$$` for a literal
dollar sign. For example, `APP_METHOD = "$request_method"` adds a
parameter that contains the HTTP method. Available substitutions are
limited to the following names.

| Group | Names |
|---|---|
| Controller | `document_root`, `fastcgi_script_name`, `request_filename`, `fastcgi_path_info` |
| Request | `request_uri`, `uri`, `document_uri`, `query_string`, `request_method` |
| Connection | `scheme`, `https`, `remote_addr`, `remote_port`, `server_addr`, `server_port`, `server_name`, `server_protocol` |
| Body | `content_type`, `content_length` |

Use **literal INI assignments** for `PHP_VALUE` and `PHP_FLAG`. Each
line has the form `name=value`. Dollar signs are invalid in both fields.
Use boolean values such as `on` and `off` for `PHP_FLAG`. TOML double
quotes turn `\n` into a newline. PHP-FPM's [FastCGI configuration parser](https://github.com/php/php-src/blob/PHP-8.5/sapi/fpm/fpm/fpm_main.c)
reads `PHP_VALUE`. Phrust forwards `PHP_FLAG` and also prepends its
assignments to `PHP_VALUE` so FPM applies them. Explicit `PHP_VALUE`
assignments follow the flags.

**Use a separate FPM pool and socket for different PHP settings.**
The [PHP-FPM manual](https://www.php.net/manual/en/install.fpm.configuration.php)
warns that `PHP_VALUE` can override pool settings and persist for later
requests in the same child. Keep common settings in FPM whenever possible
and check effective INI values in a private fixture. Phrust logs a startup
warning if two configured routes use the same socket path with different
INI assignments. It cannot detect other clients of that socket.

### FastCGI timeouts

Both optional timeouts are positive integers in seconds. The ten-second
Phrust admission queue deadline still applies before connecting.

| Route options | Time budget after admission |
|---|---|
| Neither | `server.request_timeout` covers the connection and the whole exchange together. |
| `connect_timeout` only | A separate connection deadline, followed by `server.request_timeout` for the exchange. |
| `read_timeout` | After the upload to FPM finishes, limits the wait for data and the idle time between reads. Sending still uses `server.request_timeout`. The connection has its own `server.request_timeout` budget unless `connect_timeout` is set. |

Like [nginx's read timeout](https://nginx.org/en/docs/http/ngx_http_fastcgi_module.html#fastcgi_read_timeout),
an explicit `read_timeout` can allow the total exchange to exceed that
duration while data keeps arriving. Phrust still buffers the response.
Set PHP and FPM execution limits separately and account for how long a
slow request can occupy one of the route's slots.

## Monitoring

Start Phrust and test a harmless request to each route
in a private environment.

```sh
phrust serve --config /etc/phrust.toml
```

In another terminal, check the two listeners configured above.

```sh
curl -fsS http://127.0.0.1:9080/ready
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/admin
curl -fsS http://127.0.0.1:9080/metrics | grep 'pool="admin"'
```

Expect `phrust_pool_policy_info{pool="admin",mode="fastcgi"} 1` and an
increase in `phrust_requests_total` for the admin pool. Confirm the
application response and the FPM access log, if enabled. In a disposable
test controller, [`PHP_SAPI`](https://www.php.net/manual/en/function.php-sapi-name.php)
reports `fpm-fcgi` on this route. Keep diagnostic output off public pages.

- `/health` checks the HTTP master. `/ready` also connects to each FPM
  socket and closes it without executing PHP. The full readiness check
  has one second to finish. A failed connection or expired check makes
  readiness return 503 for the service, even when native routes still
  work. Check a real application endpoint separately.
- `phrust_pool_children` and `phrust_pool_busy` report Phrust's configured
  and occupied slots. Watch `phrust_pool_queued`,
  `phrust_request_failures_total` and `phrust_worker_timeouts_total`.
  External pools have no `phrust_pool_live` or zygote restart series.
  Use FPM's own monitoring for child counts and internal queues.

## Failure handling

Phrust never retries a failed FastCGI request or redirects it to a
native pool. An ordinary PHP application response keeps its HTTP status.
Configure PHP and FPM error logs directly. Phrust discards FastCGI
standard error output.

| Phrust response | What to check |
|---|---|
| 400 Bad Request | One encoded FastCGI parameter exceeds 65,535 bytes, including length prefixes, or expanded custom parameters exceed 128 KiB. Check large headers and repeated substitutions. |
| 404 Not Found | A selected route's `split_path_info` did not match the fixed controller and suffix, or public script resolution refused the path. |
| 502 Bad Gateway | Missing socket, permissions, stopped FPM service, early disconnect or invalid FastCGI response. Check both logs and the [response limits](configuration.md#request-limits) of 64 KiB and 256 lines for headers and 32 MiB for the body. |
| 503 Service Unavailable | The upload budget was full or Phrust could not reserve capacity within the ten-second queue deadline. Inspect queue and busy metrics. |
| 504 Gateway Timeout | A [FastCGI deadline](#fastcgi-timeouts) expired. Check FPM load and PHP execution times. |

Closing the connection cannot guarantee cancellation. PHP may finish a
write after a timeout, disconnect or Phrust shutdown. Reconcile the
operation before retrying it. Manage execution limits and restarts in
PHP-FPM independently. To roll back, restore the previous route plan
and restart Phrust after checking that the remaining pools have enough
capacity.
