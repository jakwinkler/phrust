<?php
declare(strict_types=1);

namespace Phrust\Laravel;

use Illuminate\Contracts\Http\Kernel;
use Illuminate\Contracts\Routing\ResponseFactory;
use Illuminate\Foundation\Application;
use Illuminate\Foundation\Bootstrap\HandleExceptions;
use Illuminate\Http\Request;
use Illuminate\Support\Facades\Facade;
use Phrust\Core\Worker;
use Phrust\Request as NativeRequest;

/** Run one Laravel 13 application in a serial Phrust worker. */
final class LaravelWorker
{
    /**
     * @param callable(): Application $boot
     * @param (callable(): non-empty-string)|null $revision
     * @param (callable(Application, non-empty-string): void)|null $refresh
     */
    public static function run(
        callable $boot,
        ?callable $revision = null,
        ?callable $refresh = null,
    ): void {
        Worker::run(
            boot: static function () use ($boot, &$kernel): Application {
                $app = $boot();
                // Providers can resolve the request while bootstrapping. Never
                // let a real client's request become the application baseline.
                $app->instance('request', new Request());
                $kernel = $app->make(Kernel::class);
                $kernel->bootstrap();

                return $app;
            },
            handle: static function (Application $app, ?NativeRequest $input) use (&$kernel): void {
                if ($input !== null) {
                    $_SERVER = $input->serverParams() + $_SERVER;
                }
                $request = Request::capture();
                // Auth::shouldUse() can change this setting during middleware.
                $guard = $app['config']['auth.defaults.guard'];
                try {
                    $response = $kernel->handle($request);
                    $response->send();
                    $kernel->terminate($request, $response);
                } finally {
                    $app['config']['auth.defaults.guard'] = $guard;
                }
            },
            reset: self::reset(...),
            shutdown: static function (Application $app): void {
                // Phrust has the final response. Prevent Laravel's shutdown
                // handler rendering an uncaught worker failure a second time.
                HandleExceptions::flushState();
            },
            revision: $revision,
            refresh: $refresh,
        );
    }

    private static function reset(Application $app): void
    {
        // StartSession retains the manager. Its cached driver would merge the
        // next client's session data into the previous client's attributes.
        if ($app->resolved('session')) {
            $app->make('session')->forgetDrivers();
            $app->forgetInstance('session.store');
            // Both the redirector and response factory retain a concrete store.
            $app->forgetInstance('redirect');
            $app->forgetInstance(ResponseFactory::class);
        }
        if ($app->resolved('auth')) {
            $app->make('auth')->forgetGuards();
            $app->forgetInstance('auth.driver');
        }
        if ($app->resolved('cookie')) {
            $app->make('cookie')->flushQueuedCookies();
        }
        if ($app->resolved('view')) {
            $app->make('view')->flushState();
        }
        $app->make('request')->route()?->flushController();
        $app->instance('request', new Request());
        $app->forgetScopedInstances();
        Facade::clearResolvedInstances();
    }
}
