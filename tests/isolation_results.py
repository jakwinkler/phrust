"""Recompute the published isolation tables from the local data, without Docker."""
import csv
import json
import math
from pathlib import Path
from statistics import median
import sys

ROOT = Path(__file__).resolve().parents[1]
STEM = ROOT / 'bench/results/2026-12-18-isolation'
GC_POOL = STEM.with_name('2026-12-18-symfony-gc-pool')
GUIDE = ROOT / 'docs/1.1.0-benchmarks.md'
APPS = {'shop': 'Magento / emCube', 'symfony': 'Symfony', 'laravel': 'Laravel'}
MODES = {'worker': 'Worker', 'single-use': 'Single-use',
         'request-cycle': 'Request-cycle', 'fpm': 'nginx + FPM'}


def read_csv(path):
    with path.open(newline='') as source:
        return list(csv.DictReader(source))


def key(row):
    return row['app'], row['mode'], int(row['round'])


def check():
    env = json.loads(STEM.with_suffix('.json').read_text())
    assert env['settings']['children'] == 32 and env['settings']['clients'] == 64
    assert env['settings']['seconds'] == 15 and env['settings']['warm'] == 5
    checks = next(c['fpc'] for c in env['campaigns'] if 'shop' in c['apps'])
    assert len(checks) == 2 and all(r.endswith('full_page: 0') for r in checks)
    runtimes = json.loads(Path(str(STEM) + '-runtime.json').read_text())
    assert set(runtimes) == set(MODES)
    for runtime in runtimes.values():
        assert runtime['php'] == '8.5.13' and not runtime['zts']
        assert runtime['opcache'] and not runtime['jit']
        assert runtime['settings'] == runtimes['worker']['settings']
        assert len(runtime['extensions']) == 54

    expected = {(a, m, r) for a in APPS for m in MODES for r in range(1, 5)}
    return trials(STEM, env, expected)


def trials(stem, env, expected):
    runs = read_csv(stem.with_suffix('.csv'))
    series = read_csv(Path(str(stem) + '-samples.csv'))
    assert len(runs) == env['trials'] == len(expected)
    assert len(series) == env['samples']
    assert sum(int(row['requests']) for row in runs) == env['requests']
    assert set(map(key, runs)) == set(map(key, series)) == expected
    for row in runs:
        assert row['oom_events'] == row['memory_max_events'] == '0'
        if row['mode'] != 'fpm':
            assert row['phrust_dispatches'] == row['requests']
            assert row['phrust_failures'] == row['zygote_restarts'] == '0'
        group = [s for s in series if key(s) == key(row)]
        assert len(group) == int(row['samples']) >= 45
        times = [float(s['t']) for s in group]
        assert times == sorted(set(times)) and 0 < times[0] < times[-1] < 15
        values = [float(s['anon_mib']) + float(s['shmem_mib']) for s in group]
        assert abs(float(row['anon_mib']) - median(values)) < .000002
        assert abs(float(row['high_mib']) - max(values)) < .000002
        assert float(row['peak_mib']) >= max(float(s['current_mib']) for s in group)
        assert int(row['replaced']) == (32 if row['mode'] == 'single-use' else 0)
        requests = int(row['requests'])
        assert math.isclose(requests / float(row['seconds']), float(row['rps']), rel_tol=1e-6)
        assert abs(int(row['total_cpu_us']) / requests - float(row['cpu_us'])) < .000001
        assert 0 < float(row['p50_ms']) <= float(row['p95_ms']) <= float(row['p99_ms'])
        if row['app'] == 'shop':
            assert row['path'] == '/consumer-electronics/computers-displays/laptops.html'
            assert int(row['body_bytes']) >= 50_000 * requests
        else:
            assert row['path'] == '/bench-whoami'
            assert int(row['body_bytes']) == len(b'user=anonymous\n') * requests
    return runs


def diagnostics():
    allocations = read_csv(STEM.with_name('2026-12-18-gc.csv'))
    assert len(allocations) == 50
    for variant in ('default', 'collect_1000'):
        selected = [r for r in allocations if r['variant'] == variant]
        assert [int(r['completed_requests']) for r in selected] == list(range(1000, 25001, 1000))
        arenas = [int(r['allocated_bytes']) for r in selected]
        if variant == 'default':
            assert all(n == 12 * 2**20 for n in arenas[9:])
            for i in (9, 19):
                assert int(selected[i]['used_after_bytes']) < int(selected[i-1]['used_after_bytes'])
        else:
            assert set(arenas) == {4 * 2**20}
    primary = json.loads(STEM.with_suffix('.json').read_text())
    env = json.loads(GC_POOL.with_suffix('.json').read_text())
    assert env['variant'] == 'Symfony worker collecting cycles every 1000 requests'
    assert env['settings'] == {**primary['settings'], 'modes': ['worker']}
    for field in ('image_id', 'phrust_sha256', 'client_sha256', 'ini', 'sources'):
        assert env[field] == primary[field]
    return trials(GC_POOL, env, {('symfony', 'worker', r) for r in range(1, 5)})


def tables(runs):
    memory, speed = [], []
    for app, title in APPS.items():
        subset = [row for row in runs if row['app'] == app]
        assert len({r['path'] for r in subset}) == 1
        for mode, name in MODES.items():
            selected = [r for r in subset if r['mode'] == mode]
            assert sorted(int(r['position']) for r in selected) == [1,2,3,4]

            def values(field):
                return [float(r[field]) for r in selected]

            def mid(field):
                return median(values(field))

            first = f'| {title} | {name} |'
            memory.append(f"{first} {mid('anon_mib'):,.1f} | {max(values('high_mib')):,.1f} | "
                          f"{mid('idle_mib'):,.1f} | {mid('after_pss_mib'):,.1f} | "
                          f"{mid('idle_child_uss_mean_mib'):.2f} | {max(values('peak_mib')):,.1f} |")
            speed.append(f"{first} {mid('rps'):,.0f} | {min(values('rps')):,.0f}–{max(values('rps')):,.0f} | "
                         f"{mid('p95_ms'):,.2f} | {mid('p99_ms'):,.2f} | {mid('cpu_us'):,.0f} |")
    return ['\n'.join(memory), '\n'.join(speed)]


def checkout_memory():
    """Rebuild the mixed-pool checkpoints separately from the timed trials."""
    stem = STEM.with_name('2026-12-18-checkout')
    data = json.loads(stem.with_suffix('.json').read_text())
    primary = json.loads(STEM.with_suffix('.json').read_text())
    for field in ('image_id', 'phrust_sha256'):
        assert data[field] == primary[field]
    runs = data['runs']
    assert len(runs) == 10
    expected = {(i, mode) for i in range(1, 6) for mode in ('ordinary', 'paused')}
    assert {(r['run'], r['variant']) for r in runs} == expected
    for r in runs:
        assert r['checkout_pids'] == 1024 and r['catalog_pids'] == 32
        assert r['peak_bytes'] >= r['start_peak_bytes'] >= r['start_bytes'] > 0
        assert r['peak_bytes'] >= r['end_bytes'] > 0

    def totals(row):
        children = row['checkout_children_pss_kib']
        parent = row['checkout_zygote_pss_kib']
        catalog = row['catalog_children_pss_kib'] + row['catalog_zygote_pss_kib']
        assert row['tree_pss_kib'] == children + parent + catalog + row['master_pss_kib']
        assert 0 < row['checkout_children_uss_kib'] <= children
        assert 0 < row['catalog_children_uss_kib'] <= row['catalog_children_pss_kib']
        return children, parent, children + parent, catalog, row['tree_pss_kib']

    def middle(group):
        return tuple(map(median, zip(*group)))

    waves = [{k: int(v) for k, v in row.items()} for row in read_csv(stem.with_suffix('.csv'))]
    assert len(waves) == 160
    private = []
    phases = {name: [] for name in ('Before traffic', 'First 32', 'All groups', 'Last 32', 'One second later')}
    for run in runs:
        if run['variant'] == 'ordinary':
            totals(run['before'])
            totals(run['after'])
            continue
        group = [w for w in waves if w['run'] == run['run']]
        assert [w['wave'] for w in group] == list(range(1, 33))
        samples = list(map(totals, group))
        private.append(median(w['checkout_children_uss_kib'] / 32 for w in group))
        phases['Before traffic'].append(totals(run['before']))
        phases['First 32'].append(samples[0])
        phases['All groups'].append(middle(samples))
        phases['Last 32'].append(samples[-1])
        phases['One second later'].append(totals(run['after']))
    text = []
    for name, readings in phases.items():
        cells = ' | '.join(f'{v/1024:.1f}' for v in middle(readings))
        text.append(f'| {name} | {cells} |')
    peaks = [r['peak_bytes']/2**20 for r in runs if r['variant'] == 'ordinary']
    highest = max(totals(w)[2] for w in waves) / 1024
    return ['\n'.join(text), f'**{median(peaks):.1f} MiB** (range {min(peaks):.1f}–{max(peaks):.1f} MiB)',
            f'The highest checkout pool reading was **{highest:.1f} MiB**.',
            f'**{median(private):.0f} KiB of private memory**']


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Run with assertions enabled')
    rows = check()
    for block in tables(rows) + checkout_memory():
        if '--print' in sys.argv:
            print(block)
        else:
            assert block in GUIDE.read_text(), 'Table mismatch, inspect --print'
    print(f"{len(rows)} runs and {sum(int(row['requests']) for row in rows):,} responses checked")
    print("10 mixed-pool runs and 160 occupied checkout snapshots checked")
    extra = diagnostics()
    print(f"{len(extra)} additional Symfony GC runs and 50 allocation checkpoints checked")
