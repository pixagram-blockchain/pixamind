# Promoted posts

Paid promotion is back: anyone can push a post up the **Promoted** feed by burning the
stable token for it.

## How it works

1. A user sends PXS to the `null` account. The memo is the address of the post,
   `/category/@author/permlink`, which is the `url` every post object carries:

   ```json
   ["transfer", {"from": "carol", "to": "null", "amount": "1.500 PXS", "memo": "/pixelart/@alice/cat"}]
   ```

2. The chain burns what `null` receives — no consensus change is needed: Hive and Pixa
   accept transfers to `null` and clear its balance. Steem's promotion worked exactly this
   way; Hive removed only the **indexing** from hivemind (January 2025), and Pixamind
   restores it.
3. Pixamind records the payment and adds it to the post's promoted total.
4. The post appears in the promoted feed, ranked by total, until its payout.

Rules (Steem's, as Hivemind applied them until 2025, with one more way to write the memo):

| Rule | Value |
|---|---|
| Operation | `transfer` only; a recurrent transfer or a savings withdrawal to `null` burns without promoting |
| Recipient | `null` |
| Asset | PXS only (NAI `@@000000013`); PIXA sent to `null` burns without promoting |
| Memo | the post's address, `/category/@author/permlink`, and nothing before or after it, not even a space. Its leading slash and its category can each be left out ([below](#the-memo)) |
| Target | a root post, not deleted, created in that block or earlier (the rule Hivemind applies to votes, so a batch of 1,000 blocks counts a burn as block-by-block processing does). A reply cannot be promoted. The post is found by author and permlink |
| Amount | any amount from 0.001 PXS; burns from any account add up |
| Listed | while the post awaits its payout, 7 days from posting; it keeps its `promoted` total afterwards |
| Order | promoted total, highest first; on a tie, the newest post first |
| Scope | all posts, a tag, a community, or the communities the observer subscribes to (`tag: "my"`) |

A burn that matches no such post (a reply, a post created later, a missing post) is
recorded in `pixamind.post_promotions` with no post and ranks nothing. Payments are
never refunded — the funds are burned.

### The memo

| Memo | |
|---|---|
| `/pixelart/@alice/cat` | counted: the post's address, the form to write |
| `pixelart/@alice/cat` | counted: its leading slash left out |
| `@alice/cat` | counted: its category left out. This is Steem's memo, and the only one Pixamind counted up to 1.0.0 |
| `/pixelart/@alice/cat/`, `https://pixagram.com/pixelart/@alice/cat` | not counted: something comes before or after the address |
| `/pixelart/cats/@alice/cat`, `/@carol/@alice/cat` | not counted: the category is one path segment, and not an account |
| `alice/cat` | not counted: no `@` |

The category is not compared with the post's: author and permlink name one post, so
`/art/@alice/cat` promotes `alice/cat` wherever it was posted. It is there for whoever
reads the memo: in a wallet's history or a block explorer, the memo is the post's path
on a front end.

The rule is `pixamind.promotion_memo_post(memo)`. A burn whose memo a node does not read
is not a promotion on that node, and the PXS is burned all the same: **a node that runs
Pixamind 1.0.0 counts only `@author/permlink`**. A client therefore writes the address
with its category only once the nodes it relies on count it, which a node tells:

```json
{"jsonrpc": "2.0", "id": 1, "method": "pixamind_api.get_info"}
→ "features": {"promotions": true, "promotion_memos": ["/category/@author/permlink", "@author/permlink"], …}
```

`promotion_memos` lists the memos a node counts, the one to write first. It is missing
on 1.0.0 and empty on a node that does not index promotions.

### Upgrading from 1.0.0

Blocks indexed by 1.0.0 keep what 1.0.0 counted: a burn whose memo has a category is not
a promotion there, and installing a later version does not read those blocks again (a
database synced from scratch by the later version counts it). Once the indexer runs the
new version, this lists the burns it reads and has not recorded:

```sql
SELECT ho.block_num, ho.body_value->>'memo' AS memo
FROM hivemind_app.operations_view ho
WHERE ho.op_type_id = 2 AND ho.body_value->>'to' = 'null'
  AND ho.body_value->'amount'->>'nai' = '@@000000013'
  AND pixamind.promotion_memo_post(ho.body_value->>'memo') IS NOT NULL
  AND NOT EXISTS (SELECT 1 FROM pixamind.post_promotions pp WHERE pp.op_id = ho.id)
ORDER BY ho.block_num, ho.id;
```

Rebuild the range of blocks it names, which changes nothing when it is run twice:

```bash
pixamind events backfill --database-url postgresql://hivemind@haf/haf_block_log --from-block 3078819 --to-block 3078842
```

The range of the example is the one of two burns of Pixa mainnet, on 20 December 2026:
1.000 PXS each for `saitam/pixelart-myself-1797545486431`, with the memos
`pixelart/@saitam/…` (block 3,078,819) and `/pixelart/@saitam/…` (block 3,078,842).

## Reading it

| Method | |
|---|---|
| `bridge.get_ranked_posts` `{"sort": "promoted", "tag": …, "observer": …}` | the feed, bridge post objects with `"promoted": "1.750 PXS"`; `tag` can be a tag, a community (`portal-…`), `my` (with an observer) or empty |
| any bridge or condenser post | `"promoted"`: the total burned for it, `"0.000 PXS"` when none |
| `pixamind_content.get_content_metadata` | `promoted` when something was burned for the post |
| `condenser_api.get_discussions_by_promoted` | the same feed for condenser-style clients |
| `pixamind_feed.get_promoted_posts` | alias of the bridge call |
| `pixamind_feed.get_promotions` `{"author", "permlink"}` / `{"sender"}` | payments behind a post / spending of an account |
| `pixamind_api.get_events` `{"types": ["promotion"]}` | promotions as they happen |

The observer's mutes apply, as in other feeds. Paging uses `start_author`/`start_permlink`.

## In the Pixagram UI

A "Promote" action needs only a transfer signed with the active key. The web app's API
(`src/js/utils/api/pixaproxyapi.js`) has it as `api.broadcast.promote`, which asks the node
for `features.promotion_memos` and writes the address where the node counts it:

```js
await api.broadcast.promote(account, author, permlink, '1.500 PXS', { category });
// a transfer to null with the memo "/pixelart/@alice/cat"; "@alice/cat" on a node that counts only that
```

and a **Promoted** tab reading `bridge.get_ranked_posts({sort: 'promoted', tag, observer})`.
The ad-density rules of the Pixagram feeds decide where promoted posts show up; Pixamind
only ranks them.

## Implementation

* `pixamind/sql/runtime/50_promotions.sql` — `process_promotions(first, last)` reads
  transfers to `null` from PAF (`operations_view`, using PAF's op-type index), writes
  `pixamind.post_promotions`, recomputes `pixamind.promoted_posts` for the touched posts;
  `promotion_memo_post(memo)` reads a memo; `get_promoted_ranked_posts(...)` builds the
  feed with hivemind's post objects.
* Runs in phase 8 of every batch/block; `--pixamind-promotions=false` turns it off.
* Re-processing a range (crash replay, micro-fork) replaces its payments and recomputes
  the totals, so the feed converges to the chain.
