# Read-only execution-quality diagnostics and shadow collection

## Scope

- `backend/execution_quality.py` calculates spread, visible depth, imbalance,
  hypothetical VWAP/slippage and explicitly supplied fee estimates from a single
  L2 snapshot.
- `backend/order_book_collector.py` retrieves public Coinbase Advanced L2
  snapshots for BTC-USD and ETH-USD only. It uses an unauthenticated GET request,
  with a 50-level cap, strict response validation and a client-receipt UTC time.
- The owner-authenticated API stores each collected snapshot in the research
  database and exposes recent snapshots for review.

## Safety boundary

The collector has no API key, account, wallet, signing, order, or trade endpoint.
It does not connect to strategy signals or Paper Trading. Collection is scheduled
by the existing worker watcher (default 300 seconds; minimum 120 seconds), with
two sequential requests per cycle. It runs only while the worker and watchers
are online. Stored snapshots
are observational samples, not continuous or complete historical order-book
reconstruction. The calculator continues to set
`usable_for_execution_decision=false`.

## API

- `POST /api/research/execution-quality/collect?symbol=BTCUSD`
- `POST /api/research/execution-quality/collect?symbol=ETHUSD`
- `GET /api/research/execution-quality/snapshots?symbol=BTCUSD&limit=20`
- `GET /api/research/execution-quality/summary?symbol=BTCUSD&limit=100`

The collection route accepts either the owner dashboard token or the existing
research-worker token. Snapshot history and summary routes require owner
authentication. Collection accepts only BTCUSD/ETHUSD. Snapshot timestamps identify local receipt time,
not an exchange event timestamp. Duplicate payloads with the same symbol and
receipt timestamp are ignored by a unique fingerprint.

## Validation

Run from `backend`:

```powershell
..\worker\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_order_book_collector.py" -v
..\worker\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_execution_quality.py" -v
```

The summary compares observed spread, visible bid/ask depth and depth imbalance over stored samples; it is descriptive only and always marks execution decisions unusable. No current prices, fees, or funding rates are embedded in tests.
