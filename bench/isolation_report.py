"""Audit the isolation run directories and export comparable per-trial and sampled measurements."""
import argparse
import csv
import json
import math
from pathlib import Path
from statistics import median

MIB = 1024 ** 2
MODES = ('worker', 'single-use', 'request-cycle', 'fpm')
ORDER = ((0, 1, 3, 2), (1, 2, 0, 3), (2, 3, 1, 0), (3, 0, 2, 1))


def check(ok, message):
    if not ok:
        raise ValueError(message)


def convert(row, args):
    mode = row['mode']
    group = dict(app=row['app'], mode=mode, round=row['round'])
    n = args['children']
    fpm = mode == 'fpm'
    for key in ('cold', 'baseline', 'settled'):
        snapshot = row[key]
        check(snapshot['complete'] and snapshot['sampled'] == n + (3 if fpm else 2),
              'incomplete process tree')
        check(len(snapshot['children']) == n and snapshot['swap_pss_kib'] == 0,
              'wrong slot count or swapped application pages')
    old, new = (set(map(tuple, row[k]['children'])) for k in ('baseline', 'settled'))
    check(len(old-new) == row['replaced'] == (n if mode == 'single-use' else 0), 'unexpected churn')
    count, duration = row['requests'], row['seconds']
    check(duration >= args['seconds'] and count >= args['clients'], 'short run')
    order = [MODES[i] for i in ORDER[(row['round']-1) % 4]]
    check(row['position'] == order.index(mode)+1, 'wrong order')
    # The runner records positions before filtering. The CSV describes
    # the actual run order, including for single-mode diagnostic campaigns.
    position = [m for m in order if m in args['modes']].index(mode) + 1
    dispatched = failures = restarts = None
    if not fpm:
        before, after = row['counts_before'], row['counts_after']
        dispatched = after['phrust_requests_total'] - before['phrust_requests_total']
        failures = after['phrust_request_failures_total']
        restarts = after['phrust_zygote_restarts_total']
        check(dispatched == count, 'missing requests')
        check(restarts == failures == 0, 'failed requests or restarts')
    if row['app'] != 'shop':
        check(row['bytes'] == count * len(b'user=anonymous\n'), 'wrong framework response sizes')
    cpu = row['cpu_after']['usage_usec'] - row['cpu_before']['usage_usec']
    check(cpu > 0 and math.isclose(cpu/count, row['cpu_us']), 'invalid CPU delta')
    check(math.isclose(count/duration, row['rps']), 'invalid rate')
    check(0 < row['p50_ms'] <= row['p95_ms'] <= row['p99_ms'], 'invalid percentiles')
    check(row['events']['max'] == row['events']['oom'] == 0, 'cgroup memory pressure')
    raw = row['samples']
    check(len(raw) >= 3 * args['seconds'] and all(0 < r['t'] < args['seconds'] for r in raw)
          and all(a['t'] < b['t'] for a,b in zip(raw,raw[1:])), 'invalid sample times')
    check(all(r['swap.current'] == 0 for r in raw), 'server swapped')
    active = [(r['anon'] + r['shmem'])/MIB for r in raw]
    check(row['anon_mib'] == median(active) and row['high_mib'] == max(active), 'bad memory totals')
    check(row['after_pss_mib'] == median(row['idle_pss_kib'])/1024, 'bad idle PSS')
    trace = [{**group, 't': r['t'], **{k+'_mib': r[k]/MIB for k in ('anon','shmem','current','kernel')}}
             for r in raw]
    idle = row['idle_memory']
    check(idle['peak'] >= max(r['current'] for r in raw), 'impossible memory high-water mark')
    child = row['settled']['roles']['fpm_worker' if fpm else 'child']
    summary = {**group, 'position': position, **{k: row[k] for k in ('path','requests','seconds','rps',
                'p50_ms','p95_ms','p99_ms','cpu_us','anon_mib','high_mib','after_pss_mib','replaced')},
               'cold_pss_mib': row['cold']['pss_kib']/1024,
               'warm_pss_mib': row['baseline']['pss_kib']/1024,
               'idle_mib': (idle['anon'] + idle['shmem']) / MIB,
               'idle_child_pss_mean_mib': child['pss_kib']/1024/n,
               'idle_child_uss_mean_mib': child['uss_kib']/1024/n,
               'warm_peak_mib': row['warm_memory']['peak']/MIB,
               'peak_mib': idle['peak']/MIB, 'samples': len(trace), 'total_cpu_us': cpu,
               'cpu_user_us': row['cpu_after']['user_usec'] - row['cpu_before']['user_usec'],
               'cpu_system_us': row['cpu_after']['system_usec'] - row['cpu_before']['system_usec'],
               'warm_requests': row['warmup']['requests'], 'body_bytes': row['bytes'],
               'phrust_dispatches': dispatched, 'phrust_failures': failures, 'zygote_restarts': restarts,
               'memory_max_events': row['events']['max'], 'oom_events': row['events']['oom'],
               'ended': row['ended']}
    return summary, trace


def write_csv(path, rows):
    with path.open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator='\n')
        writer.writeheader()
        for row in rows:
            writer.writerow({k: round(v, 6) if isinstance(v,float) else v for k,v in row.items()})


def export(inputs, out, stem, variant=None):
    out.mkdir(parents=True, exist_ok=True)
    records, samples, campaigns = [], [], []
    expected = set()
    for folder in inputs:
        metadata = json.loads((folder/'environment.json').read_text())
        config = metadata['args']
        # Strip local paths before publication.
        for key in ('out', 'phrust', 'fixtures', 'load'):
            config.pop(key, None)
        comparable = {k:v for k,v in metadata.items() if k not in ('started','args')}
        comparable['settings'] = {k:v for k,v in config.items() if k != 'apps'}
        if campaigns:
            check(common == comparable, 'inconsistent binaries or conditions')
        common = comparable
        campaign = dict(apps=config['apps'], started=metadata['started'])
        if 'shop' in config['apps']:
            checks = (folder/'fpc.log').read_text().splitlines()
            check(len(checks) == 2 and all(line.endswith('full_page: 0') for line in checks),
                  'missing full-page cache check')
            campaign['fpc'] = checks
        campaigns.append(campaign)
        for app in config['apps']:
            for mode in config['modes']:
                for r in range(1,config['rounds']+1):
                    name = f'{app}-{r}-{mode}.json'
                    check(name not in expected, 'duplicate trial')
                    expected.add(name)
                    data = json.loads((folder/name).read_text())
                    check((app,r,mode) == (data['app'],data['round'],data['mode']), name)
                    row, trace = convert(data, config)
                    records.append(row)
                    samples.extend(trace)
                subset = records[-config['rounds']:]
                print(app, mode, ' '.join(f'{key}={median(s[key] for s in subset):.2f}'
                      for key in ('rps','p95_ms','cpu_us','anon_mib','after_pss_mib')))
    write_csv(out/(stem+'.csv'), records)
    write_csv(out/(stem+'-samples.csv'), samples)
    common.update(campaigns=campaigns, trials=len(records), samples=len(samples),
                  requests=sum(t['requests'] for t in records))
    if variant:
        common['variant'] = variant
    (out/(stem+'.json')).write_text(json.dumps(common, indent=2)+'\n')
    print(len(records), 'trials,', len(samples), 'memory samples,', common['requests'], 'checked responses')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('inputs', type=Path, nargs='+')
    parser.add_argument('--out', type=Path, default=Path('bench/results'))
    parser.add_argument('--stem', required=True)
    parser.add_argument('--variant', help='Describe a separate diagnostic fixture in the JSON manifest')
    options = parser.parse_args()
    export(options.inputs, options.out, options.stem, options.variant)
