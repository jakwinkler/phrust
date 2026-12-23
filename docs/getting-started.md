# Running your PHP application

[Install or upgrade Phrust](1.1.0.md#install-or-upgrade) and check
`phrust --version`. From your project directory, create the initial
configuration and start the server.

```bash
cd /path/to/your/app
phrust init .
phrust serve --config phrust.toml
```

That is the whole procedure. `init` works out what kind of application it is,
where the front controller lives, and writes a `phrust.toml` you can read and
edit.

## What init decides

It recognises Symfony, Laravel, WordPress and Magento by the marker files each
framework's own tooling relies on — `artisan`, `bin/magento`, `wp-load.php`,
`bin/console` plus `src/Kernel.php` — and falls back to plain PHP, looking for a
front controller in `public/`, `web/`, `htdocs/` or the root.

Order matters: Magento is checked before Symfony, because a Magento install's
`composer.json` is full of Symfony components and a naive check calls it
Symfony.

**The generated configuration starts in `request-cycle`.** PHP starts and
ends a request on each call, as it does under PHP-FPM. Check the PHP
extensions your application requires against the running server's build.

Phrust 1.1.0 also lets you [choose a pool by path and HTTP method](1.1.0.md).
For example, you can reuse workers for catalog reads, give each checkout
request a fresh child and [send admin requests to PHP-FPM](fastcgi.md).
Enable these options explicitly in `phrust.toml`.

For HTTPS, follow the [nginx, Apache or H2O setup](deployment.md#reverse-proxy-setup).
It includes downloadable configurations and a local check before changing DNS.

## Making it fast

Worker mode boots the application once and serves many requests from it.
This saves startup time. Your application must clear request-specific
state between calls.

`init` writes the worker script for frameworks phrust has a recipe for, and
comments the two lines that switch it on. It also tells you how much that recipe
is worth trusting:

| | what phrust claims |
|---|---|
| **Symfony** | Proven. `symfony_worker.rs` runs a real Symfony install in worker mode and checks that session isolation and authorization still hold. Measured at about 3× request-cycle. |
| **Laravel** | Proven. `laravel_worker.rs` runs a real Laravel install in worker mode and checks two users' sessions stay separate across interleaved requests. |
| **WordPress** | Start with request-cycle. The worker experiment returned HTTP 200 on pages that were missing stylesheets. [Why there is no worker recipe](worker-mode.md#wordpress-why-there-is-no-recipe). |
| **Magento** | Start with request-cycle and a PHP build that meets your store's requirements. [Magento workers](worker-mode.md#magento-why-there-is-no-recipe) need a separate application integration. See the [emCube measurements](1.1.0-benchmarks.md). |

Where the table says proven, a test in this repository runs that framework in
worker mode against a real installation and checks its own defences still hold.
Phrust ships no WordPress or Magento worker script. Magento needs to
reset its container between requests. Test your own extensions before
enabling a custom worker.

Framework guides, with measured numbers and troubleshooting:

- [Running Symfony](running-symfony.md)
- [Running Laravel](running-laravel.md)

See [worker mode](worker-mode.md) for what the model asks of your code, and
[configuration](configuration.md) for every option.

## If init gets it wrong

It is a generator, not a runtime dependency: nothing phrust does later consults
it. Edit `phrust.toml`, or write one yourself.

`init` refuses to overwrite an existing `phrust.toml` — pass `--force` when you
mean it — and leaves an existing worker script alone, because both are files you
may have edited.
