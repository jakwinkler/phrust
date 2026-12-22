<?php
declare(strict_types=1);

const GATEWAY_APPS = ['tiny'=>'Tiny PHP', 'symfony'=>'Symfony', 'laravel'=>'Laravel'];
const GATEWAY_PATHS = [
    'fpm'=>'Direct PHP-FPM', 'gateway4'=>'Phrust → FPM, 4 slots',
    'gateway64'=>'Phrust → FPM, 64 slots', 'worker'=>'Phrust workers',
];
// Keep the single-client measurement separate from saturated latency.
const GATEWAY_METRICS = [
    'rps'=>['Throughput', 'req/s', 0, '64 clients · Higher is better'],
    'p50_us'=>['Median latency', 'µs', 1, '1 client · Lower is better'],
    'p95_ms'=>['p95 latency', 'ms', 3, '64 clients · Lower is better'],
    'cpu_us'=>['Server CPU', 'µs/req', 1, '64 clients · Lower is better'],
];
const GATEWAY_SETUP = 'All requests passed through nginx 1.30.8. The first three paths shared four PHP-FPM children and one Unix socket. Slots limit concurrent FastCGI exchanges. The last path used four resident Phrust processes that kept the application booted.';
const GATEWAY_SCOPE = '22 December 2026 · Phrust 1.1.0-dev · PHP 8.5.13 NTS · OPcache on · JIT off. Medians of four rounds on one machine. We ran 64 clients for six seconds and one client for two seconds per round. Symfony and Laravel checked an anonymous user. Tiny PHP returned two bytes.';
const GATEWAY_FINDING = 'Forwarding through four slots added 20–28 µs of server CPU time per request. Throughput fell by nearly half for tiny PHP responses and stayed within a few percent of direct FPM on the framework routes. Resident workers reused the application and served 5.6× as many Symfony requests and 3.5× as many Laravel requests per second as direct FPM.';

function gatewayReport(): array
{
    static $report;
    if (isset($report)) {
        return $report;
    }
    $file = fopen(ROOT.'/data/gateway.csv', 'r');
    $columns = fgetcsv($file, escape:'');
    $runs = $groups = $medians = [];
    while ($values = fgetcsv($file, escape:'')) {
        $row = array_combine($columns, $values);
        foreach ($row as $key=>$value) {
            $row[$key] = match ($key) {
                'app', 'mode' => $value,
                'clients', 'round', 'position', 'requests' => (int)$value,
                default => (float)$value,
            };
        }
        $runs[] = $row;
        $groups[$row['app']][$row['mode']][$row['clients']][$row['round']] = $row;
    }
    fclose($file);
    if (count($runs) !== 96) {
        throw new LogicException('Expected 96 gateway samples');
    }
    foreach (GATEWAY_APPS as $app=>$_app) {
        foreach (GATEWAY_PATHS as $mode=>$_path) {
            $group = $groups[$app][$mode];
            foreach ([1, 64] as $clients) {
                if (array_keys($group[$clients]) !== [1, 2, 3, 4]) {
                    throw new LogicException("Expected four rounds for $app $mode $clients");
                }
            }
            foreach (GATEWAY_METRICS as $field=>$_spec) {
                $values = $field === 'p50_us'
                    ? array_map(static fn($r) => $r['p50_ms'] * 1000, $group[1])
                    : array_column($group[64], $field);
                sort($values, SORT_NUMERIC);
                $medians[$app][$mode][$field] = ($values[1] + $values[2]) / 2;
            }
        }
    }
    return $report = [
        'date'=>'2026-12-22', 'version'=>'1.1.0-dev', 'php'=>'8.5.13 NTS', 'nginx'=>'1.30.8',
        'method'=>ORIGIN.'/docs/1.1.0#gateway', 'route'=>'GET /bench-whoami',
        'paths'=>GATEWAY_PATHS, 'php_processes'=>4, 'requests'=>array_sum(array_column($runs, 'requests')),
        'median_clients'=>['rps'=>64, 'p50_us'=>1, 'p95_ms'=>64, 'cpu_us'=>64],
        'medians'=>$medians, 'runs'=>$runs,
    ];
}

function gatewayTable(string $metric): array
{
    [, $unit, $digits] = GATEWAY_METRICS[$metric];
    $medians = gatewayReport()['medians'];
    $table = [['After nginx', ...array_map(static fn($name) => "$name $unit", array_values(GATEWAY_APPS))]];
    foreach (GATEWAY_PATHS as $mode=>$label) {
        $row = [$label];
        foreach (GATEWAY_APPS as $app=>$_app) {
            $value = $medians[$app][$mode][$metric];
            $row[] = $metric === 'p95_ms' ? sprintf('%.3f', $value) : number_format($value, $digits);
        }
        $table[] = $row;
    }
    return $table;
}
