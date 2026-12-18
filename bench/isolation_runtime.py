"""Probe the active PHP SAPI for each isolation mode in a disposable app."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import isolation as runner

PROBE = r"""<?php
$describe = static function () {
    $extensions = get_loaded_extensions();
    sort($extensions);
    $active = opcache_get_status(false);
    $keys = ['opcache.memory_consumption', 'opcache.max_accelerated_files',
        'opcache.validate_timestamps', 'memory_limit', 'auto_globals_jit',
        'display_errors', 'realpath_cache_size', 'implicit_flush', 'output_buffering'];
    echo json_encode([
        'php'=>PHP_VERSION, 'zts'=>PHP_ZTS, 'sapi'=>PHP_SAPI,
        'extensions'=>$extensions, 'opcache'=>$active['opcache_enabled'] ?? false,
        'jit'=>$active['jit']['on'] ?? false,
        'settings'=>array_combine($keys, array_map('ini_get', $keys)),
    ], JSON_THROW_ON_ERROR);
};
"""


def describe(command):
    with subprocess.Popen(command, stdout=sys.stderr) as server:
        try:
            for _ in range(150):
                if server.poll() is not None:
                    raise RuntimeError('server exited')
                try:
                    print(runner.fetch(8080, '/bench-whoami'))
                    return
                except (OSError, RuntimeError):
                    time.sleep(.025)
            raise RuntimeError('no probe response')
        finally:
            server.terminate()
            server.wait(6)


def measure(args, work, mode):
    public = work / 'symfony/public'
    public.mkdir(parents=True)
    (public / 'index.php').write_text(PROBE+'$describe();')
    (public.parent / 'phrust-worker.php').write_text(PROBE+'while (phrust_handle_request($describe)) {}')
    cfg = work / 'config'
    cfg.mkdir()
    command = runner.config(cfg, 'symfony', mode, 1)
    result = runner.docker(
        'run', '--rm', '--init', '-u', runner.USER, '--cpuset-cpus', str(args.cpu),
        '-v', f'{args.phrust.resolve()}:/phrust:ro', '-v', f'{cfg}:/cfg:ro',
        '-v', f'{runner.HERE}:/tools:ro', '-e', 'PHP_INI_SCAN_DIR=/etc/php.d:/cfg',
        '-e', 'HOME=/tmp', '-e', 'RUST_LOG=warn', *runner.application('symfony', work),
        args.image, 'python3', '-B', '/tools/isolation_runtime.py', 'probe', *command,
    )
    return json.loads(result)


if __name__ == '__main__':
    if sys.argv[1:2] == ['probe']:
        describe(sys.argv[2:])
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument('--image', default='phrust-dev:latest')
        parser.add_argument('--cpu', type=int, default=0)
        parser.add_argument('--phrust', type=Path, default=Path('target/release/phrust'))
        args = parser.parse_args()
        modes = {}
        for mode in runner.MODES:
            with tempfile.TemporaryDirectory() as work:
                modes[mode] = measure(args, Path(work), mode)
        print(json.dumps(modes, indent=2))
