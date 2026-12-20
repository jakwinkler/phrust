#!/usr/bin/env python3
"""Build a public, offline GitHub activity snapshot for the documentation site."""
import json
import os
import re
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

OUTPUT = Path(os.environ.get('PHRUST_ACTIVITY_FILE') or
              Path(__file__).resolve().parents[1] / 'data' / 'activity.json')
PROJECTS = {'phrust': 'jakwinkler/phrust', 'frankenphp': 'php/frankenphp'}
API = 'https://api.github.com/'


def fetch(url):
    if not url.startswith(API):
        raise ValueError('Unexpected pagination URL')
    request = Request(url, headers={'User-Agent': 'phrust.dev-activity'})
    for attempt in range(3):
        try:
            with urlopen(request, timeout=30) as response:
                # GitHub can use cursor parameters for the next page of issues.
                link = re.search(r'<([^>]+)>; rel="next"', response.headers.get('Link', ''))
                return json.load(response), link[1] if link else None
        except (URLError, TimeoutError) as error:
            if attempt == 2 or (isinstance(error, HTTPError) and error.code < 500):
                raise
            time.sleep(2 ** (attempt + 1))


def get(repo, path=''):
    return fetch(f'{API}repos/{repo}{path}')[0]


def pages(repo, path, **params):
    seen = set()
    url = f'{API}repos/{repo}{path}?' + urlencode(dict(per_page=100, **params))
    while url:
        batch, url = fetch(url)
        if not isinstance(batch, list) or (url and not batch):
            raise ValueError(f'Invalid response for {repo}{path}')
        for row in batch:
            key = row.get('sha') or row['id']
            if key in seen:
                raise ValueError(f'{repo}{path} changed during pagination, retry later')
            seen.add(key)
            yield row


def snapshot(repo, start, end):
    print('Reading', repo, flush=True)
    meta = get(repo)
    if meta['private'] or meta['full_name'] != repo:
        raise ValueError('Expected the public upstream repository')
    branch = meta['default_branch']
    tip = get(repo, '/branches/' + branch)['commit']['sha']
    counts = {name: Counter() for name in ('commits', 'merged', 'releases')}
    recent = []
    first = None
    # Pin pagination to one default-branch revision, including merge commits.
    for row in pages(repo, '/commits', sha=tip):
        commit = row['commit']
        date = commit['committer']['date']
        first = min(first or date, date)
        if date <= end and len(recent) < 3:
            recent.append({'sha': row['sha'], 'date': date[:10],
                           'title': commit['message'].partition('\n')[0][:160]})
        if start <= date <= end:
            counts['commits'][date[:10]] += 1
    if not first or not recent:
        raise ValueError(f'No commit history for {repo}')

    # GitHub's issues feed includes PRs. A merge updates the issue, so include
    # updates from just before midnight, then filter by the actual merge time.
    since = datetime.fromisoformat(start) - timedelta(seconds=1)
    for item in pages(repo, '/issues', state='closed', since=since.strftime('%Y-%m-%dT%H:%M:%SZ')):
        if 'pull_request' in item:
            merged = item['pull_request']['merged_at']
            if merged and start <= merged <= end:
                counts['merged'][merged[:10]] += 1
    latest = None
    for release in pages(repo, '/releases'):
        date = release['published_at']
        if release['draft'] or not date or date > end:
            continue
        if not latest or date > latest['published']:
            latest = {'tag': release['tag_name'], 'published': date}
        if start <= date:
            counts['releases'][date[:10]] += 1

    open_items = Counter('pulls' if 'pull_request' in item else 'issues'
                         for item in pages(repo, '/issues', state='open'))
    languages = get(repo, '/languages')
    if not languages or sum(languages.values()) <= 0:
        raise ValueError(f'No language data for {repo}')
    return {
        'repo': repo, 'branch': branch, 'first_commit': first[:10],
        'stars': meta['stargazers_count'], 'forks': meta['forks_count'],
        'open_issues': open_items['issues'], 'open_pulls': open_items['pulls'], 'languages': languages,
        'recent': recent, 'latest_release': latest,
        'daily': {k: dict(sorted(v.items())) for k, v in counts.items()},
    }


def main():
    now = datetime.now(timezone.utc)
    # Include the entire first month so that the site can show 24 full months
    # and the in-progress month, even across a leap year.
    start = f'{now.year - 2}-{now.month:02}-01T00:00:00Z'
    end = now.strftime('%Y-%m-%dT%H:%M:%SZ')
    data = {'from': start, 'as_of': end, 'projects': {
        key: snapshot(repo, start, end) for key, repo in PROJECTS.items()
    }}
    # No partial updates if a request fails or the anonymous API quota runs out.
    temp = NamedTemporaryFile('w', encoding='utf-8', dir=OUTPUT.parent, delete=False)
    path = Path(temp.name)
    try:
        with temp as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        path.chmod(0o644)
        path.replace(OUTPUT)
    finally:
        path.unlink(missing_ok=True)
    print('Saved', OUTPUT, 'as of', end)


if __name__ == '__main__':
    main()
