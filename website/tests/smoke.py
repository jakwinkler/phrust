"""Verify the running site over HTTP. Uses only Python's standard library."""
from concurrent.futures import ThreadPoolExecutor
import csv
from html import unescape
from html.parser import HTMLParser
import io
import json
from pathlib import Path
import re
from statistics import median
import sys
import tomllib
import zipfile
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree

from agents import check_agents

BASE = (sys.argv[1] if len(sys.argv) > 1 else 'http://127.0.0.1:8197').rstrip('/')
ORIGIN = 'https://phrust.dev'
RELEASE_GUIDE = '/docs/1.1.0'
VIDEO_CUES = {'/': 19, '/docs/workers': 26, RELEASE_GUIDE: 23}
GTM = 'https://www.googletagmanager.com/gtm.js?id=GTM-PMV7S4MV'
USER_AGENT = 'Phrust-Site-Checks (+https://github.com/jakwinkler/phrust)'


def get(path, mime='text/html', status=200, accept="*/*"):
    # Caddy rewrites only the published discovery URLs in production.
    if BASE.startswith('http://127.0.0.1:') and path.startswith('/.well-known/'):
        path = path.replace('/.well-known/', '/discovery/', 1)
    try:
        headers = {'Accept': accept, 'User-Agent': USER_AGENT}
        response = urlopen(Request(BASE + path, headers=headers), timeout=6)
    except HTTPError as error:
        response = error
    with response:
        assert response.status == status, (path, response.status)
        if mime:
            assert response.headers.get_content_type() == mime, (path, response.headers)
        data = response.read()
        assert data, path
        return data


class Page(HTMLParser):
    def __init__(self, path):
        super().__init__()
        self.links, self.ids, self.assets = [], set(), set()
        self.videos, self.captions = [], []
        self.snippets, self.highlighted = [], set()
        self.in_pre = False
        self.body = get(path).decode()
        self.feed(self.body)
        assert '<h1>' in self.body and '</html>' in self.body, path

    def handle_starttag(self, tag, attrs):
        info = dict(attrs)
        if tag == 'pre':
            self.in_pre = True
            self.snippets.append('')
        elif self.in_pre and tag == 'span' and 'tok-' in info.get('class', ''):
            self.highlighted.add(len(self.snippets) - 1)
        if 'id' in info:
            assert info['id'] not in self.ids
            self.ids.add(info['id'])
        if tag == 'a' and 'href' in info:
            self.links.append(info['href'])
        if tag == 'script' and info.get('src') == GTM:
            assert 'async' in info
        elif tag in ('img', 'script') and 'src' in info:
            self.assets.add(info['src'])
        elif tag == 'video':
            assert 'controls' in info and 'playsinline' in info and 'autoplay' not in info
            assert info['preload'] == 'none' and info['aria-label']
            self.assets.add(info['poster'])
            self.videos.append(info['src'])
        elif tag == 'track':
            assert info['kind'] == 'captions' and info['srclang'] == 'en'
            self.captions.append(info['src'])
        if tag == 'link' and info.get('rel') in ('stylesheet', 'preload', 'icon'):
            self.assets.add(info['href'])

    def handle_data(self, data):
        if self.in_pre:
            self.snippets[-1] += data

    def handle_endtag(self, tag):
        if tag == 'pre':
            self.in_pre = False


def check_snippets(url, page, markdown):
    # Compare textContent from server-rendered code to the plain fenced examples.
    blocks = re.findall(r'^```(\w+)\n(.*?)\n```$', markdown, re.M | re.S)
    if url == '/':
        # The homepage combines the installer and CLI tabs in one Markdown block.
        install, cli, docker = page.snippets
        assert blocks == [('sh', install + '\n' + cli)] and 'docker run' in docker
        assert page.highlighted == {0, 1, 2}
        return
    assert page.snippets == [source for _, source in blocks], url
    expected = {i for i, (language, _) in enumerate(blocks) if language != 'text'}
    assert page.highlighted == expected, (url, page.highlighted, expected)


def check_release_guide(pages, markdown):
    for path in ('/', '/docs', RELEASE_GUIDE):
        header = pages[path].body.partition('</header>')[0]
        link = re.search(fr'<a\b[^>]*\bhref="{re.escape(RELEASE_GUIDE)}"[^>]*>(.*?)</a>', header, re.S)
        assert link and ' '.join(re.sub(r'<[^>]+>', ' ', link[1]).split()) == '1.1.0 Stable', path
    page = pages[RELEASE_GUIDE]
    assert 'http-methods' in page.ids and '#http-methods' in page.links
    assert '/docs/configuration#http-methods' in page.links
    assert '## HTTP method isolation' in markdown
    assert '`GET /catalog/shoes` | Catalog (20 slots) | `worker`' in markdown
    assert '`POST /catalog/shoes` | Default (8 slots) | `single-use`' in markdown
    for guide in ('/docs/configuration', '/docs/modes', '/docs/workers'):
        assert RELEASE_GUIDE + '#http-methods' in pages[guide].links, guide
    assert 'single-use-video' in page.ids and page.captions == ['/videos/single-use.en.vtt']
    assert RELEASE_GUIDE + '.md' in page.links
    assert '/compare#differences' in page.links and ORIGIN + '/compare#differences' in markdown
    article = page.body.partition('<article')[2].partition('</article>')[0]
    article = unescape(re.sub(r'<[^>]+>', '', article))
    assert '# Phrust 1.1.0 (Stable)' in markdown
    assert 'Stable release · 22 December 2026' in article
    assert 'https://github.com/jakwinkler/phrust/releases/tag/v1.1.0' in page.links
    for term in ('Phrust 1.1.0 shipped on 22 December 2026', '1.1.0-dev', 'single-use', '[[pool.route]]', '/checkout', '35.6 MiB'):
        assert term in article and term in markdown, term
    examples = [tomllib.loads(code) for code in re.findall(r'```toml\n(.*?)\n```', markdown, re.S)]
    pool = examples[0]['pool']
    assert (pool['mode'], pool['children']) == ('single-use', 8)
    catalog, checkout = pool['route']
    assert (catalog['mode'], catalog['children'], catalog['methods']) == ('worker', 20, ['GET', 'HEAD'])
    assert (checkout['mode'], checkout['children']) == ('single-use', 4)
    assert {next(iter(match)) for match in checkout['matches']} == {'prefix', 'glob', 'regex', 'exact'}
    assert 'fastcgi' in page.ids and '#fastcgi' in page.links
    assert '/docs/configuration#fastcgi' in page.links
    assert RELEASE_GUIDE + '#fastcgi' in pages['/docs/modes'].links
    assert 'tests/fastcgi.py' in markdown and 'PHP-FPM' in article
    assert 'gateway' in page.ids and '#gateway' in page.links
    for label in ('Direct PHP-FPM', 'Phrust → FPM, 4 slots', 'Phrust → FPM, 64 slots', 'Phrust workers'):
        assert label in article and '| ' + label + ' |' in markdown
    admin, = examples[1]['pool']['route']
    assert admin == {'name': 'admin', 'mode': 'fastcgi', 'prefix': '/admin',
                     'socket': '/run/php/magento-admin.sock', 'children': 4}


def check_differences(page, markdown):
    heading = 'What makes Phrust different'
    capabilities = [
        'Persistent PHP workers', 'Application reset between requests', 'Worker recycling',
        'URL-based worker selection', 'Fresh OS process per request',
        'Independent PHP process crash containment',
        'Mix resident workers and single-use processes on one listener',
    ]
    assert 'differences' in page.ids
    html = page.body.partition('id="differences"')[2].partition('</section>')[0]
    html = ' '.join(re.sub(r'<[^>]+>', ' ', html).split())
    section = markdown.partition('## ' + heading)[2].partition('\n## ')[0]
    assert heading in html
    for term in (capabilities[0], capabilities[-1], 'without external process managers',
                 'max_requests 1', 'single-use'):
        assert term in html and term in section, term
    table = [line for line in section.splitlines() if line.startswith('|')]
    assert table and table[0] == '| Capability | FrankenPHP | Phrust 1.1 |'
    assert table[2:] == [f"| {name} | {'✅' if i < 4 else '❌'} | ✅ |"
                         for i, name in enumerate(capabilities)]


def check_proxies(page, markdown):
    root = Path(__file__).resolve().parents[2]
    book = (root / 'docs/deployment.md').read_text()
    for name, language in [('nginx', 'nginx'), ('apache', 'apache'), ('h2o', 'yaml')]:
        path = f'/examples/proxies/{name}.conf'
        assert name in page.ids and path in page.links and ORIGIN + path in markdown
        example = (root / 'website/public' / path.lstrip('/')).read_bytes()
        assert get(path, None) == example, path
        code = example.decode().rstrip()
        section = page.body.partition(f'<section id="{name}">')[2].partition('</section>')[0]
        assert code in unescape(re.sub(r'<[^>]+>', '', section)), name
        block = f'```{language}\n{code}\n```'
        assert block in markdown and block in book, name
    print('nginx, Apache and H2O examples match the downloads, HTML, Markdown and book')


def check_pages():
    sitemap = ElementTree.fromstring(get('/sitemap.xml', 'application/xml'))
    locations = [item.text for item in sitemap.findall('.//{*}loc')]
    assert all(url.startswith(ORIGIN + '/') for url in locations)
    urls = [urlsplit(url).path for url in locations]
    assert len(set(urls)) == len(urls) and '/search' not in urls
    pages = {url: Page(url) for url in [*urls, '/search']}
    # Render the production host in CI without sending test traffic to Google.
    for path in ('/', '/docs', '/benchmarks'):
        request = Request(BASE + path, headers={'Host': 'phrust.dev', 'User-Agent': USER_AGENT})
        with urlopen(request, timeout=6) as response:
            head = response.read().decode().split('</head>', 1)[0]
        assert head.count(GTM) == 1 and head.count("gtag('js', new Date());") == 1, path
        if urlsplit(BASE).hostname == '127.0.0.1':
            assert GTM not in pages[path].body, path
    assert {'/', '/docs', RELEASE_GUIDE, '/benchmarks', '/testing', '/agents', '/about', '/compare'} <= pages.keys()
    assert {'/about', '/compare'} <= set(pages['/'].links)
    assert 'https://github.com/jakwinkler/phrust' in pages['/'].links
    assert {'#resources', '/docs/configuration'} <= set(pages['/'].links)
    assert '/compare' in pages['/benchmarks'].links
    assert '/docs/workers#process-isolation' in pages['/compare'].links
    for location in ('/', '/benchmarks', '/testing', '/docs/amphp'):
        assert '/benchmarks/modes' in pages[location].links
    docs = 'https://github.com/jakwinkler/phrust/blob/HEAD/docs/'
    markdown = get('/benchmarks.md', 'text/markdown').decode()
    for guide in ('benchmark-method.md', 'benchmark-history.md', '1.0.1.md#release-checks'):
        assert docs + guide in pages['/benchmarks'].links
        assert docs + guide in markdown
    assert any(link.startswith(docs + 'benchmark-history.md#') for link in pages['/about'].links)
    assert '/assets/jakub-winkler.jpg' in pages['/about'].assets
    assert 'https://github.com/jakwinkler' in pages['/about'].links
    for query, route in [('Jakub', '/about'), ('session%20isolation', '/compare'), ('single-use', RELEASE_GUIDE),
                         ('HTTP%20method%20isolation', RELEASE_GUIDE), ('methods%20POST', '/docs/configuration'),
                         ('nginx%20Apache%20H2O', '/docs/deployment')]:
        hits = json.loads(get('/search.json?q=' + query, 'application/json'))
        assert any(hit['url'] == route for hit in hits)
    index, full = get('/llms.txt', 'text/plain'), get('/llms-full.txt', 'text/plain')
    for endpoint in ['/llms.txt', '/benchmarks.json']:
        assert 'Read ' + ORIGIN + endpoint in pages['/agents'].body
    for metric in ('pss_mib', 'cpu_us', 'cycles_per_request'):
        assert metric in pages['/agents'].body
    for url in urls:
        assert f'rel="canonical" href="{ORIGIN}{url}"' in pages[url].body
        md = '/index.md' if url == '/' else url + '.md'
        assert (ORIGIN + md + ')').encode() in index, md
        content = get(md, 'text/markdown')
        assert get(url, 'text/markdown', accept='text/markdown') == content, url
        assert get(url, accept='text/markdown;q=0, text/html').startswith(b'<!doctype html>'), url
        assert content.startswith(b'---\nagent:\n') and b'/.well-known/search?q={query}' in content, md
        body = content.split(b'\n---\n\n', 1)[1]
        assert body.startswith(b'# ') and (url == '/' or body in full), md
        check_snippets(url, pages[url], body.decode())
        if url == '/docs':
            assert pages['/'].snippets[2].encode() in body
        if url in VIDEO_CUES:
            page = pages[url]
            assert len(page.videos) == len(page.captions) == 1
            video, captions = page.videos[0], page.captions[0]
            assert video.startswith(ORIGIN + '/releases/videos/') and video.endswith('.mp4')
            assert video in page.links and video.encode() in body and (ORIGIN + captions).encode() in body
            track = get(captions, 'text/vtt')
            assert track.startswith(b'WEBVTT\n\n') and track.count(b' --> ') == VIDEO_CUES[url]
        if url == RELEASE_GUIDE:
            check_release_guide(pages, body.decode())
        elif url == '/docs/deployment':
            check_proxies(pages[url], body.decode())
        elif url == '/compare':
            check_differences(pages[url], body.decode())
    assets = set()
    for path, page in pages.items():
        assets.update(page.assets)
        for link in page.links:
            if link in page.videos:
                # MP4s live on the download server. The online Chrome check plays them.
                continue
            target = urlsplit(urljoin(ORIGIN + path, link))
            if target.hostname != urlsplit(ORIGIN).hostname:
                continue
            if target.path not in pages:
                get(target.path, None)
            elif target.fragment:
                assert target.fragment in pages[target.path].ids, (path, link)
    for url in assets | {'/assets/fonts/geist-mono.woff2'}:
        assert url.startswith('/assets/')
        get(url, {'.svg': 'image/svg+xml', '.css': 'text/css', '.js': 'text/javascript',
                  '.woff2': 'font/woff2', '.jpg': 'image/jpeg', '.png': 'image/png'}['.' + urlsplit(url).path.split('.')[-1]])
    assert f'Sitemap: {ORIGIN}/sitemap.xml'.encode() in get('/robots.txt', 'text/plain')
    assert get('/not-a-page', status=404)
    assert Page('/?setup=docker').snippets == pages['/'].snippets
    assert b'worker.php' in get('/docs/workers.md', 'text/markdown')
    config = get('/docs/configuration.md', 'text/markdown').decode()
    for table in ('[server]', '[php]', '[php.directives]', '[routing]', '[[routing.fallback]]',
                  '[pool]', '[[pool.route]]', '[pool.route.env]', '[store]'):
        assert '## ' + table + ' ' in config, table
    examples = [tomllib.loads(code) for code in re.findall(r'```toml\n(.*?)\n```', config, re.S)]
    assert examples[0]['pool']['mode'] == 'request-cycle'
    assert examples[0]['php']['directives']['memory_limit'] == '256M'
    assert any('store' in example for example in examples)
    assert 'http-methods' in pages['/docs/configuration'].ids
    assert ORIGIN + RELEASE_GUIDE + '#http-methods' in config
    policy = next(example['pool'] for example in examples if example.get('pool', {}).get('mode') == 'single-use')
    catalog, = policy['route']
    assert (catalog['prefix'], catalog['mode'], catalog['methods']) == ('/catalog', 'worker', ['GET', 'HEAD'])
    assert 'fastcgi' in pages['/docs/configuration'].ids
    assert ORIGIN + RELEASE_GUIDE + '#fastcgi' in config
    routes = [example.get('pool', {}).get('route', []) for example in examples]
    admin, updater = [route for group in routes if isinstance(group, list) for route in group
                      if route.get('mode') == 'fastcgi']
    assert f"listen = {admin['socket']}\n" in config and 'listen.mode = 0660' in config
    settings, = [group['fastcgi'] for group in routes if isinstance(group, dict) and 'fastcgi' in group]
    assert settings['read_timeout'] == settings['connect_timeout'] == 600
    assert settings['params']['PHP_VALUE'].splitlines() == ['memory_limit=756M', 'max_execution_time=600']
    assert updater['prefix'] == '/' + updater['index']
    split = updater['fastcgi']['split_path_info']
    assert re.fullmatch(split, '/update/index.php/jobs/42').groups() == ('/update/index.php', '/jobs/42')
    assert updater['fastcgi']['params']['PATH_INFO'] == '$fastcgi_path_info'
    assert '/docs/configuration#magento-fastcgi' in pages[RELEASE_GUIDE].links
    version = re.search(r"version='([^']+)'", get('/install.sh', None).decode()).group(1)
    assert version == '1.1.0'
    assert f'Stable installer · {version}' in pages[RELEASE_GUIDE].body
    assert f'Installer {version}' in pages['/'].body
    assert f'installer ships {version}' in pages['/docs'].body
    assert f'<span>{version}</span>' in pages['/'].body
    assert '/docs/amphp' in pages['/'].links and '/docs/amphp' in pages['/docs/workers'].links
    assert 'Experimental' in pages['/docs/amphp'].body and 'amp-overlap' in pages['/docs/amphp'].ids
    amp = get('/docs/amphp.md', 'text/markdown').decode()
    assert '\n# AMPHP (Experimental)' in amp and '--features amphp' in amp
    assert 'finally' in amp and 'session startup' in amp and 'amphp_concurrency' in config
    toml = tomllib.loads(re.search(r'```toml\n(.*?)\n```', amp, re.S).group(1))
    assert toml['pool']['amphp'] is True and toml['pool']['amphp_concurrency'] == 2
    assert any(hit['url'] == '/docs/amphp' for hit in json.loads(get('/search.json?q=AMPHP', 'application/json')))
    samples = list(csv.DictReader(io.StringIO(get('/assets/rc2-amphp.csv', None).decode())))
    assert len(samples) == 60 and all(r['http_200'] == r['n'] for r in samples)
    for framework in ('symfony', 'laravel'):
        for slots in ('0', '5', '20'):
            group = [float(r['rps']) for r in samples if r['framework'] == framework
                     and r['route'] == 'lookup' and r['workers'] == '4' and r['slots'] == slots]
            assert len(group) == 3 and f'{median(group):,.0f}' in amp
    assert any(hit['url'] == '/docs/storage' for hit in json.loads(get('/search.json?q=LMDB', 'application/json')))
    print(f'{len(pages)} pages, Markdown, site navigation, search and assets passed')


def check_modes():
    path = '/benchmarks/modes'
    page = Page(path)
    md = get(path + '.md', 'text/markdown').decode()
    report = json.loads(get(path + '.json', 'application/json'))
    rows = list(csv.DictReader(io.StringIO(get(path + '.csv', 'text/csv').decode())))
    assert len(rows) == 99 and report['requests'] == sum(int(r['n']) for r in rows)
    assert 'full_page: 0' in md and 'AMPHP is unavailable' in md
    assert set(report['apps']) == {'magento', 'symfony', 'laravel'}
    assert 'Magento · Homepage' in Page(path + '?app[]=other&route[]=missing').body
    samples = {}
    for r in rows:
        key = 'amp' + r['slots'] if r['mode'] == 'amphp' else r['mode']
        sample = (r['app'], r['route'], key, int(r['run']))
        assert sample not in samples and r['workers'] == '4'
        assert int(r['n']) == int(r['http_200']) > 0 and float(r['p95_ms']) > 0
        assert abs(float(r['rps']) - int(r['n']) / float(r['seconds'])) < .02
        samples[sample] = r
    for app, info in report['apps'].items():
        shop = app == 'magento'
        assert info['full_page_cache'] is False
        assert info['amphp_supported_in_fixture'] == (not shop)
        assert info['connections'] == (8 if shop else 96)
        assert set(info['routes']) == ({'home', 'category', 'product'} if shop else {'json', 'lookup'})
        for route, data in info['routes'].items():
            modes = {'request-cycle', 'process', 'zts'}
            assert set(data['results']) == (modes if shop else modes | {'amp1', 'amp5', 'amp20'})
            chart = Page(f'{path}?app={app}&route={route}').body.split('class="mode-plot"')[1].split('</section>')[0]
            assert chart.count('data-mode=') == len(data['results'])
            for key, result in data['results'].items():
                assert [v['run'] for v in result['runs']] == [1, 2, 3]
                for run in result['runs']:
                    row = samples.pop((app, route, key, run['run']))
                    assert int(row['slots']) == result['slots_per_worker']
                    assert int(row['connections']) == info['connections']
                    assert run['requests'] == int(row['n'])
                    for metric in ('seconds', 'rps', 'p95_ms', 'http_200'):
                        assert run[metric] == float(row[metric])
                rate = median(x['rps'] for x in result['runs'])
                assert result['median_rps'] == rate
                assert all(f'{rate:,.2f}' in text for text in (page.body, chart, md))
    assert not samples
    print('All 99 mode samples, medians, route selections and cache labels passed')


def check_data():
    report = json.loads(get('/benchmarks.json', 'application/json'))
    rows = list(csv.DictReader(io.StringIO(get('/benchmarks.csv', 'text/csv').decode())))
    assert len(rows) == 20
    comparison = get('/compare.md', 'text/markdown').decode()
    assert '| Decision | Phrust | FrankenPHP |' in comparison
    assert '1 → 1 → 2' in comparison and 'session_start()' in comparison
    html = get('/compare').decode()
    download = '/assets/phrust-worker-comparison.zip'
    assert download in html and ORIGIN + download in comparison
    with zipfile.ZipFile(io.BytesIO(get(download, 'application/zip'))) as archive:
        assert archive.testzip() is None and 'test.sh' in archive.namelist()
        for server in ('phrust', 'frankenphp'):
            source = archive.read(server + '/index.php').decode().strip()
            assert source in comparison
            assert f'<mark>{server}_handle_request</mark>' in html
    gallery = re.findall(r'<img src="(/assets/gallery/[^"]+\.png)"', html)
    assert len(set(gallery)) == 4
    for path in gallery:
        assert ORIGIN + path in comparison and f'href="{path}"' in html
    home = get('/').decode()
    tables = dict(re.findall(r'<table data-usage="(\w+)">(.*?)</table>', home, re.S))
    units = {'pss_mib': 1, 'cycles_per_request': 0, 'cpu_us': 1}
    assert tables.keys() == units.keys()
    for app, route in report['routes'].items():
        for metric, digits in units.items():
            baseline = route['servers']['FrankenPHP']['median'][metric]
            phrust = route['servers']['Phrust']['median'][metric]
            for value in (baseline, phrust):
                assert f'<td>{value:,.{digits}f}</td>' in tables[metric]
            assert f'<td>{100 * (1 - phrust / baseline):.1f}%</td>' in tables[metric]
        for name, result in route['servers'].items():
            matches = [r for r in rows if r['framework'] == route['framework'] and r['server'] == name]
            assert len(matches) == len(result['runs']) == report['samples']
            value = f"{result['median']['rps']:,.0f} req/s"
            assert value in comparison and value in html, (app, name)
            for row, run in zip(matches, result['runs']):
                assert int(row['cycles']) == run['cycles'] > 0
                assert run['cycles'] / run['requests'] == run['cycles_per_request']
                assert run['pss_mib'] > 0 and run['cpu_us'] > 0
            for key, published in result['median'].items():
                values = [sample[key] for sample in result['runs']]
                assert [float(row[key]) for row in matches] == values
                assert abs(median(values) - published) <= .00051
            page = Page('/benchmarks?framework=' + app + '&metric=p95_ms').body
            assert f'data-framework="{app}"' in page
            assert 'data-unit="p95_ms" hidden' not in page
            assert 'data-chart="' + app + '" hidden' not in page
            assert f"{result['median']['p95_ms']:.3f}" in page
    print('All 20 rounds, exported values and computed medians passed')


def check_gateway():
    path = '/benchmarks/gateway'
    report = json.loads(get(path + '.json', 'application/json'))
    samples = list(csv.DictReader(io.StringIO(get(path + '.csv', 'text/csv').decode())))
    assert len(samples) == len(report['runs']) == 96
    assert sum(int(s['requests']) for s in samples) == report['requests'] == 11889679
    assert report['php_processes'] == 4 and report['version'] == '1.1.0-dev'
    for row, run in zip(samples, report['runs']):
        assert row.keys() == run.keys()
        for key, value in row.items():
            assert (value if key in ('app', 'mode') else float(value)) == run[key]
    pages = [Page(url) for url in ('/benchmarks', RELEASE_GUIDE)]
    assert RELEASE_GUIDE + '#gateway' in pages[0].links and '/benchmarks#gateway' in pages[1].links
    assert all('gateway' in page.ids and path + '.json' in page.links for page in pages)
    assert path + '.csv' in pages[0].links
    assert path + '.json' in json.loads(get('/openapi.json', 'application/vnd.oai.openapi+json'))['paths']
    assert (ORIGIN + path + '.json').encode() in get('/llms.txt', 'text/plain')
    benchmarks, release_guide = (get(url + '.md', 'text/markdown').decode() for url in ('/benchmarks', RELEASE_GUIDE))
    for key, clients, scale, digits in [('rps', 64, 1, 0), ('p50_us', 1, 1000, 1),
                                        ('p95_ms', 64, 1, 3), ('cpu_us', 64, 1, 1)]:
        assert report['median_clients'][key] == clients
        metric = 'p50_ms' if key == 'p50_us' else key
        for mode, label in report['paths'].items():
            cells = [label]
            for app in ('tiny', 'symfony', 'laravel'):
                values = [r[metric] * scale for r in report['runs']
                          if (r['app'], r['mode'], r['clients']) == (app, mode, clients)]
                assert len(values) == 4
                assert median(values) == report['medians'][app][mode][key]
                cells.append(f'{median(values):,.{digits}f}')
            line = '| ' + ' | '.join(cells) + ' |'
            assert line in benchmarks and (key != 'rps' or line in release_guide), line
    for app, label in [('tiny', 'Tiny PHP'), ('symfony', 'Symfony'), ('laravel', 'Laravel')]:
        data = {(r['mode'], r['clients'], r['round']): r for r in report['runs'] if r['app'] == app}
        busy = [(data['gateway4', 64, r], data['fpm', 64, r]) for r in range(1, 5)]
        change = median(100 * (a['rps'] / b['rps'] - 1) for a, b in busy)
        cpu = median(a['cpu_us'] - b['cpu_us'] for a, b in busy)
        delay = median((data['gateway4', 1, r]['p50_ms'] - data['fpm', 1, r]['p50_ms']) * 1000
                       for r in range(1, 5))
        line = f'| {label} | {change:+.1f}% | {delay:g} µs | {cpu:.1f} µs |'
        assert line.replace('-', '−') in release_guide, line
    print('All 96 nginx samples, medians, paired overhead and guide links passed')


def check_soak():
    path = '/benchmarks/soak'
    page = Page(path)
    md = get(path + '.md', 'text/markdown').decode()
    report = json.loads(get(path + '.json', 'application/json'))
    samples = get(path + '.csv', 'text/csv').decode()
    rows = list(csv.DictReader(io.StringIO(samples)))
    archive_path = '/assets/phrust-soak-2026-12-14.zip'
    prefix = 'phrust-soak-2026-12-14/'
    source = Path(__file__).resolve().parents[2] / 'bench/results/2026-12-14-zts-soak.json'
    if source.is_file():
        assert report == json.loads(source.read_text())
    for location in ('/', '/benchmarks', '/testing'):
        assert path in Page(location).links
    for link in (path + '.csv', path + '.json', archive_path):
        assert link in page.links and ORIGIN + link in md
    traces = dict(re.findall(r'<polyline class="(\w+)" points="([^"]+)"', page.body))
    with zipfile.ZipFile(io.BytesIO(get(archive_path, 'application/zip'))) as archive:
        assert archive.testzip() is None
        assert json.loads(archive.read(prefix + 'summary.json')) == report
        assert archive.read(prefix + 'samples.csv').decode().splitlines() == samples.splitlines()
        for mode, limit in [('cycle', 5000), ('steady', 0)]:
            log = [json.loads(line) for line in archive.read(prefix + 'raw/' + mode + '.jsonl').splitlines()]
            final = log.pop()
            run = report[mode]
            assert final == run['final'] and final['passed'] and final['seconds'] == 28800
            assert final['requests_per_child'] == limit and (limit or final['boots'] == 4)
            assert sum(final['clients']) == final['requests'] == run['requests']
            assert not any(run['errors'].values())
            assert run['high_anon_kib'] == max(r['anon_kib'] for r in log)
            warm = next(r for r in log if r['seconds'] >= 60)
            assert run['growth_kib'] == log[-1]['anon_kib'] - warm['anon_kib']
            for value in (final['requests'], final['evictions'], run['growth_kib']):
                assert f'{value:,}' in md and f'{value:,}' in page.body
            points = [tuple(map(float, pair.split(','))) for pair in traces[mode].split()]
            measured = [r for r in rows if int(r['worker_limit']) == limit]
            assert len(log) == len(measured) == len(points) == run['samples']
            for sample, row, point in zip(log, measured, points):
                assert all(float(row[key]) == value for key, value in sample.items())
                assert point == (sample['seconds'], 12288 - sample['anon_kib'])
    total = sum(run['requests'] for run in report.values())
    for location in ('/', '/benchmarks', path):
        assert f'{total:,}' in Page(location).body
    print(f'{total:,} soak requests and {len(rows):,} graph samples match raw logs and exports')


def check_emcube():
    path = '/benchmarks/emcube'
    page = Page(path)
    md = get(path + '.md', 'text/markdown').decode()
    report = json.loads(get(path + '.json', 'application/json'))
    samples = list(csv.DictReader(io.StringIO(get(path + '.csv', 'text/csv').decode())))
    for location in ('/', '/benchmarks', '/testing', '/benchmarks/soak'):
        assert path in Page(location).links
    for ext in ('.csv', '.json'):
        assert path + ext in page.links and ORIGIN + path + ext in md
    soak, browser = report['soak'], report['chromium']
    assert soak['status'] == 'passed' and not soak['idle_timer_patch']
    assert browser['passed'] and browser['clean_exit'] and browser['idle_timer_patch']
    assert len(samples) == 4 * soak['sample_count'] == 5760
    assert sum(soak['statuses'].values()) == sum(soak['pools'].values()) == soak['requests']
    assert soak['pages']['missing'] == soak['statuses']['404']
    assert soak['pages']['add'] == soak['statuses']['302']
    views = sum(r['filled'] + r['empty'] for r in browser['checks'].values())
    assert views == sum(r['badges'] for r in browser['checks'].values()) == 738
    for text in [f"{soak['requests']:,}", f"{views} cart views", 'A full day with the timer fix remains unverified']:
        assert text in page.body and text in md
    for scope, total in soak['pools'].items():
        rows = [r for r in samples if r['scope'] == scope]
        assert len(rows) == 1440 and int(rows[-1]['scope_requests']) == total
        assert int(rows[-1]['requests']) == soak['requests'] and int(rows[-1]['guest_adds']) == soak['pages']['add']
        if scope in ('zts', 'pool'):
            assert all(row['ready'] == 'True' for row in rows) and not soak['samples_not_ready']
            assert int(rows[-1]['recycles']) == soak['counters'][scope + '_recycle']
            assert max(int(row['anon_kib']) for row in rows) == soak[scope]['peak_anon_kib']
            p95 = [int(row['interval_p95_ms']) for row in rows]
            assert all(p95[i] > p95[i+1] for i in range(0, 1440, 10))
            assert f'{median(p95[::10]):.0f} ms' in md
    for metric, hours in [('anon', 24), ('p95', 1), ('recycles', 6)]:
        body = Page(f'{path}?measure={metric}&hours={hours}').body
        top = float(re.search(r'data-top="([^"]+)"', body)[1])
        lines = dict(re.findall(r'<polyline class="(\w+)" points="([^"]+)"', body))
        assert set(lines) == {'zts', 'pool'}
        for mode, line in lines.items():
            rows = [r for r in samples if r['scope'] == mode][-hours*60:]
            for i, (row, point) in enumerate(zip(rows, line.split(), strict=True)):
                minute, y = map(float, point.split(','))
                assert minute == 1440 - hours*60 + i + 1
                expected = {'anon': int(row['anon_kib'])/1024, 'p95': int(row['interval_p95_ms']),
                            'recycles': int(row['recycles'])}[metric]
                assert abs(top - y - expected) < .00501
    print('24-hour emCube timeline, load bursts and separate Chromium results match the exports')


def check_activity():
    data = json.loads(get('/activity.json', 'application/json'))
    assert '/activity' in Page('/').links and '/activity' in Page('/compare').links
    page = Page('/activity')
    assert '/activity.json' in page.links
    assert f'<time datetime="{data["as_of"]}">' in page.body
    assert data['as_of'].encode() in get('/activity.md', 'text/markdown')
    assert page.body == Page('/activity?view[]=x&range=invalid&measure=foo').body
    projects = data['projects']
    assert [p['repo'] for p in projects.values()] == ['jakwinkler/phrust', 'php/frankenphp']
    first = data['from'][:10]
    last = data['as_of'][:10]
    shared = max(first, *(project['first_commit'] for project in projects.values()))
    for window, start in [('2y', first), ('shared', shared)]:
        for metric in ['commits', 'days', 'merged', 'releases']:
            page = Page('/activity?range=' + window + '&measure=' + metric)
            rows = re.findall(r'<tr><th scope="row">([0-9-]+)</th>(.*?)</tr>', page.body, re.S)
            if window == '2y':
                assert len(rows) == 25
            assert rows[0][0] == last[:7] and rows[-1][0] == start[:7]
            for i, project in enumerate(projects.values()):
                series = project['daily']['commits' if metric == 'days' else metric]
                assert all(first <= date <= last and n > 0 for date, n in series.items())
                for month, cells in rows:
                    value = re.findall(r'<td>(.*?)</td>', cells)[i]
                    counts = [n for day, n in series.items() if day.startswith(month) and day >= start]
                    if month < project['first_commit'][:7]:
                        assert value == '—' and not counts
                    else:
                        assert int(value) == (len(counts) if metric == 'days' else sum(counts))
    print('GitHub monthly values, shared history and pre-project gaps match daily JSON')


def check_reuse():
    def request(i):
        if i % 4 == 0:
            return get('/missing', status=404)
        if i % 4 == 1:
            return get('/', 'text/markdown', accept='text/markdown')
        if i % 4 == 2:
            return get('/benchmarks.json', 'application/json')
        return get('/')
    expected = [request(i) for i in range(4)]
    with ThreadPoolExecutor(max_workers=8) as clients:
        for index, result in enumerate(clients.map(request, range(256))):
            assert result == expected[index % 4], index
    print('256 mixed responses across concurrent clients passed')


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Run without -O so assertions are active')
    check_pages()
    check_agents(BASE, through_proxy=not BASE.startswith('http://127.0.0.1:'))
    check_data()
    check_gateway()
    check_modes()
    check_soak()
    check_emcube()
    check_activity()
    check_reuse()
