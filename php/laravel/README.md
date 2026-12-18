# phrust/laravel

This optional adapter runs a Laravel 13 application in a serial Phrust
worker. It supports CGI and native input, both in PHP child processes and
in ZTS threads. Use the application's ordinary front controller for
request-cycle and single-use pools.

## Try the local checkout

From the Laravel project, adjust the path to this checkout and run these
commands. The development versions apply only to the local path repository.

```sh
composer config repositories.phrust '{"type":"path","url":"../phrust/php/*","options":{"versions":{"phrust/core":"1.1.x-dev","phrust/laravel":"1.1.x-dev"}}}'
composer require 'phrust/core:^1.1@dev' 'phrust/laravel:^1.1@dev'
```

Save this as `phrust-worker.php` next to `composer.json`.

```php
<?php
use Illuminate\Foundation\Application;
use Phrust\Laravel\LaravelWorker;

define('LARAVEL_START', microtime(true));
require __DIR__.'/vendor/autoload.php';

LaravelWorker::run(
    boot: static fn (): Application => require __DIR__.'/bootstrap/app.php',
);
```

Point `phrust.toml` at the worker.

```toml
[php]
docroot = "/srv/app/public"
worker = "/srv/app/phrust-worker.php"

[pool]
mode = "worker"
children = 4
request_format = "native"
```

## Request boundaries and settings

The adapter bootstraps the HTTP kernel once with an empty request. Service
providers must defer reads of the actual host, user and request until
dispatch. Each request runs through Laravel's HTTP kernel, response sender
and termination middleware. Cleanup discards cached session drivers,
stores, redirectors and response factories after the middleware saves
the session. It clears resolved guards, queued cookies, view rendering
state, the current route's controller, scoped instances and cached facades.
The default auth guard is restored. At worker shutdown the adapter releases
Laravel's exception handlers so Phrust can send a single error response.

Use `$app->scoped(...)` for services that hold per-request data. Review
custom singletons, static properties, event listeners, database transactions
and other mutations of the configuration repository. They can survive
across requests. `LARAVEL_START` is the worker start time.

For live application settings, pass both `revision` and `refresh` as named
arguments to `run()`. The former reads a nonempty string from a shared
source available before Laravel boots. The latter receives the running
`Application` and the new string before dispatch. Load the new settings,
update their configuration keys and refresh dependent services. Throw on
failure. Restart workers after deployment or changes to startup-only
settings, including a rebuilt configuration cache. See the
[core lifecycle](../core/README.md) for publication and failure handling.

The [integration test](../../tests/framework_adapters.py) exercises
interleaved sessions, guards, queued cookies, scoped services and a live
revision change.
