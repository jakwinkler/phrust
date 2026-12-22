"""Run with python3 -B tests/fastcgi.py path/to/phrust in the dev image."""
from contextlib import closing, contextmanager
import hashlib
import http.client
import json
import os
from pathlib import Path
import pwd
import subprocess
import sys
import tempfile
import time
from urllib.parse import unquote

from production import HOST, get, server


CONTROLLER = r"""
if (PHP_SAPI !== 'fpm-fcgi') {
    echo 'single-use';
    return;
}
if (isset($_GET['hold'])) {
    file_put_contents(__DIR__.'/effects', "saved\n", FILE_APPEND | LOCK_EX);
    sleep(15);
}
header('X-Pid: '.getmypid());
header('Set-Cookie: first=1', false);
header('Set-Cookie: second=2', false);
if (isset($_GET['denied'])) {
    http_response_code(403);
    echo 'denied';
    return;
}
if (isset($_GET['echo'])) {
    header('Content-Type: '.$_SERVER['CONTENT_TYPE']);
    header('X-Length: '.$_SERVER['CONTENT_LENGTH']);
    echo file_get_contents('php://input');
    return;
}
if (isset($_FILES['photo'])) {
    http_response_code(201);
    echo json_encode([$_POST['title'], $_FILES['photo']['name'],
                      hash_file('sha256', $_FILES['photo']['tmp_name'])]);
    return;
}
echo json_encode([
    'sapi' => PHP_SAPI,
    'precision' => ini_get('precision'),
    'root' => $_SERVER['DOCUMENT_ROOT'],
    'file' => $_SERVER['SCRIPT_FILENAME'],
    'script' => $_SERVER['SCRIPT_NAME'],
    'path' => $_SERVER['PATH_INFO'],
    'uri' => $_SERVER['REQUEST_URI'],
    'method' => $_SERVER['REQUEST_METHOD'],
    'query' => $_SERVER['QUERY_STRING'],
    'order' => $_GET['order'] ?? null,
    'host' => $_SERVER['HTTP_HOST'],
    'peer' => $_SERVER['REMOTE_ADDR'],
    'label' => $_SERVER['HTTP_X_LABEL'] ?? null,
    'cookies' => $_COOKIE,
], JSON_THROW_ON_ERROR);
"""


@contextmanager
def fpm(directory, app_env=None):
    # CI runs the master as root. The PHP worker always runs unprivileged.
    config = directory / "fpm.conf"
    sock = directory / "admin.sock"
    log = directory / "fpm.log"
    settings = "php_admin_value[precision] = 11"
    if app_env:
        settings = f"""env[APP_ENV] = {app_env}
env[APP_DEBUG] = 0
php_admin_value[session.save_path] = {directory}"""
    config.write_text(f"""
[global]
error_log = {log}
[admin]
{"user = nobody" if os.geteuid() == 0 else ""}
listen = {sock}
listen.mode = 0600
pm = static
pm.max_children = 1
{settings}
""")
    # Framework fixtures need the development image's extensions.
    command = [os.environ.get("PHP_FPM_BIN", "php-fpm")]
    if not app_env:
        command.append("-n")
    proc = subprocess.Popen([*command, "-F", "-y", config])
    try:
        for _ in range(250):
            if proc.poll() is not None:
                raise RuntimeError(log.read_text() if log.exists() else "PHP-FPM failed to start")
            if sock.is_socket():
                break
            time.sleep(.02)
        else:
            raise RuntimeError("PHP-FPM did not create its socket")
        yield proc
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise


def fastcgi(directory):
    worker = directory / "worker.php"
    worker.write_text("<?php while (phrust_handle_request(fn() => print('worker'))) {}")
    config = directory / "phrust.toml"
    config.write_text(f"""
[server]
request_timeout = 1
[php]
ini = "precision=13"
[routing]
discover = true
[pool]
mode = "single-use"
[[pool.route]]
prefix = "/"
mode = "worker"
worker = "{worker}"
methods = ["GET", "HEAD"]
children = 1
[[pool.route]]
prefix = "/admin"
mode = "fastcgi"
socket = "{directory}/admin.sock"
children = 2
[[pool.route]]
prefix = "/admin/checkout"
mode = "single-use"
children = 1
""")
    with fpm(directory) as upstream, server(CONTROLLER, options=["--config", config]) as site:
        port, status, root, _ = site
        effects = root / "effects"
        effects.touch()
        if os.geteuid() == 0:
            root.chmod(0o711)
            (root / "index.php").chmod(0o644)
            os.chown(effects, pwd.getpwnam("nobody").pw_uid, -1)
        (root / "admin").mkdir()
        (root / "admin/style.css").write_text("body {}")
        (root / "admin/other.php").write_text("<?php echo 'other';")

        assert get(port, "/administrator") == (200, "worker")
        assert get(port, "/catalog", method="POST") == (200, "single-use")
        assert get(port, "/admin/checkout") == (200, "single-use")
        assert get(port, "/admin/style.css") == (200, "body {}")
        assert get(port, "/admin/other.php")[0] == 404

        with closing(http.client.HTTPConnection(HOST, port, timeout=6)) as conn:
            target = "/admin/order%20list?order=one%20two"
            conn.putrequest("GET", target)
            conn.putheader("Cookie", "cart=alpha")
            conn.putheader("Cookie", "shop=beta")
            conn.putheader("X-Label", "x" * 150)
            conn.endheaders()
            reply = conn.getresponse()
            data = reply.read()
            assert reply.status == 200, (reply.status, data[:400])
            assert reply.headers.get_all("Set-Cookie") == ["first=1", "second=2"], reply.headers
            pid = int(reply.getheader("X-Pid"))
            assert json.loads(data) == {
                "sapi": "fpm-fcgi", "precision": "11", "root": str(root),
                "file": str(root / "index.php"), "script": "/index.php",
                "path": "/admin/order list", "uri": target, "method": "GET",
                "query": "order=one%20two", "order": "one two", "host": f"{HOST}:{port}",
                "peer": HOST, "label": "x" * 150, "cookies": {"cart": "alpha", "shop": "beta"},
            }, data

            # A fresh FastCGI connection may still reach the same PHP-FPM child.
            conn.request("HEAD", "/admin")
            reply = conn.getresponse()
            assert reply.status == 200 and not reply.read()
            assert int(reply.getheader("X-Pid")) == pid

            # Reuse the same PHP process without carrying over the previous cookies.
            conn.request("GET", "/admin/orders")
            reply = conn.getresponse()
            assert int(reply.getheader("X-Pid")) == pid
            assert json.loads(reply.read())["cookies"] == []

            # An application error is a complete response, not a gateway failure.
            conn.request("POST", "/admin?denied=1")
            reply = conn.getresponse()
            assert (reply.status, reply.read()) == (403, b"denied")

            # Chunked input needs an accurate CGI length. Both directions span records.
            payload = bytes(range(256)) * 1025
            conn.request("POST", "/admin?echo=1", iter([payload]),
                         {"Content-Type": "application/octet-stream"})
            reply = conn.getresponse()
            assert reply.status == 200 and reply.read() == payload
            assert reply.getheader("Content-Type") == "application/octet-stream"
            assert reply.getheader("X-Length") == str(len(payload))

            upload = (b'--test\r\nContent-Disposition: form-data; name="title"\r\n\r\norder\r\n'
                      b'--test\r\nContent-Disposition: form-data; name="photo"; filename="item.bin"\r\n'
                      b'Content-Type: application/octet-stream\r\n\r\n' + payload + b'\r\n--test--\r\n')
            conn.request("POST", "/admin", upload, {"Content-Type": "multipart/form-data; boundary=test"})
            reply = conn.getresponse()
            data = reply.read()
            assert reply.status == 201, (reply.status, data[:400])
            assert json.loads(data) == ["order", "item.bin", hashlib.sha256(payload).hexdigest()], data

        # A committed effect cannot be retried on timeout or routed to a native pool.
        assert get(port, "/admin?hold=1", method="POST")[0] == 504
        assert effects.read_text() == "saved\n"
        upstream.terminate()
        upstream.wait(5)
        assert get(status, "/health")[0] == 200
        assert get(status, "/ready")[0] == 503
        assert get(port, "/admin")[0] == 502
        assert get(port, "/admin", method="POST")[0] == 502
        assert get(port, "/admin/style.css") == (200, "body {}")
        assert get(port, "/catalog") == (200, "worker")
        assert get(port, "/admin/checkout", method="POST") == (200, "single-use")
        with fpm(directory):
            for _ in range(250):
                if get(status, "/ready")[0] == 200:
                    break
                time.sleep(.02)
            else:
                raise AssertionError("Phrust did not recover when PHP-FPM restarted")
            code, data = get(port, "/admin")
            assert code == 200 and json.loads(data)["sapi"] == "fpm-fcgi", data

        lines = get(status, "/metrics")[1].splitlines()
        assert 'phrust_pool_policy_info{pool="/admin",mode="fastcgi"} 1' in lines, lines
        assert 'phrust_pool_children{pool="/admin"} 2' in lines, lines
        assert 'phrust_requests_total{pool="/admin"} 10' in lines, lines
        assert 'phrust_request_failures_total{pool="/admin"} 3' in lines, lines
        assert 'phrust_worker_timeouts_total{pool="/admin"} 1' in lines, lines
        assert not any(line.startswith(('phrust_pool_live{pool="/admin"}',
                                        'phrust_zygote_restarts_total{pool="/admin"}')) for line in lines)


def magento_routes(directory):
    """Keep the updater outside the public tree and split only its fixed script."""
    shop = directory / "shop"
    update = shop / "update"
    update.mkdir(parents=True)
    script = update / "index.php"
    script.write_text(r"""<?php
$result = [
    'source' => __FILE__,
    'path' => $_SERVER['PATH_INFO'] ?? '',
    'body' => file_get_contents('php://input'),
    'memory' => ini_get('memory_limit'),
    'time' => ini_get('max_execution_time'),
    'html_errors' => filter_var(ini_get('html_errors'), FILTER_VALIDATE_BOOLEAN),
];
foreach ([
    'SCRIPT_FILENAME', 'SCRIPT_NAME', 'DOCUMENT_ROOT', 'DOCUMENT_URI', 'REQUEST_URI',
    'REQUEST_METHOD', 'QUERY_STRING', 'REMOTE_ADDR', 'REMOTE_PORT', 'SERVER_ADDR',
    'SERVER_PORT', 'REQUEST_SCHEME', 'REDIRECT_STATUS', 'MAGE_MODE', 'MAGE_RUN_CODE',
    'SITE_ORIGIN', 'PHP_FLAG',
] as $key) {
    $result[$key] = $_SERVER[$key] ?? null;
}
echo json_encode($result, JSON_THROW_ON_ERROR);
""")
    (update / "other.php").write_text("<?php echo 'other';")
    (update / "private.txt").write_text("private")
    if os.geteuid() == 0:
        for folder in (directory, shop, update):
            folder.chmod(0o711)
        script.chmod(0o644)

    config = directory / "phrust.toml"
    config.write_text(rf"""
[server]
request_timeout = 8
[routing]
discover = true
[pool]
mode = "single-use"
[[pool.route]]
prefix = "/update"
mode = "fastcgi"
socket = "{directory}/admin.sock"
index = "update/index.php"
[pool.route.fastcgi]
docroot = "{shop}"
split_path_info = '^(/update/index\.php)(/.+)$'
connect_timeout = 600
read_timeout = 600
[pool.route.fastcgi.params]
SCRIPT_FILENAME = "$document_root$fastcgi_script_name"
PATH_INFO = "$fastcgi_path_info"
PHP_FLAG = "session.auto_start=off\nhtml_errors=off"
PHP_VALUE = "memory_limit=756M\nmax_execution_time=600"
MAGE_MODE = "production"
MAGE_RUN_CODE = "shop"
SITE_ORIGIN = "$scheme://$server_name:$server_port"

[[pool.route]]
prefix = "/account"
mode = "fastcgi"
socket = "{directory}/admin.sock"
[pool.route.fastcgi]
read_timeout = 1

[[pool.route]]
prefix = "/shop"
mode = "fastcgi"
socket = "{directory}/admin.sock"
[pool.route.fastcgi.params]
DOCUMENT_URI = "$fastcgi_script_name"
PATH_INFO = ""
HTTPS = "on"
REQUEST_SCHEME = "https"
SERVER_NAME = "shop.example.test"
SERVER_PORT = "443"
ORIGIN_URL = "${{scheme}}://${{server_name}}:$server_port$uri"
MAGE_RUN_TYPE = "store"
""")
    public = """
if (isset($_GET['hold'])) sleep(10);
if (isset($_GET['store'])) {
    foreach (['REQUEST_URI', 'DOCUMENT_URI', 'PATH_INFO', 'HTTPS', 'REQUEST_SCHEME',
              'SERVER_NAME', 'SERVER_PORT', 'ORIGIN_URL', 'MAGE_RUN_TYPE'] as $name) {
        $values[$name] = $_SERVER[$name] ?? null;
    }
    echo json_encode($values, JSON_THROW_ON_ERROR);
    return;
}
echo json_encode([$_SERVER['DOCUMENT_ROOT'], __FILE__, $_SERVER['MAGE_MODE'] ?? null]);
"""
    with fpm(directory), server(public, options=["--config", config]) as (port, status, root, _):
        assert "different PHP settings share a FastCGI socket" in (root / "server.log").read_text()
        if os.geteuid() == 0:
            root.chmod(0o711)
            (root / "index.php").chmod(0o644)
        with closing(http.client.HTTPConnection(HOST, port, timeout=5)) as conn:
            # The Host authority has a different port from the local listener.
            headers = {"Host": "shop.test:8443", "Mage-Mode": "development",
                       "Mage-Run-Code": "external", "Php-Value": "memory_limit=64M",
                       "Script-Filename": "other.php", "Content-Type": "application/json"}
            for method, suffix, body in [
                ("GET", "", ""),
                ("POST", "/install%20step?step=2", '{"action":"next"}'),
                ("GET", "/other.php", ""),
            ]:
                target = "/update/index.php" + suffix
                conn.request(method, target, body or None, headers)
                peer_port = conn.sock.getsockname()[1]
                reply = conn.getresponse()
                data = reply.read()
                assert reply.status == 200, (target, reply.status, data[:400])
                path, _, query = suffix.partition("?")
                path = unquote(path)
                assert json.loads(data) == {
                    "source": str(script), "path": path, "body": body, "memory": "756M",
                    "time": "600", "html_errors": False, "SCRIPT_FILENAME": str(script),
                    "SCRIPT_NAME": "/update/index.php", "DOCUMENT_ROOT": str(shop),
                    "DOCUMENT_URI": "/update/index.php" + path, "REQUEST_URI": target,
                    "REQUEST_METHOD": method, "QUERY_STRING": query, "REMOTE_ADDR": HOST,
                    "REMOTE_PORT": str(peer_port), "SERVER_ADDR": HOST, "SERVER_PORT": str(port),
                    "REQUEST_SCHEME": "http", "REDIRECT_STATUS": "200",
                    "MAGE_MODE": "production", "MAGE_RUN_CODE": "shop",
                    "SITE_ORIGIN": f"http://shop.test:{port}",
                    "PHP_FLAG": "session.auto_start=off\nhtml_errors=off",
                }, data

        for path in ("/update", "/update/index.php/", "/update/other.php", "/update/private.txt"):
            assert get(port, path)[0] == 404, path
        # Neither the native default nor the next FPM route inherits the private
        # document root or application parameters, even on the same FPM child.
        for path in ("/catalog", "/account"):
            code, data = get(port, path)
            assert code == 200 and json.loads(data) == [str(root), str(root / "index.php"), None], data
        code, data = get(port, "/shop/item?store=1")
        assert code == 200 and json.loads(data) == {
            "REQUEST_URI": "/shop/item?store=1", "DOCUMENT_URI": "/index.php",
            "PATH_INFO": None, "HTTPS": "on", "REQUEST_SCHEME": "https",
            "SERVER_NAME": "shop.example.test", "SERVER_PORT": "443",
            "ORIGIN_URL": "https://shop.example.test:443/index.php", "MAGE_RUN_TYPE": "store",
        }, data
        assert get(port, "/style.css") == (200, "body {margin:0}")
        # The route's read timeout is shorter than both the HTTP client's
        # timeout and the global deadline. FPM can keep working afterwards.
        assert get(port, "/account?hold=1")[0] == 504
        lines = get(status, "/metrics")[1].splitlines()
        assert 'phrust_requests_total{pool="/update"} 3' in lines, lines
        assert 'phrust_worker_timeouts_total{pool="/account"} 1' in lines, lines


def framework_sessions(app):
    """Run login and admin through FPM and read sessions from a warm worker."""
    from in_process import fetch, server as worker_server
    from native_frameworks import ROOT, exercise_sessions, session_client

    public = ROOT / "apps" / app / "public"
    env = "prod" if app == "symfony" else "production"
    os.environ.update(APP_ENV=env, APP_DEBUG="0")
    with tempfile.TemporaryDirectory(prefix="fpm-app-") as directory, fpm(Path(directory), env):
        routes = f"""
[[pool.route]]
mode = "fastcgi"
name = "account"
matches = [{{prefix="/login"}}, {{exact="/logout"}}, {{exact="/admin"}}]
socket = "{directory}/admin.sock"
children = 1
"""
        with worker_server(1, public=public, ini=f"session.save_path={directory}",
                           in_process=False, extra=routes) as (_, port, status, _):
            boots = set()
            exercise_sessions(app, session_client(app, port, boots))
            # Only the resident worker emits X-Phrust-Boot.
            assert None in boots and len(boots) == 2, boots
            metrics = fetch(status, "/metrics")[1].decode().splitlines()
            assert 'phrust_request_failures_total{pool="account"} 0' in metrics
            assert 'phrust_request_failures_total{pool="default"} 0' in metrics
            expected = 4 if app == "symfony" else 3
            assert f'phrust_requests_total{{pool="account"}} {expected}' in metrics
    print(app, "sessions across PHP-FPM and a Phrust worker passed", flush=True)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run with assertions enabled")
    with tempfile.TemporaryDirectory(prefix="fastcgi-") as directory:
        fastcgi(Path(directory).resolve())
    print("PHP-FPM routing and recovery passed", flush=True)
    with tempfile.TemporaryDirectory(prefix="fpm-shop-") as directory:
        magento_routes(Path(directory).resolve())
    print("PHP-FPM updater routes and parameters passed", flush=True)
    if "--frameworks" in sys.argv:
        for app in ("symfony", "laravel"):
            framework_sessions(app)
