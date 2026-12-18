"""Reproduce the Symfony worker's PHP memory high-water mark with one CPU.

After isolation_frameworks.py, run from the repository root on Linux.
python3 -B bench/isolation_gc.py --cpu 16 --phrust target/release/phrust > /tmp/gc.csv

Each variant gets a fresh copy, one worker and one client in an offline
container. Read PHP's live and allocated bytes every 1,000 completed
requests. Use the main isolation runner to measure process PSS separately.
"""
import argparse
import csv
import hashlib
import http.client
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

import isolation

REQUESTS = 25_000
PROBE = r"""
    revision: static function (): string {
        // Core reads once before boot and once before handling each request.
        static $completed = -2;
        if (++$completed > 0 && $completed % 1000 === 0) {
            $before = memory_get_usage();
            $roots = gc_status()['roots'];
            $manual = COLLECT ? gc_collect_cycles() : 0;
            $after = memory_get_usage();
            $gc = gc_status();
            file_put_contents('/bench/stats.csv', implode(',', [
                $completed, $before, $after, memory_get_usage(true), $roots,
                $gc['roots'], $gc['runs'], $gc['collected'], $manual,
            ])."\n", FILE_APPEND);
        }
        return 'unchanged';
    },
    refresh: static function (): void {
        throw new LogicException('Unexpected revision change');
    },
"""


def drive(command):
    """Runs inside the container. A final request observes the last interval."""
    server = subprocess.Popen(command)
    try:
        for _ in range(250):
            if server.poll() is not None:
                raise RuntimeError('Phrust exited before readiness')
            probe = http.client.HTTPConnection('127.0.0.1', 9080, timeout=5)
            try:
                probe.request('GET', '/ready')
                if probe.getresponse().status == 200:
                    break
            except OSError:
                pass
            finally:
                probe.close()
            time.sleep(.02)
        else:
            raise RuntimeError('Readiness timeout')
        client = http.client.HTTPConnection('127.0.0.1', 8080, timeout=5)
        headers = {'Host': 'localhost', 'Accept': '*/*', 'User-Agent': 'PhrustIsolationBenchmark/1'}
        for i in range(REQUESTS + 1):
            client.request('GET', '/bench-whoami', headers=headers)
            response = client.getresponse()
            if response.status != 200 or response.read() != b'user=anonymous\n':
                raise RuntimeError(f'Unexpected response at request {i + 1}')
        client.close()
    finally:
        server.terminate()
        server.wait(timeout=10)
    if server.returncode:
        raise RuntimeError(f'Phrust exited with {server.returncode}')


def measure(args, work, collect):
    root = work / 'symfony'
    shutil.copytree(args.fixtures / 'symfony', root)
    # Instrument the copy's entry point through public callbacks. Adapter,
    # controller and core sources stay unchanged.
    worker = root / 'phrust-worker.php'
    prefix, end, suffix = worker.read_text().rpartition(');')
    if not end or not prefix.rstrip().endswith(',') or suffix.strip():
        raise ValueError('Expected the Symfony worker from isolation_frameworks.py')
    worker.write_text(prefix + PROBE.replace('COLLECT', str(collect).lower()) + end + suffix)
    config = work / 'config'
    config.mkdir()
    command = isolation.config(config, 'symfony', 'worker', 1)
    isolation.docker(
        'run', '--rm', '-u', isolation.USER, '--cpuset-cpus', str(args.cpu),
        '-v', f'{args.phrust.resolve()}:/phrust:ro', '-v', f'{config}:/cfg:ro',
        '-v', f'{isolation.HERE}:/tools:ro', '-e', 'PHP_INI_SCAN_DIR=/etc/php.d:/cfg',
        '-e', 'HOME=/tmp', '-e', 'RUST_LOG=warn', *isolation.application('symfony', work),
        args.image, 'python3', '-B', '/tools/isolation_gc.py', 'drive', *command,
    )
    with (work / 'stats.csv').open() as stream:
        rows = list(csv.reader(stream))
    if [int(row[0]) for row in rows] != list(range(1000, REQUESTS + 1, 1000)):
        raise RuntimeError('Incomplete series or worker restart')
    return rows


def prepare_pool(source, dest):
    """Make an isolated Symfony tree to test one change after the reset pass."""
    if dest.exists():
        raise FileExistsError(f'Choose a new directory for the GC experiment: {dest}')
    target = dest / 'symfony'
    shutil.copytree(source / 'symfony', target)
    adapter = target / 'vendor/phrust/symfony/src/SymfonyWorker.php'
    original = adapter.read_text()
    hook = '                $kernel->boot();'
    if original.count(hook) != 2 or not adapter.resolve().is_relative_to(target.resolve()):
        raise RuntimeError('Expected the local Symfony 7.4 adapter')
    before, _, after = original.rpartition(hook)
    adapter.write_text(before + hook + """
                static $completed = 0;
                if (++$completed % 1000 === 0 && gc_enabled()) {
                    gc_collect_cycles();
                }""" + after)
    print('Disposable adapter SHA-256:', hashlib.sha256(adapter.read_bytes()).hexdigest())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', default='phrust-dev:latest')
    parser.add_argument('--cpu', type=int, default=0)
    parser.add_argument('--phrust', type=Path, default=Path('target/release/phrust'))
    parser.add_argument('--fixtures', type=Path, default=Path('target/bench-frameworks'))
    parser.add_argument('--prepare-pool', type=Path,
                        help='Prepare a disposable 32-worker variant instead of running the single-worker probe')
    args = parser.parse_args()
    if args.prepare_pool:
        prepare_pool(args.fixtures, args.prepare_pool)
        return
    output = csv.writer(sys.stdout, lineterminator='\n')
    output.writerow(['variant', 'completed_requests', 'used_before_bytes', 'used_after_bytes',
                     'allocated_bytes', 'roots_before', 'roots_after', 'gc_runs_total',
                     'collected_total', 'manual_collected'])
    for collect in (False, True):
        with tempfile.TemporaryDirectory() as directory:
            for row in measure(args, Path(directory), collect):
                output.writerow(['collect_1000' if collect else 'default', *row])


if __name__ == '__main__':
    if sys.argv[1:2] == ['drive']:
        drive(sys.argv[2:])
    else:
        main()
