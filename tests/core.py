"""Run with python3 tests/core.py <phrust binary> [--process-only]."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import tempfile

from in_process import fetch, server

CORE = Path(__file__).resolve().parents[1] / "php/core/src/Worker.php"
WORKER = r"""<?php
use Phrust\Core\Worker;

require CORE_SOURCE;
function revision(): string {
    if (isset($_GET['unavailable'])) return '';
    $file = __DIR__.'/revision';
    return is_file($file) ? file_get_contents($file) : 'initial';
}
function record(object $app, string $event): void {
    file_put_contents(__DIR__.'/events', "$app->id $event\n", FILE_APPEND | LOCK_EX);
}
Worker::run(
    boot: static fn () => (object) [
        'id' => bin2hex(random_bytes(6)), 'rev' => revision(), 'seen' => null,
    ],
    handle: static function (object $app, ?Phrust\Request $input): void {
        record($app, 'handle');
        if (isset($_GET['barrier'])) {
            // Hold each worker until both have observed the revision.
            $prefix = __DIR__.'/joined-'.$app->rev.'-';
            touch($prefix.$app->id);
            $until = microtime(true) + 3;
            while (count(glob($prefix.'*')) < 2) {
                if (microtime(true) > $until) throw new RuntimeException('worker barrier');
                usleep(1000);
            }
        }
        header("X-Worker: $app->id");
        echo json_encode([$input?->path() ?? 'cgi', $app->rev, $app->seen]);
        $app->seen = 'private state';
        if (isset($_GET['throw'])) throw new RuntimeException('handler failed');
        if (isset($_GET['exit'])) exit;
    },
    reset: static function (object $app): void {
        record($app, 'reset');
        if (isset($_GET['broken'])) throw new RuntimeException('reset failed');
        $app->seen = null;
    },
    shutdown: static fn (object $app) => record($app, 'shutdown'),
    revision: 'revision',
    refresh: static function (object $app, string $revision): bool {
        record($app, 'refresh');
        $app->rev = $revision;
        return !isset($_GET['reject']);
    },
);
""".replace("CORE_SOURCE", json.dumps(str(CORE)))


def exercise(local, mode, log):
    options = dict(source=WORKER, extra=f'request_format="{mode}"', in_process=local, stderr=log)

    def healthy(revision, path="/shop"):
        status, body, worker = fetch(port, path)
        assert status == 200 and worker, (status, body)
        assert json.loads(body) == ["/shop" if mode == "native" else "cgi", revision, None], body
        return worker

    def events(worker):
        return [line.split()[1] for line in (root / "events").read_text().splitlines()
                if line.split()[0] == worker]

    with server(1, **options) as (_, port, _, root):
        worker = healthy("initial")
        (root / "revision").write_text("new")
        assert healthy("new") == healthy("new") == worker
        assert events(worker) == ["handle", "reset", "refresh", "handle", "reset", "handle", "reset"]
        (root / "revision").write_text("next")
        for fault, expected, last in [
            ("reject", 503, ["refresh", "reset", "shutdown"]),
            ("unavailable", 503, ["reset", "shutdown"]),
            ("throw", 500, ["handle", "reset", "shutdown"]),
            ("broken", 500, ["handle", "reset", "shutdown"]),
            ("exit", 200, ["handle", "reset", "shutdown"]),
        ]:
            before = events(worker)
            status, body, header = fetch(port, "/shop?" + fault)
            assert status == expected, (fault, status, body)
            if expected != 200:
                assert body == b"Internal Server Error" and header is None, (fault, body, header)
            fresh = healthy("next")
            assert fresh != worker, fault
            assert events(worker) == before + last, (fault, events(worker))
            worker = fresh

    # Simulate an Admin save between two waves without restarting a worker.
    # Publish atomically and require exactly one refresh per existing worker.
    with server(2, **options) as (_, port, _, root), ThreadPoolExecutor(max_workers=2) as threads:
        def wave(revision):
            workers = set(threads.map(lambda _: healthy(revision, "/shop?barrier"), range(2)))
            assert len(workers) == 2, workers
            return workers

        original = wave("initial")
        (root / "revision.tmp").write_text("published")
        (root / "revision.tmp").replace(root / "revision")
        assert wave("published") == original
        assert healthy("published") in original
        for worker in original:
            assert events(worker).count("refresh") == 1, events(worker)

    with server(1, limit=2, **options) as (_, port, _, root):
        worker = healthy("initial")
        assert healthy("initial") == worker
        assert healthy("initial") != worker
        assert events(worker) == ["handle", "reset", "handle", "reset", "shutdown"]


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable Python assertions")
    for local in ([False] if "--process-only" in sys.argv else [False, True]):
        for mode in ("cgi", "native"):
            # The failure cases intentionally produce PHP fatal diagnostics.
            with tempfile.TemporaryFile() as log:
                try:
                    exercise(local, mode, log)
                except Exception:
                    log.seek(0)
                    print(log.read().decode(errors="replace"), file=sys.stderr)
                    raise
            print("in-process" if local else "process", mode, "core lifecycle passed", flush=True)
