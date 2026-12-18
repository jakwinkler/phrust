"""Measure a fresh 32-slot PHP server per application, mode and round.

Run on Linux with Docker and cgroup v2. See docs/1.1.0-benchmarks.md.
Only run on disposable app copies. No ports are published.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import re
from statistics import median
import subprocess
import sys
import tempfile
import time

from isolation_memory import sample

HERE = Path(__file__).resolve().parent
MODES = ('worker', 'single-use', 'request-cycle', 'fpm')
# Balanced crossover. Each mode occupies each position and follows every other
# mode once within a four-round block.
ORDERS = ((0, 1, 3, 2), (1, 2, 0, 3), (2, 3, 1, 0), (3, 0, 2, 1))
INI = """opcache.enable=1
opcache.enable_cli=1
opcache.jit=disable
opcache.jit_buffer_size=0
opcache.memory_consumption=512
opcache.max_accelerated_files=60000
opcache.validate_timestamps=0
opcache.file_update_protection=0
memory_limit=1024M
realpath_cache_size=10M
realpath_cache_ttl=7200
display_errors=0
log_errors=1
html_errors=0
register_argc_argv=0
auto_globals_jit=0
output_buffering=0
implicit_flush=1
max_execution_time=0
"""
HOST = "127.0.0.1"
USER = f"{os.getuid()}:{os.getgid()}"


def utc():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def docker(*command, **kwargs):
    return subprocess.check_output(['docker', *command], text=True, **kwargs).strip()


def config(directory, app, mode, children):
    root = '/tmp/shop' if app == 'shop' else f'/bench/{app}'
    public = root + ('/pub' if app == 'shop' else '/public')
    index = 'emcube.php' if app == 'shop' and mode == 'worker' else 'index.php'
    worker = f'worker = "{root}/phrust-worker.php"' if mode == 'worker' else ''
    (directory / '99-isolation.ini').write_text(INI)
    if mode != 'fpm':
        (directory / 'phrust.toml').write_text(f"""
[server]
listen = "127.0.0.1:8080"
status_listen = "127.0.0.1:9080"
[php]
ini_file = "/etc/php.ini"
docroot = "{public}"
index = "{index}"
{worker}
[routing]
discover = false
[pool]
mode = "{mode}"
children = {children}
""")
        return ['/phrust', 'serve', '--config', '/cfg/phrust.toml']
    (directory / 'fpm.conf').write_text(f"""
[global]
daemonize = no
error_log = /tmp/fpm-errors
[www]
listen = 127.0.0.1:9000
pm = static
pm.max_children = {children}
pm.max_requests = 0
clear_env = no
catch_workers_output = yes
""")
    (directory / 'nginx.conf').write_text(f"""
daemon off;
worker_processes 1;
pid /tmp/nginx.pid;
error_log /tmp/nginx-errors;
events {{ worker_connections 2048; }}
http {{
    access_log off;
    keepalive_requests 1000000;
    client_body_temp_path /tmp/body;
    proxy_temp_path /tmp/proxy;
    fastcgi_temp_path /tmp/fastcgi;
    uwsgi_temp_path /tmp/uwsgi;
    scgi_temp_path /tmp/scgi;
    server {{
        listen 127.0.0.1:8080;
        root {public};
        location / {{
            rewrite ^ /index.php break;
            include /etc/nginx/fastcgi_params;
            fastcgi_param SCRIPT_FILENAME $document_root/index.php;
            fastcgi_pass 127.0.0.1:9000;
        }}
    }}
}}
""")
    return ['bash', '-ec', 'php-fpm -F -c /etc/php.ini -y /cfg/fpm.conf & '
            'nginx -e /tmp/nginx-errors -p /tmp -c /cfg/nginx.conf & wait -n']


def application(app, fixtures):
    if app == 'shop':
        return ['--network', 'container:phrust-isolation-shop-services',
                '-v', 'phrust-isolation-shop-code:/tmp/shop', '-w', '/tmp/shop',
                '-e', 'EMCUBE_ROOT=/tmp/shop', '-e', 'EMCUBE_AREA=frontend',
                '-e', 'EMCUBE_DIAGNOSTICS=1', '-e', 'NO_COLOR=1']
    return ['--network', 'none', '-v', f'{fixtures}:/bench', '-w', f'/bench/{app}',
            '-e', 'APP_ENV=' + ('prod' if app == 'symfony' else 'production'),
            '-e', 'APP_DEBUG=0', '-e', 'SESSION_DRIVER=array', '-e', 'CACHE_STORE=file']


def endpoint(app):
    if app == 'shop':
        return ['-host', 'mcube.test:9443', '-https', '-path',
                '/consumer-electronics/computers-displays/laptops.html',
                '-marker', 'Laptops', '-products', '8', '-min', '50000']
    return ['-path', '/bench-whoami', '-exact', 'user=anonymous\n']


def stat(path):
    return {k: int(v) for k, v in (line.split() for line in path.read_text().splitlines())}


def memory(cgroup):
    # shmem is included in file, never add both to memory.current.
    stats = stat(cgroup / 'memory.stat')
    return {**{k: stats[k] for k in ('anon', 'shmem', 'kernel', 'file')},
            **{k: int((cgroup / ('memory.' + k)).read_text())
               for k in ('current', 'swap.current', 'peak')}}


def master(name):
    for proc in Path('/proc').glob('[0-9]*'):
        try:
            if (proc / 'comm').read_text().strip() != name:
                continue
            parent = (proc / 'stat').read_text().rsplit(')', 1)[1].split()[1]
            if Path('/proc', parent, 'comm').read_text().strip() != name:
                return int(proc.name)
        except FileNotFoundError:
            pass
    raise RuntimeError(f'{name} master not running')


def fetch(port, path):
    conn = http.client.HTTPConnection(HOST, port, timeout=1)
    try:
        conn.request('GET', path)
        res = conn.getresponse()
        text = res.read().decode()
        if res.status != 200:
            raise RuntimeError(f'{path} HTTP {res.status}')
        return text
    finally:
        conn.close()


def counters():
    return {key: int(n) for key, n in re.findall(
        r'^(phrust_(?:requests_total|request_failures_total|zygote_restarts_total|pool_live))(?:\{pool="default"\})? (\d+)$',
        fetch(9080, '/metrics'), re.M)}


def measure(app, mode, children, clients, warm, seconds):
    fpm = mode == 'fpm'
    pid = master('php-fpm' if fpm else 'phrust')
    extra = {master('nginx'): 'nginx'} if fpm else {}
    cgroup = Path(f'/proc/{pid}/root/sys/fs/cgroup')
    if (cgroup / 'cpu.stat').samefile('/sys/fs/cgroup/cpu.stat'):
        raise RuntimeError("load client must not share the server's cgroup")

    def snapshot():
        for _ in range(100):
            row = sample(pid, kind='fpm' if fpm else 'phrust', extra_roots=extra,
                         expected_children=children, budget_ms=1500)
            if row['complete'] and row['sampled'] == children + (3 if fpm else 2):
                return row
            time.sleep(.05)
        raise RuntimeError(f"incomplete tree: {row['errors']} ({row['sampled']} processes)")

    if not fpm:
        for _ in range(600):
            try:
                if counters()['phrust_pool_live'] == children:
                    break
            except (OSError, RuntimeError):
                pass
            time.sleep(.05)
        else:
            raise RuntimeError("PHP pool did not become ready")

    def client(duration):
        args = ['/load', '-clients', str(clients), '-duration', f'{duration}s', *endpoint(app)]
        if app == 'shop' and mode == 'worker':
            args.append('-emcube')
        return args

    cold = snapshot()
    warmup = json.loads(subprocess.check_output(client(warm), timeout=warm + 30))
    time.sleep(.4)
    baseline = snapshot()
    warm_memory = memory(cgroup)
    pre = counters() if not fpm else {}
    if not fpm and pre['phrust_requests_total'] != warmup['requests']:
        raise RuntimeError(f"warmup dispatch mismatch: {pre}, {warmup}")
    stats = []
    before = stat(cgroup / 'cpu.stat')
    start = time.monotonic()
    with subprocess.Popen(client(seconds), stdout=subprocess.PIPE) as load:
        while load.poll() is None:
            elapsed = time.monotonic() - start
            if elapsed > seconds + 30:
                load.kill()
                raise RuntimeError('client deadline exceeded')
            if .1 < elapsed < seconds:
                stats.append(dict(t=round(elapsed, 4), **memory(cgroup)))
            try:
                load.wait(timeout=.2)
            except subprocess.TimeoutExpired:
                continue
        if load.returncode:
            raise RuntimeError('load generator failed')
        timed = json.load(load.stdout)
    after = stat(cgroup / 'cpu.stat')
    time.sleep(.5)
    idle = [snapshot()]
    for _ in range(2):
        time.sleep(.25)
        idle.append(snapshot())
    if not all(row['children'] == idle[0]['children'] for row in idle):
        raise RuntimeError('unstable pool after load')
    settled = sorted(idle, key=lambda row: row['pss_kib'])[1]
    idle_memory = memory(cgroup)
    final = counters() if not fpm else {}
    if not fpm and (final['phrust_requests_total'] - pre['phrust_requests_total'] != timed['requests']
                    or final['phrust_request_failures_total'] or final['phrust_zygote_restarts_total']):
        raise RuntimeError(f'dispatch mismatch or failures: {pre} => {final}')
    replaced = len(set(map(tuple, baseline['children'])) - set(map(tuple, settled['children'])))
    if replaced != (children if mode == 'single-use' else 0):
        raise RuntimeError(f'unexpected number of child identities replaced: {replaced}')
    events = stat(cgroup / 'memory.events')
    if events['oom'] or events['max'] or any(row['swap.current'] for row in stats):
        raise RuntimeError('memory pressure or swap detected')
    if len(stats) < seconds * 3:
        raise RuntimeError('insufficient memory samples')
    active = [(row['anon'] + row['shmem']) / 2**20 for row in stats]
    cpu_us = after['usage_usec'] - before['usage_usec']
    return {**timed, 'cpu_us': cpu_us / timed['requests'],
            'anon_mib': median(active), 'high_mib': max(active),
            'after_pss_mib': settled['pss_kib'] / 1024, 'replaced': replaced,
            'warm_memory': warm_memory, 'idle_memory': idle_memory,
            'idle_pss_kib': [r['pss_kib'] for r in idle], 'cold': cold, 'baseline': baseline, 'settled': settled, 'events': events,
            'cpu_before': before, 'cpu_after': after, 'warmup': warmup,
            'counts_before': pre, 'counts_after': final, 'samples': stats}


def trial(args, app, mode, directory):
    command = config(directory, app, mode, args.children)
    container = docker('run', '-d', '--init', '-u', USER,
                       '--cpuset-cpus', args.server_cpus, '--memory', args.memory,
                       '--memory-swap', args.memory, '--pids-limit', '512',
                       '-v', f'{args.phrust.resolve()}:/phrust:ro', '-v', f'{directory}:/cfg:ro',
                       '-e', 'PHP_INI_SCAN_DIR=/etc/php.d:/cfg', '-e', 'HOME=/tmp',
                       '-e', 'RUST_LOG=warn', *application(app, args.fixtures.resolve()),
                       args.image, *command)
    try:
        # Docker starts the observer after the service has entered its PID namespace.
        time.sleep(.5)
        return json.loads(docker('run', '--rm', '-u', USER, '--cpuset-cpus', args.client_cpus,
                         '--network', 'container:' + container, '--pid', 'container:' + container,
                         '-v', f'{HERE}:/tools:ro', '-v', f'{args.load.resolve()}:/load:ro',
                         args.image, 'python3', '-B', '/tools/isolation.py', 'observe',
                         app, mode, str(args.children), str(args.clients), str(args.warm),
                         str(args.seconds), timeout=args.seconds + args.warm + 115))
    except Exception:
        print(docker('logs', '--tail=10', container, stderr=subprocess.STDOUT)[-1400:], file=sys.stderr)
        raise
    finally:
        docker('stop', '-t', '6', container)
        docker('rm', container)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', default='phrust-dev:latest')
    parser.add_argument('--phrust', type=Path, default=Path('target/release/phrust'))
    parser.add_argument('--fixtures', type=Path, default=Path('target/bench-frameworks'))
    parser.add_argument('--load', type=Path, default=Path('target/bench-110/load'))
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--apps', nargs='+', choices=['symfony', 'laravel', 'shop'], default=['symfony','laravel'])
    parser.add_argument('--modes', nargs='+', choices=MODES, default=MODES)
    parser.add_argument('--server-cpus', default='0-7')
    parser.add_argument('--client-cpus', default='8-11')
    parser.add_argument('--memory', default='8g')
    for key, default in [('children', 32), ('clients', 64), ('seconds', 15), ('warm', 4), ('rounds', 4)]:
        parser.add_argument('--' + key, type=int, default=default)
    args = parser.parse_args()
    if min(args.children, args.clients, args.seconds, args.warm, args.rounds) < 1:
        parser.error('all numeric arguments must be positive')
    args.out.mkdir(parents=True, exist_ok=False)
    metadata = dict(started=utc(), kernel=platform.release(), args=vars(args),
                    cpu=re.search(r'model name\s+: (.+)', Path('/proc/cpuinfo').read_text())[1],
                    image_id=docker('image', 'inspect', '-f', '{{.Id}}', args.image),
                    phrust_sha256=sha(args.phrust), client_sha256=sha(args.load), ini=INI,
                    sources={p.name: sha(p) for p in (HERE/'isolation.py', HERE/'isolation_load.go',
                             HERE/'isolation_memory.py', HERE/'isolation_frameworks.py')})
    (args.out/'environment.json').write_text(json.dumps(metadata,default=str,indent=2)+'\n')
    def verify_shop():
        if 'shop' in args.apps:
            status = docker('run', '--rm', '-u', USER, '-e', 'HOME=/tmp',
                            *application('shop', args.fixtures.resolve()), args.image, 'php',
                            '-d', 'memory_limit=1024M', 'bin/magento', 'cache:status', '--no-ansi')
            if not re.search(r'^\s*full_page:\s+0\s*$', status, re.M):
                raise RuntimeError("Magento full-page cache must be disabled")
            with (args.out/'fpc.log').open('a') as log:
                print(utc(), 'full_page: 0', file=log)
    verify_shop()
    for r in range(args.rounds):
        for app in args.apps:
            for i, index in enumerate(ORDERS[r % len(ORDERS)]):
                mode = MODES[index]
                if mode not in args.modes:
                    continue
                print(utc(), app, mode, r+1, 'starting', flush=True)
                with tempfile.TemporaryDirectory() as work:
                    row = trial(args, app, mode, Path(work))
                row.update(ended=utc(), app=app, mode=mode, round=r+1, position=i+1,
                           path=endpoint(app)[endpoint(app).index('-path')+1])
                (args.out/f'{app}-{r+1}-{mode}.json').write_text(json.dumps(row,indent=2)+'\n')
                print(f"{row['rps']:,.0f} req/s, {row['p95_ms']:.2f} ms p95, "
                      f"{row['anon_mib']:.1f} MiB anon+shmem, {row['after_pss_mib']:.1f} MiB settled PSS",
                      flush=True)

    verify_shop()


if __name__ == '__main__':
    if sys.argv[1:2] == ['observe']:
        print(json.dumps(measure(*sys.argv[2:4], *map(int, sys.argv[4:]))))
    else:
        main()
