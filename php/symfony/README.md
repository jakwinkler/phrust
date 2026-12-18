# phrust/symfony

This optional adapter runs a Symfony 7.4 kernel in a serial Phrust worker.
It supports CGI and native input, both in PHP child processes and in ZTS
threads. Use the application's ordinary front controller for request-cycle
and single-use pools.

## Try the local checkout

From the Symfony project, adjust the path to this checkout and run these
commands. The development versions apply only to the local path repository.

```sh
composer config repositories.phrust '{"type":"path","url":"../phrust/php/*","options":{"versions":{"phrust/core":"1.1.x-dev","phrust/symfony":"1.1.x-dev"}}}'
composer require 'phrust/core:^1.1@dev' 'phrust/symfony:^1.1@dev'
```

Save this as `phrust-worker.php` next to `composer.json`. The example assumes
the standard Symfony skeleton with `symfony/dotenv`. Use the ordinary
Composer autoloader so Symfony Runtime leaves the worker loop to Phrust.

```php
<?php
use App\Kernel;
use Phrust\Symfony\SymfonyWorker;
use Symfony\Component\Dotenv\Dotenv;

require __DIR__.'/vendor/autoload.php';

SymfonyWorker::run(
    boot: static function (): Kernel {
        (new Dotenv())->bootEnv(__DIR__.'/.env');
        return new Kernel($_SERVER['APP_ENV'], (bool) $_SERVER['APP_DEBUG']);
    },
);
```

Point `phrust.toml` at the worker and set `APP_ENV=prod` and `APP_DEBUG=0`
in the service environment for production-style testing.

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

The adapter boots the kernel once, saves the Dotenv environment and
restores it for each request. It builds an HttpFoundation request, sends
the response and invokes `terminate()`. In cleanup it calls `boot()` on
the running kernel. Symfony 7.4 uses that call to run the pending
`kernel.reset` pass once. The kernel shuts down when the loop ends.

Implement `Symfony\Contracts\Service\ResetInterface` on your autoconfigured
services, or tag them with `kernel.reset`. Check the reset methods actually
discard all request data. Inspect static state, custom singletons and open
database transactions separately.

For live application settings, pass both `revision` and `refresh` as named
arguments to `run()`. The former reads a nonempty string from a shared source
available before Dotenv boots. The latter receives the running `App\Kernel`
and the new string before dispatch. Reload the specific settings through
your own service and throw on failure. Restart the workers for changes to
compiled services, PHP code or the startup environment. See the
[core lifecycle](../core/README.md) for publication and failure handling.

The [integration test](../../tests/framework_adapters.py) exercises the real
firewall, interleaved users, the reset count and a live revision change.
