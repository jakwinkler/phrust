"""Measure nginx -> FPM, nginx -> Phrust -> FPM and nginx -> Phrust worker.

Run as a regular user inside an isolated dev container. See docs/gateway-benchmark.md.
"""
import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time

from isolation import INI, ORDERS, fetch, sha
from isolation_memory import sample
from gateway_apps import ENV, prepare

SLOTS = {'gateway4': 4, 'gateway64': 64}
MODES = ('fpm', *SLOTS, 'worker')
APP_NAMES = ('tiny', 'symfony', 'laravel')
BINARY = Path('/phrust')
LOAD = Path('/load')
PHP_OVERRIDES = INI + 'session.save_path=/tmp\n'
PROBE = """$extensions = get_loaded_extensions();
sort($extensions);
$settings = json_encode([
    'version' => PHP_VERSION, 'zts' => PHP_ZTS, 'extensions' => $extensions,
    'opcache' => opcache_get_status(false)['opcache_enabled'] ?? false,
    'jit' => opcache_get_status(false)['jit']['on'] ?? false,
    'ini' => array_map('ini_get', ['memory_limit', 'opcache.validate_timestamps',
                                   'opcache.jit_buffer_size', 'auto_globals_jit']),
], JSON_THROW_ON_ERROR);
"""


def check(value, detail):
    if not value:
        raise RuntimeError(detail)


def application(name, root, source):
    if name == 'tiny':
        public = root / 'public'
        public.mkdir(parents=True)
        (public / 'index.php').write_text("<?php header('Content-Type: text/plain'); echo 'ok';")
        (public / 'phrust-worker.php').write_text("""<?php
while (phrust_handle_request(static function () {
    header('Content-Type: text/plain');
    echo 'ok';
})) {}
""")
        return '/bench-whoami', 'ok', None
    shutil.copytree(source / name, root, ignore=shutil.ignore_patterns('.git', 'node_modules'))
    path, body = prepare(name, root)
    packages = json.loads((root / 'composer.lock').read_text())['packages']
    version = next(p['version'] for p in packages if p['name'] in ('symfony/framework-bundle', 'laravel/framework'))
    return path, body.decode(), version


def configs(directory, public):
    # All listeners share the very same nginx workers and loopback namespace.
    (directory / 'fpm.conf').write_text(f"""
[global]
error_log = {directory}/fpm.log
[bench]
listen = {directory}/php.sock
pm = static
pm.max_children = 4
pm.max_requests = 0
pm.status_path = /_status
clear_env = no
""")
    (directory / 'probe.php').write_text('<?php\n' + PROBE + 'echo $settings;')
    (directory / 'worker.php').write_text('<?php\n' + PROBE +
        f"file_put_contents('{directory}/worker-'.getmypid(), $settings);\n"
        f"require '{public}/phrust-worker.php';\n")
    nginx = f"""
daemon off;
worker_processes 2;
pid {directory}/nginx.pid;
error_log {directory}/nginx.log warn;
events {{ worker_connections 1024; }}
http {{
    access_log off;
    keepalive_requests 10000000;
    client_body_temp_path {directory}/body;
    proxy_temp_path {directory}/proxy;
    fastcgi_temp_path {directory}/fcgi;
    uwsgi_temp_path {directory}/uwsgi;
    scgi_temp_path {directory}/scgi;
    fastcgi_keep_conn off;
    fastcgi_next_upstream off;
    proxy_next_upstream off;
    server {{
        listen 127.0.0.1:8080;
        server_name bench.local;
        root {public};
        location = /_probe {{
            include /etc/nginx/fastcgi_params;
            fastcgi_param SCRIPT_FILENAME {directory}/probe.php;
            fastcgi_pass unix:{directory}/php.sock;
        }}
        location = /_status {{
            include /etc/nginx/fastcgi_params;
            fastcgi_param SCRIPT_FILENAME /_status;
            fastcgi_pass unix:{directory}/php.sock;
        }}
        location / {{
            rewrite ^ /index.php break;
            include /etc/nginx/fastcgi_params;
            fastcgi_param SCRIPT_FILENAME $document_root/index.php;
            fastcgi_pass unix:{directory}/php.sock;
        }}
    }}
"""
    for i, mode in enumerate(MODES[1:], 1):
        nginx += f"""
    upstream {mode} {{
        server 127.0.0.1:{8180+i};
        keepalive 128;
        keepalive_requests 10000000;
    }}
    server {{
        listen 127.0.0.1:{8080+i};
        server_name bench.local;
        location / {{
            proxy_http_version 1.1;
            proxy_set_header Connection "";
            proxy_set_header Host $http_host;
            proxy_pass http://{mode};
        }}
    }}
"""
        config = f"""
[server]
listen = "127.0.0.1:{8180+i}"
status_listen = "127.0.0.1:{9080+i}"
[php]
ini_file = "/etc/php.ini"
docroot = "{public}"
"""
        if mode == 'worker':
            config += f"""worker = "{directory}/worker.php"
[routing]
discover = false
[pool]
mode = "worker"
children = 4
requests_per_child = 0
"""
        else:
            config += f"""
[routing]
discover = false
[pool]
mode = "request-cycle"
children = 1

[[pool.route]]
prefix = "/"
name = "gateway"
mode = "fastcgi"
socket = "{directory}/php.sock"
children = {SLOTS[mode]}
[pool.route.fastcgi.params]
SERVER_NAME = "bench.local"
SERVER_PORT = "8080"
DOCUMENT_URI = "$fastcgi_script_name"
PATH_INFO = ""
"""
        (directory / (mode + '.toml')).write_text(config)
    (directory / 'nginx.conf').write_text(nginx + '}\n')


def counters():
    # Pool-wide counters can miss concurrent updates. Read per-child totals at rest.
    status = json.loads(fetch(8080, '/_status?json&full'))
    check(len(status['processes']) == 4, status)
    out = {'fpm': sum(child['requests'] for child in status['processes'])}
    for i, mode in enumerate(MODES[1:], 1):
        data = fetch(9080+i, '/metrics')
        counts = dict(re.findall(r'^phrust_requests_total\{pool="([^"]+)"\} (\d+)$', data, re.M))
        out[mode] = int(counts['default' if mode == 'worker' else 'gateway'])
        if mode != 'worker':
            check(counts['default'] == '0', counts)
        for field in ('request_failures', 'queue_rejections', 'worker_timeouts', 'zygote_restarts'):
            errors = re.findall(r'^phrust_' + field + r'_total(?:\{[^}]*\})? (\d+)$', data, re.M)
            check(errors and all(int(n) == 0 for n in errors), (mode, field, errors))
    return out


def snapshot(servers):
    result = {}
    for key, proc in servers.items():
        kind = key if key in ('nginx', 'fpm') else 'phrust'
        count = {'nginx': 2, 'fpm': 4, 'worker': 4}.get(key, 1)
        row = sample(proc.pid, kind=kind, expected_children=count, include_processes=True, budget_ms=1000)
        check(row['complete'], (key, row['errors']))
        result[key] = (row['cpu_ticks'], row['pss_kib'], sorted(
            (pid, item['start']) for pid, item in row['processes'].items()))
    return result


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=6)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def measure(servers, mode, load, clients, seconds):
    before = counters()
    a = snapshot(servers)
    data = load(mode, clients, seconds)
    b = snapshot(servers)
    after = counters()
    check(all(a[key][2] == b[key][2] for key in servers), 'server PID change')
    n = data['requests']
    deltas = {key: after[key] - before[key] for key in MODES}
    deltas['fpm'] -= 1  # Exclude the status poll itself.
    expected = dict.fromkeys(MODES, 0)
    expected[mode] = n
    if mode != 'worker':
        expected['fpm'] = n
    check(deltas == expected, (mode, expected, deltas))

    active = ['nginx'] + [key for key, count in expected.items() if count]
    ticks = {key: b[key][0] - a[key][0] for key in active}
    cpu = {key: round(t * 1e6 / os.sysconf('SC_CLK_TCK') / n, 4) for key, t in ticks.items()}
    pss = {key: b[key][1] for key in active}
    return dict(backend_requests=deltas, cpu_us=round(sum(cpu.values()), 4),
                component_cpu_us=cpu, ticks=ticks, pss_mib=round(sum(pss.values()) / 1024, 3),
                component_pss_kib=pss, **data)


def run(args, app, directory, stack, save):
    root = directory / app
    public = root / 'public'
    path, body, version = application(app, root, args.fixtures)
    configs(directory, public)
    ini_dir = directory / 'ini'
    ini_dir.mkdir()
    (ini_dir / '99-gateway.ini').write_text(PHP_OVERRIDES)
    env = dict(os.environ, **ENV.get(app, {}))
    env.update(PHP_INI_SCAN_DIR=f':{ini_dir}', TOKIO_WORKER_THREADS='2')
    servers = {}

    def start(key, *cmd):
        proc = subprocess.Popen(['taskset', '-c', args.servers, *cmd], cwd=root,
                                env=env, stdout=subprocess.DEVNULL)
        servers[key] = proc
        stack.callback(stop, proc)

    start('fpm', 'php-fpm', '-F', '-c', '/etc/php.ini', '-y', directory / 'fpm.conf')
    for mode in MODES[1:]:
        start(mode, BINARY, 'serve', '--config', directory / (mode + '.toml'))
    start('nginx', 'nginx', '-e', directory / 'nginx.log', '-p', directory, '-c', directory / 'nginx.conf')
    for _ in range(300):
        check(all(p.poll() is None for p in servers.values()), 'server exited')
        try:
            ready = all(fetch(9080 + i, '/ready').strip() == 'ready' for i in range(1, len(MODES)))
            if ready and len(list(directory.glob('worker-*'))) == 4:
                break
        except (OSError, RuntimeError):
            pass
        time.sleep(.05)
    else:
        raise RuntimeError('servers did not become ready')
    settings = json.loads(fetch(8080, '/_probe'))
    check(settings['opcache'] and not settings['jit'], settings)
    expected_extensions = sorted('phrust' if ext == 'cgi-fcgi' else ext for ext in settings['extensions'])
    for file in directory.glob('worker-*'):
        info = json.loads(file.read_text())
        check(info == dict(settings, extensions=expected_extensions), (settings, info))
    print(app, version, settings['version'], 'OPcache enabled, matched non-SAPI extensions, JIT off', flush=True)

    def load(mode, clients, duration):
        command = ['taskset', '-c', args.client, LOAD, '-clients', str(clients),
                   '-duration', f'{duration}s', '-path', path, '-host', 'bench.local',
                   '-exact', body, '-address', f'127.0.0.1:{8080+MODES.index(mode)}']
        return json.loads(subprocess.check_output(command, timeout=duration+25))

    for mode in MODES:
        load(mode, 64, .5)
    time.sleep(.2)
    route = {'tiny': 'public/index.php', 'symfony': 'src/Controller/BenchmarkController.php',
             'laravel': 'routes/web.php'}[app]
    info = dict(version=version, path=path, expected_body=body, php=settings, worker_extensions=expected_extensions,
                route_sha256=sha(root / route), lock_sha256=sha(root / 'composer.lock') if version else None,
                controller_sha256=sha(public / 'index.php'), worker_sha256=sha(public / 'phrust-worker.php'))
    for cycle in range(args.blocks):
        for j, order in enumerate(ORDERS):
            for clients, seconds in [(1, args.serial), (64, args.seconds)]:
                if not seconds:
                    continue
                for pos, k in enumerate(order):
                    mode = MODES[k]
                    load(mode, clients, args.warm)
                    data = measure(servers, mode, load, clients, seconds)
                    row = dict(app=app, clients=clients, mode=mode,
                               round=cycle * len(ORDERS) + j + 1, position=pos + 1, **data)
                    save(app, info, row)
                    print(f"{app:7} {clients:2}c r{row['round']} {mode:9} {data['rps']:8.0f} r/s "
                          f"p50={data['p50_ms']:.3f}ms p95={data['p95_ms']:.3f}ms "
                          f"cpu={data['cpu_us']:.2f}us", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fixtures', type=Path, default=Path('/fixtures'))
    parser.add_argument('--apps', nargs='+', choices=APP_NAMES, default=list(APP_NAMES))
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--servers', default='0-7')
    parser.add_argument('--client', default='8-15')
    parser.add_argument('--seconds', type=float, default=6)
    parser.add_argument('--serial', type=float, default=2)
    parser.add_argument('--warm', type=float, default=1)
    parser.add_argument('--blocks', type=int, default=1)
    args = parser.parse_args()
    check(len(set(args.apps)) == len(args.apps), 'duplicate workloads')
    check(os.geteuid() and args.blocks > 0 and args.warm > 0 and args.seconds > 0 and args.serial >= 0,
          'use a non-root user and valid positive durations')
    check(not args.out.exists(), f'output already exists: {args.out}')
    cpu = re.search(r'^model name\s*:\s*(.+)$', Path('/proc/cpuinfo').read_text(), re.M)
    report = dict(started=datetime.now(timezone.utc).isoformat(), cpu=cpu[1] if cpu else platform.machine(),
                  server_cpus=args.servers, client_cpus=args.client, kernel=platform.release(),
                  nginx=subprocess.getoutput('nginx -v'), phrust=subprocess.getoutput('/phrust --version'),
                  binary_sha256=sha(BINARY), client_sha256=sha(LOAD), clock_ticks=os.sysconf('SC_CLK_TCK'),
                  seconds=args.seconds, serial=args.serial, warmup=args.warm, blocks=args.blocks,
                  image=os.environ.get('BENCH_IMAGE'), php_overrides=PHP_OVERRIDES,
                  workloads=args.apps, apps={}, runs=[])

    def save(name, info, row):
        report['apps'][name] = info
        report['runs'].append(row)
        with tempfile.NamedTemporaryFile('w', dir=args.out.parent, delete=False) as tmp:
            tmp.write(json.dumps(report, indent=2) + '\n')
        Path(tmp.name).replace(args.out)

    for app in args.apps:
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            directory = Path(tmp)
            try:
                run(args, app, directory, stack, save)
            except Exception:
                for file in ['nginx.log', 'fpm.log']:
                    if (directory/file).exists():
                        print((directory/file).read_text()[-800:], file=sys.stderr)
                raise


if __name__ == '__main__':
    main()
