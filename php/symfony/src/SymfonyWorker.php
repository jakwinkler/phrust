<?php
declare(strict_types=1);

namespace Phrust\Symfony;

use Phrust\Core\Worker;
use Phrust\Request as NativeRequest;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\HttpKernel\Kernel;

/** Run one Symfony 7.4 kernel in a serial Phrust worker. */
final class SymfonyWorker
{
    /**
     * @param callable(): Kernel $boot
     * @param (callable(): non-empty-string)|null $revision
     * @param (callable(Kernel, non-empty-string): void)|null $refresh
     */
    public static function run(
        callable $boot,
        ?callable $revision = null,
        ?callable $refresh = null,
    ): void {
        Worker::run(
            boot: static function () use ($boot, &$environment): Kernel {
                $kernel = $boot();
                $kernel->boot();
                $environment = $_ENV;

                return $kernel;
            },
            handle: static function (Kernel $kernel, ?NativeRequest $input) use (&$environment): void {
                if ($input !== null) {
                    $_SERVER = $input->serverParams() + $_SERVER;
                }
                // Phrust rebuilds globals per request. Preserve Dotenv for lazy %env()% lookups.
                $_ENV = $environment + $_ENV;
                $_SERVER += $environment;
                $request = Request::createFromGlobals();
                $response = $kernel->handle($request);
                $response->send();
                $kernel->terminate($request, $response);
            },
            reset: static function (Kernel $kernel): void {
                // On an already booted Symfony 7.4 kernel, boot() consumes the pending
                // services_resetter pass once, before the next refresh or request.
                $kernel->boot();
            },
            shutdown: static function (Kernel $kernel): void {
                $kernel->shutdown();
            },
            revision: $revision,
            refresh: $refresh,
        );
    }
}
