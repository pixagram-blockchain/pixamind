"""`pixamind trace`, against a small chain kept in memory that answers as a node's API does."""

from __future__ import annotations

import io
import json

import pytest
from chain import LIQUID_NAI, STABLE_NAI, VESTS_NAI, nai, transfer

from pixamind.tools import trace
from pixamind.tools.jsonrpc import Reply

BLOCK_LEVEL = 4294967295  # trx_in_block of the virtual operations a block makes by itself


def pixa(amount: str) -> dict:
    return nai(amount, LIQUID_NAI)


def pxs(amount: str) -> dict:
    return nai(amount, STABLE_NAI)


def op(kind: str, **value) -> tuple[str, dict]:
    return kind + '_operation', {k.rstrip('_'): v for k, v in value.items()}


def send(payer: str, payee: str, amount: str, asset: str = LIQUID_NAI, memo: str = '') -> tuple[str, dict]:
    return 'transfer_operation', transfer(payer, payee, amount, memo, asset)[1]


class FakeChain:
    """1 PXS = 2 PIXA; 1,000 VESTS = 1 PXP = 1 PIXA."""

    def __init__(self):
        self.items: list[dict] = []
        self.histories: dict[str, list[dict]] = {}
        self.refused = 0
        self.history_ends = 28

    def add(self, block: int, *ops: tuple[str, dict], trx: int = 0) -> FakeChain:
        for n, (kind, value) in enumerate(ops):
            item = {
                'block': block,
                'trx_in_block': trx,
                'op_in_trx': n,
                'virtual_op': trx == BLOCK_LEVEL,
                'timestamp': f'2026-12-{block:02d}T12:00:00',
                'trx_id': f'{block:08x}',
                'operation_id': 0,
                'op': {'type': kind, 'value': value},
            }
            names = {v for v in value.values() if isinstance(v, str) and v and v[0].isalpha()}
            for name in names:
                self.histories.setdefault(name, []).append(item)
        return self

    # ------------------------------------------------------- what RpcClient does
    url = 'fake://node'

    def close(self) -> None:
        pass

    def call(self, method: str, params: dict) -> Reply:
        answer = getattr(self, method.split('.')[1])(**params)
        return Reply(200, answer if 'error' in answer else {'result': answer}, 0.0)

    def get_dynamic_global_properties(self) -> dict:
        return {
            'last_irreversible_block_num': 28,
            'time': '2026-12-28T12:00:00',
            'total_vesting_fund_pixa': pixa('1000.000'),
            'total_vesting_shares': nai('1000000.000000', VESTS_NAI),
        }

    def get_ops_in_block(self, block_num: int) -> dict:
        return {'ops': [{'op': {'type': 'producer_reward_operation'}}] if block_num <= self.history_ends else []}

    def get_feed_history(self) -> dict:
        return {'current_median_history': {'base': pxs('1.000'), 'quote': pixa('2.000')}}

    def find_accounts(self, accounts: list[str]) -> dict:
        zero = {'balance': pixa('5.000'), 'savings_balance': pixa('1.000')}
        zero |= {'pxs_balance': pxs('0.500'), 'savings_pxs_balance': pxs('0.000')}
        zero |= {'vesting_shares': nai('2000.000000', VESTS_NAI)}
        return {
            'accounts': [
                {'name': a, 'transfer_restricted': a == 'listed', 'vote_restricted': False, **zero}
                for a in accounts
                if a in self.histories
            ]
        }

    def get_account_history(self, account, start, limit, operation_filter_low=0, operation_filter_high=0) -> dict:
        history = self.histories.get(account, [])
        assert limit <= 1000 and (start == -1 or start >= limit - 1)
        if not operation_filter_low and not operation_filter_high:
            assert (start, limit) == (-1, 1)
            return {'history': [[len(history) - 1, history[-1]]] if history else []}
        wanted = {
            name
            for name, i in trace.OPERATIONS.items()
            if (operation_filter_low | operation_filter_high << 64) >> i & 1
        }
        top = len(history) - 1 if start == -1 else min(start, len(history) - 1)
        found = []
        for n in range(top, -1, -1):
            if top - n >= 2000:  # partial results, or where to go on when there are none
                if found:
                    break
                self.refused += 1
                text = f'Could not find filtered operation in 2000 operations, to continue searching, set start={n}.'
                return {'error': {'code': -32003, 'message': 'Assert Exception:total_processed_items < 2000: ' + text}}
            if history[n]['op']['type'].removesuffix('_operation') in wanted:
                found.append([n, history[n]])
                if len(found) == limit:
                    break
        return {'history': found[::-1]}


def run(monkeypatch, chain: FakeChain, *args: str) -> dict:
    out = printed(monkeypatch, chain, '--json', *(() if '--min' in args else ('--min', '0')), *args)[0]
    return json.loads(out)


def printed(monkeypatch, chain: FakeChain, *args: str) -> tuple[str, str]:
    """What goes to the output and to the error output."""
    monkeypatch.setattr(trace, 'RpcClient', lambda url, timeout: chain)
    monkeypatch.setattr(trace.time, 'sleep', lambda seconds: None)
    out, err = io.StringIO(), io.StringIO()
    assert trace.main(['--url', 'x', '--account', 'peggy', *args], out, err) == 0
    return out.getvalue(), err.getvalue()


def amounts(report: dict) -> dict[str, list[str]]:
    return {a['account']: a['at_most'] for a in report['accounts']}


def test_step_by_step_and_never_more_than_arrived(monkeypatch):
    chain = FakeChain()
    chain.add(1, send('carol', 'dave', '7.000'))  # before carol had any of the money
    chain.add(2, send('peggy', 'bob', '100.000', memo='for you'))
    chain.add(3, send('bob', 'carol', '40.000'), send('bob', 'erin', '500.000'))  # bob has money of his own too
    chain.add(4, send('carol', 'dave', '90.000'))
    chain.add(5, send('zoe', 'yves', '1.000'))
    report = run(monkeypatch, chain)
    assert amounts(report) == {
        'bob': ['100.000 PIXA'],
        'erin': ['100.000 PIXA'],
        'carol': ['40.000 PIXA'],
        'dave': ['40.000 PIXA'],
    }
    by_name = {a['account']: a for a in report['accounts']}
    assert by_name['dave']['path'] == ['peggy', 'bob', 'carol', 'dave'] and by_name['dave']['steps'] == 3
    assert [p['block'] for p in by_name['dave']['payments']] == [4]
    assert by_name['dave']['payments'][0]['amount'] == '90.000 PIXA'
    assert by_name['bob']['payments'][0]['memo'] == 'for you'
    assert by_name['bob']['holds_now'] == ['8.000 PIXA', '0.500 PXS']  # 5 liquid, 1 in savings, 2 PXP


def test_order_inside_a_block(monkeypatch):
    """bob passes the money on in the block in which he got it, and pays frank before he got it."""
    chain = FakeChain()
    chain.add(2, send('bob', 'frank', '5.000'), trx=0)
    chain.add(2, send('peggy', 'bob', '10.000'), send('bob', 'carol', '10.000'), trx=1)
    assert set(amounts(run(monkeypatch, chain))) == {'bob', 'carol'}


def test_money_in_a_circle_is_not_counted_again(monkeypatch):
    chain = FakeChain().add(2, send('peggy', 'bob', '10.000'))
    for block in range(3, 13):
        chain.add(block, send('bob', 'carol', '10.000'), send('carol', 'bob', '10.000'))
    chain.add(13, send('bob', 'dave', '1000.000'), send('bob', 'peggy', '10.000'))
    assert amounts(run(monkeypatch, chain)) == dict.fromkeys(('bob', 'carol', 'dave'), ['10.000 PIXA'])


WAYS = {
    'a transfer': op('transfer', from_='bob', to='carol', amount=pixa('8'), memo=''),
    'savings of another': op('transfer_to_savings', from_='bob', to='carol', amount=pixa('8'), memo=''),
    'from savings': op('fill_transfer_from_savings', from_='bob', to='carol', amount=pixa('8'), request_id=1, memo=''),
    'a recurrent transfer': op('fill_recurrent_transfer', from_='bob', to='carol', amount=pixa('8'), memo=''),
    'a power up': op('transfer_to_vesting', from_='bob', to='carol', amount=pixa('8')),
    'a power down': op(
        'fill_vesting_withdraw',
        from_account='bob',
        to_account='carol',
        withdrawn=nai('8000', VESTS_NAI),
        deposited=pixa('8'),
    ),
    'a power down kept as PXP': op(
        'fill_vesting_withdraw',
        from_account='bob',
        to_account='carol',
        withdrawn=nai('8000', VESTS_NAI),
        deposited=nai('8000', VESTS_NAI),
    ),
    'an escrow': op(
        'escrow_release',
        from_='bob',
        to='carol',
        agent='agent',
        who='bob',
        receiver='carol',
        escrow_id=1,
        pxs_amount=pxs('0'),
        pixa_amount=pixa('8'),
    ),
    'the fee of an escrow': op('escrow_approved', from_='bob', to='x-x', agent='carol', escrow_id=1, fee=pixa('8')),
}


@pytest.mark.parametrize('way', WAYS)
def test_ways_to_another_account(monkeypatch, way):
    chain = FakeChain().add(2, send('peggy', 'bob', '100.000')).add(3, WAYS[way], trx=BLOCK_LEVEL)
    chain.add(4, send('carol', 'dave', '1.000'))
    found = amounts(run(monkeypatch, chain))
    assert found['carol'] == ['8.000 PIXA'] and found['dave'] == ['1.000 PIXA'], way


def test_an_nft_pays_the_seller_and_the_creator(monkeypatch):
    sale = op(
        'nft_sold',
        seller='carol',
        buyer='bob',
        author='dave',
        permlink='cat',
        edition=1,
        price=pxs('9'),
        royalty=pxs('1'),
    )
    chain = FakeChain().add(2, send('peggy', 'bob', '100.000', STABLE_NAI)).add(3, sale)
    assert amounts(run(monkeypatch, chain)) == {'bob': ['100.000 PXS'], 'carol': ['8.000 PXS'], 'dave': ['1.000 PXS']}


def test_conversions_change_the_asset(monkeypatch):
    chain = FakeChain()
    # PXS to PIXA: a quarter of what bob converts is peggy's
    chain.add(2, send('peggy', 'bob', '10.000', STABLE_NAI))
    fill = op('fill_convert_request', owner='bob', requestid=1, amount_in=pxs('40'), amount_out=pixa('80'))
    chain.add(3, fill, trx=BLOCK_LEVEL)
    chain.add(4, send('bob', 'carol', '80.000'))
    # PIXA to PXS: half of the collateral pays for the PXS
    chain.add(5, send('peggy', 'dave', '25.000'))
    chain.add(
        6,
        op('collateralized_convert', owner='dave', amount=pixa('100'), requestid=7),
        op('collateralized_convert_immediate_conversion', owner='dave', requestid=7, pxs_out=pxs('24')),
    )
    chain.add(7, send('dave', 'erin', '24.000', STABLE_NAI))
    found = amounts(run(monkeypatch, chain))
    assert found['carol'] == ['20.000 PIXA']
    assert found['erin'] == ['12.000 PXS'] and found['dave'] == ['25.000 PIXA', '12.000 PXS']


def test_converting_again_and_again_makes_no_money(monkeypatch):
    """bob gets 10 PXS, worth 20 PIXA, and turns his own money round and round."""
    chain = FakeChain().add(2, send('peggy', 'bob', '10.000', STABLE_NAI))
    for block in range(3, 13):
        trade = {'current_owner': 'bob', 'current_orderid': 1, 'open_owner': 'shop', 'open_orderid': 2}
        chain.add(block, op('fill_order', current_pays=pxs('100'), open_pays=pixa('200'), **trade), trx=0)
        chain.add(block, op('fill_order', current_pays=pixa('200'), open_pays=pxs('100'), **trade), trx=1)
    chain.add(13, send('bob', 'carol', '500.000'), send('bob', 'dave', '500.000', STABLE_NAI))
    found = amounts(run(monkeypatch, chain))
    assert found == {'bob': ['20.000 PIXA', '10.000 PXS'], 'carol': ['20.000 PIXA'], 'dave': ['10.000 PXS']}


def test_payments_between_the_sources_do_not_count(monkeypatch):
    chain = FakeChain().add(2, send('peggy', 'peggy2', '1000.000')).add(3, send('peggy2', 'bob', '10.000'))
    for block in range(4, 14):
        chain.add(block, send('bob', 'carol', '10.000'), send('carol', 'bob', '10.000'))
    found = amounts(run(monkeypatch, chain, '--account', 'peggy2'))
    assert found == dict.fromkeys(('bob', 'carol'), ['10.000 PIXA'])


def test_the_shortest_way_is_shown(monkeypatch):
    chain = FakeChain().add(2, send('peggy', 'bob', '10.000')).add(3, send('bob', 'carol', '1.000'))
    chain.add(4, send('carol', 'dave', '1.000')).add(5, send('peggy', 'carol', '900.000'))
    by_name = {a['account']: a for a in run(monkeypatch, chain)['accounts']}
    assert by_name['carol']['path'] == ['peggy', 'carol'] and by_name['carol']['first'] == '2026-12-03T12:00:00'
    # what dave got had come through bob: peggy paid carol only the day after
    assert by_name['dave']['path'] == ['peggy', 'bob', 'carol', 'dave'] and by_name['dave']['steps'] == 3
    chain.add(6, send('carol', 'dave', '1.000'))
    assert {a['account']: a['steps'] for a in run(monkeypatch, chain)['accounts']} == {'bob': 1, 'carol': 1, 'dave': 2}


def test_a_trade_is_a_tie_not_a_payment(monkeypatch):
    chain = FakeChain().add(2, send('peggy', 'bob', '100.000'))
    for block in (3, 4):
        chain.add(
            block,
            op(
                'fill_order',
                current_owner='bob',
                current_orderid=1,
                current_pays=pixa('20'),
                open_owner='shop',
                open_orderid=2,
                open_pays=pxs('10'),
            ),
        )
    chain.add(5, send('bob', 'carol', '20.000', STABLE_NAI))
    report = run(monkeypatch, chain)
    assert amounts(report) == {'bob': ['100.000 PIXA', '20.000 PXS'], 'carol': ['20.000 PXS']}
    (tie,) = report['links']
    assert (tie['type'], tie['account'], tie['by']) == ('trade', 'shop', 'bob')
    assert (tie['amount'], tie['got']) == ('40.000 PIXA', '20.000 PXS')
    text = printed(monkeypatch, chain)[0]
    assert '40.000 PIXA for 20.000 PXS' in text and 'The other side of a trade is not followed' in text


def test_ties_of_the_source_do_not_depend_on_since(monkeypatch):
    chain = FakeChain()
    chain.add(
        1, op('create_claimed_account', creator='peggy', new_account_name='alt-one'), send('peggy', 'old', '1.000')
    )

    def lend(vests: str) -> tuple[str, dict]:
        return op(
            'delegate_vesting_shares', delegator='peggy', delegatee='alt-two', vesting_shares=nai(vests, VESTS_NAI)
        )

    chain.add(2, lend('9000'), lend('3000'))
    chain.add(
        3, op('delegate_vesting_shares', delegator='peggy', delegatee='gone', vesting_shares=nai('5000', VESTS_NAI))
    )
    chain.add(4, op('delegate_vesting_shares', delegator='peggy', delegatee='gone', vesting_shares=nai('0', VESTS_NAI)))
    chain.add(10, send('peggy', 'bob', '1.000'))
    report = run(monkeypatch, chain, '--since', '2026-12-09')
    assert set(amounts(report)) == {'bob'} and report['since'] == '2026-12-09T00:00:00'
    assert [(e['type'], e['account'], e['amount']) for e in report['links']] == [
        ('created', 'alt-one', None),
        ('lent PXP', 'alt-two', '3.000 PIXA'),
    ]


def market(chain: FakeChain, payers: int) -> FakeChain:
    """An account that `payers` accounts paid long ago, which paid 40 accounts after peggy's money came."""
    for i in range(payers):
        chain.add(1, send(f'payer{i}', 'market', '1.000'))
    chain.add(2, send('peggy', 'market', '50.000'))
    for i in range(40):
        chain.add(3, send('market', f'buyer{i}', '1.000'))
    return chain


def test_a_market_is_listed_but_not_followed(monkeypatch):
    report = run(monkeypatch, market(FakeChain(), 31))
    assert amounts(report) == {'market': ['50.000 PIXA']}
    assert report['accounts'][0]['followed'] is False
    assert report['accounts'][0]['reason'] == 'an exchange or a market'
    assert len(run(monkeypatch, market(FakeChain(), 31), '--follow', '@market')['accounts']) == 41


def test_an_account_that_splits_the_money_is_followed(monkeypatch):
    """It pays many accounts too, but only a few pay it."""
    assert len(run(monkeypatch, market(FakeChain(), 3))['accounts']) == 41


def test_limits_are_said(monkeypatch):
    chain = FakeChain().add(2, send('peggy', 'bob', '10.000'), send('peggy', 'erin', '10.000'))
    chain.add(3, send('bob', 'carol', '10.000'), send('erin', 'null', '4.000'), send('bob', 'dust', '0.001'))
    stopped = run(monkeypatch, chain, '--stop', 'bob')
    assert {a['account']: a['reason'] for a in stopped['accounts']} == {'bob': '--stop', 'erin': None, 'null': 'burned'}
    limited = {a['account']: a['reason'] for a in run(monkeypatch, chain, '--max-accounts', '2')['accounts']}
    assert limited == {
        'bob': None,
        'erin': None,
        'carol': '--max-accounts reached',
        'null': 'burned',
        'dust': '--max-accounts reached',
    }
    follow = run(monkeypatch, chain, '--max-accounts', '2', '--follow', 'carol')
    assert {a['account'] for a in follow['accounts'] if a['followed']} == {'bob', 'erin', 'carol'}
    small = run(monkeypatch, chain, '--min', '1')
    assert 'dust' not in amounts(small) and small['left_out_below_minimum'] == 1
    text, _ = printed(monkeypatch, chain, '--stop', 'bob')
    assert 'Not followed, --stop: @bob\n' in text and 'Not followed, burned: @null\n' in text


def test_names_do_not_hide_what_was_cut_off(monkeypatch):
    chain = FakeChain().add(2, *(send('peggy', f'acct{i}', '999.000') for i in range(5)))
    chain.add(3, send('peggy', 'dust', '0.500'))
    names, notes = printed(monkeypatch, chain, '--names', '--max-accounts', '2')
    assert names == 'acct0\nacct1\n'
    assert 'Not followed, --max-accounts reached: @acct2, @acct3, @acct4\n' in notes
    assert '1 account(s) received less than 1.000 PIXA (--min) and are not listed; 1 of them less than 1 PIXA' in notes


def test_a_high_minimum_hides_nobody_behind_the_small_ones(monkeypatch):
    chain = FakeChain()
    for i in range(20):
        chain.add(2, send('peggy', f'acct{i}', '999.000')).add(3, send(f'acct{i}', 'carol', '999.000'))
    report = run(monkeypatch, chain, '--min', '1000')
    assert amounts(report) == {'carol': ['19980.000 PIXA']} and report['left_out_below_minimum'] == 20
    none = FakeChain().add(2, send('peggy', 'bob', '999.000'))
    assert 'No account received at least 1000.000 PIXA from @peggy.' in printed(monkeypatch, none, '--min', '1000')[0]


def test_accounts_of_the_chain_are_listed_but_not_followed(monkeypatch):
    """The voters decide whom the treasury pays, and the node refuses these names on a blacklist."""
    chain = FakeChain().add(2, send('peggy', 'pixa.omnibus', '10.000'), send('peggy', 'temp', '10.000'))
    chain.add(3, send('pixa.omnibus', 'bob', '5.000'), send('temp', 'carol', '5.000'))
    assert {a['account']: a['followed'] for a in run(monkeypatch, chain)['accounts']} == {
        'pixa.omnibus': False,
        'temp': False,
    }
    names, notes = printed(monkeypatch, chain, '--names')
    assert names == '' and 'the voters decide whom it pays: @pixa.omnibus' in notes


def test_a_history_that_is_not_there_is_not_an_empty_one(monkeypatch):
    chain = FakeChain().add(2, send('peggy', 'bob', '10.000')).add(3, send('bob', 'carol', '10.000'))
    chain.histories['bob'] = []
    (bob,) = run(monkeypatch, chain)['accounts']
    assert bob['followed'] is False and bob['reason'] == 'the node has no history of it'

    chain.histories['peggy'] = []
    err = io.StringIO()
    assert trace.main(['--url', 'x', '--account', 'peggy'], io.StringIO(), err) == 1
    assert 'has no history of @peggy' in err.getvalue()

    chain.history_ends = 27  # an SQL database that is still catching up
    err = io.StringIO()
    assert trace.main(['--url', 'x', '--account', 'peggy'], io.StringIO(), err) == 1
    assert 'do not reach block 28 yet' in err.getvalue()


def test_a_busy_node_does_not_lose_the_report(monkeypatch):
    chain = FakeChain().add(2, send('peggy', 'bob', '10.000'))
    answer, locked = chain.find_accounts, []

    def find_accounts(accounts):
        if accounts == ['bob'] and len(locked) < limit:
            locked.append(accounts)
            return {'error': {'code': -32003, 'message': 'Unable to acquire database lock'}}
        return answer(accounts)

    chain.find_accounts = find_accounts
    limit = 2
    assert run(monkeypatch, chain)['accounts'][0]['holds_now'] == ['8.000 PIXA', '0.500 PXS'] and len(locked) == 2
    limit = 99
    text, notes = printed(monkeypatch, chain)
    assert 'bob      10.000 PIXA  1      ?' in text and 'What the accounts hold now is not in the report' in notes


def test_since_reads_a_time_zone():
    assert trace._since('2027-03-01') == '2027-03-01T00:00:00'
    assert trace._since('2027-03-01T07:40+05:00') == '2027-03-01T02:40:00' == trace._since('2027-03-01T02:40Z')


def test_small_payments_add_up(monkeypatch):
    chain = FakeChain()
    for block in range(2, 12):
        chain.add(block, send('peggy', 'bob', '0.200'))
    chain.add(12, send('bob', 'carol', '2.000'))
    assert amounts(run(monkeypatch, chain, '--min', '1')) == {'bob': ['2.000 PIXA'], 'carol': ['2.000 PIXA']}


def test_long_histories(monkeypatch):
    """The node looks through 2000 operations at a time, and answers with 1000 at most."""
    chain = FakeChain()
    chain.add(1, send('peggy', 'early', '1.000'))
    chain.add(2, *(op('claim_account', creator='peggy') for _ in range(6100)))
    chain.add(3, *(send('peggy', 'bob', '0.010') for _ in range(2300)))
    chain.add(4, *(op('claim_account', creator='peggy') for _ in range(4100)))
    assert amounts(run(monkeypatch, chain)) == {'bob': ['23.000 PIXA'], 'early': ['1.000 PIXA']}
    assert chain.refused == 4


def test_text_and_names(monkeypatch):
    chain = FakeChain().add(2, send('peggy', 'listed', '1234.500'), send('peggy', 'null', '1.000'))
    chain.add(3, op('create_claimed_account', creator='peggy', new_account_name='alt-one'))
    monkeypatch.setattr(trace, 'RpcClient', lambda url, timeout: chain)
    text, names = io.StringIO(), io.StringIO()
    assert trace.main(['--url', 'x', '--account', 'peggy'], text, io.StringIO()) == 0
    text = text.getvalue()
    assert 'listed (restricted)  1,234.500 PIXA' in text and 'peggy > listed' in text
    assert 'alt-one' in text and 'Check each name before you list it.' in text and 'Whom the accounts' not in text
    assert trace.main(['--url', 'x', '--account', 'peggy', '--names'], names, io.StringIO()) == 0
    assert names.getvalue() == 'listed\n'


def test_errors(monkeypatch, capsys):
    chain = FakeChain().add(2, send('peggy', 'bob', '1.000'))
    monkeypatch.setattr(trace, 'RpcClient', lambda url, timeout: chain)
    for args in (
        ['--account', 'nobody'],
        ['--account', 'no such name'],
        ['--account', 'peggy', '--since', 'yesterday'],
        [],
    ):
        with pytest.raises(SystemExit):
            trace.main(['--url', 'x', *args])
    assert 'there is no account @nobody' in capsys.readouterr().err
    chain.get_feed_history = lambda: {'error': {'code': -32601, 'message': 'no such method'}}
    err = io.StringIO()
    assert trace.main(['--url', 'x', '--account', 'peggy'], io.StringIO(), err) == 1
    assert 'no such method' in err.getvalue()
