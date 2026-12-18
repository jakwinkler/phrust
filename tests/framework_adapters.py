"""Exercise the Composer adapters on disposable copies of tests/setup-apps.sh fixtures."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from in_process import server
from native_frameworks import ROOT, exercise_sessions, session_client

FIXTURES = Path(os.environ.get('PHRUST_FIXTURES', ROOT / 'apps'))

WORKER = r"""<?php
$root = dirname(__DIR__);
require $root.'/vendor/autoload.php';
%adapter%::run(
    boot: static function () use ($root) {
        file_put_contents($root.'/events', "boot\n", FILE_APPEND);
        %boot%
    },
    revision: static fn () => file_get_contents($root.'/revision'),
    refresh: static function (%type% $app, string $next) use ($root): void {
        file_put_contents($root.'/events', "refresh $next\n", FILE_APPEND);
        if ($next === 'broken') {
            throw new RuntimeException('Settings unavailable');
        }
        %refresh%
    },
);
"""

SYMFONY_PROBE = r"""<?php
namespace App\Controller;

use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\Routing\Attribute\Route;
use Symfony\Contracts\Service\ResetInterface;

final class AdapterProbe implements ResetInterface
{
    public string $revision = 'first';
    private int $resets = 0;
    private int $requests = 0;

    #[Route('/adapter-state')]
    public function __invoke(): Response
    {
        ++$this->requests;
        return new Response("$this->revision $this->resets $this->requests ".$_ENV['ADAPTER_ENV']);
    }

    public function reset(): void
    {
        ++$this->resets;
        $this->requests = 0;
    }
}
"""

LARAVEL_PROBE = r"""
Route::get('/adapter-state', function (Request $request) {
    $scope = app('probe');
    $result = implode(' ', [
        config('probe.revision', 'first'), ++$scope->requests, auth()->getDefaultDriver(),
        auth()->id() ?? 'guest', cookie()->hasQueued('probe') ? 'queued' : 'clean',
        response()->redirectTo('/whoami')->getSession() === $request->session() ? 'current' : 'stale',
    ]);
    auth()->guard('web')->setUser(new Illuminate\Auth\GenericUser(['id' => 42]));
    auth()->shouldUse('other');
    cookie()->queue('probe', 'value');
    return response($result);
});
"""


def install_adapter(app, root):
    # Resolve against the copied application's lock file, entirely offline.
    manifest = root / 'composer.json'
    config = json.loads(manifest.read_text())
    config['repositories'] = [{'packagist.org': False}]
    for package in ('core', app):
        name = f'phrust/{package}'
        config['repositories'].append({
            'type': 'path', 'url': str(ROOT / 'php' / package),
            'options': {'versions': {name: '1.1.x-dev'}},
        })
        config['require'][name] = '^1.1@dev'
    manifest.write_text(json.dumps(config))
    subprocess.run([
        'composer', 'update', 'phrust/core', f'phrust/{app}', '--no-dev', '--no-progress',
        '--no-interaction', '--no-scripts', '--no-plugins', '--no-audit',
    ], cwd=root, env=dict(os.environ, COMPOSER_DISABLE_NETWORK='1'), check=True)


def prepare(app, root):
    shutil.copytree(FIXTURES / app, root, ignore=shutil.ignore_patterns('.git', 'node_modules'))
    os.environ.update(APP_ENV='prod' if app == 'symfony' else 'production', APP_DEBUG='0')
    install_adapter(app, root)
    if app == 'symfony':
        if (root / 'var/cache').exists():
            shutil.rmtree(root / 'var/cache')
        (root / 'src/Controller/AdapterProbe.php').write_text(SYMFONY_PROBE)
        worker = WORKER.replace('%adapter%', r'Phrust\Symfony\SymfonyWorker').replace('%type%', r'App\Kernel')
        worker = worker.replace('%boot%', r"""
        (new Symfony\Component\Dotenv\Dotenv())->bootEnv($root.'/.env');
        $_ENV['ADAPTER_ENV'] = 'worker';
        return new App\Kernel('prod', false);""")
        worker = worker.replace('%refresh%', r"""
        $app->getContainer()->get(App\Controller\AdapterProbe::class)->revision = $next;""")
    else:
        for cache in (root / 'bootstrap/cache').glob('*.php'):
            cache.unlink()
        with (root / 'routes/web.php').open('a') as routes:
            routes.write(LARAVEL_PROBE)
        subprocess.run(['php', 'artisan', 'config:cache'], cwd=root, check=True)
        worker = WORKER.replace('%adapter%', r'Phrust\Laravel\LaravelWorker')
        worker = worker.replace('%type%', r'Illuminate\Foundation\Application')
        worker = worker.replace('%boot%', r"""
        define('LARAVEL_START', microtime(true));
        $app = require $root.'/bootstrap/app.php';
        $app->scoped('probe', static fn () => (object) ['requests' => 0]);
        return $app;""")
        worker = worker.replace('%refresh%', "$app['config']['probe.revision'] = $next;")
    (root / 'public/phrust-worker.php').write_text(worker)


def exercise(app, root, local, mode, log):
    (root / 'events').write_text('')
    (root / 'revision').write_text('first')
    with server(1, public=root / 'public', extra=f'request_format="{mode}"',
                in_process=local, stderr=log) as (_, port, _, _):
        headers = set()
        request = session_client(app, port, headers)
        for i, revision in enumerate(('first', 'second', 'second')):
            (root / 'revision').write_text(revision)
            body = request('guest', '/adapter-state')
            state = f'{i} 1 worker' if app == 'symfony' else '1 web guest clean current'
            assert body == f'{revision} {state}'.encode(), (app, body)
        exercise_sessions(app, request)
        assert headers == {None}, headers
        assert (root / 'events').read_text().splitlines() == ['boot', 'refresh second']
        (root / 'revision').write_text('broken')
        assert request('guest', '/adapter-state', expected=503) == b'Internal Server Error'
    log.seek(0)
    assert b'Cannot modify header information' not in log.read()


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Run with assertions enabled')
    with tempfile.TemporaryDirectory() as directory:
        for app in ('symfony', 'laravel'):
            root = Path(directory) / app
            prepare(app, root)
            for local in ([False] if '--process-only' in sys.argv else [True, False]):
                for mode in ('cgi', 'native'):
                    # The failed refresh intentionally produces PHP fatal diagnostics.
                    with tempfile.TemporaryFile() as log:
                        try:
                            exercise(app, root, local, mode, log)
                        except Exception:
                            log.seek(0)
                            print(log.read().decode(errors='replace'), file=sys.stderr)
                            raise
                    print(app, 'ZTS' if local else 'process', mode, 'adapter passed', flush=True)
