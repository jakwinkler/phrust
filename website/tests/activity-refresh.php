<?php
declare(strict_types=1);

// Keep one PHP process alive for all requests, including both snapshot swaps.
function request(string $path, array $query = [], string $accept = 'text/html'): string
{
    $_SERVER['REQUEST_METHOD'] = 'GET';
    $_SERVER['REQUEST_URI'] = $path;
    $_SERVER['HTTP_ACCEPT'] = $accept;
    $_GET = $query;
    ob_start();
    try {
        respond();
        return ob_get_contents();
    } finally {
        ob_end_clean();
    }
}

function check(bool $ok, string $message): void
{
    if (!$ok) {
        throw new RuntimeException($message);
    }
}

function checkSnapshot(array $expected): void
{
    $stamp = $expected['as_of'];
    $stars = number_format($expected['projects']['phrust']['stars']);
    $hits = json_decode(request('/search.json', ['q' => $stamp]), true, flags: JSON_THROW_ON_ERROR);
    check(in_array('/activity', array_column($hits, 'url'), true), "Search missing $stamp");
    check(str_contains(request('/discovery/search', ['q' => $stamp]), ORIGIN.'/activity.md'), "Agent search missing $stamp");
    check(str_contains(request('/activity'), '<time datetime="'.$stamp.'">'), "Activity page missing $stamp");
    check(str_contains(request('/'), "<dt>Stars</dt><dd>$stars</dd>"), "Homepage missing $stars stars");
    $markdown = request('/activity.md');
    check(str_contains($markdown, $stamp), "Markdown missing $stamp");
    check(request('/activity', [], 'text/markdown') === $markdown, 'Negotiated Markdown differs');
    check(str_contains(request('/llms-full.txt'), $stamp), "Agent guide missing $stamp");
    check(json_decode(request('/activity.json'), true, flags: JSON_THROW_ON_ERROR) === $expected, 'JSON differs');
}

$directory = sys_get_temp_dir().'/phrust-activity-'.bin2hex(random_bytes(8));
check(mkdir($directory, 0700), 'Could not create temporary directory');
$file = $directory.'/activity.json';
try {
    check(putenv('PHRUST_ACTIVITY_FILE='.$file), 'Could not set activity file');
    require __DIR__.'/../src/site.php';
    $snapshot = json_decode(file_get_contents(ROOT.'/data/activity.json'), true, flags: JSON_THROW_ON_ERROR);
    checkSnapshot($snapshot); // Missing override must use the packaged snapshot.

    $mtime = time();
    foreach ([73192001, 73192002] as $stars) {
        $previous = $snapshot['as_of'];
        $snapshot['as_of'] = gmdate('Y-m-d\TH:i:s\Z', strtotime($previous) + 1);
        $snapshot['projects']['phrust']['stars'] = $stars;
        // Make length and mtime identical across generations, as with a fast retry.
        $json = json_encode($snapshot, JSON_THROW_ON_ERROR);
        check(file_put_contents($file.'.new', $json) === strlen($json), 'Short write');
        check(touch($file.'.new', $mtime) && rename($file.'.new', $file), 'Could not publish snapshot');
        checkSnapshot($snapshot);
        check(request('/search.json', ['q' => $previous]) === '[]', "Search retained $previous");
    }
} finally {
    foreach ([$file, $file.'.new'] as $path) {
        if (is_file($path)) {
            unlink($path);
        }
    }
    rmdir($directory);
}
echo "Bundled fallback and two activity refreshes passed in one PHP process\n";
