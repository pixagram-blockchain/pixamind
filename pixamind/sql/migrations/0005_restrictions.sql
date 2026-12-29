-- Pixamind 0005: accounts the witnesses restrict (Pixa chain hardfork 32).
--
-- The witnesses keep two blacklists together: an account on the `transfer` one cannot move value out,
-- an account on the `vote` one cannot vote. The chain reports every start and every end of a
-- restriction with the virtual operation account_restriction_changed_operation (id 96). This table
-- keeps those operations in chain order; the last one of an account and a blacklist is its state now.
--
-- Like every Pixamind table it is derived data, rebuilt from the chain by
-- pixamind.process_restrictions (runtime/57_restrictions.sql).
CREATE TABLE IF NOT EXISTS pixamind.restriction_events (
    op_id      BIGINT PRIMARY KEY,                -- HAF operation id: chain order, same on every node
    block_num  INT NOT NULL,
    created_at TIMESTAMP NOT NULL,                -- block time
    account    VARCHAR(16) COLLATE "C" NOT NULL,
    blacklist  TEXT NOT NULL,                     -- transfer or vote
    restricted BOOLEAN NOT NULL                   -- true: a restriction starts, false: it ends
);
CREATE INDEX IF NOT EXISTS restriction_events_block_num_idx ON pixamind.restriction_events (block_num);
CREATE INDEX IF NOT EXISTS restriction_events_state_idx ON pixamind.restriction_events (account, blacklist, op_id DESC);
