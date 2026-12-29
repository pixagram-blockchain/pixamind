"""End to end: the accounts the witnesses restrict (chain hardfork 32).

Block 2  bob is put on the transfer blacklist, mallory on both
Block 4  bob is put on the vote blacklist
Block 5  mallory's restrictions end; the one on transfers starts again in the same block
Block 7  bob may move value again
"""

import harness
import pytest
from chain import restriction, transfer
from conftest import Sql
from livesync import Chain, Indexer

from pixamind.conf import PixamindSettings
from pixamind.indexer.hooks import PixamindHooks

BLOCKS = {
    1: [],
    2: [restriction('bob', 'transfer'), restriction('mallory', 'transfer'), restriction('mallory', 'vote')],
    3: [transfer('alice', 'bob', '1.000', 'hello')],
    4: [restriction('bob', 'vote')],
    5: [
        restriction('mallory', 'transfer', False),
        restriction('mallory', 'vote', False),
        restriction('mallory', 'transfer'),
    ],
    6: [],
    7: [restriction('bob', 'transfer', False)],
}
LAST_BLOCK = 7


def load(chain) -> None:
    for block, ops in sorted(BLOCKS.items()):
        chain.add(block, *ops)


def rows(sql) -> list:
    return sql.all('SELECT * FROM pixamind.restriction_events ORDER BY op_id')


@pytest.fixture
def synced(indexer, chain, sql):
    load(chain)
    for block in range(1, LAST_BLOCK + 1):
        indexer.process_live(block)
    return sql


def time_of(sql, block: int) -> str:
    return sql.one(
        """SELECT to_char(created_at, 'YYYY-MM-DD"T"HH24:MI:SS') FROM hivemind_app.blocks_view WHERE num = %s""", block
    )


def test_status_of_accounts(synced):
    status = synced.result('pixamind_api.get_account_restrictions', {'accounts': ['bob', 'alice', 'mallory']})
    assert status == [
        {
            'account': 'bob',
            'transfer_restricted': False,
            'vote_restricted': True,
            'restrictions': [{'blacklist': 'vote', 'since_block': 4, 'since': time_of(synced, 4)}],
        },
        {'account': 'alice', 'transfer_restricted': False, 'vote_restricted': False, 'restrictions': []},
        {
            'account': 'mallory',
            'transfer_restricted': True,
            'vote_restricted': False,
            'restrictions': [{'blacklist': 'transfer', 'since_block': 5, 'since': time_of(synced, 5)}],
        },
    ]
    assert synced.result('pixamind_api.get_account_restrictions', {'accounts': []}) == []
    assert synced.result('pixamind_api.get_account_restrictions', [['alice']])[0]['account'] == 'alice'


def test_status_follows_the_chain(indexer, chain, sql):
    load(chain)
    seen = []
    for block in range(1, LAST_BLOCK + 1):
        indexer.process_live(block)
        bob = sql.result('pixamind_api.get_account_restrictions', {'accounts': ['bob']})[0]
        seen.append((bob['transfer_restricted'], bob['vote_restricted']))
    none, transfers, both, votes = (False, False), (True, False), (True, True), (False, True)
    assert seen == [none, transfers, transfers, both, both, both, votes]


def test_list(synced):
    def names(**params):
        return [a['account'] for a in synced.result('pixamind_api.list_restrictions', params)]

    everyone = synced.result('pixamind_api.list_restrictions', {})
    assert everyone == synced.result('pixamind_api.get_account_restrictions', {'accounts': ['bob', 'mallory']})
    assert names(blacklist='vote') == ['bob']
    assert names(blacklist='transfer') == ['mallory']
    assert [a['account'] for a in synced.result('pixamind_api.list_restrictions')] == ['bob', 'mallory']  # no params
    assert names(limit=1) == ['bob'] and names(limit=1, start='bob') == ['mallory'] and names(start='mallory') == []


def test_an_account_on_both_lists_shows_both(indexer, chain, sql):
    load(chain)
    for block in range(1, 5):
        indexer.process_live(block)
    only_votes = sql.result('pixamind_api.list_restrictions', {'blacklist': 'vote'})
    assert [a['account'] for a in only_votes] == ['bob', 'mallory']
    assert all(a['transfer_restricted'] and a['vote_restricted'] for a in only_votes)


def test_bad_requests(synced):
    assert 'at most 100' in str(
        synced.error('pixamind_api.get_account_restrictions', {'accounts': [f'user-{i}' for i in range(101)]})
    )
    assert synced.error('pixamind_api.get_account_restrictions', {'accounts': ['No Such Name']})
    assert synced.error('pixamind_api.get_account_restrictions', {})
    assert 'transfer or vote' in str(synced.error('pixamind_api.list_restrictions', {'blacklist': 'votes'}))
    assert synced.error('pixamind_api.list_restrictions', {'limit': 1001})


def test_replaying_blocks_changes_nothing(synced):
    before = rows(synced)
    assert len(before) == 8
    assert synced.one('SELECT pixamind.process_restrictions(2, 5)') == 7
    assert rows(synced) == before


def _sync(name: str, massive: bool) -> tuple:
    idx = Indexer(harness.build_database(name))
    try:
        load(Chain(idx.db))
        if massive:
            idx.process_massive(1, 4)
            idx.process_massive(5, LAST_BLOCK)
        else:
            for block in range(1, LAST_BLOCK + 1):
                idx.process_live(block)
    finally:
        idx.close()
    sql = Sql(harness.test_dsn(name))
    try:
        assert sql.one('SELECT count(*) FROM pixamind.projection_failures') == 0
        fingerprint = sql.all("SELECT * FROM pixamind.projection_fingerprints(ARRAY['restrictions'])")
        return rows(sql), fingerprint
    finally:
        sql.close()


def test_massive_and_live_agree(pg_server):
    massive = _sync(harness.TEST_DB, massive=True)
    live = _sync('pixamind_test_live', massive=False)
    assert massive == live and len(massive[0]) == 8


STATUS = 'pixamind_api.get_account_restrictions'


def answer(sql) -> dict:
    """(transfer_restricted, vote_restricted) of bob and mallory."""
    accounts = sql.result(STATUS, {'accounts': ['bob', 'mallory']})
    return {a['account']: (a['transfer_restricted'], a['vote_restricted']) for a in accounts}


def ready(sql) -> bool:
    return sql.result('pixamind_api.get_info')['features']['restrictions']


def test_blocks_indexed_without_restrictions_are_read_with_the_next_block(dsn, sql):
    """With the option off, or by a version that did not know restrictions: the node answers nothing until
    the first block after that, which records what is missing."""
    off, on = PixamindSettings(restrictions=False, events=True), PixamindSettings(events=True)
    idx = Indexer(dsn, off)
    try:
        load(Chain(idx.db))
        for block in range(1, 4):
            idx.process_live(block)
        assert rows(sql) == [] and ready(sql) is False
        for method, params in ((STATUS, {'accounts': ['bob']}), ('pixamind_api.list_restrictions', {})):
            assert 'not indexed on this node' in str(sql.error(method, params))

        PixamindHooks.configure(None, idx.db, on)  # the indexer starts again
        assert ready(sql) is False and 'up to block 0 only' in str(sql.error(STATUS, {'accounts': ['bob']}))
        idx.process_live(4)
        assert len(rows(sql)) == 4 and ready(sql) is True
        assert answer(sql) == {'bob': (True, True), 'mallory': (True, True)}

        PixamindHooks.enabled = False  # an earlier version runs: nothing of Pixamind is told about restrictions
        idx.process_live(5)
        idx.process_live(6)
        PixamindHooks.configure(None, idx.db, on)
        assert ready(sql) is False and 'up to block 4 only' in str(sql.error(STATUS, {'accounts': ['bob']}))
        idx.process_live(LAST_BLOCK)
    finally:
        idx.close()
    assert len(rows(sql)) == 8 and ready(sql) is True
    assert answer(sql) == {'bob': (False, True), 'mallory': (True, False)}
    # what is recorded already is not read again
    sql.run('DELETE FROM pixamind.restriction_events WHERE block_num = 2')
    assert sql.one('SELECT pixamind.index_restrictions(7, 7)') == 1 and len(rows(sql)) == 5


def test_blocks_paf_no_longer_holds_are_reported(indexer, chain, sql):
    load(chain)
    indexer.process_live(1)
    sql.run('DELETE FROM hivemind_app.operations_view WHERE block_num <= 3')  # as hive.prune_blocks_data does
    sql.run('DELETE FROM hafd.blocks WHERE num <= 3')
    del sql.conn.notices[:]
    sql.one('SELECT pixamind.index_restrictions(5, 5)')
    assert 'PAF does not hold blocks 2..3' in sql.conn.notices[-1]


def test_a_failure_is_recorded_and_stops_nothing(indexer, chain, sql):
    load(chain)
    indexer.process_live(1)
    broken = 'pixamind.process_restrictions(INT, INT)'
    sql.run(f'ALTER FUNCTION {broken} RENAME TO put_aside')
    indexer.process_live(2)
    indexer.process_live(3)
    assert sql.one('SELECT last_completed_block_num FROM hivemind_app.hive_state') == 3
    failures = 'SELECT projection, first_block FROM pixamind.projection_failures WHERE resolved_at IS NULL ORDER BY 2'
    assert sql.all(failures) == [('restrictions', 2), ('restrictions', 3)]
    assert 'up to block 1 only' in str(sql.error(STATUS, {'accounts': ['bob']}))  # better than a wrong answer

    sql.run('ALTER FUNCTION pixamind.put_aside(INT, INT) RENAME TO process_restrictions')
    indexer.process_live(4)
    assert sql.all(failures) == [] and answer(sql) == {'bob': (True, True), 'mallory': (True, True)}
