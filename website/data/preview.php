<?php
// The example, its interactive request picker and the Markdown table describe the same pools.
return [
    'title' => 'Phrust 1.1.0',
    'label' => 'Preview',
    'lead' => 'Keep catalog browsing fast with warm PHP workers for GET and HEAD. Give every POST a fresh PHP process, even on the same URL and connection.',
    'intro_video' => [
        'key' => 'single-use',
        'summary' => 'In this local demo, 24 checkout requests share one connection. Each PHP process exits after one request. The cart survives because the app saves it in a shared session store.',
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
            'The public installer still delivers Phrust '.INSTALL_VERSION.'. The examples on this page use the unreleased `1.1.0-dev` build. Existing configurations keep their behavior until you opt in.',
            ['Table', [
                ['Version', 'How to isolate requests'],
                ['1.0.1 · Stable', 'Use `request-cycle` with `requests_per_child = 1` for the whole service. To mix that policy with a warm catalog, put separate services behind a proxy.'],
                ['1.1.0 · Preview', 'Choose a lifecycle, controller and child count for each route pool behind one HTTP listener. Reserve separate capacity for checkout.'],
            ]],
            'The preview also supports reusable `request-cycle` pools. PHP starts and ends a request each time, while the child can live on. A `worker` keeps the application booted. A `single-use` child serves at most one PHP request and exits.',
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
            'If explicit rules overlap, single-use wins, followed by request-cycle and then worker. For example, `GET /catalog/checkout/review` matches both the catalog prefix and the checkout wildcard. Checkout wins.',
            'Within one lifecycle, exact paths win, followed by the longest prefix, globs and regexes. Declaration order breaks ties between globs or between regexes. If the winning rule rejects the HTTP method, the request goes to the single-use default.',
        ],
        'settings' => [
            'When an admin saves settings',
            'A warm worker can keep old application settings in memory. The optional worker libraries for PHP, Symfony 7.4 and Laravel 13 provide reset and refresh hooks. A reset clears request state after each response.',
            'After a successful settings change, publish a new revision that all workers can read. The `revision` callback checks it before handling the next request. The `refresh` callback reloads settings when it changes. A failed refresh returns HTTP 503 and retires the worker.',
            'Magento Admin saves need an application integration to publish that revision. The preview has no automatic Magento listener. Restart the workers when PHP code or compiled services change.',
        ],
        'measurements' => [
            'RAM for 1,024 checkouts',
            'We tested a different split here. On 64 persistent connections, a synthetic PHP handler alternated between 32 resident catalog slots and 32 single-use checkout slots. The test checked each cookie, URI, request body and process ID.',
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
            'Before the stable release',
            'The development build already routes requests, enforces single-use lifetimes and exposes per-pool counters. The test suite covers route precedence, cookie isolation, child replacement and an interrupted synthetic checkout.',
            ['Table', [
                ['Planned checks', 'What we still need to verify'],
                ['Store workflows', 'Exercise guest and signed-in carts, two tabs, real store codes, GraphQL orders and duplicate callbacks against a test payment provider.'],
                ['Capacity', 'Compare mixed pools with a proxy split and PHP-FPM. Vary worker counts and traffic independently. Measure latency, memory and queueing by route.'],
                ['Long runs', 'Run an eight-hour mixed workload with payment callback bursts, restart and graceful drain. Check order ownership and duplicate effects.'],
            ]],
            'Keep production on the stable configuration while testing the preview on disposable data.',
        ],
        'try' => [
            'Try the development build',
            'If you have the development checkout containing `fixtures/mixed`, run these checks from its root with Docker. The first test exercises route matching and recovery. The second starts the 32 + 32 setup described above.',
            ['Shell', <<<'SH'
docker compose run --rm --no-deps dev bash -ec '
  cargo build --locked --release -p phrust
  python3 -B tests/mixed_pools.py target/release/phrust
  python3 -B tests/isolation_pool.py target/release/phrust
'
SH],
            'To see HTTP method isolation, start `target/release/phrust serve --config fixtures/mixed/phrust.toml` inside the development container. In another shell in that container, send GET, POST, POST and GET to the same URL. Each `-d` makes curl send a POST.',
            ['Shell', <<<'SH'
url=http://127.0.0.1:8080/catalog/shoes
curl -fsS "$url" \
  --next -fsS -d qty=1 "$url" \
  --next -fsS -d qty=2 "$url" \
  --next -fsS "$url"
SH],
            'The demo uses one slot per pool. The first and last responses show `who=worker` with the same `pid` and `boot`. The two middle responses show `who=front-controller` with different process IDs. The demo prints IDs for local testing only.',
            ['Link', REPO.'/blob/feature/1.1.0/fixtures/mixed/README.md', 'Run the one-command Docker demo'],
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
