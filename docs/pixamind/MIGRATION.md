# From pixagram-blockchain/hivemind to Pixamind

Pixamind is a drop-in replacement for the Pixa Hivemind deployment: same database
schemas, roles, Docker entrypoint commands and JSON-RPC API. What changes is the name on
the outside, a few defaults, the PAF context mode (irreversible blocks only, as
upstream), and the additions.

## What is renamed, what is not

| | Hivemind | Pixamind |
|---|---|---|
| Repository | `pixagram-blockchain/hivemind` | `pixagram-blockchain/pixamind` |
| Python distribution | `hivemind` | `pixamind` (packages `hive` + `pixamind`) |
| Command | `hive sync` | `pixamind sync` (`hive` still installed) |
| Docker image | `pixadock/hivemind` | `pixarex/pixamind` |
| Entrypoint commands | `setup`, `install_app`, `uninstall_app`, `sync`, `server` | unchanged |
| Chain symbols | `HIVEMIND_HIVE_SYMBOL`, `HIVEMIND_HBD_SYMBOL` | `PIXAMIND_HIVE_SYMBOL`, `PIXAMIND_HBD_SYMBOL` (old names still read) |
| Default symbols | HIVE / HBD | PIXA / PXS |
| Default community start block | 37,500,000 | 1 |
| Compose image variable | `HIVEMIND_IMAGE` | `PIXAMIND_IMAGE` |
| Database schemas | `hivemind_app`, `hivemind_endpoints`, `hivemind_postgrest_utilities` | unchanged, plus `pixamind` |
| Database roles, unix user, container paths | `hivemind`, `hivemind_user`, `/home/hivemind` | unchanged |
| PAF context / registry name | `hivemind_app` | unchanged |
| PAF context mode | forking: reversible blocks, tables registered with the fork manager | non-forking: irreversible blocks only, no registration (upstream's setup) |

Keeping the database names is deliberate (the proposal's §15: no destructive migration
in the first release). Other PAF applications and operator scripts that know
`hivemind_app` keep working, and upstream Hivemind releases still merge cleanly.

## New settings

| Option | Environment | Default | |
|---|---|---|---|
| — | `PIXAMIND_CHAIN` | `pixa` | `hive` restores Hivemind's Hive-specific behaviour (used by the API test suite) |
| `--pixamind-promotions` | `PIXAMIND_PROMOTIONS` | `true` | index promotions, serve the promoted feed |
| `--pixamind-events` | `PIXAMIND_EVENTS` | `false` | write the event outbox |
| `--pixamind-events-retention-days` | `PIXAMIND_EVENTS_RETENTION_DAYS` | `30` | `0` keeps everything |
| `--pixamind-telemetry` | `PIXAMIND_TELEMETRY` | `true` | per-batch timings for `get_metrics` |
| — | `PIXAMIND_COMMUNITY_START_BLOCK` | `1` | default of `--community-start-block` |
| — | `PIXAMIND_CURATION_REWARDS_PERCENT` | `4000` | curators' share in basis points (pending-reward endpoints) |
| — | `PIXAMIND_LEGACY_RSHARES_UPSCALE_BEFORE_BLOCK` | `0` | Steem HF1 correction; `905693` on Hive |

## Upgrading a node

1. Build or pull `pixarex/pixamind` (see the README) and point the compose file at it.
2. Stop `sync`, then run the `setup` command once with the PAF admin URL, as for any
   Hivemind upgrade. It creates the `pixamind` schema (creating a schema needs the admin
   role; the sync role usually cannot) and switches the `hivemind_app` context to
   non-forking: PAF rewinds it to the last irreversible block and the indexer re-indexes
   the few blocks after it. Without this step the indexer still runs, forking and with
   Pixamind features off, and says so in the log.
3. Start `sync` and `server` as before. Optionally set `PIXAMIND_EVENTS=true`.
4. Check: `pixamind info --url <api>` or the `pixamind_api.get_info` method.

### Resync recommended

Two corrections apply to data written from now on, not to rows already stored:

* vote rshares of blocks below 905,693 (×10⁶ too large in the current database);
* `max_accepted_payout` (and other amounts formatted by `legacy_amount`) stored as `HBD`.

Patching those rows in place would mean recomputing derived values (post rshares,
payouts, scores) by hand. A resync recomputes everything, and it also drops the old
build's fork-manager registrations, which stay after `setup` and keep massive sync from
dropping indexes and foreign keys. About 1.2M blocks in October 2026, a short job:

```bash
docker run --rm ... pixarex/pixamind:<tag> uninstall_app --database-admin-url=postgresql://haf_admin@haf/haf_block_log
docker run --rm ... pixarex/pixamind:<tag> setup --database-admin-url=postgresql://haf_admin@haf/haf_block_log
docker run -d   ... pixarex/pixamind:<tag> sync --database-url=postgresql://hivemind@haf/haf_block_log
```

Before switching API traffic, compare the new node with the old one (see
[TESTING.md](TESTING.md)):

```bash
pixamind corpus sample --url https://old-node --out pixa.jsonl
pixamind apidiff --left https://old-node --right https://new-node --corpus pixa.jsonl
```

Expected differences: amounts in `PXS` instead of `HBD`, rshares of first-month votes,
and anything about promoted posts.

## PAF and PAFAH

On Pixagram, HAF is named PAF (repository [paf](https://github.com/pixagram-blockchain/paf)), and
HAfAH is PAFAH, a repository of its own ([pafah](https://github.com/pixagram-blockchain/pafah)) that
this one carries as the submodule `pafah` in place of `hafah`. Both are names on the outside, like
Pixamind's own:

| | Before | Now |
|---|---|---|
| Framework | HAF, `pixagram-blockchain/haf` | PAF, `pixagram-blockchain/paf` |
| Its Docker image | `pixarex/haf` (1.31.1 and `mainnet` stay there) | `pixarex/paf`, from the next image on |
| Account history application | HAfAH 1.28.8, `openhive-network/HAfAH` | PAFAH, `pixagram-blockchain/pafah`: the same SQL |
| Submodule, and its folder in the image | `hafah`, `/home/hivemind/app/hafah` | `pafah`, `/home/hivemind/app/pafah` |
| Database, roles and schemas | `haf_block_log`; `haf_admin`, `hafah_owner`, `hafah_user`; `hive`, `hafd`, `hafah_backend`, `hafah_endpoints` | unchanged |

A node has nothing to do: its database is the same, and `setup --with-apps` installs the same
applications. In a checkout of this repository the submodule moved:

```bash
git submodule sync && git submodule update --init pafah
rm -rf hafah        # the folder the old submodule leaves behind
```

## Later: renaming the database objects

A future release can move `hivemind_app` to `pixamind_app` (and the role names). PAF has
no in-place context rename, so it will be a fresh sync into the new context name,
followed by switching PostgREST (`PGRST_DB_SCHEMAS`) and retiring the old schema — cheap
on a chain this size. It only makes sense once no other PAF application depends on the
`hivemind_app` name.
