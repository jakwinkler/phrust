# phrust/core

Use this optional PHP 8.3+ library when an application stays in memory across
requests. It owns the serial `phrust_handle_request()` loop. Your application
boots, serves the response, resets request state and releases its resources.
It works with CGI and native input in regular process and in-process workers.
It has no Composer dependencies beyond PHP. Use a separate entry point for
request-cycle, single-use or concurrent AMPHP requests.

## Try the local checkout

Add a path repository to the application's root `composer.json`, adjusting
the path to the checkout. The development version here is local to Composer.

```json
{
    "repositories": [
        {
            "type": "path",
            "url": "../phrust/php/core",
            "options": { "versions": { "phrust/core": "1.1.x-dev" } }
        }
    ],
    "require": { "phrust/core": "^1.1@dev" }
}
```

Run `composer update phrust/core` and point `php.worker` at a script such as
`/srv/shop/worker.php`. Set `pool.mode = "worker"`. The example assumes
`App\Shop` and `App\Settings` are your application's classes.

```php
<?php
declare(strict_types=1);

use App\Settings;
use App\Shop;
use Phrust\Core\Worker;
use Phrust\Request;

require __DIR__.'/vendor/autoload.php';

Worker::run(
    boot: static fn () => Shop::boot(),
    handle: static function (Shop $shop, ?Request $input): void {
        if ($input !== null) {
            $_SERVER = $input->serverParams() + $_SERVER;
        }
        $shop->serveFromGlobals();
    },
    reset: static fn (Shop $shop) => $shop->resetRequestState(),
    shutdown: static fn (Shop $shop) => $shop->close(),
    revision: static fn () => Settings::publishedRevision(),
    refresh: static fn (Shop $shop, string $next) => $shop->reloadSettings($next),
);
```

The required callbacks are `boot`, `handle` and `reset`. Return an object
from `boot`. Emit a response and run framework termination listeners inside
`handle`. CGI supplies a null input and the usual superglobals. Native mode
supplies a scoped `Phrust\Request`. Read it inside the callback only. An
adapter can instead build and emit PSR-7 messages with the optional
[`phrust/psr7` bridge](../psr7/README.md).

## How configuration changes reach workers

Omit both `revision` and `refresh` for applications without live settings.
If the framework already checks configuration at each request boundary,
keep that mechanism in charge.

1. Publish a new, unique, nonempty string revision **after** committing
   the settings and making them readable in the application's shared cache.
   All workers must see the same source. The library stores only the last
   observed revision in each worker. It never writes settings or polls in
   the background.
2. The worker reads the revision before booting the application, then again
   before each request. A change during boot is visible on the first request.
   A request already in progress finishes with the settings it started with.
3. If the string differs, `refresh` must reload the published settings or
   invalidate every dependent in-memory value before returning. Publish
   a complete snapshot atomically. Throw on failure. Returning `false` also
   counts as a failed refresh. The handler runs only after a successful check.

An invalid initial revision or failed boot prevents startup. During a
request, a failed check or refresh sets HTTP 503 and skips the handler.
Phrust discards partial output and retires the failed worker. A stale
revision that still looks valid cannot be detected here. If an Admin save
doesn't publish a change, invalidate through the application or restart
the workers. Restart for changes to code or startup-only configuration.

## Reset and shutdown

`reset` runs in a `finally` block after each callback, including on exceptions
and failed revision checks. Clear user identity, request-scoped services and
other mutable state there. A thrown handler or reset exception retires the
worker. The optional `shutdown` hook runs once on normal loop exit or before
an exception reaches the SAPI. Keep reset and shutdown free of response writes.

Return normally from handlers. PHP `exit()` bypasses `finally` blocks.
When Phrust returns control after an early exit, the library attempts any
pending reset and retires that application. Forced termination, PHP engine
failures and process crashes can skip cleanup. Keep durable writes inside
the request. The library cannot isolate arbitrary statics or make side
effects exactly once.

## Verify

Run these checks at the repository root. Add `--process-only` to the second
command for a non-ZTS binary.

```sh
php -n php/core/tests/lifecycle.php
python3 tests/core.py target/zts/release/phrust
```
