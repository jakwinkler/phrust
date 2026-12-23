# phrust.dev

A server-rendered PHP site for developers and coding agents. The website has
no runtime dependencies beyond Phrust and its PHP library. No Composer, Node
build or database is required. The public directory contains the front
controller and static assets. Keep the rest of the folder outside the web root.

## Preview with Docker

From the repository root on Linux, run

```bash
./website/serve.sh
```

Open [the local preview](http://127.0.0.1:8197). The script uses the repository
development image and release binary, building them when missing. During
serving it mounts the binary and the site read-only. Stop with Ctrl+C.
Use a different port or try an in-process build with

```bash
PORT=8198 ZTS=1 ./website/serve.sh
```

Use `REBUILD=1` after changing the Rust server. To reload PHP changes, restart
the preview. Each resident worker loads the routing functions, content and
benchmark data once.

## Run with an installed Phrust binary

From this directory, run the bundled release or a source build with its matching libphp.

```bash
phrust serve --config phrust.toml
```

The example binds to `127.0.0.1:8080` and uses four worker processes.
Add `--listen 127.0.0.1:8197` to match the Docker preview port, or
`--in-process` with a ZTS binary to use PHP threads. For a request-cycle
preview without the worker config, use

```bash
phrust serve --docroot public --listen 127.0.0.1:8197
```

For hosting, place a TLS reverse proxy in front of the private Phrust
listener. Set the working directory to this folder before launching.
Serve the site at the root of `https://phrust.dev`. The `ORIGIN` constant in
`src/ui.php` supplies the canonical URLs, sitemap and agent prompts.
[Browsers require HTTPS for .dev](https://www.registry.google/domains/dev/).

## Deployment and downloads

Build from the committed revision with PHP CLI and Git. The script generates
`data/sitemap.xml` from the same route list used by the PHP application.

```sh
mkdir -p target
bash website/deploy/package-site.sh HEAD > target/site.tar.gz
```

Extract the archive into a fresh directory under `/srv/phrust.dev/builds`.
Place the verified binary at `bin/phrust`. Validate `deploy/Caddyfile` with
`caddy validate --config deploy/Caddyfile --adapter caddyfile`. Install it
as `/etc/caddy/Caddyfile` and reload Caddy when the rules change. Point
`/srv/phrust.dev/current` at that directory and restart `phrust-site`. The
service uses two process workers and a private readiness listener. Check
`curl -fsS http://127.0.0.1:9090/ready` on the host and verify the HTTPS site.
For a new host or changed units, follow the [daily activity setup](#github-activity).
For rollback, restore the previous symlink and restart the service.

Build downloadable binaries away from the web server. From the repository
root, run `website/deploy/build-release.sh` with Docker, the pinned Rust
toolchain and Python 3.11+. The builder verifies the PHP source digest and
links PHP into Phrust. The package includes licenses and third-party notices.
Run `bash tests/ci/verify-package.sh` before publishing. See the
[CI instructions](../docs/development.md#github-actions-and-release-checks)
for the isolated installer, rollback, browser and soak tests.
Publish the version directory from `target/website-release/` under
`/srv/phrust.dev/downloads/` before updating the version, binary hash suffix and pinned archive digest in
`public/install.sh`. Keep published archives immutable. Check the CLI and
extension versions in a clean Linux environment with no PHP installed.

## Explainer videos

The homepage overview, [worker isolation demo](https://phrust.dev/docs/workers#process-isolation)
and [1.1.0 single-use demo](https://phrust.dev/docs/1.1.0#single-use-video)
use the original portrait H.264/AAC MP4s. The players request video only on
play. Local previews also stream the MP4s from phrust.dev. Caddy serves byte
ranges directly from `/srv/phrust.dev/downloads/videos/` via `/releases/videos/`.
Keep those files across site deployments. For a replacement, append the first
12 hex digits of its SHA-256 digest to the new filename, publish it there
and update `VIDEOS` in `src/ui.php`. Published URLs are cached for a year.

The website package includes PNG posters in `public/assets/videos/` and
English WebVTT tracks in `data/videos/`. The routes in `src/site.php`
serve the captions as `text/vtt`. Update the expected durations and cue counts
in the tests when replacing a video. With Playwright and Google Chrome
installed, run the online playback check against either the preview or the
live site.

```sh
node website/tests/videos.cjs http://127.0.0.1:8197
node website/tests/videos.cjs https://phrust.dev
```

## Content

- `src/site.php` routes requests. `public/index.php` and `worker.php` share
  the same response function.
- `data/guides.php` supplies the articles, including `data/configuration.php`.
  A section starts with a heading
  followed by paragraphs, language/code pairs, `['Link', URL, label]`,
  `['Video', key, description]` or `['Table', rows]` blocks.
  The first table row contains headings. Inline backticks indicate code.
  Add the URL to `GUIDE_GROUPS` in `src/guides.php`.
  The same source generates the HTML, Markdown, full context, search index
  and sitemap.
- `src/syntax.php` highlights authored examples on the server. Use the labels
  `PHP`, `Shell`, `TOML`, `INI`, `nginx`, `Apache`, `YAML` or `Python`.
  Prompts and unknown languages stay plain. Keep source text in the guide
  so Markdown, downloads and clipboard contents match. Each worker caches
  the rendered examples, so only pass fixed site content to `snippet()`.
- The **1.1.0 Stable** header link opens `/docs/1.1.0`.
  `data/preview.php` supplies both the request picker and its Markdown table
  at `/docs/1.1.0.md`. The picker works without JavaScript and sends no
  requests. Keep its illustrative 20/4/8 split in sync with the
  [mixed pool example](../docs/1.1.0.md#mixed-configuration). The
  [checkout RAM test](../docs/1.1.0-benchmarks.md#how-much-ram-did-1024-checkout-processes-use)
  uses a separate 32/32 split. Keep the original build numbers on historical
  measurements, even when updating the stable installer.
- The [nginx comparison](../docs/gateway-benchmark.md) appears in
  `/docs/1.1.0#gateway` and `/benchmarks#gateway`. Both read the same 96
  samples from `data/gateway.csv`. The median latency uses one client.
  Throughput, p95 and CPU use 64. To regenerate this file from the
  archive and verify the book and chart, run from the repository root

  ```sh
  python3 -B bench/gateway_report.py bench/results/2026-12-22-gateway.json \
    --site-csv website/data/gateway.csv
  python3 -B tests/gateway_results.py
  ```

- `data/amphp.php` supplies the experimental AMPHP guide. Its PHP and TOML
  samples match `experiments/rc2/async/quote.php` and `quote.toml`. Run
  `php website/export-amphp.php > docs/amphp.md` at the repository root
  to refresh the book, then run the site checks and `check_quote.py`.
  The installer and guide share the release version in `src/ui.php`.
  The guide links to `public/assets/rc2-amphp.csv`,
  a standalone copy of `bench/results/2026-12-16-rc2-multi.csv`.
- `data/modes.csv` is the published copy of
  `bench/results/2026-12-16-rc2-modes.csv`. The [benchmark README](../experiments/rc2/async/README.md)
  documents the two fixtures. `src/modes.php` groups the raw rates by route,
  mode and slots. `data/modes.php` uses those medians for the article.
  Run `php -r 'require "website/src/site.php"; echo markdown(guides()["/benchmarks/modes"]);' > docs/rc2-modes.md`
  from the repository root to regenerate the book chapter.
- `data/compare.php` and `data/about.php` provide the comparison and author
  pages. The comparison reads medians from the benchmark report and cites
  the FrankenPHP version used for each observation. The crash diagram
  illustrates a process failure with CSS. Toggling it sends no requests.
  The author photo is a local copy of
  [Jakub Winkler’s GitHub avatar](https://github.com/jakwinkler).
- `data/worker-comparison/` contains the two PHP examples displayed at
  `/compare#worker-code`. Both HTML and Markdown read these files as text.
  Run `bash test.sh` in that directory with Phrust ZTS and FrankenPHP on
  your PATH. After changing any of the example files, rebuild the download
  from the same directory with
  `zip -X ../../public/assets/phrust-worker-comparison.zip README.md test.sh phrust/index.php frankenphp/index.php`.
  The gallery at `/compare#gallery` serves four PNGs from `public/assets/gallery/`.
- `data/benchmarks.json` contains 20 measured runs of the
  [RC1 worker benchmark](../docs/benchmarks.md#2026-12-13-rc1-worker-performance).
  Each run includes total hardware cycles, cycles per successful request,
  CPU time per request and server PSS. Compute medians across the five
  samples to three decimal places. The smoke test checks exports and medians.
- `data/soak.php` describes the [eight-hour RC1 soak](../docs/benchmark-history.md#2026-12-14-zts-worker-and-memory-cache-soak).
  The website ships independently of the rest of the checkout. Its
  `data/soak.json` mirrors the [archived summary](../bench/results/2026-12-14-zts-soak.json).
  The graph reads elapsed seconds and anonymous PSS from `data/soak.csv`
  once per PHP worker. The original measurements, script, checksums and
  offline report are in `public/assets/phrust-soak-2026-12-14.zip`.
  Extract the ZIP and run `python3 analyse.py --final` in the extracted
  folder to regenerate the summary and samples. The smoke test compares
  the graph and both exports with the archived logs.
- `data/emcube.json` contains two separate results. The `soak` object records
  24 hours on the original revision. The `chromium` object records the
  shorter three-host guest cart test on the patched build. Preserve the
  `idle_timer_patch` flag on each result. The public exports include only
  aggregate measurements. Keep the store, backups and private verification
  bundle outside the website.
- `data/emcube.csv` contains one row per minute for each of the two storefronts
  and two APIs. The application reads the CSV once per worker on the first
  visit to `/benchmarks/emcube`. Add `?measure=p95&hours=1#trace` to see the last
  six bursts. The server renders every point. JavaScript adds a range slider
  and a readout for the traffic phase. Rate uses the change in each storefront
  counter divided by actual elapsed seconds. Memory, descriptors and worker
  recycles cover a full process tree, including API workers on the process server.
- `views/` contains page templates. The small browser script adds panel
  switching, a search dialog, copy buttons and a persistent theme. All pages,
  filters and search results are accessible through regular links and forms.
- `public/assets/` includes original pixel artwork, locally hosted Geist
  and Geist Mono with OFL license files, and GitHub, Symfony and Laravel
  marks from [Simple Icons](https://simpleicons.org/). The respective
  projects own their trademarks.

## Machine-readable routes

| URL | Response |
|---|---|
| `/llms.txt` | Index of guides and data |
| `/llms-full.txt` | Complete website guides and benchmark summary |
| `/docs.md`, `/docs/workers.md`, `/testing.md`, `/agents.md` | Individual guides |
| `/docs/1.1.0.md` | Stable release guide with per-route isolation, PHP-FPM configuration and deployment checks |
| `/docs/amphp.md` | Experimental AMPHP scheduler, executable example, cleanup and measurements |
| `/benchmarks.md` | Methods and medians for the 1.1.0-dev nginx study and the RC1 comparison with FrankenPHP |
| `/benchmarks/gateway.json`, `/benchmarks/gateway.csv` | All 96 nginx samples with PHP-FPM, FastCGI forwarding and resident workers. JSON also includes medians |
| `/benchmarks/modes.md` | RC2 request-cycle, process workers, in-process workers and experimental AMPHP |
| `/benchmarks/modes.json`, `/benchmarks/modes.csv` | Per-route medians and 99 samples for Magento, Symfony and Laravel |
| `/benchmarks/emcube.md` | 24-hour Magento soak and separate guest cart checks |
| `/benchmarks/emcube.json`, `/benchmarks/emcube.csv` | Both test summaries and 5,760 workload samples from the soak |
| `/benchmarks/soak.md` | Eight-hour worker and cache test, limits and reproduction steps |
| `/benchmarks/soak.json`, `/benchmarks/soak.csv` | Per-run summaries and 1,917 samples from both servers |
| `/compare.md` | Process models, PHP sessions, example worker and throughput |
| `/activity.md`, `/activity.json` | GitHub comparison method and dated snapshot |
| `/about.md` | Author, project history and links |
| `/benchmarks.json`, `/benchmarks.csv` | The 20 RC1 worker runs against FrankenPHP |
| `/search.json?q=workers` | Search results |
| `/index.md` | Homepage, installation and measurements |
| `/.well-known/search?q=workers` | Keyword search with Markdown links, also accepts QUERY with plain text or JSON |
| `/.well-known/api-catalog`, `/openapi.json`, `/api/status` | API linkset, OpenAPI description and documentation status |
| `/.well-known/ai-catalog.json`, `/.well-known/poppy.json` | Public capability catalog and signed-out discovery |
| `/.well-known/agent-skills/index.json` | Phrust setup skill, download path and SHA-256 |
| `/.well-known/mcp/server-card.json`, `/mcp/server-card` | MCP metadata for the read-only `/mcp` endpoint |
| `/sitemap.xml`, `/robots.txt` | Site discovery |

Phrust hides dotfiles. The Caddy configuration maps a short list of
`/.well-known/` paths to `/discovery/` routes before proxying. Direct
development servers use those internal paths. Run `python3 -B website/tests/agents.py https://phrust.dev`
to exercise the public URLs after deployment. A checkout without the generated
sitemap renders it from the route list on demand.

The homepage, guides and benchmarks honor `Accept: text/markdown`.
The YAML search metadata matches the HTML head. `X-Markdown-Tokens` is a
four-bytes-per-token estimate. Skill downloads have their own front matter.
The MCP tools accept only a search query or an existing public page path.
They have no user accounts, write operations, or external fetches.
WebMCP is a progressive enhancement for browsers that support tool registration.

```bash
curl -fsS -H 'Accept: text/markdown' http://127.0.0.1:8197/docs/workers
```

## Verification

After publishing an installer, test the actual download, a second install,
project initialization and all three supported request-cycle and worker
configurations in clean, memory-limited containers. These commands exercise
both root and regular users. Run them on a Linux x86-64 Docker host.

```bash
bash website/tests/install.sh
BASE=ubuntu:22.04 bash website/tests/install.sh
```

Run the following from the repository root against a running preview.
The smoke test needs Python 3.11+ and uses only the standard library. It
checks local links, assets, exports, benchmark medians and mixed responses
across concurrent clients.

```bash
python3 website/tests/smoke.py http://127.0.0.1:8197
```

The optional Chromium tests use Playwright. Install it in a temporary
directory to keep the runtime dependency-free.

```bash
tools=$(mktemp -d)
npm install --prefix "$tools" playwright
"$tools/node_modules/.bin/playwright" install chromium
NODE_PATH="$tools/node_modules" node website/tests/browser.cjs http://127.0.0.1:8197
```

The browser tests cover framework and latency filters, history, keyboard
search, copy actions, dark mode, mobile navigation and disabled JavaScript.

## GitHub activity

Open [Activity](http://127.0.0.1:8197/activity) for the two-year comparison.
The default view covers 24 complete UTC months plus the month in progress.
Use `/activity?view=both&range=shared&measure=commits` to start at the later
first commit within that window. Choose `phrust`, `frankenphp` or `both`
for the view, `shared`, `3m`, `6m`, `1y` or `2y` for the range and `commits`,
`days`, `merged` or `releases` for the measure. Links and the monthly table
work without JavaScript. The chart supports touch and keyboard inspection.

The production server refreshes both projects daily at **04:15 Europe/Warsaw**.
The systemd timer follows daylight saving changes and catches up after downtime.
It runs independently of deployments. The page, homepage, search, agent guides,
`/activity.md` and `/activity.json` all use the same snapshot. Its timestamp is UTC.

On the host, after setting up the current release and its binary, run these
commands as root. The collector requires Python 3.11+ and the standard library.

```sh
cd /srv/phrust.dev/current
echo 'u phrust-activity - "Phrust activity collector"' | systemd-sysusers -
install -m 0644 deploy/phrust-site.service deploy/phrust-activity.service \
    deploy/phrust-activity.timer /etc/systemd/system/
systemctl daemon-reload
systemctl restart phrust-site.service
systemctl enable --now phrust-activity.timer
systemctl start phrust-activity.service
systemctl list-timers --all phrust-activity.timer
journalctl -u phrust-activity.service -n 20 --no-pager
```

The collector runs as a dedicated system user. It publishes to
`/var/lib/phrust-activity/activity.json` using an atomic rename after both
repositories finish. The site reads that file via `PHRUST_ACTIVITY_FILE`.
Workers detect a replacement on the next request and refresh their cached
guides and search index. No daily restart or visitor-triggered API call is
needed. Each build also includes `data/activity.json` for offline use and
first startup.

If GitHub is unavailable or the quota runs out, the last good file remains
in place. Systemd retries after 70 minutes, with up to three starts in six
hours. Check the journal and the `as_of` field at `/activity.json` if the date
falls behind. To retry manually, run `systemctl start phrust-activity.service`.

To update the bundled fallback from a local checkout, run

```bash
env -u PHRUST_ACTIVITY_FILE python3 -B website/tools/refresh-activity.py
```

The collector reads both public repositories using the unauthenticated GitHub
REST API. It pins the default branch revision while paging commits. The
[issues feed](https://docs.github.com/en/rest/issues/issues#list-repository-issues)
also includes pull requests. Merges use the PR merge time across branches,
releases use the publication time and
active days count distinct UTC commit dates. Each daily map omits zeroes.
Months before the first commit are unavailable. Stars, forks, issues, open PRs
and language bytes are point-in-time values. GitHub releases may differ from
versions distributed through this website.

Run `python3 -B website/tests/refresh-activity.py` and
`php website/tests/activity-refresh.php` for offline collector and warm-worker
regressions. Restart the local preview after changing the bundled fallback.
