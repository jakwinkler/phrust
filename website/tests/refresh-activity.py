"""Offline tests for the GitHub collector and its publication boundary."""
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

spec = importlib.util.spec_from_file_location('activity', Path(__file__).parents[1] / 'tools/refresh-activity.py')
activity = importlib.util.module_from_spec(spec)
spec.loader.exec_module(activity)


def response(data, link=''):
    stream = io.BytesIO(json.dumps(data).encode())
    stream.headers = {'Link': link}
    return stream


class CollectorTest(unittest.TestCase):
    def test_issue_cursor_and_merge_dates(self):
        def github(request, timeout):
            url = urlsplit(request.full_url)
            query = parse_qs(url.query)
            if url.path == '/repos/org/app':
                return response({'private': False, 'full_name': 'org/app', 'default_branch': 'main',
                                 'stargazers_count': 3, 'forks_count': 1})
            if url.path.endswith('/branches/main'):
                return response({'commit': {'sha': 'abc'}})
            if url.path.endswith('/commits'):
                self.assertEqual(query['sha'], ['abc'])
                return response([{'sha': 'abc', 'commit': {'committer': {'date': '2026-01-02T00:00:00Z'},
                                                          'message': 'Hello'}}])
            if url.path.endswith('/issues'):
                if query['state'] == ['open']:
                    return response([{'id': 5}, {'id': 6}, {'id': 7, 'pull_request': {}}])
                self.assertEqual(query['since'], ['2025-12-31T23:59:59Z'])
                return response([{'id': 1}, {'id': 2, 'pull_request': {'merged_at': None}}],
                                '<https://api.github.com/next?after=abc>; rel="next"')
            if url.path == '/next':
                self.assertEqual(query['after'], ['abc'])
                return response([{'id': 3, 'pull_request': {'merged_at': '2026-01-01T00:00:00Z'}},
                                 {'id': 4, 'pull_request': {'merged_at': '2025-12-31T23:59:59Z'}}])
            if url.path.endswith('/releases'):
                return response([])
            if url.path.endswith('/languages'):
                return response({'PHP': 1024})
            self.fail(url.path)

        with patch.object(activity, 'urlopen', github):
            report = activity.snapshot('org/app', '2026-01-01T00:00:00Z', '2026-01-03T00:00:00Z')
        self.assertEqual(report['daily']['merged'], {'2026-01-01': 1})
        self.assertEqual((report['open_issues'], report['open_pulls']), (2, 1))

    def test_retry_and_rate_limit(self):
        with patch.object(activity.time, 'sleep'), patch.object(activity, 'urlopen') as api:
            api.side_effect = [HTTPError('url', 503, 'unavailable', {}, None), response({'ok': 1})]
            self.assertEqual(activity.get('org/app'), {'ok': 1})
            api.side_effect = HTTPError('url', 429, 'quota', {}, None)
            with self.assertRaises(HTTPError):
                activity.get('org/app')
            self.assertEqual(api.call_count, 3)

    def test_keep_last_good_file(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'activity.json'
            output.write_text('previous')
            with patch.object(activity, 'OUTPUT', output), patch.object(activity, 'snapshot') as collect:
                collect.side_effect = [{}, TimeoutError()]
                with self.assertRaises(TimeoutError):
                    activity.main()
                self.assertEqual(output.read_text(), 'previous')
                collect.side_effect = [{}, {}]
                with patch.object(activity.os, 'fsync', side_effect=OSError()), self.assertRaises(OSError):
                    activity.main()
                self.assertEqual(output.read_text(), 'previous')
                self.assertEqual(list(output.parent.iterdir()), [output])


if __name__ == '__main__':
    unittest.main()
