-- Pixamind runtime: notifications of native NFTs.
--
-- hivemind tells an account what others did that concerns it (votes, replies, follows, ...) through
-- hivemind_app.hive_notification_cache, which bridge.account_notifications, post_notifications and
-- unread_notifications read. The chain's NFT operations concern other accounts as well, and the
-- inherited indexer knows nothing of them. This projection writes a notification for each account an
-- NFT operation concerns other than the one that signed it:
--
--   type          id  for           from       message
--   nft_sold      32  the seller    the buyer  "@buyer bought your copy 4 for 10.000 PXS"
--   nft_royalty   33  the creator   the buyer  "@buyer paid you a royalty of 1.000 PXS on copy 4"
--   nft_transfer  34  the receiver  the giver  "@giver gave you copy 4 of an NFT"
--
-- nft_royalty is written when a royalty is paid, that is when the seller is not the creator and the
-- royalty is not zero: the chain produces its nft_royalty_operation in the same case. A mint, an offer,
-- its withdrawal and a burn concern nobody but their signer and notify nobody. These are the accounts
-- the node files the operations under in their account history, the signer left out.
--
-- The notifications are read from pixamind.nft_events (55_nft.sql), so they follow the NFT projection:
-- a sale is one event, taken from its nft_sold_operation. Each belongs to the minted post (post_id and
-- dst_post_id), which gives it its `url` and lists it in bridge.post_notifications of that post.
--
-- hivemind keeps one notification for a sender, a receiver, a type, a post and a block, so the copies of
-- one NFT that an account buys or gives to the same account in one block make one notification: "@buyer
-- bought 3 of your copies for 30.000 PXS". Like the inherited notifications, these are kept 90 days
-- (hivemind_app.prune_notification_cache), are not written for older blocks, and are not written when
-- the receiver mutes the sender, directly or through a mute list it follows. Their score is 50 whoever
-- the sender is: it does not come from the reputation tracker, which every node syncs on its own.

-- The type ids above. A type id has 6 bits (hivemind_app.notification_id); hivemind's own types end at
-- 17, and Pixamind's start at 32, which leaves the ids in between to hivemind.
CREATE OR REPLACE FUNCTION pixamind.nft_notification_types()
RETURNS INT[] LANGUAGE sql IMMUTABLE AS $$ SELECT ARRAY[32, 33, 34] $$;

CREATE OR REPLACE FUNCTION pixamind.nft_notification_score()
RETURNS INT LANGUAGE sql IMMUTABLE AS $$ SELECT 50 $$;

-- The part of the message that changes from one notification to the next; the rest is in
-- hivemind_postgrest_utilities.get_notify_message. _edition is the copy when there is one, _amount the
-- price (nft_sold) or the royalty (nft_royalty) of all the copies together.
CREATE OR REPLACE FUNCTION pixamind.nft_notification_payload(_type_id INT, _copies INT, _edition INT, _amount NUMERIC)
RETURNS TEXT LANGUAGE sql IMMUTABLE AS
$$
  SELECT CASE _type_id
    WHEN 32 THEN CASE WHEN _copies = 1 THEN 'your copy ' || _edition ELSE _copies || ' of your copies' END
                 || ' for ' || pixamind.nft_amount_text(_amount)
    WHEN 33 THEN pixamind.nft_amount_text(_amount)
                 || CASE WHEN _copies = 1 THEN ' on copy ' || _edition ELSE ' on ' || _copies || ' copies' END
    WHEN 34 THEN CASE WHEN _copies = 1 THEN 'copy ' || _edition ELSE _copies || ' copies' END || ' of an NFT'
  END
$$;

-- Write the NFT notifications of blocks [_first, _last] from pixamind.nft_events, replacing those an
-- earlier run of the range wrote. Returns the number written.
--
-- A notification id holds the time of its block, its type and a counter (hivemind_app.notification_id).
-- The counter numbers the notifications of one type in one block in the order of their operations, and
-- is given before the mutes are looked at: the ids are a function of the chain alone, whatever the
-- batch boundaries were.
CREATE OR REPLACE FUNCTION pixamind.process_nft_notifications(_first INT, _last INT)
RETURNS INT LANGUAGE plpgsql VOLATILE AS
$$
DECLARE
  -- like the inherited flushes: nothing for blocks the API would not show any more
  _from INT := GREATEST(_first, COALESCE(hivemind_app.block_before_irreversible('90 days'), 0) + 1);
  _after BIGINT;
  _count INT;
BEGIN
  IF _last < _from THEN
    RETURN 0;
  END IF;

  -- What an earlier run wrote for these blocks. An id starts with the time of its block, so these rows
  -- come after every id of the block before the range, whatever the time of a block that a fork has
  -- replaced since. That bound lets the primary key find them in every sync stage: the index on
  -- block_num is dropped during an initial massive sync, when the range is the end of the table.
  SELECT hivemind_app.notification_id(b.created_at, 63, 4194303) INTO _after
  FROM hivemind_app.blocks_view b
  WHERE b.num = _from - 1;

  DELETE FROM hivemind_app.hive_notification_cache n
  WHERE n.block_num BETWEEN _from AND _last
    AND n.type_id = ANY(pixamind.nft_notification_types())
    AND n.id > COALESCE(_after, (-9223372036854775808)::BIGINT);

  WITH concerned AS (
    -- a sale concerns the seller ...
    SELECT e.op_id, e.block_num, e.created_at, 32 AS type_id, e.account AS src, e.counterparty AS dst,
           e.author, e.permlink, e.edition, e.price AS amount
    FROM pixamind.nft_events e
    WHERE e.block_num BETWEEN _from AND _last AND e.type = 'sale'
    UNION ALL
    -- ... and the creator, when it is paid a royalty
    SELECT e.op_id, e.block_num, e.created_at, 33, e.account, e.author,
           e.author, e.permlink, e.edition, e.royalty
    FROM pixamind.nft_events e
    WHERE e.block_num BETWEEN _from AND _last AND e.type = 'sale'
      AND e.royalty > 0 AND e.author <> e.counterparty
    UNION ALL
    -- a gift concerns its receiver (given to null, the copy is burned: a 'burn' event)
    SELECT e.op_id, e.block_num, e.created_at, 34, e.account, e.counterparty,
           e.author, e.permlink, e.edition, NULL
    FROM pixamind.nft_events e
    WHERE e.block_num BETWEEN _from AND _last AND e.type = 'transfer'
  ),
  grouped AS (
    SELECT c.block_num, c.created_at, c.type_id, c.src, c.dst, c.author, c.permlink,
           min(c.op_id) AS first_op_id, count(*)::INT AS copies, min(c.edition) AS edition, sum(c.amount) AS amount
    FROM concerned c
    WHERE c.src <> c.dst
    GROUP BY c.block_num, c.created_at, c.type_id, c.src, c.dst, c.author, c.permlink
  ),
  numbered AS (
    SELECT g.*, row_number() OVER (PARTITION BY g.block_num, g.type_id ORDER BY g.first_op_id)::INT AS counter
    FROM grouped g
  )
  INSERT INTO hivemind_app.hive_notification_cache
    (id, block_num, type_id, created_at, src, dst, dst_post_id, post_id, score, payload, community, community_title)
  SELECT hivemind_app.notification_id(n.created_at, n.type_id, n.counter),
         n.block_num, n.type_id, n.created_at, src.id, dst.id, nft.post_id, nft.post_id,
         pixamind.nft_notification_score(),
         pixamind.nft_notification_payload(n.type_id, n.copies, n.edition, n.amount),
         '', ''
  FROM numbered n
  JOIN hivemind_app.hive_accounts src ON src.name = n.src
  JOIN hivemind_app.hive_accounts dst ON dst.name = n.dst
  LEFT JOIN pixamind.nfts nft ON nft.author = n.author AND nft.permlink = n.permlink
  WHERE NOT EXISTS (SELECT 1 FROM hivemind_app.muted m WHERE m.follower = dst.id AND m.following = src.id)
    AND NOT EXISTS (SELECT 1
                    FROM hivemind_app.follow_muted fm
                    JOIN hivemind_app.muted mi ON mi.follower = fm.following AND mi.following = src.id
                    WHERE fm.follower = dst.id)
  ORDER BY n.block_num, n.type_id, n.counter
  ON CONFLICT DO NOTHING;
  GET DIAGNOSTICS _count = ROW_COUNT;
  RETURN _count;
END
$$;

-- The NFT notifications of every NFT event still inside the 90-day window, in one call. The indexer runs
-- it once (pixamind/indexer/hooks.py), so that the sales and gifts indexed by a version that did not
-- notify get their notification; it is also the way to rebuild them by hand. Returns the number written.
CREATE OR REPLACE FUNCTION pixamind.backfill_nft_notifications()
RETURNS INT LANGUAGE plpgsql VOLATILE AS
$$
DECLARE
  _first INT;
  _last INT;
BEGIN
  SELECT min(e.block_num), max(e.block_num) INTO _first, _last
  FROM pixamind.nft_events e
  WHERE e.type IN ('sale', 'transfer')
    AND e.block_num > COALESCE(hivemind_app.block_before_irreversible('90 days'), 0);
  IF _first IS NULL THEN
    RETURN 0;
  END IF;
  RETURN pixamind.process_nft_notifications(_first, _last);
END
$$;
