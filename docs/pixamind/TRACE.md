# Where an account's money went: `pixamind trace`

A restricted account may have spread its PIXA and PXS over many others before the witnesses named it. This
tool lists every account that received some of it, directly or through others, with the amounts.

**It shows where money went, not who owns an account.** Shops, artists and exchanges receive money too.
Check each name before you put it on a list.

```bash
pixamind trace --url https://api.example.org --account mallory --since 2027-03-01
```

It needs the JSON-RPC API of a node with `account_history_api`, and nothing else: no PAF, no database of
Pixamind, no key. It only reads.

```
Money of @mallory, sent since 2027-03-01T00:00:00
Read up to block 5210400 (2027-03-20T10:15:00 UTC) from https://api.example.org
PXP counts as PIXA. 1 PXS = 1,000.0 PIXA

3 account(s) received some of it:

Account     At most                       Steps  Holds now        First       Shortest way
bob         90,000.000 PIXA + 12.000 PXS  1      10.000 PIXA      2027-03-04  mallory > bob
carol       90,000.000 PIXA               2      90,004.120 PIXA  2027-03-05  mallory > bob > carol
big.market  5,000.000 PIXA                1      750,000.000 PIXA 2027-03-09  mallory > big.market  [not followed: an exchange or a market]

Not followed, an exchange or a market: @big.market

Whom the accounts that were not followed paid is not in this report. An exchange or a market pays many
people who have nothing to do with the money. To go on through one of them: --follow NAME. When
--max-accounts was reached, a higher one goes on through all of them.
```

| Column | |
|---|---|
| At most | the most of the traced money that can have reached the account, see below |
| Steps | on the shortest way the money took. 1: paid by the traced account itself. 2: by one it paid. And so on |
| Holds now | what the account has today, its own money included: liquid, savings and PXP. `?` when the node did not say |
| First | the day the first of it arrived |

`(restricted)` after a name: the `transfer` blacklist holds for it already.

## Options

| Option | |
|---|---|
| `--account NAME` | whose money to follow. Repeat it to follow several as one, so that payments between them do not count |
| `--since DATE` | only money this account sent from this UTC time on. Without it: from its first day on |
| `--follow NAME` | go on through this account, however many it trades with, and past `--max-accounts` |
| `--stop NAME` | list this account, but do not go on through it |
| `--busy 30` | the size from which an account counts as an exchange or a market, see below |
| `--max-accounts 1000` | go on through this many accounts at most |
| `--min 1` | do not list accounts that received less than this, in PIXA |
| `--names` | only the names of the followed accounts, one per line. What was cut off goes to the error output |
| `--json` | everything, with each single payment: block, transaction, amount and memo |

The report says when one of these limits cut something off. An account that `--min` leaves out is still
followed, so nobody hides behind many small ones. Only one that got less than 1 PIXA is not: the report counts them.

## What it follows

Transfers, recurrent transfers and savings; power ups for another account and power downs paid to another;
escrow; and NFT sales, where the seller and the creator are paid. Conversions change the asset: when a traced
account turns PXS into PIXA or PIXA into PXS, what it gets counts as traced as well, in the same
proportion.

Three things are ties, not payments. They come in a table of their own, and they can show who belongs
together: accounts created, PXP lent, and trades on the internal market. Accounts that the traced account
itself created or lent PXP to are shown whatever `--since` says.

**A trade can hide a payment.** The other side of a trade gets traced money, but pays for it, so it is not
followed. The table shows both amounts (`40.000 PIXA for 20.000 PXS`). When the other side paid far too little,
run the trace for it as well: `--account mallory --account NAME`.

**An NFT that is given away is not shown**, whatever it cost. Look at the NFTs of a restricted account separately
([NFT.md](NFT.md)).

The treasury (`pixa.omnibus`, and its old name `steem.dao`), `null`, `temp` and `miners` are listed but not followed. They belong to nobody, and
the node refuses them on a blacklist.

## "At most"

Money in an account cannot be told apart. When bob had 500 PIXA, received 100 from mallory, and then
paid 100 to carol, nobody can say whose they were. The report takes the case that hides nothing: it counts
them as mallory's. So:

* an account that received traced money is never missing because the payer sent other money too;
* the amount is an upper bound, and the amounts of all accounts add up to more than was sent. Do not add them.

No amount is ever higher than what left the traced account, however often the money went in circles. For an
account that converted, the limit is all of it turned into the other asset once, at the best rate seen.

## Exchanges and markets

An exchange receives from many people and pays many. Everyone it pays would end up in the report. So
an account that pays more than 30 accounts **and** is paid by more than 30 is listed, but not followed. An account
that splits money over a hundred new ones pays many but is paid by few, so it is followed.

What went through such an account can only be found by asking who runs it, or by reading its payments: the
memo of a payment to an exchange names the customer (`--json` shows memos), and `--follow NAME` goes on through it.

## Time

A few seconds for an account with a handful of payments, and some minutes when the money went through many
accounts or through ones with a long history: a node looks through 2,000 operations per call, and the tool
makes four calls at a time. Progress goes to the error output, so `> report.txt` keeps the report clean.

The tool stops when the node's account histories end before its last block, as those of an SQL server do that
is still catching up: a payment would be missing without a word.
