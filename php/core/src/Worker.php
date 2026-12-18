<?php
declare(strict_types=1);

namespace Phrust\Core;

use Phrust\Request;

/** One application per serial PHP worker. The application owns its response and state. */
final class Worker
{
    private const IDLE = 0;
    private const DISPATCHING = 1;
    private const RESETTING = 2;

    /**
     * @template T of object
     * @param callable(): T $boot
     * @param callable(T, ?Request): void $handle
     * @param callable(T): void $reset
     * @param (callable(T): void)|null $shutdown
     * @param (callable(): non-empty-string)|null $revision
     * @param (callable(T, non-empty-string): void)|null $refresh
     */
    public static function run(
        callable $boot,
        callable $handle,
        callable $reset,
        ?callable $shutdown = null,
        ?callable $revision = null,
        ?callable $refresh = null,
    ): void {
        if (($revision === null) !== ($refresh === null)) {
            throw new \InvalidArgumentException('Provide both revision and refresh or neither.');
        }
        if (!function_exists('phrust_handle_request') || ($_SERVER['PHRUST_WORKER'] ?? null) !== '1') {
            throw new \LogicException('Phrust worker mode is required.');
        }

        // A change during boot must be visible to the very first request.
        $current = $revision === null ? null : self::readRevision($revision);
        $app = $boot();
        if (!is_object($app)) {
            throw new \UnexpectedValueException('The worker boot callback must return an object.');
        }

        $close = static function () use ($app, &$shutdown): void {
            if ($shutdown !== null) {
                $cleanup = $shutdown;
                $shutdown = null;
                $cleanup($app);
            }
        };
        $phase = self::IDLE;
        $dispatch = static function (?Request $input = null) use (
            $app, $handle, $reset, $close, $revision, $refresh, &$current, &$phase
        ): void {
            $phase = self::DISPATCHING;
            try {
                try {
                    if ($revision !== null) {
                        $current = self::checkRevision($app, $revision, $refresh, $current);
                    }
                    $handle($app, $input);
                } finally {
                    $phase = self::RESETTING;
                    $reset($app);
                    $phase = self::IDLE;
                }
            } catch (\Throwable $failure) {
                // Phrust retires the interpreter on an uncaught callback exception.
                // Close before handing it back to the SAPI, which discards partial output.
                $close();
                throw $failure;
            }
        };

        try {
            while (\phrust_handle_request($dispatch) && $phase === self::IDLE) {
            }
        } finally {
            // exit() bypasses PHP finally blocks inside a handler. Phrust returns
            // control to the loop after flushing that response. Retire this app.
            try {
                if ($phase === self::DISPATCHING) {
                    $reset($app);
                }
            } finally {
                $close();
            }
        }
    }

    private static function readRevision(callable $revision): string
    {
        $value = $revision();
        if (!is_string($value) || $value === '') {
            throw new \UnexpectedValueException('Expected a non-empty configuration revision.');
        }
        return $value;
    }

    private static function checkRevision(object $app, callable $revision, callable $refresh, string $current): string
    {
        try {
            $next = self::readRevision($revision);
            if ($next !== $current && $refresh($app, $next) === false) {
                throw new \RuntimeException('Configuration refresh failed.');
            }
            return $next;
        } catch (\Throwable $failure) {
            http_response_code(503);
            throw $failure;
        }
    }
}
