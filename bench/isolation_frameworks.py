r"""Prepare private Symfony and Laravel copies for the isolation benchmarks.

Run after tests/setup-apps.sh, keeping the output at the same path for all
measurements. The example uses an existing local image and no network.

mkdir -p target/bench-frameworks
docker run --rm --network none -u "$(id -u):$(id -g)" -e HOME=/tmp/user \
  -v "$PWD:/work:ro" -v "$PWD/target/bench-frameworks:/bench" -w /work \
  phrust-dev:latest python3 -B bench/isolation_frameworks.py /bench \
  --fixtures /work/apps --smoke /work/target/release/phrust

GET /bench-whoami without cookies must return HTTP 200 and user=anonymous
followed by a newline. Run one pool per measurement. Its document root is
/bench/{app}/public, index is index.php and worker is /bench/{app}/phrust-worker.php
only for mode worker. Leave input at the default CGI in all modes.

Use APP_DEBUG=0 on both, APP_ENV=prod on Symfony and APP_ENV=production
SESSION_DRIVER=array CACHE_STORE=file on Laravel. Symfony resolves its lazy
firewall user. Laravel reads the fixture's session through web middleware.
This tests anonymous framework dispatch without persistent session I/O.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tests'))
from framework_adapters import install_adapter
from in_process import HOST, fetch, ports

APPS = ('symfony', 'laravel')
ENV = {
    'symfony': dict(APP_ENV='prod', APP_DEBUG='0'),
    'laravel': dict(APP_ENV='production', APP_DEBUG='0', SESSION_DRIVER='array', CACHE_STORE='file'),
}

SYMFONY_ROUTE = r"""<?php
namespace App\Controller;

use Symfony\Bundle\FrameworkBundle\Controller\AbstractController;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\Routing\Attribute\Route;

final class BenchmarkController extends AbstractController
{
    #[Route('/bench-whoami', methods: ['GET'])]
    public function __invoke(): Response
    {
        $identity = $this->getUser() === null ? 'anonymous' : 'authenticated';
        return new Response("user=$identity\n", 200, ['Content-Type' => 'text/plain']);
    }
}
"""

LARAVEL_ROUTE = r"""
Route::get('/bench-whoami', function (Request $request) {
    $identity = $request->session()->has('user') ? 'authenticated' : 'anonymous';
    return response("user=$identity\n", 200, ['Content-Type' => 'text/plain']);
});
"""

WORKERS = {
    'symfony': r"""<?php
require __DIR__.'/vendor/autoload.php';
Phrust\Symfony\SymfonyWorker::run(
    boot: static function (): App\Kernel {
        (new Symfony\Component\Dotenv\Dotenv())->bootEnv(__DIR__.'/.env');
        return new App\Kernel($_SERVER['APP_ENV'], (bool) $_SERVER['APP_DEBUG']);
    },
);
""",
    'laravel': r"""<?php
define('LARAVEL_START', microtime(true));
require __DIR__.'/vendor/autoload.php';
Phrust\Laravel\LaravelWorker::run(
    boot: static fn () => require __DIR__.'/bootstrap/app.php',
);
""",
}


def prepare(app, source, root):
    def ignore(path, files):
        relative = Path(path).relative_to(source)
        if str(relative) in ('bootstrap/cache', 'storage/framework/views',
                              'storage/framework/sessions', 'storage/logs'):
            return files
        if relative == Path('public'):
            return {'phrust-worker.php'}
        return {'.git', 'node_modules', 'var'} if relative == Path('.') else set()

    shutil.copytree(source, root, ignore=ignore)
    install_adapter(app, root)
    (root / 'phrust-worker.php').write_text(WORKERS[app])
    if app == 'symfony':
        (root / 'src/Controller/BenchmarkController.php').write_text(SYMFONY_ROUTE)
        with (root / '.env.local').open('a') as dotenv:
            dotenv.write('\nAPP_ENV=prod\nAPP_DEBUG=0\n')
        command = ['php', 'bin/console', 'cache:clear']
        package = 'symfony/framework-bundle'
    else:
        with (root / 'routes/web.php').open('a') as routes:
            routes.write(LARAVEL_ROUTE)
        command = ['php', 'artisan', 'config:cache']
        package = 'laravel/framework'
    env = dict(os.environ, **ENV[app])
    subprocess.run(command, cwd=root, env=env, check=True)
    if app == 'laravel':
        # A file-session store grows with every anonymous request and makes
        # timings depend on directory size and the cleanup lottery.
        subprocess.run(['php', '-r', """
            $config = require 'bootstrap/cache/config.php';
            exit($config['session']['driver'] === 'array' ? 0 : 1);
        """], cwd=root, env=env, check=True)
    packages = json.loads((root / 'composer.lock').read_text())['packages']
    version = next(p['version'] for p in packages if p['name'] == package)
    print(package, version, root, flush=True)


def smoke(binary, app, root, mode):
    port, status = ports()
    worker = f'worker = "{root}/phrust-worker.php"' if mode == 'worker' else ''
    with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        config = Path(tmp) / 'phrust.toml'
        config.write_text(f"""
[server]
listen = "{HOST}:{port}"
status_listen = "{HOST}:{status}"
[php]
docroot = "{root}/public"
index = "index.php"
{worker}
[routing]
discover = false
[pool]
mode = "{mode}"
children = 2
""")
        proc = subprocess.Popen([binary, 'serve', '--config', config],
                                env=dict(os.environ, TMPDIR=tmp, **ENV[app]))
        try:
            for _ in range(500):
                if proc.poll() is not None:
                    raise RuntimeError(f'{app} {mode} exited during startup')
                try:
                    if fetch(status, '/ready')[0] == 200:
                        break
                except OSError:
                    pass
                time.sleep(.02)
            else:
                raise RuntimeError(f'{app} {mode} startup timeout')
            for _ in range(12):
                code, body, _ = fetch(port, '/bench-whoami')
                if code != 200 or body != b'user=anonymous\n':
                    raise RuntimeError((app, mode, code, body[:100]))
        finally:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise
        if proc.returncode:
            raise RuntimeError(f'{app} {mode} exited with {proc.returncode}')
        print(app, mode, 'passed 12 requests', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('output', type=Path)
    parser.add_argument('--fixtures', type=Path, default=ROOT / 'apps')
    parser.add_argument('--smoke', type=Path, metavar='PHRUST')
    args = parser.parse_args()
    # Keep package copies self-contained when the benchmark container mounts
    # only the output directory.
    os.environ['COMPOSER_MIRROR_PATH_REPOS'] = '1'
    for app in APPS:
        if (args.output / app).exists():
            parser.error(f'refusing to overwrite {args.output / app}')
        if not (args.fixtures / app / 'vendor/autoload.php').is_file():
            parser.error(f'missing {app} fixture, run tests/setup-apps.sh first')
    for app in APPS:
        root = (args.output / app).resolve()
        prepare(app, args.fixtures / app, root)
        if args.smoke:
            for mode in ('worker', 'request-cycle', 'single-use'):
                smoke(args.smoke.resolve(), app, root, mode)
