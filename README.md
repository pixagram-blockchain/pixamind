# Pixamind

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**The social indexing and query engine of the Pixa blockchain.**

Pixamind interprets the social operations of the Pixa chain — posts and artworks,
votes, follows, reblogs, communities (`portal-…`), payouts, promotions — and serves
them to Pixagram and other applications through a JSON-RPC API. It is a fork of
[Hivemind](https://github.com/openhive-network/hivemind) 1.28.8 and runs on
[PAF](https://github.com/pixagram-blockchain/paf), Pixagram's Hive Application Framework (HAF). It
stays compatible with Hivemind's API: existing clients work unchanged.

The chain is the source of truth. Everything Pixamind stores is derived from blocks and
can be rebuilt from them.

## What Pixamind adds to Hivemind

| | |
|---|---|
| **Promoted posts** | Burn PXS to `@null` with the post's address as memo (`/category/@author/permlink`, or Steem's `@author/permlink`) and the post climbs the promoted feed (`bridge.get_ranked_posts` sort `promoted`). Upstream had removed it. [→](docs/pixamind/PROMOTED_POSTS.md) |
| **Event outbox** | A cursor-paged, fork-safe stream of social events (`pixamind_api.get_events`) for Pixagram Search, the Control Tower and other services. [→](docs/pixamind/EVENTS.md) |
| **Artwork metadata** | Format, pixel size, animation, licence and AI disclosure of each post, read from chain data (`pixamind_content.get_content_metadata`). [→](docs/pixamind/API.md#pixamind_content) |
| **Shared feeds cache** | The feeds every visitor gets alike (trending, hot, new, promoted first pages) are computed once per block and answered from a table, byte-identical, never older than the block the API is at. [→](docs/pixamind/FEED-CACHE.md) |
| **Post and comment history** | Every version of every post and comment (creation and each edit, diff patches applied like hivemind), with what changed: `pixamind_content.get_post_history`. [→](docs/pixamind/POST-HISTORY.md) |
| **Native NFTs** | The chain's NFT operations, indexed for a marketplace: each NFT with its terms, copies, offers and sales (`pixamind_nft`), `nft_minted` on every post, an account's NFT history, and notifications of sales, royalties and gifts. [→](docs/pixamind/NFT.md) |
| **Restricted accounts** | Which accounts the witnesses restrict (chain hardfork 32) and since when: `pixamind_api.get_account_restrictions` and `list_restrictions`. [→](docs/pixamind/RESTRICTIONS.md) |
| **Money trace** | `pixamind trace` lists every account that received PIXA or PXS from a given one, directly or through others, for the witnesses to check. [→](docs/pixamind/TRACE.md) |
| **No JIT in API calls** | Every API function runs with `jit = off`, whatever the database settings: no LLVM compilation on feed queries. [→](docs/pixamind/OPERATIONS.md#jit) |
| **Engine health** | Lag, throughput, block-to-API latency, per-phase timings: `pixamind_api.get_metrics` and Prometheus. [→](docs/pixamind/OPERATIONS.md) |
| **Integrity and differential testing** | Projection fingerprints to prove two databases agree; API diff and benchmark tools; a SQL test harness that runs the real indexer without a PAF node. [→](docs/pixamind/TESTING.md) |
| **Pixa fixes** | Vote rshares of the chain's first month no longer ×10⁶, `PXS` instead of `HBD` in amounts, communities from block 1. [→](docs/pixamind/ARCHITECTURE.md#3-findings-specific-to-pixa) |

## How it works

```
hived (Pixa) ─► PAF (PostgreSQL) ─► pixamind sync ─► hivemind_app.* + pixamind.*
                                                          │
                     clients ─► nginx ─► PostgREST ─► hivemind_endpoints.home (JSON-RPC)
                     clients ─► pixamind-api (Rust) ─┘   (in place of nginx + PostgREST)
```

* **Indexer** (`pixamind sync`): pulls block ranges from PAF and processes them with
  set-based SQL — large batches while catching up, one block at a time at the head. After
  each batch, Pixamind's own phase indexes promotions, writes the event outbox and
  records telemetry; it can never stop the core indexer. After each live block it
  recomputes the shared feeds once for the API.
* **API server** (`server`): PostgREST runs PL/pgSQL functions; there is no Python in the
  request path. `pixamind-api`, a single Rust binary, can replace PostgREST and the nginx
  rewriter: same functions, same answers byte for byte
  ([docs/pixamind/API-SERVER.md](docs/pixamind/API-SERVER.md)).

Details: [docs/pixamind/ARCHITECTURE.md](docs/pixamind/ARCHITECTURE.md).

## Running it

Pixamind runs inside the database of [PAF](https://github.com/pixagram-blockchain/paf), Pixagram's
HAF: the Pixa node with the SQL serializer and PostgreSQL. Its image is `pixarex/paf` from 1.32.1 on, the version
with the node of hardfork 32; 1.31.1 was published under the earlier name, as `pixarex/haf`.
Two applications go in beside Pixamind, both carried here as submodules:
[reputation_tracker](https://github.com/openhive-network/reputation_tracker), which the indexer
reads, and [PAFAH](https://github.com/pixagram-blockchain/pafah), Pixagram's HAfAH. The order is
PAF → reputation_tracker → PAFAH → Pixamind; `setup --with-apps` installs the last three, and
[pixa-node-api](https://github.com/pixagram-blockchain/pixa-node-api) runs the whole stack that way.

The names inside the database are the ones they have on Hive: the database `haf_block_log`, the
role `haf_admin`, the schemas `hive`, `hafd`, `hivemind_app` and `hafah_backend`. In the commands
below, `paf` is the name of the Docker network and of PAF's container.

```bash
# install (once per upgrade; needs PAF's admin role, haf_admin)
docker run --rm --network=paf pixarex/pixamind:<tag> setup \
  --database-admin-url=postgresql://haf_admin@paf:5432/haf_block_log

# indexer
docker run -d --network=paf --name=pixamind pixarex/pixamind:<tag> sync \
  --database-url=postgresql://hivemind@paf:5432/haf_block_log --prometheus-port 11011

# API (PostgREST) and the JSON-RPC rewriter
docker run -d --network=paf --name=pixamind-server pixarex/pixamind:<tag> server \
  --database-url=postgresql://hivemind@paf:5432/haf_block_log
docker run -d --network=paf -p 8080:80 --name=pixamind-rewriter <rewriter image>

# or, in place of the two containers above, the Rust API server
docker build -f Dockerfile.api -t pixarex/pixamind-api:local .
docker run -d --network=paf -p 8080:8080 --name=pixamind-api pixarex/pixamind-api:local \
  --database-url=postgresql://hivemind@paf:5432/haf_block_log

curl -s localhost:8080 -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"pixamind_api.get_info"}'
```

Build the images from this repository (`git clone --recurse-submodules`):

```bash
docker build -t pixarex/pixamind:local .
docker build -t pixarex/pixamind-rewriter:local -f Dockerfile.rewriter .
```

Coming from `pixagram-blockchain/hivemind`? Read [MIGRATION.md](docs/pixamind/MIGRATION.md)
first: names, defaults, and why a resync is recommended.

### Configuration

| Option | Environment | Default | |
|---|---|---|---|
| `--database-url` | `DATABASE_URL` | | PAF's database |
| `--pixamind-promotions` | `PIXAMIND_PROMOTIONS` | `true` | promoted feed |
| `--pixamind-nfts` | `PIXAMIND_NFTS` | `true` | native NFTs and their notifications |
| `--pixamind-restrictions` | `PIXAMIND_RESTRICTIONS` | `true` | accounts the witnesses restrict |
| `--pixamind-events` | `PIXAMIND_EVENTS` | `false` | event outbox |
| `--pixamind-events-retention-days` | `PIXAMIND_EVENTS_RETENTION_DAYS` | `30` | |
| `--pixamind-telemetry` | `PIXAMIND_TELEMETRY` | `true` | |
| `--pixamind-feed-cache` | `PIXAMIND_FEED_CACHE` | `true` | shared feeds cache |
| `--pixamind-post-history` | `PIXAMIND_POST_HISTORY` | `true` | every version of posts and comments |
| `--prometheus-port` | `PROMETHEUS_PORT` | | metrics endpoint |
| `--community-start-block` | `COMMUNITY_START_BLOCK` | `1` | |
| | `PIXAMIND_CHAIN` | `pixa` | `hive` reproduces Hivemind on Hive data |
| | `PIXAMIND_HIVE_SYMBOL` / `PIXAMIND_HBD_SYMBOL` | `PIXA` / `PXS` | `HIVEMIND_*` names still accepted |

`pixamind sync --help` lists every option.

## API

All of Hivemind's namespaces — `bridge`, `condenser_api`, `follow_api`, `tags_api`,
`database_api`, `hive`, `search-api` — plus `pixamind_api`, `pixamind_content`,
`pixamind_graph` and `pixamind_feed`. Reference and examples:
[docs/pixamind/API.md](docs/pixamind/API.md).

## Operator tools

```
pixamind info         node, lag, throughput and latency of a running node
pixamind integrity    projection fingerprints; compare two databases row by row
pixamind events       backfill the event outbox for a block range, or tail it
pixamind corpus       request corpus from the API test suite or sampled from a node
pixamind apidiff      replay a corpus against two nodes and report differences
pixamind bench        latency percentiles and throughput for a corpus
pixamind trace        accounts that received an account's PIXA or PXS, directly or through others
pixamind sync-report  where indexing time goes, from an indexer log
```

## Development

```bash
python3 -m venv venv && . venv/bin/activate
pip install -e '.[dev]'
export PIXAMIND_TEST_ADMIN_DSN=postgresql://postgres:postgres@localhost:5432/postgres
cargo build -p pixamind-api              # the API server; its tests below use the binary
pytest tests/utils tests/pixamind        # unit, SQL harness, end-to-end sync, API server
ruff check pixamind tests/pixamind && ruff format pixamind tests/pixamind
cargo fmt --check && cargo clippy --all-targets -- -D warnings && cargo test
```

The SQL tests need only a PostgreSQL server: they install the production SQL over a
small stand-in for PAF and drive the real block processor over synthetic Pixa blocks.

Code layout: `hive/` is the inherited engine, kept close to upstream so Hivemind
releases can still be merged; `pixamind/` holds everything Pixamind adds, with its SQL in
`pixamind/sql/`; `crates/` holds the Rust code. The inherited API test suite (tavern) and its HAF-based CI are described
in the [upstream README](docs/hivemind/README.md).

## Documentation

* [Architecture](docs/pixamind/ARCHITECTURE.md) — the system as built, findings, guarantees
* [Roadmap](docs/pixamind/ROADMAP.md) — the modernization plan against the code
* [Migration](docs/pixamind/MIGRATION.md) — from `pixagram-blockchain/hivemind`
* [API](docs/pixamind/API.md) · [Events](docs/pixamind/EVENTS.md) · [Promoted posts](docs/pixamind/PROMOTED_POSTS.md) · [Shared feeds cache](docs/pixamind/FEED-CACHE.md) · [Post history](docs/pixamind/POST-HISTORY.md) · [NFTs](docs/pixamind/NFT.md) · [Restricted accounts](docs/pixamind/RESTRICTIONS.md) · [Money trace](docs/pixamind/TRACE.md)
* [API server in Rust](docs/pixamind/API-SERVER.md) — `pixamind-api`, in place of PostgREST and nginx
* [Operations](docs/pixamind/OPERATIONS.md) · [Testing and benchmarks](docs/pixamind/TESTING.md)
* Upstream: [Hivemind README](docs/hivemind/README.md), [communities](docs/communities.md), [follows](docs/follows.md)

## License

MIT, like Hivemind. See [LICENSE](LICENSE).
