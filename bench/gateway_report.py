"""Verify a gateway run, print its tables and optionally refresh the chart and website data."""
import argparse
import csv
import io
import json
import math
from pathlib import Path
import re
from statistics import median

from isolation import ORDERS

MODES = ('fpm', 'gateway4', 'gateway64', 'worker')
LABELS = ('Direct FPM', 'Via Phrust, 4 slots', 'Via Phrust, 64 slots', 'Resident workers')
NAMES = {'tiny': 'Tiny PHP', 'symfony': 'Symfony', 'laravel': 'Laravel'}


def check(condition, message):
    if not condition:
        raise ValueError(message)


def verify(data):
    apps = data['workloads']
    checks = [(1, data['serial']), (64, data['seconds'])]
    rounds = range(1, data['blocks'] * len(ORDERS) + 1)
    check(apps and set(apps) == data['apps'].keys() and len(set(apps)) == len(apps),
          'missing or duplicate workloads')
    expected = [(app, r, clients, duration, pos, MODES[i])
                for app in apps for r in rounds for clients, duration in checks if duration
                for pos, i in enumerate(ORDERS[(r - 1) % len(ORDERS)], 1)]
    check(expected and len(data['runs']) == len(expected), 'incomplete run')
    results = {}
    for test, row in zip(expected, data['runs']):
        app, r, clients, duration, pos, mode = test
        check((app, r, clients, pos, mode) == tuple(row[k] for k in ('app', 'round', 'clients', 'position', 'mode')),
              f'wrong order at {test}')
        n = row['requests']
        body = 'ok' if app == 'tiny' else 'user=anonymous\n'
        check(data['apps'][app]['expected_body'] == body and row['bytes'] == n * len(body),
              f'wrong body size at {test}')
        check(n >= clients and row['seconds'] >= duration and math.isclose(n / row['seconds'], row['rps']),
              f'invalid rate or duration at {test}')
        check(0 < row['p50_ms'] <= row['p95_ms'] <= row['p99_ms'], f'invalid latency at {test}')
        counters = {key: n if key == mode or (key == 'fpm' and mode != 'worker') else 0 for key in MODES}
        check(row['backend_requests'] == counters, f'backend mismatch at {test}')
        components = {'nginx'} | {k for k, count in counters.items() if count}
        check(row['ticks'].keys() == components == row['component_pss_kib'].keys(), f'wrong components at {test}')
        cpu = {k: round(t * 1e6 / data['clock_ticks'] / n, 4) for k, t in row['ticks'].items()}
        check(cpu == row['component_cpu_us'] and round(sum(cpu.values()), 4) == row['cpu_us'],
              f'CPU mismatch at {test}')
        check(round(sum(row['component_pss_kib'].values()) / 1024, 3) == row['pss_mib'], f'PSS mismatch at {test}')
        results.setdefault((app, clients, mode), []).append(row)
    return results


def tables(data):
    runs = verify(data)
    chart = {}
    measured = sum(row['requests'] for row in data['runs'])
    print(f"{measured:,} validated requests in {len(data['runs'])} samples.\n")
    print('| Application | Path | Req/s | Range (req/s) | p50 (1 client, µs) | p95 (ms) | p99 (ms) | CPU (µs/req) |')
    print('|---|---|---:|---:|---:|---:|---:|---:|')
    for app in data['workloads']:
        chart[app] = {}
        for mode, label in zip(MODES, LABELS):
            group = runs[app, 64, mode]
            rates = [row['rps'] for row in group]
            latency = median(row['p50_ms'] * 1000 for row in runs[app, 1, mode]) if data['serial'] else None
            p95, p99, cpu = [median(row[key] for row in group) for key in ('p95_ms', 'p99_ms', 'cpu_us')]
            chart[app][mode] = dict(rps=median(rates), p50_us=latency, p95_ms=p95, cpu_us=cpu)
            serial = f'{latency:,.1f}' if latency is not None else '—'
            print(f'| {NAMES[app]} | {label} | {median(rates):,.0f} | {min(rates):,.0f}–{max(rates):,.0f} '
                  f'| {serial} | {p95:.3f} | {p99:.3f} | {cpu:,.1f} |')

    print('\n| Application | Slots | Req/s change | Range across rounds | p50 change (1 client, µs) '
          '| Server CPU change (µs/req) | Phrust CPU (µs/req) |')
    print('|---|---:|---:|---:|---:|---:|---:|')
    for app in data['workloads']:
        for mode in ('gateway4', 'gateway64'):
            pairs = list(zip(runs[app, 64, mode], runs[app, 64, 'fpm']))
            changes = [100 * (a['rps'] / b['rps'] - 1) for a, b in pairs]
            cpu = median(a['cpu_us'] - b['cpu_us'] for a, b in pairs)
            phrust_cpu = median(a['component_cpu_us'][mode] for a, _ in pairs)
            serial = '—'
            if data['serial']:
                latency = median((a['p50_ms'] - b['p50_ms']) * 1000
                                 for a, b in zip(runs[app, 1, mode], runs[app, 1, 'fpm']))
                serial = f'{latency:+.1f}'
            print(f"| {NAMES[app]} | {mode[7:]} | {median(changes):+.1f}% | {min(changes):+.1f}% to "
                  f"{max(changes):+.1f}% | {serial} | {cpu:+.1f} | {phrust_cpu:.1f} |")
    return chart


def site_csv(data):
    """Keep the standalone website's public measurements in sync with the full archive."""
    fields = ('app', 'mode', 'clients', 'round', 'position', 'seconds', 'requests',
              'rps', 'p50_ms', 'p95_ms', 'p99_ms', 'cpu_us')
    stream = io.StringIO()
    writer = csv.writer(stream, lineterminator='\n')
    writer.writerow([*fields, 'nginx_cpu_us', 'phrust_cpu_us', 'fpm_cpu_us'])
    for row in data['runs']:
        cpu = row['component_cpu_us']
        writer.writerow([*(row[k] for k in fields), cpu['nginx'],
                         0 if row['mode'] == 'fpm' else cpu[row['mode']], cpu.get('fpm', 0)])
    return stream.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('--update-chart', type=Path, help='replace the medians in an existing chart')
    parser.add_argument('--site-csv', type=Path, help='export all timed samples for the documentation site')
    args = parser.parse_args()
    data = json.loads(args.input.read_text())
    chart = tables(data)
    if args.update_chart or args.site_csv:
        check(chart.keys() == NAMES.keys() and chart['tiny']['fpm']['p50_us'] is not None,
              'exports need all three apps and both client counts')
    if args.site_csv:
        args.site_csv.write_text(site_csv(data))
    if args.update_chart:
        tag = '<script type="application/json" id="medians">'
        html, count = re.subn(re.escape(tag) + r'.*?</script>', tag + json.dumps(chart) + '</script>',
                              args.update_chart.read_text())
        check(count == 1, 'expected a single medians block')
        args.update_chart.write_text(html)


if __name__ == '__main__':
    main()
