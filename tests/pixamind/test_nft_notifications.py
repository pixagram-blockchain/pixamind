"""End to end: what the NFT operations tell other accounts.

Blocks 1-15 are the NFT history of test_nft.py, with the account eve created in block 9. It goes on:

Block 16  alice offers her reserve for 10 PXS
Block 17  bob buys three copies from it (4, 6 and 7) and gives two of them to carol; alice gives
          copy 8 to dave, who mutes her, and copy 9 to eve
Block 18  eve buys copies 4 and 6 from carol: 2.000 PXS royalty each to alice; alice buys copy 7 back
          from bob (the royalty would be her own) and, in the same block, bob's own NFT bob/blog-1
"""

import harness
import pytest
import test_nft
from chain import account_create, nft_buy, nft_list, nft_royalty, nft_sold, nft_transfer
from conftest import Sql
from livesync import Chain, Indexer

from pixamind.conf import PixamindSettings

MORE_BLOCKS = {
    16: [nft_list('alice', 'alice', 'cat', '10.000', edition=0)],
    17: [
        nft_buy('bob', 'alice', 'cat', '10.000', edition=0),
        nft_sold('alice', 'bob', 'alice', 'cat', '10.000', edition=4),
        nft_buy('bob', 'alice', 'cat', '10.000', edition=0),
        nft_sold('alice', 'bob', 'alice', 'cat', '10.000', edition=6),
        nft_buy('bob', 'alice', 'cat', '10.000', edition=0),
        nft_sold('alice', 'bob', 'alice', 'cat', '10.000', edition=7),
        nft_transfer('bob', 'alice', 'cat', 'carol', edition=4),
        nft_transfer('bob', 'alice', 'cat', 'carol', edition=6),
        nft_transfer('alice', 'alice', 'cat', 'dave', edition=8),
        nft_transfer('alice', 'alice', 'cat', 'eve', edition=9),
    ],
    18: [
        nft_list('carol', 'alice', 'cat', '20.000', edition=4),
        nft_list('carol', 'alice', 'cat', '20.000', edition=6),
        nft_list('bob', 'alice', 'cat', '15.000', edition=7),
        nft_list('bob', 'bob', 'blog-1', '1.000'),
        nft_buy('eve', 'alice', 'cat', '20.000', edition=4),
        nft_sold('carol', 'eve', 'alice', 'cat', '20.000', '2.000', edition=4),
        nft_royalty('alice', 'carol', 'eve', 'cat', '2.000', edition=4),
        nft_buy('eve', 'alice', 'cat', '20.000', edition=6),
        nft_sold('carol', 'eve', 'alice', 'cat', '20.000', '2.000', edition=6),
        nft_royalty('alice', 'carol', 'eve', 'cat', '2.000', edition=6),
        nft_buy('alice', 'alice', 'cat', '15.000', edition=7),
        nft_sold('bob', 'alice', 'alice', 'cat', '15.000', '1.500', edition=7),
        nft_royalty('alice', 'bob', 'alice', 'cat', '1.500', edition=7),
        nft_buy('alice', 'bob', 'blog-1', '1.000'),
        nft_sold('bob', 'alice', 'bob', 'blog-1', '1.000'),
    ],
}
LAST_BLOCK = 18

# (block, type, from, to, post, message), in the order of the notification ids
EXPECTED = [
    (10, 'nft_sold', 'bob', 'alice', 'alice/cat', '@bob bought your copy 1 for 50.000 PXS'),
    (12, 'nft_sold', 'carol', 'bob', 'alice/cat', '@carol bought your copy 1 for 75.000 PXS'),
    (12, 'nft_royalty', 'carol', 'alice', 'alice/cat', '@carol paid you a royalty of 7.500 PXS on copy 1'),
    (13, 'nft_transfer', 'carol', 'dave', 'alice/cat', '@carol gave you copy 1 of an NFT'),
    (15, 'nft_sold', 'carol', 'dave', 'alice/cat', '@carol bought your copy 1 for 300.000 PXS'),
    (15, 'nft_royalty', 'carol', 'alice', 'alice/cat', '@carol paid you a royalty of 30.000 PXS on copy 1'),
    (15, 'nft_transfer', 'alice', 'eve', 'alice/cat', '@alice gave you copy 10000 of an NFT'),
    # three purchases and two gifts of one NFT between the same accounts in one block: one notification each
    (17, 'nft_sold', 'bob', 'alice', 'alice/cat', '@bob bought 3 of your copies for 30.000 PXS'),
    (17, 'nft_transfer', 'bob', 'carol', 'alice/cat', '@bob gave you 2 copies of an NFT'),
    # nothing tells dave that alice gave him copy 8: he mutes her
    (17, 'nft_transfer', 'alice', 'eve', 'alice/cat', '@alice gave you copy 9 of an NFT'),
    (18, 'nft_sold', 'eve', 'carol', 'alice/cat', '@eve bought 2 of your copies for 40.000 PXS'),
    # two NFTs between the same accounts in one block: one notification for each
    (18, 'nft_sold', 'alice', 'bob', 'alice/cat', '@alice bought your copy 7 for 15.000 PXS'),
    (18, 'nft_sold', 'alice', 'bob', 'bob/blog-1', '@alice bought your copy 1 for 1.000 PXS'),
    # alice is paid the royalty of the copies eve bought, and none for the copy she bought herself
    (18, 'nft_royalty', 'eve', 'alice', 'alice/cat', '@eve paid you a royalty of 4.000 PXS on 2 copies'),
]

# What the API makes of a stored row: the type by its id, the message from the stored payload.
MESSAGE = {
    32: ('nft_sold', 'bought '),
    33: ('nft_royalty', 'paid you a royalty of '),
    34: ('nft_transfer', 'gave you '),
}
NFT_ROWS = """
    SELECT n.id, n.block_num, n.type_id, s.name, d.name, pa.name || '/' || pd.permlink, n.payload, n.score, n.created_at
    FROM hivemind_app.hive_notification_cache n
    JOIN hivemind_app.hive_accounts s ON s.id = n.src
    JOIN hivemind_app.hive_accounts d ON d.id = n.dst
    JOIN hivemind_app.hive_posts p ON p.id = n.post_id AND p.id = n.dst_post_id
    JOIN hivemind_app.hive_accounts pa ON pa.id = p.author_id
    JOIN hivemind_app.hive_permlink_data pd ON pd.id = p.permlink_id
    WHERE n.type_id = ANY(pixamind.nft_notification_types())
    ORDER BY n.id"""
FORGET = 'DELETE FROM hivemind_app.hive_notification_cache WHERE type_id = ANY(pixamind.nft_notification_types())'


def load(chain) -> None:
    test_nft.load(chain)
    chain.add_account(9, 'eve')
    chain.add(9, account_create('initminer', 'eve'))
    for block, ops in sorted(MORE_BLOCKS.items()):
        chain.add(block, *ops)


def rows(sql) -> list:
    return sql.all(NFT_ROWS)


def told(stored: list) -> list:
    """Stored rows as (block, type, from, to, post, message), like EXPECTED."""
    return [
        (block, MESSAGE[type_id][0], src, dst, post, f'@{src} {MESSAGE[type_id][1]}{payload}')
        for _, block, type_id, src, dst, post, payload, _, _ in stored
    ]


@pytest.fixture
def synced(indexer, chain, sql):
    load(chain)
    for block in range(1, LAST_BLOCK + 1):
        indexer.process_live(block)
    return sql


def test_who_is_told_what(synced):
    assert synced.one('SELECT count(*) FROM pixamind.projection_failures') == 0
    assert told(rows(synced)) == EXPECTED
    # the same score on every node, and the time of their block, like the NFT history
    assert {score for *_, score, _ in rows(synced)} == {50}
    assert synced.all(
        'SELECT DISTINCT n.created_at = b.created_at FROM hivemind_app.hive_notification_cache n '
        'JOIN hafd.blocks b ON b.num = n.block_num WHERE n.type_id = ANY(pixamind.nft_notification_types())'
    ) == [(True,)]
    # the indexer's step reports them: block 17 holds 7 NFT events (a purchase counts once, as its sale)
    summary = synced.one("SELECT pixamind.after_batch('live', 17, 17, 0, '{}', '{\"telemetry\": false}')")
    assert (summary['nfts'], summary['nft_notifications'], summary['failures']) == (7, 3, 0)
    assert told(rows(synced)) == EXPECTED


def test_notifications_api(synced):
    of_alice = synced.result('bridge.account_notifications', {'account': 'alice'})
    nft = [n for n in of_alice if n['type'].startswith('nft_')]
    assert [(n['type'], n['msg'], n['url'], n['score']) for n in nft] == [
        (kind, msg, f'@{post}', 50) for _, kind, _, dst, post, msg in reversed(EXPECTED) if dst == 'alice'
    ]
    assert nft[0]['date'] == '2026-09-01T00:00:54'  # block 18
    # they come after the older notifications of the other types
    assert [n['type'] for n in of_alice[len(nft) :]] == ['reblog', 'follow', 'follow', 'reply']
    # paging and the score filter work as for any notification
    older = synced.result(
        'bridge.account_notifications', {'account': 'alice', 'last_id': int(nft[0]['id']), 'limit': 1}
    )
    assert older[0]['id'] == nft[1]['id']
    high = synced.result('bridge.account_notifications', {'account': 'alice', 'min_score': 51}) or []
    assert not [n for n in high if n['type'].startswith('nft_')]

    of_bob = synced.result('bridge.account_notifications', {'account': 'bob'})
    assert [(n['msg'], n['url']) for n in of_bob[:2]] == [
        ('@alice bought your copy 1 for 1.000 PXS', '@bob/blog-1'),
        ('@alice bought your copy 7 for 15.000 PXS', '@alice/cat'),
    ]
    assert synced.result('bridge.unread_notifications', {'account': 'eve'})['unread'] == 2
    assert [n['msg'] for n in synced.result('bridge.account_notifications', {'account': 'dave'})] == [
        '@carol bought your copy 1 for 300.000 PXS',
        '@carol gave you copy 1 of an NFT',
    ]

    # an id has more digits than a JSON number keeps in JavaScript: a client pages with the string
    as_text = synced.result('bridge.account_notifications', {'account': 'alice', 'last_id': nft[0]['id'], 'limit': 1})
    assert as_text == older
    assert synced.result('pixamind_api.get_info')['features']['nft_notifications'] is True

    # the minted post lists what happened to its copies
    of_post = synced.result('bridge.post_notifications', {'author': 'alice', 'permlink': 'cat'})
    assert [n['msg'] for n in of_post if n['type'].startswith('nft_')] == [
        msg for *_, post, msg in reversed(EXPECTED) if post == 'alice/cat'
    ]
    of_blog = synced.result('bridge.post_notifications', {'author': 'bob', 'permlink': 'blog-1'})
    assert [n['type'] for n in of_blog] == ['nft_sold']


def test_any_batch_boundaries_give_the_same_rows(synced):
    live = rows(synced)
    others = 'SELECT count(*) FROM hivemind_app.hive_notification_cache WHERE type_id < 32'
    before = synced.one(others)
    synced.run(FORGET)
    assert synced.one(f'SELECT pixamind.process_nft_notifications(1, {LAST_BLOCK})') == len(EXPECTED)
    assert rows(synced) == live
    # replaying part of the range replaces its rows and nothing else
    synced.run("UPDATE hivemind_app.hive_notification_cache SET payload = 'stale' WHERE type_id = 32")
    assert synced.one('SELECT pixamind.process_nft_notifications(12, 17)') == len(
        [e for e in EXPECTED if 12 <= e[0] <= 17]
    )
    assert [row[1] for row in rows(synced) if row[6] == 'stale'] == [10, 18, 18, 18]
    assert synced.one(f'SELECT pixamind.process_nft_notifications(1, {LAST_BLOCK})') == len(EXPECTED)
    assert rows(synced) == live
    # the notifications of the other types are left alone
    assert synced.one(others) == before > 0


@pytest.mark.parametrize('seconds', [-1, 1])
def test_a_block_a_fork_replaced_takes_its_notifications_with_it(synced, chain, seconds):
    """Block 18 is replaced by another fork's block 18, produced a second earlier or later: there carol
    asks 25 PXS for copy 4, eve buys it, and nothing else happens."""
    live = rows(synced)
    synced.run('DELETE FROM hafd.operations WHERE block_num = 18')
    synced.run("UPDATE hafd.blocks SET created_at = created_at + make_interval(secs => %s) WHERE num = 18", seconds)
    chain.add(
        18,
        nft_list('carol', 'alice', 'cat', '25.000', edition=4),
        nft_buy('eve', 'alice', 'cat', '25.000', edition=4),
        nft_sold('carol', 'eve', 'alice', 'cat', '25.000', '2.500', edition=4),
        nft_royalty('alice', 'carol', 'eve', 'cat', '2.500', edition=4),
    )
    summary = synced.one("SELECT pixamind.after_batch('live', 18, 18, 0, '{}', '{\"telemetry\": false}')")
    assert (summary['nft_notifications'], summary['failures']) == (2, 0)

    assert rows(synced)[:-2] == [row for row in live if row[1] < 18]
    assert told(rows(synced))[-2:] == [
        (18, 'nft_sold', 'eve', 'carol', 'alice/cat', '@eve bought your copy 4 for 25.000 PXS'),
        (18, 'nft_royalty', 'eve', 'alice', 'alice/cat', '@eve paid you a royalty of 2.500 PXS on copy 4'),
    ]
    block_time = synced.one('SELECT created_at FROM hafd.blocks WHERE num = 18')
    assert {row[8] for row in rows(synced)[-2:]} == {block_time}


def test_a_fingerprint_of_their_own(synced):
    """`pixamind integrity`: `notifications` stays what an original Hivemind database holds."""

    def prints() -> dict:
        return {
            name: (count, digest)
            for name, count, digest in synced.all(
                'SELECT projection, rows, fingerprint FROM pixamind.projection_fingerprints(%s)',
                ['notifications', 'nft_notifications'],
            )
        }

    with_them = prints()
    others = synced.one('SELECT count(*) FROM hivemind_app.hive_notification_cache WHERE type_id < 32')
    assert (with_them['notifications'][0], with_them['nft_notifications'][0]) == (others, len(EXPECTED))
    synced.run(FORGET)
    without = prints()
    assert without['notifications'] == with_them['notifications'] and without['nft_notifications'][0] == 0
    synced.run('SELECT pixamind.backfill_nft_notifications()')
    assert prints() == with_them


def _sync(name: str, massive: bool) -> list:
    idx = Indexer(harness.build_database(name))
    try:
        load(Chain(idx.db))
        if massive:
            idx.process_massive(1, 12)
            idx.process_massive(13, LAST_BLOCK)
        else:
            for block in range(1, LAST_BLOCK + 1):
                idx.process_live(block)
    finally:
        idx.close()
    sql = Sql(harness.test_dsn(name))
    try:
        assert sql.one('SELECT count(*) FROM pixamind.projection_failures') == 0
        return rows(sql)
    finally:
        sql.close()


def test_massive_and_live_agree(pg_server):
    massive = _sync(harness.TEST_DB, massive=True)
    live = _sync('pixamind_test_live', massive=False)
    assert told(massive) == EXPECTED
    assert massive == live


def test_only_the_last_90_days(synced):
    """Like hivemind's own notifications: none for blocks the API no longer shows."""
    synced.run(FORGET)
    recent = [e for e in EXPECTED if e[0] > 12]
    synced.run(f'SELECT pixamind_test.set_context({LAST_BLOCK}, {12 + 90 * 28800})')  # 90 days past block 12
    assert synced.one(f'SELECT pixamind.process_nft_notifications(1, {LAST_BLOCK})') == len(recent)
    assert told(rows(synced)) == recent
    assert synced.one('SELECT pixamind.process_nft_notifications(1, 12)') == 0
    synced.run(FORGET)
    assert synced.one('SELECT pixamind.backfill_nft_notifications()') == len(recent)
    assert told(rows(synced)) == recent


def test_sales_and_gifts_indexed_before_get_theirs_once(dsn, sql):
    """A node that indexed NFT sales and gifts with a version that did not notify writes their
    notifications when the indexer starts, once."""
    idx = Indexer(dsn)
    try:
        load(Chain(idx.db))
        for block in range(1, LAST_BLOCK + 1):
            idx.process_live(block)
    finally:
        idx.close()
    live = rows(sql)
    assert told(live) == EXPECTED
    assert sql.one("SELECT pixamind.get_setting('nft_notifications_backfilled')") == 'true'

    sql.run(FORGET)
    sql.run("SELECT pixamind.set_setting('nft_notifications_backfilled', 'false')")
    Indexer(dsn).close()  # the indexer starts (PixamindHooks.configure)
    assert rows(sql) == live
    assert sql.one("SELECT pixamind.get_setting('nft_notifications_backfilled')") == 'true'

    sql.run(FORGET)
    Indexer(dsn).close()  # done once: a later start writes nothing
    assert rows(sql) == []

    sql.run("SELECT pixamind.set_setting('nft_notifications_backfilled', 'false')")
    Indexer(dsn, PixamindSettings(nfts=False)).close()  # NFTs are not indexed: nothing to notify
    assert rows(sql) == []
    assert sql.one("SELECT pixamind.get_setting('nft_notifications_backfilled')") == 'false'


def test_a_failure_is_recorded_and_stops_nothing(indexer, chain, sql):
    load(chain)
    sql.run('DROP FUNCTION pixamind.process_nft_notifications(INT, INT)')
    for block in range(1, 13):
        indexer.process_live(block)
    assert sql.one("SELECT last_completed_block_num FROM hivemind_app.hive_state") == 12
    assert sql.one('SELECT count(*) FROM pixamind.nft_events') == 8  # the NFTs are indexed all the same
    assert sql.all('SELECT DISTINCT projection FROM pixamind.projection_failures') == [('nft_notifications',)]
    assert rows(sql) == []
