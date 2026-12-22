<?php
// The example, its interactive request picker and the Markdown table describe the same pools.
return [
    'title' => 'Phrust 1.1.0',
    'label' => 'Stable',
    'lead' => 'Keep catalog reads on warm workers, give each checkout request a fresh PHP process and optionally send admin traffic to an existing PHP-FPM pool.',
    'intro_video' => [
        'key' => 'single-use',
        'summary' => 'This demo was recorded with the 1.1 preview. All 24 checkout requests share one connection. Each PHP process exits after one request. The cart survives because the app saves it in a shared session store.',
    ],
    'pools' => [
        'Catalog' => [20, 'worker'],
        'Checkout' => [4, 'single-use'],
        'Default' => [8, 'single-use'],
    ],
    'method_title' => 'HTTP method isolation',
    'method_summary' => 'Set `methods = ["GET", "HEAD"]` on the catalog worker and use a `single-use` default. In this example, every POST, PUT, PATCH or DELETE that reaches PHP gets a fresh process. Checkout gets one even for GET.',
    'routing' => [
        ['GET', '/catalog/shoes', 'Catalog', 'GET is on the worker’s method list. The application resets request state after each response. Two reads can reuse one worker as shown here, or land on different warm workers.'],
        ['POST', '/catalog/shoes', 'Default', 'POST is outside the worker’s method list, so Phrust sends it to the single-use default. Each request runs the front controller in a separate PHP process that exits after responding.'],
        ['POST', '/checkout/address', 'Checkout', 'The `/checkout` prefix reserves four slots for checkout and payment requests. The next step gets a fresh child even on the same connection.'],
        ['GET', '/de/checkout/cart', 'Checkout', 'The wildcard in `/*/checkout/**` matches the store code. The same rule also covers `/en/checkout`.'],
        ['POST', '/payments/provider/callback', 'Checkout', 'An exact match sends this provider callback to checkout. The application still has to verify the notification and handle duplicates.'],
        ['POST', '/graphql', 'Default', 'A GraphQL request could place an order. Phrust selects a pool by path and method, so the default handles every operation at this URL.'],
    ],
    'sections' => [
        'versions' => [
            'What changes in 1.1.0?',
            'Phrust 1.1.0 shipped on 22 December 2026. You can keep your existing pool configuration and opt in to mixed pools one service at a time.',
            ['Table', [
                ['Version', 'How to isolate requests'],
                ['1.0.1', 'Use `request-cycle` with `requests_per_child = 1` for the whole service. To mix that policy with a warm catalog, put separate services behind a proxy.'],
                ['1.1.0 · Stable', 'Choose a lifecycle, controller and child count for each route pool behind one HTTP listener. Reserve separate capacity for checkout.'],
            ]],
            'Mixed plans also support reusable `request-cycle` pools. PHP starts and ends a request each time, while the child can live on. A `worker` keeps the application booted. A `single-use` child serves at most one PHP request and exits.',
        ],
        'checkout' => [
            'One shopper, several processes',
            'A shopper opens checkout, submits an address and returns from a payment provider. Those three requests can share a session cookie while running in three different PHP children. A provider callback can arrive independently.',
            'Keep cart and order state in the application’s session store or database. A fresh process clears private PHP state when it exits. It cannot undo a database write, prevent duplicate payments or separate access to shared credentials. Check permissions and use an idempotency key for each payment attempt.',
            'A slot limits simultaneous work. With four checkout slots, a fifth request waits for capacity. Phrust never sends it to the catalog to shorten the queue.',
        ],
        'configuration' => [
            'Configure 32 PHP slots',
            'This example gives 20 slots to catalog workers, four to checkout and eight to the single-use default. Only catalog GET and HEAD requests can reuse a worker. Measure your own traffic before choosing pool sizes.',
            ['TOML', <<<'TOML'
[php]
docroot = "/srv/shop/pub"
index = "index.php"

[routing]
discover = false

[pool]
mode = "single-use"
children = 8

[[pool.route]]
prefix = "/catalog"
mode = "worker"
worker = "/srv/shop/phrust-worker.php"
index = "emcube.php"
methods = ["GET", "HEAD"]
children = 20
requests_per_child = 500

[[pool.route]]
name = "checkout"
mode = "single-use"
children = 4
matches = [
    { prefix = "/checkout" },
    { glob = "/*/checkout/**" },
    { exact = "/payments/provider/callback" },
    { regex = '/rest/(?:[^/]+/)?V1/(?:carts/mine|guest-carts/[^/]+)/payment-information/?' },
]
TOML],
            'To isolate every POST, put the method list on every worker route and keep all other pools single-use. A worker without `methods` accepts all methods, and a reusable `request-cycle` route can also handle a POST.',
            'Limit warm routes to pages you have tested for reuse. GET can reach account, admin or payment actions. Keep those paths outside warm prefixes or give them an explicit `single-use` rule.',
            ['Link', '/docs/configuration#http-methods', 'HTTP method rules and a minimal phrust.toml'],
            'Replace the paths with your own application files. The emCube example supplies a worker script and `pub/emcube.php` as its public script metadata. The fresh children run the ordinary `pub/index.php` controller. Check actual store URLs and proxy rewrites before allowing a prefix to stay warm.',
            'Mixed pools currently require process workers, a document root and master dispatch. Direct dispatch, in-process ZTS threads, AMPHP, preboot and fork-per-request cannot be combined with this setup. Keep the old binary and configuration together for rollback.',
        ],
        'matching' => [
            'How routes match',
            'Phrust checks the case-sensitive path on every request. It ignores query parameters and the request body. Each entry in `matches` can select the same pool.',
            ['Table', [
                ['Selector', 'Behavior'],
                ['`exact`', 'Matches the whole path, including any trailing slash.'],
                ['`prefix`', 'Stops at a segment boundary. `/checkout` covers `/checkout/cart` and excludes `/checkout-old`.'],
                ['`glob`', '`*` consumes one nonempty segment. A final `**` consumes zero or more segments.'],
                ['`regex`', 'Matches the whole path with Rust regex syntax. The example covers Magento REST payment requests with and without a store code.'],
            ]],
            'If explicit rules overlap, Phrust checks `single-use`, `request-cycle`, `fastcgi` and `worker` in that order. For example, `GET /catalog/checkout/review` matches both the catalog prefix and the checkout wildcard. Checkout wins.',
            'Within one lifecycle, exact paths win, followed by the longest prefix, globs and regexes. Declaration order breaks ties between globs or between regexes. If the winning rule rejects the HTTP method, the request goes to the single-use default.',
        ],
        'fastcgi' => [
            'Route admin requests to PHP-FPM',
            'Already running PHP-FPM for your admin area? Append this optional route to the 32-slot example. Use the actual admin prefix and the absolute path of your existing FPM socket.',
            ['TOML', FASTCGI_ROUTE],
            ['Table', [
                ['Request', 'With this extra route'],
                ['`GET /catalog/shoes`', 'A resident catalog worker can reuse the application.'],
                ['`POST /catalog/shoes`', 'The default pool starts a fresh PHP process for this request.'],
                ['`POST /checkout/address`', 'The checkout pool supplies a single-use child.'],
                ['`GET /admin` or `POST /admin/orders`', 'Phrust sends the request to PHP-FPM. FPM may reuse a child.'],
            ]],
            'This changes the POST rule for admin. All methods on the selected FastCGI route go to PHP-FPM. A fresh socket connection can reach the same PHP process twice. Keep any path that needs a fresh process on `single-use`.',
            'Phrust opens one connection per request and allows up to four at once here. It starts no extra PHP children for this route. PHP-FPM controls its Unix user, extensions, INI settings and process count. Both services need the same absolute path to the controller and compatible session storage if the same user moves between them.',
            'On the private status listener, `/ready` checks socket access without running PHP. Look for `phrust_pool_policy_info{pool="admin",mode="fastcgi"} 1` in `/metrics`. A failed exchange never falls through to another pool. A timeout can leave PHP running, so check the outcome before repeating a write.',
            'We tested the handoff in Symfony and Laravel with login on PHP-FPM 8.5.13 and session reads on a Phrust worker. Across 69 requests, two signed-in users and a guest kept their expected identities. The fixtures used shared session files. The check covers application behavior and does not measure throughput.',
            ['Link', '/docs/configuration#fastcgi', 'Set up the FPM pool and check socket permissions'],
            ['Link', '/docs/configuration#magento-fastcgi', 'Translate Magento’s nginx parameters to TOML'],
        ],
        'gateway' => [
            'Does Phrust add overhead to PHP-FPM?',
            'Yes. With the default four slots, forwarding added 20–28 µs of server CPU time per request. At 64 connections the tiny response lost nearly half its throughput. Both framework routes stayed within a few percent of direct FPM when comparing medians.',
            GATEWAY_SETUP,
            ['Table', gatewayTable('rps')],
            'Resident workers served 5.6× as many Symfony requests and 3.5× as many Laravel requests per second as direct PHP-FPM. They reuse the booted application. Reserve them for routes that reliably reset state after each response.',
            'To isolate forwarding costs, we paired each four-slot run with direct PHP-FPM in the same round. The table shows the median changes. Single-client latency includes PHP execution. CPU sums nginx and the active backends at 64 connections.',
            ['Table', [
                ['Workload', 'Req/s change', 'Extra p50, 1 client', 'Extra CPU per request'],
                ['Tiny PHP', '−47.4%', '17 µs', '24.5 µs'],
                ['Symfony', '+2.1%', '79.5 µs', '27.5 µs'],
                ['Laravel', '+3.2%', '250.5 µs', '20.4 µs'],
            ]],
            'Symfony throughput varied from 5.4% below direct FPM to 3.9% above it. Laravel gained 1.9–4.5% under load while taking longer with one client. Use direct FPM for a simple FPM-only service. Forward through Phrust when you need to choose the backend by route.',
            GATEWAY_SCOPE,
            'We checked 11,889,679 responses across 96 samples against the expected HTTP status, body and backend counters. There was no page cache, database workload or checkout traffic.',
            ['Link', REPO.'/blob/v1.1.0/docs/gateway-benchmark.md', 'Reproduce the nginx benchmark'],
            ['Link', '/benchmarks#gateway', 'Compare throughput, latency and CPU for all four paths'],
            ['Link', '/benchmarks/gateway.json', 'Download all 96 measurements and medians (JSON)'],
        ],
        'settings' => [
            'When an admin saves settings',
            'A warm worker can keep old application settings in memory. The optional worker libraries for PHP, Symfony 7.4 and Laravel 13 provide reset and refresh hooks. A reset clears request state after each response.',
            'After a successful settings change, publish a new revision that all workers can read. The `revision` callback checks it before handling the next request. The `refresh` callback reloads settings when it changes. A failed refresh returns HTTP 503 and retires the worker.',
            'Magento Admin saves need an application integration to publish that revision. Phrust has no automatic Magento listener. Restart the workers when PHP code or compiled services change.',
        ],
        'measurements' => [
            'RAM for 1,024 checkouts',
            'We tested a different split with Phrust 1.1.0-dev. On 64 persistent connections, a synthetic PHP handler alternated between 32 resident catalog slots and 32 single-use checkout slots. The test checked each cookie, URI, request body and process ID.',
            ['Table', [
                ['Route', 'Requests', 'Distinct PHP processes'],
                ['`GET /catalog`', '1,024', '32'],
                ['`POST /checkout`', '1,024', '1,024'],
            ]],
            'The checkout pool held 32 children at a time. We paused each group before it replied and measured its proportional share of resident memory (PSS), including the parent process. Across five runs, the pool used 24.4 MiB before traffic, 35.6 MiB while busy and 24.3 MiB one second after traffic stopped.',
            'Five separate runs without the added pauses measured a median whole-container peak of 83.4 MiB. That includes both pools. The checkout handler echoed test data. These figures cannot predict memory use for a Magento order.',
            'On a real Magento category page with full-page caching off, 32 emCube workers served 218 req/s. Running Magento’s regular controller gave 132 req/s in request-cycle mode and 111 req/s in single-use mode. The controller comparison isolates the cost of replacing a child. These were separate full-pool runs with 64 clients, four 15-second samples per mode.',
        ],
        'plans' => [
            'Before routing live checkout traffic',
            'The test suite covers route precedence, cookie isolation, child replacement and an interrupted synthetic checkout. The published benchmarks leave end-to-end orders and payments untested. Validate the following on a staging store with disposable data.',
            ['Table', [
                ['Check', 'What to verify before deployment'],
                ['Store workflows', 'Exercise guest and signed-in carts, two tabs, real store codes, GraphQL orders and duplicate callbacks against a test payment provider.'],
                ['Capacity', 'Compare mixed pools with a proxy split and PHP-FPM. Vary worker counts and traffic independently. Measure latency, memory and queueing by route.'],
                ['Long runs', 'Run an eight-hour mixed workload with payment callback bursts, restart and graceful drain. Check order ownership and duplicate effects.'],
            ]],
            'Roll out one route at a time. Monitor errors and queueing for each pool, and keep the previous binary and configuration ready for rollback.',
        ],
        'try' => [
            'Test the 1.1.0 release',
            'Run these checks from the root of the `v1.1.0` source checkout. The first tests matching and recovery. The second starts the 32 + 32 setup described above. The third launches a private PHP-FPM pool and checks uploads, cookies, timeouts and recovery after an outage.',
            ['Shell', <<<'SH'
docker compose run --rm --no-deps dev bash -ec '
  cargo build --locked --release -p phrust
  python3 -B tests/mixed_pools.py target/release/phrust
  python3 -B tests/isolation_pool.py target/release/phrust
  python3 -B tests/fastcgi.py target/release/phrust
'
SH],
            'With the Symfony and Laravel fixtures installed in a disposable checkout, add `--frameworks` to the FastCGI test to repeat the session check. Run it as the regular user that owns the fixtures.',
            'To see HTTP method isolation, start `target/release/phrust serve --config fixtures/mixed/phrust.toml` inside the development container. In another shell in that container, send GET, POST, POST and GET to the same URL. Each `-d` makes curl send a POST.',
            ['Shell', <<<'SH'
url=http://127.0.0.1:8080/catalog/shoes
curl -fsS "$url" \
  --next -fsS -d qty=1 "$url" \
  --next -fsS -d qty=2 "$url" \
  --next -fsS "$url"
SH],
            'The demo uses one slot per pool. The first and last responses show `who=worker` with the same `pid` and `boot`. The two middle responses show `who=front-controller` with different process IDs. The demo prints IDs for local testing only.',
            ['Link', REPO.'/blob/v1.1.0/fixtures/mixed/README.md', 'Run the one-command Docker demo'],
        ],
    ],
    'links' => [
        '/compare#differences' => 'What makes Phrust different from FrankenPHP',
        '/docs' => 'Install the stable version',
        '/docs/workers' => 'Write a PHP worker',
        '/docs/storage' => 'Share sessions across workers',
        '/testing' => 'Test your application',
    ],
];
