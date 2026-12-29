"""`pixamind trace`: which accounts received an account's money, directly or through others.

pixamind trace --url https://api.example.org --account NAME [--account NAME2 ...] [--since 2027-03-01]
    [--follow NAME] [--stop NAME] [--busy 30] [--max-accounts 1000] [--min 1] [--names | --json]

For the witnesses who keep the blacklists of hardfork 32: lists every account that got PIXA or PXS
from the given one, step by step, with the amounts. It shows where money went, not who owns an
account: check each name before you put it on a list. See docs/pixamind/TRACE.md.

It reads account histories over the public API of any node (account_history_api), so it needs neither
PAF nor Pixamind's database.
"""

from __future__ import annotations

import argparse
import heapq
import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import count
from math import ceil

from hive.utils.chain import HBD_SYMBOL, HIVE_SYMBOL
from pixamind.tools.jsonrpc import RpcClient

LIQUID, STABLE = HIVE_SYMBOL, HBD_SYMBOL  # PIXA, PXS
ASSETS = (LIQUID, STABLE)
VESTS = 'VESTS'
TREASURY = 'pixa.omnibus'
SYMBOLS = {'@@000000021': LIQUID, '@@000000013': STABLE, '@@000000037': VESTS}

# The operations that move money out of an account, change its asset, or tie it to another account.
OPERATIONS = {
    'transfer': 2,
    'transfer_to_vesting': 3,
    'account_create': 9,
    'create_claimed_account': 23,
    'escrow_release': 29,
    'transfer_to_savings': 32,
    'delegate_vesting_shares': 40,
    'account_create_with_delegation': 41,
    'collateralized_convert': 48,
    'fill_convert_request': 50,
    'fill_vesting_withdraw': 56,
    'fill_order': 57,
    'fill_transfer_from_savings': 59,
    'fill_recurrent_transfer': 83,
    'collateralized_convert_immediate_conversion': 88,
    'escrow_approved': 89,
    'nft_sold': 93,
}
FILTER_LOW = sum(1 << i for i in OPERATIONS.values() if i < 64)
FILTER_HIGH = sum(1 << (i - 64) for i in OPERATIONS.values() if i >= 64)
PAGE = 1000  # the most operations a node returns at once
WINDOW = 2000  # and how many it looks through for them (account_history_api.cpp)
READERS = 4  # windows read at the same time
BUSY_WINDOWS = 20  # how much further back to look only to tell an exchange from a person
WORTH_FOLLOWING = 1000  # thousandths of PIXA: whoever got less is not read, or dust would fill --max-accounts

# Chain order: block, transaction, operation, a virtual operation after the one it comes from.
Key = tuple[int, int, int, int]


@dataclass(frozen=True)
class Payment:
    """Money that goes from one account to another."""

    kind: str
    payer: str
    payee: str
    asset: str
    amount: int  # thousandths, like every amount here
    memo: str = ''


@dataclass(frozen=True)
class Swap:
    """Money of an account that turns into the other asset."""

    owner: str
    asset_in: str
    amount_in: int
    asset_out: str
    amount_out: int


@dataclass(frozen=True)
class Link:
    """What ties two accounts without a payment: an account created, PXP lent, a trade."""

    kind: str
    by: str
    to: str
    asset: str = ''
    amount: int = 0
    got_asset: str = ''  # what came back in a trade
    got: int = 0


@dataclass(frozen=True)
class Event:
    key: Key
    timestamp: str
    trx_id: str
    what: Payment | Swap | Link


@dataclass
class Traced:
    """An account that received money of the source."""

    name: str
    path: list[str]  # the shortest way its money took, from the source to this account
    status: str = 'small'  # got less than WORTH_FOLLOWING; or followed, or a key of REASONS
    at_most: dict[str, int] = field(default_factory=lambda: dict.fromkeys(ASSETS, 0))
    payments: list[dict] = field(default_factory=list)


def _is_tie(what: Payment | Swap | Link) -> bool:
    return isinstance(what, Link) and what.kind != 'trade'


class RpcRefusal(RuntimeError):
    """The node answered with an error."""


class NoHistory(RuntimeError):
    """The node keeps no history of an account, so whom it paid cannot be known."""


def _nai(value: dict | None) -> tuple[str, int]:
    """(symbol, amount) of a NAI amount object, ('', 0) without one."""
    if not isinstance(value, dict):
        return '', 0
    return SYMBOLS.get(value.get('nai'), ''), int(value.get('amount') or 0)


def _part(amount: int, part: int, whole: int) -> int:
    """amount x part / whole, rounded up, and never more than amount."""
    return amount if part >= whole else -(-amount * part // whole)


def read_operation(account: str, op: dict, collateral: dict[int, int], pxp_to_pixa) -> list[Payment | Swap | Link]:
    """What an operation in the history of `account` says about money that leaves this account.

    `collateral` remembers the PIXA of the account's collateralized conversions by request id. Before
    hardfork 31 the node named the PXS and PIXA fields after HBD and HIVE; both names are read."""
    kind = op['type'].removesuffix('_operation')
    v = op['value']
    payments: list[tuple[str, str, tuple[str, int]]] = []  # payer, payee, (asset, amount)
    out: list[Payment | Swap | Link] = []

    if kind in ('transfer', 'transfer_to_savings', 'fill_transfer_from_savings', 'fill_recurrent_transfer'):
        payments.append((v['from'], v['to'], _nai(v['amount'])))
    elif kind == 'transfer_to_vesting':  # a power up; without a receiver it is for the account itself
        payments.append((v['from'], v['to'] or v['from'], _nai(v['amount'])))
    elif kind == 'fill_vesting_withdraw':  # a power down paid to another account
        payments.append((v['from_account'], v['to_account'], _nai(v['deposited'])))
    elif kind == 'escrow_release':
        payments += [
            (v['from'], v['receiver'], _nai(v.get(name) or v.get(old)))
            for name, old in (('pxs_amount', 'hbd_amount'), ('pixa_amount', 'hive_amount'))
        ]
    elif kind == 'escrow_approved':
        payments.append((v['from'], v['agent'], _nai(v['fee'])))
    elif kind == 'nft_sold':  # the creator gets the royalty, the seller the rest
        asset, price = _nai(v['price'])
        royalty = _nai(v['royalty'])[1]
        payments += [(v['buyer'], v['seller'], (asset, price - royalty)), (v['buyer'], v['author'], (asset, royalty))]
    elif kind == 'fill_convert_request':
        out.append(Swap(v['owner'], *_nai(v['amount_in']), *_nai(v['amount_out'])))
    elif kind == 'collateralized_convert':
        collateral[v['requestid']] = _nai(v['amount'])[1]
    elif kind == 'collateralized_convert_immediate_conversion':
        # the collateral is twice what the PXS are worth, so half of it pays for them
        paid = collateral.get(v['requestid'], 0) // 2
        out.append(Swap(v['owner'], LIQUID, paid, *_nai(v.get('pxs_out') or v.get('hbd_out'))))
    elif kind == 'fill_order':
        sides = [(v['current_owner'], _nai(v['current_pays'])), (v['open_owner'], _nai(v['open_pays']))]
        for (owner, gives), (other, gets) in (sides, sides[::-1]):
            if owner != other:
                out += [Swap(owner, *gives, *gets), Link('trade', owner, other, *gives, *gets)]
    elif kind == 'delegate_vesting_shares':
        out.append(Link('lent PXP', v['delegator'], v['delegatee'], LIQUID, pxp_to_pixa(_nai(v['vesting_shares'])[1])))
    elif kind in ('account_create', 'create_claimed_account', 'account_create_with_delegation'):
        out.append(Link('created', v['creator'], v['new_account_name']))

    for payer, payee, (asset, amount) in payments:
        if asset == VESTS:
            asset, amount = LIQUID, pxp_to_pixa(amount)
        if payer != payee and amount > 0:
            out.append(Payment(kind, payer, payee, asset, amount, v.get('memo') or ''))
    return [e for e in out if account in (getattr(e, 'payer', None), getattr(e, 'owner', None), getattr(e, 'by', None))]


class Node:
    """The API calls of the report."""

    def __init__(self, url: str, timeout: float = 60.0):
        self.url, self.timeout = url, timeout
        self.clients: list[RpcClient] = []
        self._own = threading.local()  # an RpcClient belongs to one thread
        self.readers = ThreadPoolExecutor(READERS)
        props = self.call('database_api.get_dynamic_global_properties', {})
        self.block = props.get('last_irreversible_block_num') or props['head_block_number']
        self.time = props['time']
        fund = props.get('total_vesting_fund_pixa') or props.get('total_vesting_fund_hive')
        # PXP counts as the PIXA it stands for, at today's rate
        self._fund, self._shares = _nai(fund)[1], _nai(props['total_vesting_shares'])[1] or 1
        median = self.call('database_api.get_feed_history', {})['current_median_history']
        (_, stable), (_, liquid) = _nai(median['base']), _nai(median['quote'])
        self.price = liquid / stable if stable else 0.0  # PIXA for one PXS
        self._wait_for_history()

    def close(self) -> None:
        self.readers.shutdown()
        for client in self.clients:
            client.close()

    def _wait_for_history(self) -> None:
        """The histories can come from another server than the state of the chain, one that is still catching
        up. Every block has an operation, the reward of its producer."""
        for wait in (2, 4, 8, None):
            if self.call('account_history_api.get_ops_in_block', {'block_num': self.block})['ops']:
                return
            if wait:
                time.sleep(wait)
        raise RuntimeError(f'the account histories on {self.url} do not reach block {self.block} yet: try again later')

    def _client(self) -> RpcClient:
        if not hasattr(self._own, 'client'):
            self._own.client = RpcClient(self.url, self.timeout)
            self.clients.append(self._own.client)
        return self._own.client

    def call(self, method: str, params: dict):
        client = self._client()
        for wait in (1, 3, None):
            reply = client.call(method, params)
            if reply.ok:
                return reply.result
            error = reply.body.get('error') if isinstance(reply.body, dict) else None
            if error is not None:
                message = error.get('message') if isinstance(error, dict) else error
                if not wait or 'Unable to acquire database lock' not in str(message):
                    raise RpcRefusal(f'{method} failed on {self.url}: {message}')
            if wait:  # no connection, or a node that is busy
                time.sleep(wait)
        raise RuntimeError(f'{method} failed on {self.url}: {reply.error or f"HTTP status {reply.status}"}')

    def pxp_to_pixa(self, vests: int) -> int:
        return -(-vests * self._fund // self._shares)

    def value(self, amounts: dict[str, int]) -> float:
        """What the amounts are worth in PIXA at the current price."""
        return amounts[LIQUID] + amounts[STABLE] * self.price

    def windows(self, account: str):
        """The operations of an account that matter here, WINDOW by WINDOW from the newest back."""
        newest = self.call('account_history_api.get_account_history', {'account': account, 'start': -1, 'limit': 1})
        if not newest['history']:  # an account that exists has at least its creation
            raise NoHistory(f'{self.url} has no history of @{account}')
        lasts = list(range(newest['history'][-1][0], -1, -WINDOW))
        for i in range(0, len(lasts), READERS):
            yield from self.readers.map(self._window, [account] * READERS, lasts[i : i + READERS])

    def _window(self, account: str, last: int) -> list:
        """Those among the operations number `last` - WINDOW + 1 to `last` of the account."""
        first = max(last - WINDOW + 1, 0)
        found: list = []
        start = last
        while start >= first:
            params = {
                'account': account,
                'start': start,
                'limit': min(PAGE, start + 1),
                'operation_filter_low': FILTER_LOW,
                'operation_filter_high': FILTER_HIGH,
            }
            try:
                page = self.call('account_history_api.get_account_history', params)['history']
            except RpcRefusal as refusal:  # nothing in the operations it looked through
                more = re.search(r'to continue searching, set start=(\d+)', str(refusal))
                if more is None or int(more.group(1)) >= start:
                    raise
                start = int(more.group(1))
                continue
            found = [entry for entry in page if entry[0] >= first] + found
            if len(page) < params['limit']:
                break
            start = page[0][0] - 1
        return found

    def events_of(self, account: str, after: Key | None = None, busy: int = 0) -> list[Event] | None:
        """What `account` did with its money after the operation `after`, in chain order. None when it
        both pays and is paid by more than `busy` accounts, as an exchange or a market is."""
        found: list[tuple[Key, int, dict]] = []
        pays: set[str] = set()
        paid_by: set[str] = set()
        older = 0  # windows read since the operations up to `after` were reached
        for window in self.windows(account):
            for sequence, item in window:
                key = (item['block'], item['trx_in_block'], item['op_in_trx'], int(item['virtual_op']))
                if item['block'] > self.block:  # made while the report is
                    continue
                if after is None or key > after:
                    found.append((key, sequence, item))
                else:
                    older = max(older, 1)
                if busy:
                    if item['op']['type'] == 'transfer_operation' and item['op']['value']['from'] != account:
                        paid_by.add(item['op']['value']['from'])
                    events = read_operation(account, item['op'], {}, self.pxp_to_pixa)
                    pays.update(e.payee for e in events if isinstance(e, Payment))
            if busy and min(len(pays), len(paid_by)) > busy:
                return None
            if older:
                older += 1
                if not busy or older > BUSY_WINDOWS:
                    break
        found.sort(key=lambda f: f[:2])
        collateral: dict[int, int] = {}
        return [
            Event(key, item['timestamp'], item['trx_id'], what)
            for key, _, item in found
            for what in read_operation(account, item['op'], collateral, self.pxp_to_pixa)
        ]

    def accounts(self, names: list[str]) -> dict[str, dict]:
        """What each account holds now (PXP as PIXA), and whether it is restricted (from hardfork 32 on)."""
        found = {}
        for i in range(0, len(names), 50):
            for a in self.call('database_api.find_accounts', {'accounts': names[i : i + 50]})['accounts']:
                liquid = _nai(a['balance'])[1] + _nai(a['savings_balance'])[1]
                stable = sum(
                    _nai(a.get(name) or a.get(old))[1]
                    for name, old in (('pxs_balance', 'hbd_balance'), ('savings_pxs_balance', 'savings_hbd_balance'))
                )
                pxp = self.pxp_to_pixa(_nai(a['vesting_shares'])[1])
                found[a['name']] = {
                    'holds': {LIQUID: liquid + pxp, STABLE: stable},
                    'transfer_restricted': a.get('transfer_restricted'),
                    'vote_restricted': a.get('vote_restricted'),
                }
        return found


class Trace:
    """Follows money in chain order.

    Money cannot be told apart inside an account, so each account gets an upper bound per asset, the
    most it can have received of the source's money. A payment carries at most that much, however
    much of its own money the payer had, and the payer's bound is not lowered by it. That way no
    account is missed because the payer sent other money first. `_limit` bounds them all, so that
    money which goes in circles, or is converted again and again, does not count twice.
    """

    def __init__(self, node: Node, sources: list[str], since: str = '', **options):
        self.node = node
        self.sources = sources
        self.since = since
        self.follow = set(options.get('follow') or ())
        self.stop = set(options.get('stop') or ())
        self.busy = options.get('busy', 30)
        self.max_accounts = options.get('max_accounts', 1000)
        self.minimum = options.get('minimum', 0)
        self.progress = options.get('progress') or (lambda text: None)
        self.traced: dict[str, Traced] = {}
        self.links: dict[tuple[str, str, str, str], dict] = {}
        self.sent = dict.fromkeys(ASSETS, 0)  # by the sources
        self.converted = dict.fromkeys(ASSETS, 0)  # by traced accounts, into this asset
        self.best_rate = {LIQUID: node.price, STABLE: 1 / node.price if node.price else 0.0}
        self._queue: list = []
        self._order = count()  # keeps the order of events with the same key

    def run(self) -> Trace:
        for source in self.sources:
            self.progress(f'reading @{source}')
            events = self.node.events_of(source)
            # accounts it created and PXP it lent count from its first day on: they hint at who is who
            self._add([e for e in events if e.timestamp >= self.since or _is_tie(e.what)])
        while self._queue:
            event = heapq.heappop(self._queue)[2]
            if isinstance(event.what, Payment):
                self._payment(event, event.what)
            elif isinstance(event.what, Swap):
                self._swap(event.what)
            else:
                self._link(event, event.what)
        return self

    def _add(self, events: list[Event]) -> None:
        for event in events:
            heapq.heappush(self._queue, (event.key, next(self._order), event))

    def _limit(self, asset: str) -> int:
        """The most of the sources' money that can be in this asset: what they sent in it, plus what
        they sent in the other one, converted once at the best rate seen."""
        other = STABLE if asset == LIQUID else LIQUID
        return self.sent[asset] + min(self.converted[asset], ceil(self.sent[other] * self.best_rate[asset]))

    def _credit(self, account: Traced, asset: str, amount: int) -> None:
        account.at_most[asset] = min(account.at_most[asset] + amount, self._limit(asset))

    def _payment(self, event: Event, p: Payment) -> None:
        if p.payee in self.sources:  # also from one source to another: that money has not left them
            return
        if p.payer in self.sources:
            amount, path = p.amount, [p.payer, p.payee]
            self.sent[p.asset] += amount
        else:
            payer = self.traced[p.payer]
            amount, path = min(p.amount, payer.at_most[p.asset]), [*payer.path, p.payee]
        if amount == 0:
            return
        payee = self.traced.setdefault(p.payee, Traced(p.payee, path))
        if len(path) < len(payee.path):
            payee.path = path
        self._credit(payee, p.asset, amount)
        payee.payments.append(
            {
                'block': event.key[0],
                'timestamp': event.timestamp,
                'trx_id': event.trx_id,
                'type': p.kind,
                'from': p.payer,
                'amount': _text(p.amount, p.asset),
                'at_most': _text(amount, p.asset),
                'memo': p.memo,
            }
        )
        if payee.status == 'small' and self.node.value(payee.at_most) >= min(WORTH_FOLLOWING, self.minimum):
            self._follow(payee, event.key)

    def _follow(self, account: Traced, after: Key) -> None:
        followed = sum(a.status == 'followed' for a in self.traced.values())
        if account.name in CHAIN_ACCOUNTS:
            account.status = CHAIN_ACCOUNTS[account.name]
        elif account.name in self.stop:
            account.status = 'stop'
        elif followed >= self.max_accounts and account.name not in self.follow:
            account.status = 'limit'
        else:
            self.progress(f'reading @{account.name} ({followed + 1} followed, {len(self._queue)} operations waiting)')
            try:
                events = self.node.events_of(account.name, after, 0 if account.name in self.follow else self.busy)
            except NoHistory:
                account.status = 'no history'
                return
            account.status = 'busy' if events is None else 'followed'
            self._add(events or [])

    def _swap(self, s: Swap) -> None:
        if s.owner in self.sources or s.asset_in not in ASSETS or s.asset_out not in ASSETS:
            return
        owner = self.traced[s.owner]
        amount = _part(s.amount_out, owner.at_most[s.asset_in], max(s.amount_in, 1))
        self.converted[s.asset_out] += amount
        if min(s.amount_in, s.amount_out) >= 100:  # below 0.1 the rate is mostly rounding
            self.best_rate[s.asset_out] = max(self.best_rate[s.asset_out], s.amount_out / s.amount_in)
        self._credit(owner, s.asset_out, amount)

    def _link(self, event: Event, link: Link) -> None:
        if link.to in self.sources:
            return
        entry = self.links.setdefault(
            (link.kind, link.by, link.to, link.asset),
            {'type': link.kind, 'account': link.to, 'by': link.by, 'asset': link.asset, 'amount': 0, 'got': 0},
        )
        # a loan replaces the one before it; trades add up
        entry['amount'] = link.amount + (entry['amount'] if link.kind == 'trade' else 0)
        entry['got_asset'], entry['got'] = link.got_asset, entry['got'] + link.got
        entry['timestamp'] = event.timestamp

    # ------------------------------------------------------------- results
    def report(self) -> dict:
        listed = [a for a in self.traced.values() if self.node.value(a.at_most) >= self.minimum]
        listed.sort(key=lambda a: (-self.node.value(a.at_most), a.name))
        try:
            now = self.node.accounts([a.name for a in listed])
        except RuntimeError as error:  # everything else is read, which can have taken minutes
            self.progress(f'What the accounts hold now is not in the report: {error}')
            now = {}
        links = [e for e in self.links.values() if e['type'] == 'created' or e['amount'] > 0]
        return {
            'sources': self.sources,
            'since': self.since or None,
            'read_at': self.node.time,
            'block': self.node.block,
            'api': self.node.url,
            'pixa_per_pxs': round(self.node.price, 3),
            'accounts': [
                {
                    'account': a.name,
                    'at_most': _texts(a.at_most),
                    'steps': len(a.path) - 1,
                    'path': a.path,
                    'followed': a.status == 'followed',
                    'reason': REASONS.get(a.status),
                    'holds_now': _texts(now[a.name]['holds']) if a.name in now else None,
                    'transfer_restricted': now.get(a.name, {}).get('transfer_restricted'),
                    'vote_restricted': now.get(a.name, {}).get('vote_restricted'),
                    'first': a.payments[0]['timestamp'],
                    'last': a.payments[-1]['timestamp'],
                    'payments': a.payments,
                }
                for a in listed
            ],
            'minimum': _text(self.minimum, LIQUID),
            'left_out_below_minimum': len(self.traced) - len(listed),
            'too_small_to_follow': sum(a.status == 'small' for a in self.traced.values()),
            'links': [
                {
                    'type': e['type'],
                    'account': e['account'],
                    'by': e['by'],
                    'amount': _text(e['amount'], e['asset']) or None,
                    'got': _text(e['got'], e['got_asset']) or None,
                    'timestamp': e['timestamp'],
                }
                for e in sorted(links, key=lambda e: (e['type'], e['by'], e['account'], e['asset']))
            ],
        }


REASONS = {
    'busy': 'an exchange or a market',
    'stop': '--stop',
    'limit': '--max-accounts reached',
    'no history': 'the node has no history of it',
    'burned': 'burned',
    'treasury': 'the treasury: the voters decide whom it pays',
    'chain': 'an account of the chain, nobody owns it',
}
# Accounts that belong to nobody. The node refuses them on a blacklist.
CHAIN_ACCOUNTS = {'null': 'burned', TREASURY: 'treasury', 'steem.dao': 'treasury', 'temp': 'chain', 'miners': 'chain'}


# ------------------------------------------------------------------ output
def _text(amount: int, asset: str) -> str:
    return f'{amount // 1000}.{amount % 1000:03d} {asset}' if asset else ''


def _texts(amounts: dict[str, int]) -> list[str]:
    return [_text(amount, asset) for asset, amount in amounts.items() if amount]


def _grouped(texts: list[str] | None) -> str:
    """["1234.500 PIXA", "2.000 PXS"] -> "1,234.500 PIXA + 2.000 PXS"."""
    if texts is None:
        return '?'
    parts = (text.split(' ') for text in texts)
    return ' + '.join(f"{int(a.split('.')[0]):,}.{a.split('.')[1]} {asset}" for a, asset in parts) or '-'


def _table(head: list[str], rows: list[list[str]]) -> list[str]:
    widths = [max(len(row[i]) for row in [head, *rows]) for i in range(len(head))]
    return ['  '.join(cell.ljust(w) for cell, w in zip(row, widths, strict=True)).rstrip() for row in [head, *rows]]


def cut_off(report: dict) -> list[str]:
    """What the limits left out, one line for each reason. Never silent: a missing name looks like a clean one."""
    lines = []
    for reason in dict.fromkeys(a['reason'] for a in report['accounts'] if a['reason']):
        names = ', '.join('@' + a['account'] for a in report['accounts'] if a['reason'] == reason)
        lines.append(f'Not followed, {reason}: {names}')
    if report['left_out_below_minimum']:
        text = f"{report['left_out_below_minimum']} account(s) received less than {report['minimum']} (--min) and are not listed"
        small = report['too_small_to_follow']
        lines.append(text + (f'; {small} of them less than 1 {LIQUID}, and not followed' if small else ''))
    return lines


def render(report: dict) -> str:
    sources = ', '.join('@' + s for s in report['sources'])
    accounts = report['accounts']
    lines = [
        f"Money of {sources}{f', sent since {report["since"]}' if report['since'] else ''}",
        f"Read up to block {report['block']} ({report['read_at']} UTC) from {report['api']}",
        f"PXP counts as {LIQUID}. 1 {STABLE} = {report['pixa_per_pxs']:,} {LIQUID}",
        '',
    ]
    if not accounts:
        some = f"at least {report['minimum']}" if report['left_out_below_minimum'] else f'{LIQUID} or {STABLE}'
        lines.append(f'No account received {some} from {sources}.')
    else:
        rows = [
            [
                a['account'] + (' (restricted)' if a['transfer_restricted'] else ''),
                _grouped(a['at_most']),
                str(a['steps']),
                _grouped(a['holds_now']),
                a['first'][:10],
                ' > '.join(a['path']) + (f"  [not followed: {a['reason']}]" if a['reason'] else ''),
            ]
            for a in accounts
        ]
        lines += [f'{len(accounts)} account(s) received some of it:', '']
        lines += _table(['Account', 'At most', 'Steps', 'Holds now', 'First', 'Shortest way'], rows)
    if cut_off(report):
        lines += ['', *cut_off(report)]
    if any(a['reason'] and a['reason'] != REASONS['burned'] for a in accounts):
        lines += [
            '',
            'Whom the accounts that were not followed paid is not in this report. An exchange or a market pays many',
            'people who have nothing to do with the money. To go on through one of them: --follow NAME. When',
            '--max-accounts was reached, a higher one goes on through all of them.',
        ]
    if report['links']:
        lines += ['', 'Other ties, which put no account in the list above:', '']
        rows = [
            [
                e['type'],
                e['account'],
                e['by'],
                ' for '.join(_grouped([amount]) for amount in (e['amount'], e['got']) if amount),
                e['timestamp'][:10],
            ]
            for e in report['links']
        ]
        lines += _table(['Tie', 'Account', 'By', 'Amount', 'Last'], rows)
    if any(e['type'] == 'trade' for e in report['links']):
        lines += [
            '',
            'The other side of a trade is not followed: it paid for what it got. Compare the two amounts. When it',
            'paid far too little, the trade was a payment: run the trace for that account too (--account NAME).',
        ]
    lines += ['', 'The report shows where money went, not who owns an account. Check each name before you list it.']
    return '\n'.join(lines)


def _account(text: str) -> str:
    name = text.strip().lstrip('@').lower()
    if not re.fullmatch(r'[a-z0-9.-]{3,16}', name):
        raise argparse.ArgumentTypeError(f'{text!r} is not an account name')
    return name


def _since(text: str) -> str:
    try:
        when = datetime.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError('expected a UTC date such as 2027-03-01 or 2027-03-01T07:40') from None
    if when.tzinfo is not None:
        when = when.astimezone(UTC)
    return when.strftime('%Y-%m-%dT%H:%M:%S')


def main(argv: list[str], out=sys.stdout, err=sys.stderr) -> int:
    parser = argparse.ArgumentParser(prog='pixamind trace', description=__doc__.splitlines()[0])
    parser.add_argument('--url', required=True, help='JSON-RPC endpoint of a node with account_history_api')
    parser.add_argument(
        '--account', required=True, action='append', type=_account, help='whose money to follow; repeatable'
    )
    parser.add_argument('--since', type=_since, help='only money this account sent from this UTC time on')
    parser.add_argument(
        '--follow', action='append', type=_account, default=[], help='go on through this account, however many it pays'
    )
    parser.add_argument(
        '--stop', action='append', type=_account, default=[], help='list this account but do not go on through it'
    )
    parser.add_argument(
        '--busy',
        type=int,
        default=30,
        help='do not go on through an account that pays, and is paid by, more accounts than this (default 30)',
    )
    parser.add_argument(
        '--max-accounts', type=int, default=1000, help='accounts to go on through at most (default 1000)'
    )
    parser.add_argument(
        '--min',
        type=float,
        default=1.0,
        help=f'do not list accounts that got less than this value in {LIQUID} (default 1)',
    )
    parser.add_argument(
        '--names', action='store_true', help='print only the names of the followed accounts, one per line'
    )
    parser.add_argument('--json', action='store_true', help='print the whole report as JSON, with every payment')
    args = parser.parse_args(argv)
    sources = list(dict.fromkeys(args.account))

    def progress(text: str) -> None:
        print(text, file=err, flush=True)

    node = None
    try:
        node = Node(args.url)
        known = node.accounts(sources)
        for name in sources:
            if name not in known:
                parser.error(f'there is no account @{name}')
        trace = Trace(node, sources, args.since or '', follow=args.follow, stop=args.stop, busy=args.busy,
                      max_accounts=args.max_accounts, minimum=round(args.min * 1000), progress=progress)  # fmt: skip
        report = trace.run().report()
    except RuntimeError as error:
        print(f'pixamind trace: {error}', file=err)
        return 1
    finally:
        if node is not None:
            node.close()

    if args.json:
        print(json.dumps(report, indent=1), file=out)
    elif args.names:
        for a in report['accounts']:
            if a['followed']:
                print(a['account'], file=out)
        for line in cut_off(report):
            print(line, file=err)
        print('Check each name before you list it.', file=err)
    else:
        print(render(report), file=out)
    return 0
