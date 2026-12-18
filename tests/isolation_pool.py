"""Verify child identity on every dispatch, separately from the timed benchmark."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import http.client
import json
import tempfile

from in_process import HOST, server
from production import get


def source(checkpoint=''):
    """The optional PHP checkpoint lets the RAM probe hold all 64 clients."""
    return r"""<?php
$fresh = getenv('PHRUST_PROBE_ROLE') === 'fresh';
$count = 0;
$run = static function () use ($fresh, &$count) {
    // Hold each client's first request until both pools are fully occupied.
    // This makes the test independent of how idle children are selected.
    if ($_GET['step'] === '0') {
        touch(__DIR__ . '/joined-' . getmypid());
        $deadline = microtime(true) + 8;
        while (count(glob(__DIR__ . '/joined-*')) < 64) {
            if (microtime(true) > $deadline) {
                throw new RuntimeException('Not all 64 children ran concurrently');
            }
            usleep(2000);
        }
    }
""" + checkpoint + r"""    echo json_encode([getmypid(), $fresh, ++$count, $_COOKIE['shopper'] ?? null,
        $_SERVER['REQUEST_URI'], file_get_contents('php://input')], JSON_THROW_ON_ERROR);
};
if ($fresh) {
    $run();
    return;
}
while (phrust_handle_request($run)) {}
"""

ROUTE = """
[[pool.route]]
name = "checkout"
prefix = "/checkout"
mode = "single-use"
children = 32
env = { PHRUST_PROBE_ROLE = "fresh" }
"""


def exercise(port, client):
    observed = []
    with closing(http.client.HTTPConnection(HOST, port, timeout=15)) as conn:
        conn.connect()
        sock = conn.sock
        for step in range(32):
            fresh = (client + step) % 2 == 0
            path = '/checkout' if fresh else '/catalog'
            target = f'{path}?step={step}'
            token = f'{client}-{step}'
            body = f'cart={token}' if fresh else ''
            conn.request('POST' if fresh else 'GET', target, body, {'Cookie': f'shopper={token}'})
            reply = conn.getresponse()
            raw = reply.read()
            assert reply.status == 200 and conn.sock is sock, (token, reply.status, raw[:200])
            pid, role, count, cookie, uri, data = json.loads(raw)
            assert (role, cookie, uri, data) == (fresh, token, target, body), (token, raw)
            observed.append((pid, fresh, count))
    return observed


def check(port, status):
    fresh, resident = set(), {}
    checkout_steps = [set() for _ in range(32)]
    with ThreadPoolExecutor(max_workers=64) as executor:
        for batch in executor.map(lambda i: exercise(port, i), range(64)):
            for step, (pid, single, count) in enumerate(batch):
                if single:
                    assert count == 1 and pid not in fresh, (pid, count)
                    fresh.add(pid)
                    checkout_steps[step].add(pid)
                else:
                    resident.setdefault(pid, []).append(count)
    assert len(fresh) == 1024 and len(resident) == 32 and fresh.isdisjoint(resident)
    assert all(len(pids) == 32 for pids in checkout_steps)
    for counts in resident.values():
        assert sorted(counts) == list(range(1, len(counts) + 1)), counts
    code, metrics = get(status, '/metrics')
    assert code == 200
    for pool in ('default', 'checkout'):
        for key, value in (('pool_children', 32), ('requests_total', 1024),
                           ('request_failures_total', 0), ('zygote_restarts_total', 0)):
            assert f'phrust_{key}{{pool="{pool}"}} {value}' in metrics.splitlines(), (pool, key)
    return set(resident), checkout_steps


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Run with assertions enabled')
    with tempfile.TemporaryFile() as log, server(
        children=32, deadline=12, in_process=False, source=source(), extra=ROUTE, stderr=log,
    ) as (_, port, status, _):
        check(port, status)
    print('64 persistent clients passed. 1,024 catalog requests used 32 resident PIDs. '
          '1,024 checkout requests used 1,024 distinct PIDs.')
