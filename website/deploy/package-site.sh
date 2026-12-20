#!/usr/bin/env bash
# Build from a committed revision, leaving local changes and the live site alone.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
revision=$(git rev-parse --verify "${1:-HEAD}^{commit}")
staging=$(mktemp -d)
trap 'rm -rf -- "$staging"' EXIT
site=(public src data views worker.php phrust.toml deploy/Caddyfile)
# Older revisions used for rollbacks predate the external activity snapshot.
if git cat-file -e "$revision:website/deploy/phrust-activity.timer" 2>/dev/null; then
    site+=(tools/refresh-activity.py deploy/phrust-site.service
        deploy/phrust-activity.service deploy/phrust-activity.timer)
fi
git archive "$revision:website" "${site[@]}" tools/generate-sitemap.php | tar -xf - -C "$staging"
cd "$staging"
php tools/generate-sitemap.php >&2
tar -czf - "${site[@]}"
