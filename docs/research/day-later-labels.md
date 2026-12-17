# Day-later labels: which ones called a dead coin alive

Data: `labels.jsonl` and `scans.jsonl` to 14 Dec 2026, checked on 16 Dec against the coins' own PumpSwap pools on the chain. A label is right or wrong here by what the pool held at the second the label was written: the last transaction of the canonical pool before that moment gives the exact reserves, and the same rules (`dataset.judge_outcome`) are applied to the price and liquidity they imply. `analysis/label_truth.py` repeats the check on the evaluation population with the public RPC and no key. The population is the one behind the README: first scan within 60 minutes of migration, $5k+ of liquidity, $10k+ of market cap.

Short version: 18 of the 1,524 training labels are wrong, all 18 written on 26 and 29 Oct, and none of the 101 test labels that say a coin survived. Correcting them moves the headline numbers (the logistic model at its training threshold) by a point or less. A third of the test labels have a different fault: they were judged three days after the scan and not one.

## 1. Extent

Evaluation population, labels that say the coin survived (`alive`, `faded`, `graduated`), every one of them checked (one, 4kjruqGH, from its candles):

| scanned | survivors | wrong: the pool says rugged and the quote was off by 2x or more | on the line |
|---|---|---|---|
| 22 to 29 Oct (train) | 484 | 18 (8 alive, 10 faded) | 2 |
| 30 Oct to 16 Nov (test) | 101 | 0 | 0 |
| 17 Nov to 9 Dec | 69 | 0 | 1 |
| 10 to 14 Dec | 32 | 0 | 0 |

"On the line" is a pool worth $1,900 to $2,100 at the check, where the two sources land on either side of the $2,000 rule. Coins whose pool is quoted in another token than SOL (USDC, wrapped BTC; about 2% of the population) were checked in that token. Of the labels that say `rugged`, 566 were read (204 of the 239 in the test window, a random part of the others): 563 agree and 3 are on the line.

Sixteen of the 18 were written on 26 Oct between 04:01 and 10:14 UTC, the other two on 29 Oct at 21:36 and 23:40.

Outside the evaluation population (coins first scanned later than an hour after migration, or already drained at the scan) the same wave hit more labels, and a second fault is far bigger: the pool was empty before the first scan, so its price could not fall another 90%, and it sits just over the $2,000 line (section 4). Random samples of up to 60 labels for each period and outcome, weighted back, coins with a SOL pool only:

| label written | survivors outside the population | wrong quote | under 5 SOL really in the pool |
|---|---|---|---|
| 22 to 29 Oct | 1,396 | about 4% | about 80% |
| 30 Oct to 16 Nov | 729 | about 1% | about 45% |
| 17 Nov to 9 Dec | 446 | none in 93 | about 1% |
| 10 to 14 Dec | 38 | none in 25 | 1 of 25 |

So `alive` and `faded` in `labels.jsonl` before 17 Nov must not be counted as survivors without the population filter. Over all day-1 labels the check found 53 that say survived where the pool says rugged on a quote off by 2x or more, and 39 more, nearly all `alive`, where the pool's own numbers give `faded`.

Of the 3- and 7-day labels that say survived, 80 of each were drawn and 117 of the 160 could be read. About 60% of all such labels carry liquidity from RugCheck's stored report, not from DexScreener; on 43 of the 70 read of those the pool says `rugged`, against 2 of the 47 that rest on DexScreener.

The candle sample that started this (33 coins dead at the check, 23 of them labeled `alive`) is drawn from all coins recorded with $8k+ of liquidity a day later. Ten of the 33 are in the evaluation population, and 9 of those are labeled `rugged` already; the tenth had 694 SOL in its pool at the check and died later in the same hour. The others had been drained before they were scanned, so the evaluation never used them.

## 2. Cause

Not another pool, and not a late label: a dust trade. DexScreener's price is the price of the last trade, whatever its size, and its liquidity is that price times the coins in the pool. A wave of trades on 26 and 29 Oct bought and sold a few thousandths of a coin for 2 lamports, the least a trade can cost, in pools that had been drained a day earlier. Rounded to a whole lamport the price of such a trade is arbitrary, and after a drain the pool holds nearly the whole supply to multiply it by.

- Cp3m6ERy: 0.008422 coins for 2 lamports is 2.375e-07 SOL a coin; the recorded price is 2.372e-07. The pool held 0.29 SOL.
- 12V8r6YK: 973.5M coins and 0.60 SOL in the pool, worth about $2,000 (mostly the pool's virtual reserve); recorded with $80,722 of liquidity.

Of the 72 day-1 labels whose recorded price is 3 times the pool's or more, 71 follow such a trade, and the recorded price is within 5% of that trade's on 70 (61 were written on 26 Oct, 9 on 29 Oct, 1 on 30 Oct). The other one (2GNSytbM, 5 Dec) is a real stale quote, 34 hours old, from RugCheck's stored report after DexScreener had dropped the coin.

Scans read the same kind of quote. All 34 checked scans of 1 and 2 Nov with more liquidity than a pool can hold at their price were of drained pools: the watcher had been down for 27 hours, worked through its old queue some 28 hours after the coins migrated, and recorded pools with 0.3 to 2.6 SOL left, last traded 4 to 7 hours before, at $21,000 to $130,000 of liquidity. They are outside the evaluation population (over 60 minutes after migration) and all labeled `rugged`. Inside it, 329 of the 340 test scans were read: one took a dust quote (3X3NbvF2), and 5 more were off by 2x or more because the coin was being dumped in the same seconds. All six are labeled `rugged`, and with the test and training scans of this kind put right the evaluation does not move (AUC 0.82, precision 86.3%, recall 80.4%, false alarms 29.7%).

## 3. Effect on the published evaluation

Same code, same split (`--split 2026-10-30`, data to 16 Nov), labels corrected on a copy. Logistic regression at the threshold chosen for 10% false alarms on train:

| labels | test rug rate | AUC | precision | recall | false alarms | boosting AUC |
|---|---|---|---|---|---|---|
| as published | 70.3% | 0.81 | 86.1% | 80.3% | 30.7% | 0.86 |
| A: the 18 wrong labels corrected | 70.3% | 0.82 | 86.5% | 80.8% | 29.7% | 0.87 |
| B: A, and the late test labels judged at 25 hours | 64.7% | 0.82 | 82.1% | 83.2% | 33.3% | 0.87 |

The boosting model at p >= 0.5 moves more than the headline: precision 82.8% to 85.4%, recall 88.7% to 87.9%, false alarms 43.6% to 35.6% in A, and 80.5%, 90.0% and 40.0% in B. The hand-written rules hardly move (AVOID in B: precision 83%, recall 14%, false alarms 5%).

The published false alarms were not correct calls in disguise: of the 31, none was a dead coin. At the check 23 held 40 SOL or more, 4 held 10 to 20, one held 5 to 10, and the 3 not quoted in SOL were alive in their own token.

## 4. Two other things the check turned up

**Late labels.** 120 of the 340 test labels (all but one scanned on 30 and 31 Oct) were written a median of 82 hours after the scan, not 24 to 26, while the README says "within 24 hours". Judged by the pool at 25 hours, 19 of the 104 that say `rugged` had not rugged yet (10 faded, 9 alive); none of the late survivors changes. That is row B. The training labels were on time. The 3- and 7-day labels of that period are not what they say: for coins scanned 22 to 29 Oct both were written a median of 15.8 days after the scan, for 30 Oct to 16 Nov a median of 12.9 days, and on time since 17 Nov. Read them as "about two weeks later", and do not compare the two horizons for October coins.

**The $2,000 line sits on an empty pool.** A PumpSwap pool prices itself with 17.58 SOL of virtual reserve on top of what is in it, so a pool with nothing left still shows $1,880 of market cap at $107 a SOL and $1,200 at $68. With SOL at $96 to $107 in late October, pools with 1 to 5 SOL really left came out just over the line as `faded`; later, with SOL lower, the same pools come out `rugged`. In the population 80 training survivors and 8 test survivors had under 5 SOL left (10 + 8 of the 80 are the wrong quotes above). Counting all of those as drained changes more than the wrong quotes do: test rug rate 72.6%, AUC 0.78, precision 85.4%, recall 75.7%, false alarms 34.4%. That is a change of definition, not a correction, and it has not been made.

## 5. The fix for new labels

`dataset.confirm_outcome`, used by every labeling pass (horizons 1, 3 and 7 and `pumpscan.py autolabel`): when the quote says a coin survived, the reserves of its canonical pool are read from the chain, one RPC call, and the outcome is judged on those. A pool that cannot be read, or contradicts a quote of some other pool, or does not exist (a coin not launched on pump.fun) gives no label; the coin is asked about again later. A label keeps the dollars of SOL really in the pool (`pool_quote_usd`), and the quote when it was off by more than a factor of two. Only about a quarter of the labels say survived, so the extra cost is about 45 calls a day out of 14,000.

What it does not do: the labels already written stay as they are (the file is append-only and the latest row wins, so a corrected row can be appended if the owner wants it), and the definition of a rug is unchanged.
