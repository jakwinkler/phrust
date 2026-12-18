<?php
declare(strict_types=1);

use Phrust\Core\Worker;

require __DIR__.'/../src/Worker.php';

// Script a serial SAPI loop for CLI checks. tests/core.py uses the real SAPI.
function phrust_handle_request(callable $dispatch): bool
{
    global $remaining;
    if ($remaining-- <= 0) {
        return false;
    }
    $dispatch();
    return true;
}

function check(bool $valid, string $reason): void
{
    if (!$valid) {
        throw new RuntimeException($reason);
    }
}

function fails(string $class, callable $action): void
{
    try {
        $action();
    } catch (Throwable $failure) {
        if ($failure instanceof $class) {
            return;
        }
        throw $failure;
    }
    throw new RuntimeException("Expected $class");
}

$never = static fn () => throw new LogicException('Unexpected boot');
$noop = static function (): void {};
unset($_SERVER['PHRUST_WORKER']);
fails(LogicException::class, fn () => Worker::run(static fn () => new stdClass(), $noop, $noop));
$_SERVER['PHRUST_WORKER'] = '1';
fails(InvalidArgumentException::class, fn () => Worker::run($never, $noop, $noop, revision: $noop));
fails(InvalidArgumentException::class, fn () => Worker::run($never, $noop, $noop, refresh: $noop));
fails(UnexpectedValueException::class, fn () => Worker::run($noop, $noop, $noop));
foreach (['', null, false, 1] as $invalid) {
    fails(UnexpectedValueException::class, fn () => Worker::run(
        $never, $noop, $noop, revision: static fn () => $invalid, refresh: $noop
    ));
}

// A publication while the application boots must be seen on request one.
$remaining = 3;
$events = [];
$versions = ['old', '01', '01', '1'];
Worker::run(
    boot: static function () use (&$events): object {
        $events[] = 'boot';
        return (object) ['version' => 'old'];
    },
    handle: static function (object $app, ?Phrust\Request $input) use (&$events): void {
        check($input === null, 'Expected CGI');
        $events[] = "handle $app->version";
    },
    reset: static function (object $app) use (&$events): void {
        $events[] = 'reset';
    },
    shutdown: static function (object $app) use (&$events): void {
        $events[] = 'shutdown';
    },
    revision: static function () use (&$events, &$versions): string {
        $events[] = 'read';
        return array_shift($versions);
    },
    refresh: static function (object $app, string $revision) use (&$events): void {
        $events[] = 'refresh';
        $app->version = $revision;
    },
);
check($events === [
    'read', 'boot', 'read', 'refresh', 'handle 01', 'reset',
    'read', 'handle 01', 'reset', 'read', 'refresh', 'handle 1', 'reset', 'shutdown',
], json_encode($events));

foreach (['read', 'refresh', 'handle', 'reset', 'shutdown'] as $fault) {
    $remaining = 1;
    $events = [];
    $step = static function (string $name) use (&$events, $fault): void {
        $events[] = $name;
        if ($name === $fault) {
            throw new DomainException($name);
        }
    };
    fails(DomainException::class, fn () => Worker::run(
        boot: static fn () => new stdClass(),
        handle: static fn () => $step('handle'),
        reset: static fn () => $step('reset'),
        shutdown: static fn () => $step('shutdown'),
        revision: static function () use ($step): string {
            static $first = true;
            if ($first) {
                $first = false;
                return '0';
            }
            $step('read');
            return '1';
        },
        refresh: static fn () => $step('refresh'),
    ));
    $expected = match ($fault) {
        'read' => ['read', 'reset', 'shutdown'],
        'refresh' => ['read', 'refresh', 'reset', 'shutdown'],
        default => ['read', 'refresh', 'handle', 'reset', 'shutdown'],
    };
    check($events === $expected, $fault.' '.json_encode($events));
}

$remaining = 2;
$app = (object) ['count' => 0];
Worker::run(static fn () => $app, static fn (object $app) => ++$app->count, $noop);
check($app->count === 2, 'Basic loop must work without revision or shutdown hooks');
echo "Core lifecycle passed\n";
