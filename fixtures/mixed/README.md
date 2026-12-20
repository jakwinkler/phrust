# Same URL, different PHP processes

The [Phrust 1.1.0 preview configuration](phrust.toml) keeps one worker
for catalog reads. Its `methods = ["GET", "HEAD"]` rule sends a catalog
POST to the single-use default. A separate single-use pool handles checkout
even for GET requests.

Run this from the repository root. The demo needs no database.

```sh
docker compose run --rm --no-deps dev bash -ec '
  cargo build --locked --release -p phrust
  target/release/phrust serve --config fixtures/mixed/phrust.toml &
  server=$!
  trap "kill -TERM $server && wait $server" EXIT
  curl --retry 5 --retry-connrefused --retry-delay 1 -fsS http://127.0.0.1:9080/ready
  url=http://127.0.0.1:8080/catalog/shoes
  curl -fsS "$url" \
    --next -fsS -d qty=1 "$url" \
    --next -fsS -d qty=2 "$url" \
    --next -fsS "$url"
'
```

One curl invocation lets the four requests reuse the connection. Each
`-d` sends a POST. Compare the process IDs and boot identifiers in this
sample run.

```text
who=worker pid=16 boot=f894acf5 uri=/catalog/shoes
who=front-controller pid=13
who=front-controller pid=22
who=worker pid=16 boot=f894acf5 uri=/catalog/shoes
```

The two GETs share a worker and boot ID. Each POST runs the front
controller in a fresh child. The fixture prints process IDs for local
testing only. See [HTTP method isolation](https://phrust.dev/docs/1.1.0#http-methods)
for the routing rules.
