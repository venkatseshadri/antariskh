#!/usr/bin/env python3
"""
Per-instrument consumer. Reads raw bars from Redis feed:{INSTRUMENT} LIST,
buckets ticks into 1-min OHLCV bars, persists to SQLite, computes multi-TF.

Usage:
    python consumers/instrument_consumer.py --instrument NIFTY
    python consumers/instrument_consumer.py --instrument SENSEX
    python consumers/instrument_consumer.py --instrument MCX

Architecture:
    feed:{INSTRUMENT} → consumer → {instrument}.sqlite (market_data + market_data_multitf)
                                 → PUBLISH bars:{INSTRUMENT}:{tf} (downstream)
"""

import argparse
import json
import sys
import logging
import time
from datetime import datetime
from pathlib import Path
from collections import defaultdict

import redis

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from config.sqlite_schema import open_capture_db, init_schemas, get_sqlite_capture_path
from sim.sim_env import redis_kwargs  # PORCUPINE: redis target (prod 6379 / sim 6380)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [consumer] %(levelname)s %(message)s",
)
log = logging.getLogger("consumer")

TIMEFRAMES = [5, 15, 30, 60, 240, 1440]

# Newest bars scanned per cycle. Producer emits 1-min bars, so this comfortably
# covers a full trading-day catch-up (MCX ≈855 min/day) before the early-break.
HEAD_READ = 1000


# ── 1-min OHLCV bucketing from raw ticks ─────────────────────────────────────


class MinuteBuffer:
    """Buckets raw ticks into 1-min OHLCV bars. Flushes completed bar on minute change."""

    def __init__(self):
        self.bar = None

    def feed(self, bar: dict) -> dict | None:
        """Returns completed bar dict or None if bar still open."""
        minute = bar["timestamp"][:16]  # YYYY-MM-DDTHH:MM
        if self.bar is None:
            ltp = bar.get("close", 0) or 0
            self.bar = {
                "timestamp": minute + ":00",
                "instrument": bar.get("instrument", ""),
                "open": bar.get("open", ltp) or ltp,
                "high": bar.get("high", ltp) or ltp,
                "low": bar.get("low", ltp) or ltp,
                "close": ltp,
                "volume": bar.get("volume", 0) or 0,
                "ltp": ltp,
            }
            return None
        if minute != self.bar["timestamp"][:16]:
            flushed = self.bar
            ltp = bar.get("close", 0) or 0
            self.bar = {
                "timestamp": minute + ":00",
                "instrument": bar.get("instrument", ""),
                "open": bar.get("open", ltp) or ltp,
                "high": bar.get("high", ltp) or ltp,
                "low": bar.get("low", ltp) or ltp,
                "close": ltp,
                "volume": bar.get("volume", 0) or 0,
                "ltp": ltp,
            }
            return flushed
        ltp = bar.get("close", 0) or 0
        self.bar["high"] = max(self.bar["high"], ltp)
        self.bar["low"] = min(self.bar["low"], ltp)
        self.bar["close"] = ltp
        self.bar["volume"] = (self.bar.get("volume", 0) or 0) + (
            bar.get("volume", 0) or 0
        )
        self.bar["ltp"] = ltp
        return None


# ── Multi-TF OHLCV bucket aggregation ────────────────────────────────────────


class BarAggregator:
    """Rolling OHLCV buckets per timeframe. Lightweight, no external indicators.

    Fix (Oct 2026): the previous implementation computed bucket *closure* via
    `(minute+1) % tf == 0`, which only works correctly for tf that evenly
    divides 60 (5/15/30/60). For tf > 60 (240 = 4h, 1440 = daily) the special
    case `minute == 59 and tf > 60` fired every single hour, so what was
    labeled "1440min/daily" rows were actually hourly rows mislabeled as
    daily — silently wrong for both MCX and NIFTY/SENSEX (shared class) the
    whole time this has been running. Replaced with boundary-transition
    detection: a bucket closes (and is returned) the moment a bar belonging
    to a *different* bucket arrives, regardless of tf. This is correct for
    any timeframe including >60min and daily, and naturally handles session
    gaps (e.g. a daily bucket for NIFTY closes when the next trading day's
    first bar arrives, not at some fixed within-day minute).
    """

    def __init__(self):
        self.buckets = {}  # (instrument, tf) -> open bucket dict

    @staticmethod
    def _bucket_key(ts_dt: datetime, tf: int) -> str:
        if tf >= 1440:
            # Daily (or coarser): group by calendar date only.
            return ts_dt.strftime("%Y-%m-%dT00:00:00")
        if tf > 60:
            # e.g. 240min (4h): bucket by minutes-since-midnight, floor to tf.
            minutes_since_midnight = ts_dt.hour * 60 + ts_dt.minute
            bucket_start = (minutes_since_midnight // tf) * tf
            bh, bm = divmod(bucket_start, 60)
            return ts_dt.strftime("%Y-%m-%dT") + f"{bh:02d}:{bm:02d}:00"
        # tf <= 60 and divides the hour evenly (5/15/30/60): original logic.
        bucket_minute = (ts_dt.minute // tf) * tf
        return ts_dt.strftime("%Y-%m-%dT%H:") + f"{bucket_minute:02d}:00"

    def process(self, bar: dict, tf: int) -> dict | None:
        """Returns a COMPLETED bucket dict when a new bucket starts, else None.
        Note: this means a bucket is emitted one bar *after* it actually
        closes (when the first bar of the next bucket arrives) — correct and
        unavoidable without a clock-based flush, and matches how the rest of
        the pipeline already expects "completed bar" semantics.
        """
        ts_dt = datetime.fromisoformat(bar["timestamp"])
        bucket_key = self._bucket_key(ts_dt, tf)

        # Key by instrument too: the MCX consumer feeds 7 contracts through one
        # aggregator — without this they collide into one bucket per timeframe.
        state_key = (bar.get("instrument"), tf)
        current = self.buckets.get(state_key)

        if current is None:
            self.buckets[state_key] = {
                "timestamp": bucket_key,
                "instrument": bar.get("instrument"),
                "timeframe_min": tf,
                "open": bar["open"],
                "high": bar["high"],
                "low": bar["low"],
                "close": bar["close"],
                "volume": bar.get("volume", 0) or 0,
            }
            return None

        if current["timestamp"] == bucket_key:
            current["high"] = max(current["high"], bar["high"])
            current["low"] = min(current["low"], bar["low"])
            current["close"] = bar["close"]
            current["volume"] = (current.get("volume", 0) or 0) + (bar.get("volume", 0) or 0)
            return None

        # New bucket boundary crossed: close the old one, start a new one.
        completed = current
        self.buckets[state_key] = {
            "timestamp": bucket_key,
            "instrument": bar.get("instrument"),
            "timeframe_min": tf,
            "open": bar["open"],
            "high": bar["high"],
            "low": bar["low"],
            "close": bar["close"],
            "volume": bar.get("volume", 0) or 0,
        }
        return completed


# ── Main consumer loop ───────────────────────────────────────────────────────


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--instrument", required=True, choices=["NIFTY", "SENSEX", "MCX"]
    )
    args = parser.parse_args()

    instrument = args.instrument

    # PORCUPINE: resolve via sim_env so SIM_MODE redirects to the sandbox.
    db_path = get_sqlite_capture_path(instrument)

    if instrument == "MCX":
        MCX_CONTRACTS = [
            "GOLD",
            "SILVERMIC",
            "CRUDEOILM",
            "NATGASMINI",
            "ZINCMINI",
            "LEADMINI",
            "ALUMINI",
        ]
        feed_keys = [f"feed:{c}" for c in MCX_CONTRACTS]
    else:
        feed_keys = [f"feed:{instrument}"]

    log.info(
        f"Consumer starting: instrument={instrument}, feeds={feed_keys}, db={db_path}"
    )

    r = redis.Redis(**redis_kwargs())
    r.ping()
    log.info("Redis connected — waiting for producer bars...")

    startup_deadline = time.time() + 60
    while time.time() < startup_deadline:
        if any(r.llen(fk) > 0 for fk in feed_keys):
            total = sum(r.llen(fk) for fk in feed_keys)
            log.info(f"Producer active — {total} total bars queued")
            break
        time.sleep(1)
    else:
        log.warning("No bars after 60s — entering loop anyway (idempotent)")

    conn = open_capture_db(instrument)
    init_schemas(conn)
    log.info("SQLite ready")

    # Per-source high-water marks: {source_name: last_bar_timestamp}.
    # Per-source (not a single scalar) so MCX's 7 contracts don't drop each
    # other's same-minute bars. Stored as one JSON row; a legacy scalar value
    # → start fresh (re-processing is idempotent via INSERT OR REPLACE).
    row = conn.execute(
        "SELECT value FROM consumer_state WHERE key = ?", (f"last_ts:{instrument}",)
    ).fetchone()
    try:
        last_ts = json.loads(row["value"]) if row else {}
        if not isinstance(last_ts, dict):
            last_ts = {}
    except (json.JSONDecodeError, TypeError):
        last_ts = {}
    if last_ts:
        log.info(f"Resuming from checkpoint: {last_ts}")

    aggregator = BarAggregator()
    bar_count = 0
    opt_count = 0

    try:
        while True:
            # ── Process OHLCV bars (existing) ──────────────────────────────────
            all_new_bars = []
            for feed_key in feed_keys:
                src = feed_key[len("feed:") :]
                seen = last_ts.get(src, "")
                # Newest→oldest; stop at the first already-processed bar. Steady
                # state breaks after ~1 entry, independent of the buffer size.
                for raw in r.lrange(feed_key, 0, HEAD_READ):
                    bar = json.loads(raw)
                    if bar["timestamp"] <= seen:
                        break
                    all_new_bars.append(bar)
            all_new_bars.sort(key=lambda b: b["timestamp"])

            for bar in all_new_bars:
                # Producer already aggregated to a completed 1-min bar.
                completed = bar

                # Reject zero/invalid-OHLC bars before they reach raw market_data:
                # a 0 in any price field poisons low-based indicators and reaches
                # the regime agent as spot=0 (A1). feed.py drops lp-less WS ticks,
                # but bars arriving pre-aggregated via the queue need the same guard
                # here — same bug class as #2, sibling write path. (Skipping is safe:
                # the checkpoint advances on later good bars.)
                if ((completed.get("close", 0) or 0) <= 0
                        or (completed.get("low", 0) or 0) <= 0
                        or (completed.get("high", 0) or 0) <= 0
                        or (completed.get("open", 0) or 0) <= 0):
                    continue

                # Write 1-min bar to market_data
                conn.execute(
                    """INSERT OR REPLACE INTO market_data
                       (timestamp, instrument, open, high, low, close, volume, ltp, source)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'feed')""",
                    (
                        completed["timestamp"],
                        completed.get("instrument", instrument),
                        completed["open"],
                        completed["high"],
                        completed["low"],
                        completed["close"],
                        completed.get("volume", 0),
                        completed.get("ltp", 0),
                    ),
                )
                bar_count += 1

                # 2b. Publish 1-min bar for enricher pickup
                r.publish(f"bars:{instrument}:1", json.dumps(completed))

                # 2c. Multi-TF bucket aggregation
                for tf in TIMEFRAMES:
                    bucket = aggregator.process(completed, tf)
                    if bucket is None:
                        continue
                    conn.execute(
                        """INSERT OR REPLACE INTO market_data_multitf
                           (timestamp, instrument, timeframe_min,
                            open, high, low, close, volume)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            bucket["timestamp"],
                            bucket.get("instrument", instrument),
                            tf,
                            bucket["open"],
                            bucket["high"],
                            bucket["low"],
                            bucket["close"],
                            bucket.get("volume", 0),
                        ),
                    )
                    pub_key = f"bars:{instrument}:{tf}"
                    r.publish(pub_key, json.dumps(bucket))

                last_ts[completed.get("instrument", instrument)] = completed[
                    "timestamp"
                ]

            # Commit bar batch immediately — release lock so enricher can write
            # market_data_enriched. Long transaction across option_prices was
            # the root cause of sqlite3.OperationalError: database is locked.
            if all_new_bars:
                conn.execute(
                    "INSERT OR REPLACE INTO consumer_state (key, value) VALUES (?, ?)",
                    (f"last_ts:{instrument}", json.dumps(last_ts)),
                )
                conn.commit()
                if bar_count % 60 == 0:
                    log.info(
                        f"Bars: {bar_count} (ckpt: {last_ts}), Options: {opt_count}"
                    )

            # Option LTPs are written directly to option_prices by feed.py
            # (Redis purge, 06-11). The legacy block that re-synced them here from
            # the feed:{inst}:options:ltp hash + :window key was deleting feed.py's
            # fresh rows (strike NOT IN a now-frozen window) and restoring the stale
            # 06-11 hash snapshot every cycle — the cause of ~19 days of frozen
            # premiums. feed.py is the sole option_prices writer; do not touch it here.

            r.set(
                f"consumer:{instrument}:heartbeat", datetime.now().isoformat(), ex=120
            )
            time.sleep(1 if all_new_bars else 5)

    except KeyboardInterrupt:
        log.info("Shutting down")
    finally:
        conn.commit()
        conn.close()
        log.info(f"Consumer stopped — {bar_count} bars written")


if __name__ == "__main__":
    main()
