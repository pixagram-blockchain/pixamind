# Restricted accounts

From hardfork 32 on, the witnesses can restrict an account. Each witness keeps two blacklists on the
chain. An account is restricted when 17 of the 21 counting witnesses name it on the same one:

| Blacklist | A restricted account |
|---|---|
| `transfer` | cannot move value out: no transfers, conversions, market orders, or power downs to another account. With its NFTs it can only withdraw an offer, and nobody can buy one from it |
| `vote` | cannot vote, and its witness votes are removed |

The chain reports each start and each end with a virtual operation,
`account_restriction_changed_operation` (number 96):

```json
{"account": "mallory", "blacklist": "transfer", "restricted": true}
```

Pixamind records these operations and answers who is restricted, and since when.

## API

Every answer is about the block the API is at. A restriction that ends is gone from both answers.

### `pixamind_api.get_account_restrictions`

`{"accounts": ["mallory", "alice"]}` (at most 100) → one object per name, in the order asked:

```json
[{"account": "mallory", "transfer_restricted": true, "vote_restricted": false,
  "restrictions": [{"blacklist": "transfer", "since_block": 3451200, "since": "2027-01-02T12:00:00"}]},
 {"account": "alice", "transfer_restricted": false, "vote_restricted": false, "restrictions": []}]
```

A name that is no account answers like an account without restrictions.

### `pixamind_api.list_restrictions`

Every restricted account, by name, as the same objects. All parameters are optional:

| Parameter | |
|---|---|
| `blacklist` | `"transfer"` or `"vote"`: only accounts on this one. An account on both shows both |
| `start` | the last name of the page before |
| `limit` | 1 to 1000, default 100 |

### When a node does not know

Both methods refuse with error -32000 on a node that does not index restrictions
(`--pixamind-restrictions false`), and while blocks are missing in what it has recorded. So "not restricted" is
not a guess, with one exception on a PAF that prunes old blocks: see [Upgrading](#upgrading).
`features.restrictions` of `pixamind_api.get_info` is true on a node that answers; it is missing up to 1.0.0.

### What only the node knows

No operation says which witnesses name an account, how many they are, or when a restriction ends by
itself. Ask the node: `database_api.find_account_restrictions`, `list_account_restrictions` and
`list_witness_blacklist`. Its accounts have the same two fields, `transfer_restricted` and
`vote_restricted`.

To find the accounts that a restricted account sent its money to: [`pixamind trace`](TRACE.md).

## Upgrading

Every node has to run PAF 1.32.1 before hardfork 32 (31 December 2026, 12:00 UTC). One on 1.31.1 stops there, and
the same update brings it back. The update rebuilds the node's state: follow the steps of your node setup. Then
`setup` installs the new table (`setup --with-apps` on a node that serves PAFAH, because an update of the PAF
extension drops two of PAFAH's objects).

Pixamind itself needs no resync for the restrictions, and can be updated later than PAF. It remembers the
last block up to which every change is recorded. The first block it indexes with this version also reads the
changes in all blocks before it, from PAF. The same happens after a run with `--pixamind-restrictions false`, or
after going back to an earlier version for a while.

A PAF that prunes old blocks (`--psql-prune-blocks`) no longer has their operations. On such a node update Pixamind
together with PAF and leave the option on. When blocks are missing, PostgreSQL's log says which: `PAF does not hold blocks A..B`.

## Operations

The table is `pixamind.restriction_events`, one row per operation 96; an account is restricted when the last
row for it and a blacklist says so. `pixamind.process_restrictions(first, last)` (runtime
`57_restrictions.sql`) writes the rows of a block range. It deletes the range first, so a replay changes nothing.
`pixamind.after_batch` calls it through `pixamind.index_restrictions`, which starts after the setting
`restrictions_through`, the last block recorded, and moves it. The projection `restrictions` of
`pixamind integrity` covers the table.

A failed batch never stops the indexer. The API refuses until a later batch succeeds, which also reads the blocks
of the failed one, so nothing has to be repaired by hand once the cause is gone. A failure is recorded in
`pixamind.projection_failures` under `restrictions`, unless the whole Pixamind step was cancelled. To read everything
again from PAF: `SELECT pixamind.set_setting('restrictions_through', '0');`.
