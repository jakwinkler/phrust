<?php
declare(strict_types=1);

const DOCKER_BUILD = 'docker build -t phrust-dev -f docker/Dockerfile docker';
const DOCKER_RUN = <<<'SH'
docker run --rm --init -u "$(id -u):$(id -g)" \
  -p 127.0.0.1:8080:8080 -v "$PWD:/work" phrust-dev \
  cargo run --locked --release -p phrust -- serve \
  --listen 0.0.0.0:8080 --docroot fixtures/hello
SH;
const ZTS_BUILD = 'docker build -t phrust-dev-zts -f docker/Dockerfile.zts docker';
const INSTALL = 'curl -fsSL https://phrust.dev/install.sh | sh';
const CLI_START = "phrust init .\nphrust serve --config phrust.toml";
const FASTCGI_ROUTE = <<<'TOML'
[[pool.route]]
name = "admin"
prefix = "/admin"
mode = "fastcgi"
socket = "/run/php/magento-admin.sock"
children = 4
TOML;
const GUIDE_GROUPS = [
    'Get started' => ['/docs','/docs/modes','/docs/frameworks'],
    'Run an app' => ['/docs/workers','/docs/amphp','/docs/configuration','/docs/storage','/docs/deployment'],
    'Verify' => ['/testing','/benchmarks','/benchmarks/modes','/benchmarks/emcube','/benchmarks/soak','/agents'],
    'Project' => ['/docs/1.1.0','/compare','/activity','/about'],
];

function guides(): array
{
    static $pages, $version;
    $current = activitySnapshot()['version'];
    if ($pages === null) {
        $pages = require ROOT.'/data/guides.php';
    } elseif ($version !== $current) {
        $pages['/activity'] = activityGuide();
    }
    $version = $current;
    return $pages;
}

// Blocks are prose, [language, code], ['Link', URL, label], ['Video', key, description] or ['Table', rows] with a header row.
// Backticks in prose are the only inline markup.
function prose(string $text): string
{
    return preg_replace('/\x60([^\x60]+)\x60/', '<code>$1</code>', h($text));
}

function markdownTable(array $rows): string
{
    $text = '';
    foreach ($rows as $i=>$row) {
        $text .= '| '.implode(' | ', str_replace('|', '\\|', $row))." |\n";
        if ($i === 0) {
            $text .= '|'.str_repeat(' --- |', count($row))."\n";
        }
    }
    return $text."\n";
}

function markdownVideo(string $key): string
{
    $video = VIDEOS[$key];
    return "[Watch {$video['title']} ({$video['duration']})]({$video['url']}) · [English captions](".ORIGIN."/videos/$key.en.vtt)\n\n";
}

function markdown(array $page): string
{
    $label = isset($page['label']) ? ' ('.$page['label'].')' : '';
    $text = '# '.$page['title'].$label."\n\n".$page['lead']."\n\n";
    if (isset($page['intro_video'])) {
        $intro = $page['intro_video'];
        $text .= $intro['summary']."\n\n".markdownVideo($intro['key']);
    }
    if (isset($page['differences'])) {
        $diff = $page['differences'];
        $text .= "## {$diff['title']}\n\n".markdownTable($diff['table']);
        $text .= $diff['scope']."\n\n".implode("\n\n", $diff['notes'])."\n\n";
    }
    if (isset($page['workers'])) {
        $text .= "## One PHP handler, two servers\n\n";
        foreach ($page['workers'] as $name=>$example) {
            $text .= "### $name\n\n".$example['description']."\n\n```php\n".$example['code']."\n```\n\n";
        }
        $text .= '[Examples and test (ZIP)]('.ORIGIN.$page['example'].")\n\n";
    }
    $sections = $page['sections'];
    if (isset($page['routing'])) {
        $rows = [['Request', 'Pool', 'Mode', 'Why']];
        foreach ($page['routing'] as [$method, $url, $pool, $why]) {
            [$slots, $mode] = $page['pools'][$pool];
            $rows[] = ["`$method $url`", "$pool ($slots slots)", "`$mode`", $why];
        }
        array_unshift($sections, [$page['method_title'], $page['method_summary'], ['Table', $rows]]);
    }
    foreach ($sections as $blocks) {
        $text .= '## '.array_shift($blocks)."\n\n";
        foreach ($blocks as $block) {
            if (is_string($block)) {
                $text .= $block."\n\n";
            } elseif ($block[0] === 'Link') {
                $url = str_starts_with($block[1], '/') ? ORIGIN.$block[1] : $block[1];
                $text .= "[{$block[2]}]($url)\n\n";
            } elseif ($block[0] === 'Video') {
                $text .= $block[2]."\n\n".markdownVideo($block[1]);
            } elseif ($block[0] === 'Table') {
                $text .= markdownTable($block[1]);
            } else {
                [$language, $code] = $block;
                $tag = match ($language) {
                    'Shell' => 'bash', 'PHP' => 'php', 'TOML' => 'toml', 'INI' => 'ini', 'Python' => 'python',
                    'nginx' => 'nginx', 'Apache' => 'apache', 'YAML' => 'yaml', default => 'text',
                };
                $text .= "\x60\x60\x60".$tag."\n".$code."\n\x60\x60\x60\n\n";
            }
        }
    }
    foreach (($page['profiles'] ?? []) + $page['links'] + ($page['gallery'] ?? []) as $url=>$label) {
        $text .= '- ['.$label.']('.(str_starts_with($url, '/') ? ORIGIN : '').$url.")\n";
    }
    return $text;
}

function benchmarkMarkdown(array $report): string
{
    $text = "# PHP benchmarks\n\n## Phrust 1.1.0-dev behind nginx\n\n".GATEWAY_FINDING."\n\n"
        .GATEWAY_SETUP."\n\n".GATEWAY_SCOPE."\n\n";
    foreach (GATEWAY_METRICS as $field=>[$name, , , $caption]) {
        $text .= "### $name · $caption\n\n".markdownTable(gatewayTable($field));
    }
    $text .= "[Forwarding costs and method](".ORIGIN."/docs/1.1.0#gateway) · [96 samples and medians]("
        .ORIGIN."/benchmarks/gateway.json) · [CSV](".ORIGIN."/benchmarks/gateway.csv)\n\n";
    $text .= "## Phrust vs FrankenPHP\n\nRC1 · {$report['date']} · PHP {$report['php']} · {$report['workers']} workers · {$report['connections']} connections · {$report['samples']} × {$report['seconds']} seconds. Median after warmup.\n\n";
    $text .= $report['notes']."\n\n| Framework | Route | Server | Req/s | PSS MiB | Cycles/req | CPU µs/req | p50 ms | p95 ms | p99 ms |\n|---|---|---|---:|---:|---:|---:|---:|---:|---:|\n";
    foreach ($report['routes'] as $route) {
        foreach ($route['servers'] as $server=>$series) {
            $m = $series['median'];
            $text .= "| {$route['framework']} | {$route['path']} | $server | ".round($m['rps'])." | {$m['pss_mib']} | ".round($m['cycles_per_request'])." | {$m['cpu_us']} | {$m['p50_ms']} | {$m['p95_ms']} | {$m['p99_ms']} |\n";
        }
    }
    $text .= "\nThe Laravel throughput ranges overlapped. Both servers used PHP threads in one process. A native crash can stop the whole server. Phrust also offers separate worker processes for independent recovery.\n";
    return $text."\n[All rounds](".ORIGIN."/benchmarks.json) · [CSV](".ORIGIN."/benchmarks.csv)"
        ." · [Results and isolation](".$report['source'].") · [Method](".REPO."/blob/HEAD/docs/benchmark-method.md)"
        ." · [History](".REPO."/blob/HEAD/docs/benchmark-history.md)\n"
        ."\n[1.0.1 vs 1.0.0 and worker soak tests](".REPO."/blob/HEAD/docs/1.0.1.md#release-checks)\n"
        ."\n[24-hour emCube soak and separate Chromium checks](".ORIGIN."/benchmarks/emcube.md)\n"
        ."\n[Eight-hour Phrust worker and cache soak test](".ORIGIN."/benchmarks/soak.md)\n"
        ."\n[RC2 throughput by mode](".ORIGIN."/benchmarks/modes.md)\n";
}

function agentIndex(array $guides, bool $full): string
{
    $text = "# Phrust\n\n> An open-source Rust HTTP/1.1 server with embedded PHP for Linux. Begin in request-cycle mode. Use worker mode only after testing application state across requests.\n\n";
    $text .= "## Discover\n\n- [Start here](".ORIGIN."/index.md)\n- [Search guides](".ORIGIN."/.well-known/search?q=workers)\n"
        ."- [Discovery catalog](".ORIGIN."/.well-known/ai-catalog.json)\n- [Phrust skill](".ORIGIN.SKILL_PATH.")\n"
        ."- [Documentation API](".ORIGIN."/openapi.json)\n- [MCP tools](".ORIGIN."/agents#mcp)\n\n## Guides\n\n";
    foreach ($guides as $url=>$guide) {
        $label = isset($guide['label']) ? ' ('.$guide['label'].')' : '';
        $text .= "- [{$guide['title']}$label](".ORIGIN.$url.".md) - {$guide['lead']}\n";
    }
    $text .= "\n## Measurements\n\n- [Method and medians](".ORIGIN."/benchmarks.md)\n"
        ."- [1.1.0-dev behind nginx, PHP-FPM and resident workers](".ORIGIN."/benchmarks/gateway.json)\n"
        ."- [All 96 nginx samples](".ORIGIN."/benchmarks/gateway.csv)\n"
        ."- [RC1 worker runs as JSON](".ORIGIN."/benchmarks.json)\n- [RC1 worker runs as CSV](".ORIGIN."/benchmarks.csv)\n";
    $text .= "- [RC2 throughput by mode](".ORIGIN."/benchmarks/modes.json)\n- [RC2 samples by mode](".ORIGIN."/benchmarks/modes.csv)\n";
    $text .= "- [Eight-hour soak summary](".ORIGIN."/benchmarks/soak.json)\n- [Soak samples](".ORIGIN."/benchmarks/soak.csv)\n";
    $text .= "- [24-hour emCube soak and separate Chromium checks](".ORIGIN."/benchmarks/emcube.json)\n- [emCube minute samples](".ORIGIN."/benchmarks/emcube.csv)\n";
    $text .= "\n## Reference\n\n- [Complete website guides](".ORIGIN."/llms-full.txt)\n";
    $text .= "- [Source](".REPO.")\n- [Detailed project documentation](".REPO."/tree/HEAD/docs)\n";
    if ($full) {
        foreach ($guides as $guide) {
            $text .= "\n---\n\n".markdown($guide);
        }
        $text .= "\n---\n\n".benchmarkMarkdown(report());
    }
    return $text;
}
