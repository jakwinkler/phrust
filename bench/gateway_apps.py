"""Prepare disposable tests/setup-apps.sh copies for the nginx gateway comparison.

Keep the same absolute application directory for both PHP-FPM and Phrust.
Both execute the same anonymous, cookie-free route from the isolation suite.
The resident worker uses the original public/phrust-worker.php fixture.
"""
import os
from pathlib import Path
import shutil
import subprocess

from isolation_frameworks import ENV, LARAVEL_ROUTE, SYMFONY_ROUTE


def prepare(app: str, root: Path) -> tuple[str, bytes]:
    """Install the route and warm the production caches in an already copied app."""
    env = dict(os.environ, **ENV[app])
    for path in ('public/index.php', 'public/phrust-worker.php', 'vendor/autoload.php'):
        if not (root / path).is_file():
            raise FileNotFoundError(root / path)

    def php(*args):
        subprocess.run(['php', *args], cwd=root, env=env, check=True, stdout=subprocess.DEVNULL)

    if app == 'symfony':
        (root / 'src/Controller/BenchmarkController.php').write_text(SYMFONY_ROUTE)
        # FPM can clear its inherited environment. Give the front controller
        # the same production settings as the persistent worker.
        (root / '.env.local').write_text('APP_ENV=prod\nAPP_DEBUG=0\n')
        cache = root / 'var/cache/prod'
        if cache.exists():
            shutil.rmtree(cache)
        php('bin/console', 'cache:warmup', '--env=prod', '--no-debug')
    else:
        routes = root / 'routes/web.php'
        if LARAVEL_ROUTE not in routes.read_text():
            with routes.open('a') as stream:
                stream.write(LARAVEL_ROUTE)
        # Regenerate paths after copying. File sessions otherwise grow with
        # every request and bias the samples taken later in the rotation.
        (root / 'bootstrap/cache/config.php').unlink(missing_ok=True)
        php('artisan', 'config:cache')
        php('-r', """
            $config = require 'bootstrap/cache/config.php';
            exit($config['session']['driver'] === 'array' ? 0 : 1);
        """)
    return '/bench-whoami', b'user=anonymous\n'
