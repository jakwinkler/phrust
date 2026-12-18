"""Measure the synthetic 32 + 32 checkout test in a server-only Linux cgroup.

Run from the checkout root. See docs/1.1.0-benchmarks.md. Two fresh servers
per repetition keep the ordinary high-water mark independent of the pauses
needed for per-pool PSS. The observer and client share a separate cgroup.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import json
from pathlib import Path
import sys
import tempfile
import time

import isolation
from isolation_memory import sample

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tests'))
import isolation_pool as fixture

CHECKPOINT = r"""
    $wave = __DIR__ . '/wave-' . $_GET['step'];
    touch($wave . '/' . getmypid());
    $until = microtime(true) + 8;
    while (!is_file($wave . '/release')) {
        if (microtime(true) > $until) {
            throw new RuntimeException('Memory observer did not release this wave');
        }
        usleep(1000);
    }
"""

CONFIG = """
[server]
listen = "127.0.0.1:8080"
status_listen = "127.0.0.1:9080"
request_timeout = 12
[php]
docroot = "/fixture"
worker = "/fixture/index.php"
ini = ""
[pool]
mode = "worker"
in_process = false
children = 32
requests_per_child = 0
""" + fixture.ROUTE


def stable_tree(master):
    """The pool can still be replenishing the final checkout slots."""
    deadline = time.monotonic() + 4
    while True:
        row = sample(master, expected_children=64, budget_ms=1500, include_processes=True)
        if row['complete'] and row['sampled'] == 67:
            assert row['swap_pss_kib'] == 0
            return row['processes']
        if time.monotonic() > deadline:
            raise RuntimeError(f"Unstable process tree ({row['sampled']} processes): {row['errors']}")
        time.sleep(.01)


def pool_totals(tree, master, catalog, checkout):
    """Assign the two zygotes using verified PHP PIDs, independent of fork order."""
    assert len(catalog) == len(checkout) == 32 and catalog.isdisjoint(checkout)
    parents = {p for p, r in tree.items() if r['role'] == 'zygote'}
    assert len(parents) == 2 and set(tree) == catalog | checkout | parents | {master}
    result = {'master_pss_kib': tree[master]['pss_kib']}
    for name, group in [('checkout', checkout), ('catalog', catalog)]:
        owner, = {tree[p]['parent'] for p in group}
        assert owner in parents and tree[owner]['parent'] == master
        parents.remove(owner)
        result[name + '_zygote_pss_kib'] = tree[owner]['pss_kib']
        for field in ('pss_kib', 'uss_kib'):
            result[name + '_children_' + field] = sum(tree[p][field] for p in group)
    result['tree_pss_kib'] = sum(r['pss_kib'] for r in tree.values())
    return result


def held_wave(master, step, client):
    folder = Path(f'/fixture/wave-{step}')
    deadline = time.monotonic() + 7
    try:
        while True:
            pids = {int(p.name) for p in folder.iterdir()}
            if len(pids) == 64:
                tree = stable_tree(master)
                assert pids == {p for p, r in tree.items() if r['role'] == 'child'}
                return tree
            if client.done():
                client.result()
                raise RuntimeError('Client returned before the checkpoint')
            if time.monotonic() > deadline:
                raise RuntimeError(f'Only {len(pids)} children reached step {step}')
            time.sleep(.001)
    finally:
        (folder / 'release').touch()


def observe(paused):
    master = isolation.master('phrust')
    group = Path(f'/proc/{master}/root/sys/fs/cgroup')
    assert not (group / 'cpu.stat').samefile('/sys/fs/cgroup/cpu.stat')
    for _ in range(300):
        try:
            isolation.fetch(9080, '/ready')
            break
        except (OSError, RuntimeError):
            time.sleep(.02)
    else:
        raise RuntimeError('Pools not ready')

    before = stable_tree(master)
    start = isolation.memory(group)
    with ThreadPoolExecutor(max_workers=1) as executor:
        client = executor.submit(fixture.check, 8080, 9080)
        waves = [held_wave(master, i, client) for i in range(32)] if paused else []
        catalog, steps = client.result()
    time.sleep(1)
    after = stable_tree(master)
    end = isolation.memory(group)
    events = isolation.stat(group / 'memory.events')
    assert events['max'] == events['oom'] == start['swap.current'] == end['swap.current'] == 0

    # Only the single-use children should have been replaced. The very first
    # barrier holds all 64 initial processes, even in the ordinary run.
    fixed = {p: r['start'] for p, r in before.items() if r['role'] != 'child' or p in catalog}
    assert len(fixed) == 35
    for tree in [*waves, after]:
        assert all(tree[p]['start'] == starttime for p, starttime in fixed.items())
    replacements = set(after) - fixed.keys()
    assert replacements.isdisjoint(set.union(*steps))
    summary = dict(variant='paused' if paused else 'ordinary',
                   checkout_pids=sum(map(len, steps)), catalog_pids=len(catalog),
                   before=pool_totals(before, master, catalog, steps[0]),
                   after=pool_totals(after, master, catalog, replacements),
                   start_bytes=start['current'], start_peak_bytes=start['peak'],
                   peak_bytes=end['peak'], end_bytes=end['current'])
    measured = [dict(wave=i+1, **pool_totals(tree, master, catalog, steps[i]))
                for i, tree in enumerate(waves)]
    return summary, measured


def trial(args, paused, folder):
    (folder / 'phrust.toml').write_text(CONFIG)
    (folder / 'index.php').write_text(fixture.source(CHECKPOINT if paused else ''))
    if paused:
        for i in range(32):
            (folder / f'wave-{i}').mkdir()
    common = ['-u', isolation.USER, '-v', f'{folder}:/fixture', '-w', '/fixture']
    container = isolation.docker(
        'run', '-d', '--init', '--network', 'none', *common, '--cpuset-cpus', args.server_cpus,
        '--memory', '8g', '--memory-swap', '8g', '--pids-limit', '512',
        '-v', f'{args.phrust.resolve()}:/phrust:ro', '-e', 'TMPDIR=/fixture',
        args.image, '/phrust', 'serve', '--config', '/fixture/phrust.toml')
    try:
        data = isolation.docker(
            'run', '--rm', *common, '--cpuset-cpus', args.client_cpus, '--network', 'container:'+container,
            '--pid', 'container:'+container, '-v', f'{ROOT}/bench:/tools/bench:ro',
            '-v', f'{ROOT}/tests:/tools/tests:ro', args.image, 'python3', '-B',
            '/tools/bench/checkout_memory.py', 'observe', str(int(paused)), timeout=90)
        return json.loads(data)
    finally:
        isolation.docker('stop', '-t', '6', container)
        isolation.docker('rm', container)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', default='phrust-dev:latest')
    parser.add_argument('--phrust', type=Path, default=Path('target/release/phrust'))
    parser.add_argument('--server-cpus', default='0-7')
    parser.add_argument('--client-cpus', default='8-11')
    parser.add_argument('--rounds', type=int, default=5)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error('rounds must be positive')
    args.out.mkdir(parents=True, exist_ok=False)
    runs = []
    meta = dict(started=isolation.utc(), runs=runs, server_cpus=args.server_cpus,
                client_cpus=args.client_cpus, phrust_sha256=isolation.sha(args.phrust),
                image_id=isolation.docker('image', 'inspect', '-f', '{{.Id}}', args.image),
                sources={str(p.relative_to(ROOT)): isolation.sha(p) for p in
                         (Path(__file__).resolve(), ROOT/'tests/isolation_pool.py',
                          ROOT/'bench/isolation_memory.py', ROOT/'bench/isolation.py')})
    with (args.out / 'checkout.csv').open('w', newline='') as stream:
        writer = None
        for i in range(1, args.rounds+1):
            for paused in (False, True) if i % 2 else (True, False):
                with tempfile.TemporaryDirectory() as work:
                    summary, waves = trial(args, paused, Path(work))
                runs.append(dict(run=i, **summary))
                print(i, summary['variant'], summary['checkout_pids'], 'checkout PIDs,',
                      len(waves), 'held waves,', round(summary['peak_bytes']/2**20, 2),
                      'MiB container peak', flush=True)
                for wave in waves:
                    if writer is None:
                        writer = csv.DictWriter(stream, fieldnames=['run', *wave], lineterminator='\n')
                        writer.writeheader()
                    writer.writerow(dict(run=i, **wave))
    (args.out / 'checkout.json').write_text(json.dumps(meta, indent=2)+'\n')


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Run with assertions enabled')
    if sys.argv[1:2] == ['observe']:
        print(json.dumps(observe(bool(int(sys.argv[2])))))
    else:
        main()
