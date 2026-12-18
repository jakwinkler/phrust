"""Run with python3 -B tests/mixed_pools.py path/to/phrust. Uses only local fixtures."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import http.client
import json
import os
import signal
from pathlib import Path
import subprocess
import tempfile
import time
from urllib.parse import unquote

from in_process import server as worker_server
from production import BINARY, HOST, get, ports


# A worker retains the counter in its callback. A request-cycle child
# reconstructs the script each time, so compare PIDs as well as counters.
HANDLER = r"""
    if (isset($_GET['hold'])) {
        // Model a request that recorded its effect but never returned a reply.
        file_put_contents(__DIR__.'/effects', getmypid()."\n", FILE_APPEND | LOCK_EX);
        sleep(15);
    }
    header('X-Child: ' . getmypid());
    header('X-Count: ' . ++$count);
    header('Set-Cookie: first=1', false);
    header('Set-Cookie: second=2', false);
    echo json_encode([
        'area' => getenv('PHRUST_TEST_AREA'),
        'source' => __FILE__,
        'root' => $_SERVER['DOCUMENT_ROOT'],
        'file' => $_SERVER['SCRIPT_FILENAME'],
        'script' => $_SERVER['SCRIPT_NAME'],
        'path' => $_SERVER['PATH_INFO'] ?? '',
        'uri' => $_SERVER['REQUEST_URI'],
        'method' => $_SERVER['REQUEST_METHOD'],
        'query' => $_SERVER['QUERY_STRING'],
        'body' => file_get_contents('php://input'),
        'cookie' => $_COOKIE['shopper'] ?? null,
        'precision' => ini_get('precision'),
    ], JSON_THROW_ON_ERROR);
"""
SCRIPT = "<?php $count = 0;\n" + HANDLER
WORKER = """<?php
$count = 0;
while (phrust_handle_request(static function () use (&$count) {
""" + HANDLER + "})) {}\n"


@contextmanager
def server():
    port, status = ports()
    with tempfile.TemporaryDirectory(prefix="mixed-") as directory:
        root = Path(directory).resolve()
        public = root / "pub"
        for name in ("catalog/assets", "catalog/content", "checkout", "meta", "media"):
            (public / name).mkdir(parents=True)
        for script in ("index.php", "meta/emcube.php", "orders.php", "cms.php", "asset.php",
                       "catalog/other.php", "catalog/content/other.php", "checkout/other.php",
                       "media/other.php"):
            (public / script).write_text(SCRIPT)
        (public / ".user.ini").write_text("precision=13\n")
        (public / "meta/.user.ini").write_text("precision=9\n")
        (public / "catalog/assets/style.css").write_text("body {}")
        (root / "worker.php").write_text(WORKER)

        config = root / "phrust.toml"
        config.write_text(f"""
[server]
listen = "{HOST}:{port}"
status_listen = "{HOST}:{status}"
shutdown_grace = 5

[php]
docroot = "{public}"
index = "index.php"

[routing]
discover = true
no_execute = ["/media"]

[[routing.fallback]]
prefix = "/catalog/assets/"
script = "asset.php"
strip_version = true
query = "resource"

[pool]
mode = "single-use"
children = 1
fallback_children = 1

[[pool.route]]
prefix = "/catalog"
mode = "worker"
worker = "{root}/worker.php"
index = "meta/emcube.php"
methods = ["GET", "HEAD"]
children = 1
requests_per_child = 3
env = {{ PHRUST_TEST_AREA = "catalog" }}

[[pool.route]]
prefix = "/catalog/content"
mode = "request-cycle"
index = "cms.php"
children = 1
requests_per_child = 2
env = {{ PHRUST_TEST_AREA = "cms" }}

[[pool.route]]
name = "checkout"
mode = "single-use"
index = "orders.php"
children = 1
env = {{ PHRUST_TEST_AREA = "checkout" }}
matches = [
  {{ prefix = "/checkout" }},
  {{ glob = "/*/checkout/**" }},
  {{ exact = "/payments/provider/callback" }},
  {{ regex = '/rest/(?:[^/]+/)?V1/(?:carts/mine|guest-carts/[^/]+)/payment-information/?' }},
]
""")
        # An override must fail before any listener starts, including when
        # switching to a mode that would accept a different child lifetime.
        for flags, message in [
            (["--mode", "request-cycle"], "cannot override a single-use default"),
            (["--requests-per-child", "0"], "single-use requires requests_per_child"),
            (["--direct", "true"], "require master dispatch"),
        ]:
            attempt = subprocess.run([BINARY, "serve", "--config", config, *flags],
                                     capture_output=True, text=True, timeout=5)
            assert attempt.returncode == 2 and message in attempt.stderr, (flags, attempt.stderr)
        logfile = root / "server.log"
        with logfile.open("wb") as log:
            proc = subprocess.Popen(
                [BINARY, "serve", "--config", config], stdout=log, stderr=log,
                env=dict(os.environ, TMPDIR=str(root), PHRUST_TEST_AREA="site"),
            )
            try:
                for _ in range(400):
                    if proc.poll() is not None:
                        raise RuntimeError(logfile.read_text()[-1500:])
                    try:
                        if get(status, "/ready", 1)[0] == 200:
                            break
                    except OSError:
                        pass
                    time.sleep(.025)
                else:
                    raise RuntimeError("No ready pools\n" + logfile.read_text()[-1500:])
                with closing(http.client.HTTPConnection(HOST, port, timeout=6)) as conn:
                    conn.connect()
                    yield conn, status, public
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(7)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
                        raise
            assert proc.returncode == 0, logfile.read_text()[-1500:]


def mixed_pools():
    with server() as (conn, status, root):
        initial_socket = conn.sock
        counts = dict.fromkeys(["default", "/catalog", "/catalog/content", "checkout", "fallback"], 0)

        def request(target, *, method="GET", body=None, cookie=None, expected=200):
            headers = {}
            if cookie is not None:
                headers["Cookie"] = f"shopper={cookie}"
            if body is not None:
                headers["Content-Type"] = "application/json"
            conn.request(method, target, body, headers)
            reply = conn.getresponse()
            raw = reply.read()
            assert reply.status == expected, (method, target, reply.status, raw[:400])
            assert conn.sock is initial_socket, f"lost keep-alive after {method} {target}"
            return reply, raw

        def php(target, pool, *, method="GET", cookie=None, body=None, script=None, query=None, count=1):
            area, default_script = {
                "default": ("site", "index.php"),
                "/catalog": ("catalog", "meta/emcube.php"),
                "/catalog/content": ("cms", "cms.php"),
                "checkout": ("checkout", "orders.php"),
                "fallback": ("site", "asset.php"),
            }[pool]
            script = script or default_script
            reply, raw = request(target, method=method, body=body, cookie=cookie)
            counts[pool] += 1
            assert reply.headers.get_all("Set-Cookie") == ["first=1", "second=2"], reply.headers
            assert reply.getheader("X-Count") == str(count), (target, reply.headers)
            pid = int(reply.getheader("X-Child"))
            if method == "HEAD":
                assert not raw
                return pid
            row = json.loads(raw)
            assert row["area"] == area and row["method"] == method, (target, row)
            source = root.parent / "worker.php" if pool == "/catalog" else root / script
            assert Path(row["source"]) == source, (target, row)
            assert Path(row["file"]) == root / script and Path(row["root"]) == root, row
            assert row["script"] == "/" + script, row
            assert row["precision"] == ("9" if script == "meta/emcube.php" else "13"), row
            assert row["body"] == (body or b"").decode() and row["cookie"] == cookie, row
            path, _, original = target.partition("?")
            if query is None:
                assert row["uri"] == target and row["query"] == original, row
                assert row["path"] == ("" if path == "/" + script else unquote(path)), row
            else:
                assert row["query"] == query, row
            return pid

        first = php("/catalog/shoes?next=/checkout&text=a%20b", "/catalog", cookie="ada")
        fresh = set()
        # Alternate protected requests on one client connection. Each pool
        # has exactly one slot. Every protected dispatch needs a new child.
        for i in range(12):
            fresh.add(php(f"/checkout/address?step={i}", "checkout", cookie="ada"))
            fresh.add(php("/graphql", "default", method="POST",
                          body=b'{"path":"/catalog"}', cookie="ben"))
        assert len(fresh) == 24 and first not in fresh, fresh
        assert php("/catalog", "/catalog", method="HEAD", count=2) == first
        assert php("/%63atalog/item", "/catalog", count=3) == first
        assert php("/catalog/new", "/catalog") != first

        # A request-cycle route wins over the broad worker prefix. It reuses
        # the child for two PHP lifecycles, with a new counter each time.
        cycle = php("/catalog/content/first", "/catalog/content")
        assert php("/catalog/content/second", "/catalog/content") == cycle
        assert php("/catalog/content/third", "/catalog/content") != cycle

        # The method check must fall back to the single-use default.
        php("/catalog/item?next=/checkout", "default", method="POST", body=b'{"qty":2}')
        php("/catalogue", "default")
        php("/checkout-old", "default")
        php("/catalog/checkout/review", "checkout")
        php("/de/checkout", "checkout")
        php("/rest/default/V1/carts/mine/payment-information?test=1", "checkout",
            method="POST", body=b'{"operation":"sample"}', cookie="ada")
        php("/rest/V1/guest-carts/abc/payment-information/", "checkout", method="POST")
        php("/payments/provider/callback", "checkout", method="POST", body=b'{"ok":true}')
        php("/payments/provider/callback/history", "default")

        # Static files and generated assets take precedence over resident routes.
        assert request("/catalog/assets/style.css")[1] == b"body {}"
        asset = "/catalog/assets/version123/missing.css"
        assert php(asset, "fallback", query="resource=missing.css") != php(
            asset, "fallback", query="resource=missing.css"
        )
        php("/checkout/other.php", "checkout", script="checkout/other.php")
        for path in ("/catalog/other.php", "/catalog/content/other.php", "/media/other.php",
                     "/catalog//checkout", "/catalog/%2Fcheckout", "/catalog/%252Fcheckout",
                     "/catalog/%ZZ", "/catalog/%5citem", "/catalog/%2e%2e/item"):
            request(path, expected=404)

        # Concurrent connections compete for one slot in each protected pool.
        # Verify that both the response and the cookie belong to this caller.
        def shopper(i):
            target, area = ("/checkout", "checkout") if i % 2 else ("/graphql", "site")
            with closing(http.client.HTTPConnection(HOST, conn.port, timeout=6)) as client:
                client.request("GET", target, headers={"Cookie": f"shopper=user{i}"})
                reply = client.getresponse()
                assert reply.status == 200 and reply.getheader("X-Count") == "1"
                row = json.loads(reply.read())
                assert row["area"] == area and row["cookie"] == f"user{i}", row
                return int(reply.getheader("X-Child"))

        with ThreadPoolExecutor(max_workers=4) as threads:
            assert len(set(threads.map(shopper, range(8)))) == 8
        counts["default"] += 4
        counts["checkout"] += 4

        # Saturate checkout after one observable effect. The next checkout
        # queues while the catalog can still respond. Stop the test child
        # before it replies and check for a single effect and no replay.
        with closing(http.client.HTTPConnection(HOST, conn.port, timeout=6)) as held, \
                closing(http.client.HTTPConnection(HOST, conn.port, timeout=6)) as queued:
            held.request("POST", "/checkout?hold=1")
            effect = root / "effects"
            for _ in range(300):
                if effect.is_file() and effect.read_text().strip():
                    break
                time.sleep(.01)
            child = int(effect.read_text())
            assert child > 1
            queued.request("GET", "/catalog/checkout")
            for _ in range(300):
                if 'phrust_pool_queued{pool="checkout"} 1' in get(status, "/metrics")[1].splitlines():
                    break
                time.sleep(.01)
            else:
                raise AssertionError("checkout did not queue behind its only child")
            php("/catalog/available", "/catalog", count=2)
            os.kill(child, signal.SIGKILL)
            assert held.getresponse().status == 502
            result = queued.getresponse()
            assert result.status == 200 and json.loads(result.read())["area"] == "checkout"
            assert int(result.getheader("X-Child")) != child
            assert effect.read_text().splitlines() == [str(child)]
            counts["checkout"] += 2

        code, metrics = get(status, "/metrics")
        assert code == 200, code
        lines = metrics.splitlines()
        assert 'phrust_request_failures_total{pool="checkout"} 1' in lines, metrics
        for pool, total in counts.items():
            mode = {"/catalog": "worker", "/catalog/content": "request-cycle"}.get(pool, "single-use")
            assert f'phrust_pool_policy_info{{pool="{pool}",mode="{mode}"}} 1' in lines, metrics
            label = f'{{pool="{pool}"}}'
            assert f"phrust_pool_children{label} 1" in lines, metrics
            assert f"phrust_requests_total{label} {total}" in lines, metrics
            assert f"phrust_zygote_restarts_total{label} 0" in lines, metrics


def native_default():
    # A worker default may opt specific areas into fresh CGI lifecycles.
    # Its native input and its five-request limit must stay on that pool.
    source = r"""<?php
    if (getenv('PHRUST_FRESH_TEST') === 'yes') {
        echo "cgi " . $_SERVER['REQUEST_METHOD'] . " " . getmypid();
        return;
    }
    $id = bin2hex(random_bytes(6));
    while (phrust_handle_request(static function (Phrust\Request $request) use ($id) {
        echo $request->path() . " " . $id;
    })) {}
    """
    extra = """
request_format = "native"
[[pool.route]]
prefix = "/checkout"
mode = "single-use"
children = 1
env = { PHRUST_FRESH_TEST = "yes" }
"""
    with tempfile.TemporaryFile() as log, worker_server(
        children=1, limit=5, source=source, extra=extra, in_process=False, stderr=log
    ) as (_, port, _, _):
        original = get(port, "/warm")
        assert original[0] == 200 and original[1].startswith("/warm "), original
        fresh = [get(port, "/checkout", method="POST") for _ in range(3)]
        assert all(code == 200 and body.startswith("cgi POST ") for code, body in fresh), fresh
        assert len(set(fresh)) == 3, fresh
        assert get(port, "/warm") == original


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run with assertions enabled")
    mixed_pools()
    native_default()
    print("Mixed request isolation and routing passed", flush=True)
