"""Audit the recorded nginx comparison, website data and offline guides without Docker."""
import contextlib
import io
import json
from pathlib import Path
import re
from statistics import median
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'bench'))
from gateway_report import site_csv, tables, verify

RESULT = ROOT / 'bench/results/2026-12-22-gateway.json'


class GatewayResults(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(RESULT.read_text())

    def test_setup(self):
        self.assertEqual(self.data['workloads'], ['tiny', 'symfony', 'laravel'])
        self.assertEqual(len(self.data['runs']), 96)
        self.assertEqual([self.data[k] for k in ('serial', 'seconds', 'warmup', 'blocks')], [2, 6, 1, 1])
        for app in self.data['apps'].values():
            self.assertEqual(app['path'], '/bench-whoami')
            php = app['php']
            self.assertTrue(php['opcache'])
            self.assertFalse(php['jit'] or php['zts'])
            self.assertEqual(php['version'], '8.5.13')
            self.assertEqual(set(php['extensions']) - {'cgi-fcgi'}, set(app['worker_extensions']) - {'phrust'})

    def test_guide_and_chart(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            chart = tables(self.data)
        guide = (ROOT / 'docs/gateway-benchmark.md').read_text()
        for block in output.getvalue().strip().split('\n\n'):
            self.assertIn(block, guide)
        html = (ROOT / 'docs/assets/1.1.0-gateway.html').read_text()
        payload, = re.findall(r'<script type="application/json" id="medians">(.*?)</script>', html)
        self.assertEqual(json.loads(payload), chart)

    def test_incomplete_run(self):
        self.data['runs'].pop()
        with self.assertRaisesRegex(ValueError, 'incomplete run'):
            verify(self.data)

    def test_site_export(self):
        self.assertEqual(site_csv(self.data), (ROOT / 'website/data/gateway.csv').read_text())

    def test_book_summaries(self):
        groups = verify(self.data)
        rows = ['| After nginx | Tiny PHP req/s | Symfony req/s | Laravel req/s |', '|---|---:|---:|---:|']
        for mode, label in [('fpm', 'Direct PHP-FPM'), ('gateway4', 'Phrust → FPM, 4 slots'),
                            ('gateway64', 'Phrust → FPM, 64 slots'), ('worker', 'Phrust workers')]:
            rates = [median(r['rps'] for r in groups[app, 64, mode]) for app in self.data['workloads']]
            rows.append('| ' + ' | '.join([label, *(f'{rate:,.0f}' for rate in rates)]) + ' |')
        for guide in ('1.1.0.md', 'benchmarks.md'):
            text = (ROOT / 'docs' / guide).read_text()
            self.assertIn('\n'.join(rows), text)
            self.assertIn('](gateway-benchmark.md)', text)
            self.assertIn('](assets/1.1.0-gateway.html)', text)

    def test_wrong_backend(self):
        self.data['runs'][0]['backend_requests']['fpm'] -= 1
        with self.assertRaisesRegex(ValueError, 'backend mismatch'):
            verify(self.data)

    def test_missing_cpu_time(self):
        self.data['runs'][0]['ticks']['nginx'] = 0
        with self.assertRaisesRegex(ValueError, 'CPU mismatch'):
            verify(self.data)


if __name__ == '__main__':
    unittest.main()
