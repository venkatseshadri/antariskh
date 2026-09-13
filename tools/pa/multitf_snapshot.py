from typing import Dict


def snapshot_multitf(timestamp: str, index_name: str = "NIFTY") -> Dict:
    """Get raw OHLCV across all timeframes at a specific moment.

    Used for analyzing market structure across timeframes.
    PA researcher reads raw data and reasons about PHASES.

    Reads from market_data_multitf (v4 aggregated rolling bars).

    Args:
        timestamp: ISO timestamp (e.g., "2026-05-15 12:30:00")
        index_name: NIFTY or SENSEX

    Returns:
        {
            "success": True,
            "timestamp": "2026-05-15 12:30:00",
            "multitf": {
                "5min": {"open": 25280, "high": 25320, "low": 25275, "close": 25300, "volume": 9000, "adx": 35, "rsi": 72, "st": "BULLISH"},
                "15min": {...},
                "30min": {...},
                "60min": {...},
                "240min": {...},
                "1440min": {...}
            }
        }
    """
    try:
        import duckdb
        from pathlib import Path

        # Use v4 per-index database with rolling multi-TF aggregates
        db_path = Path(
            f"/home/trading_ceo/projects/varaha/data/market_data_multitf_{index_name.lower()}.duckdb"
        )
        if not db_path.exists():
            return {
                "success": False,
                "message": f"V4 multi-TF database not found at {db_path}",
            }

        db = duckdb.connect(str(db_path), read_only=True)

        timeframes = [5, 15, 30, 60, 240, 1440]
        multitf = {}

        for tf_min in timeframes:
            # Query for bars where timestamp is <= query timestamp, order by descending
            # Gets the latest bar up to the query timestamp
            result = db.execute(
                f"""
                SELECT timestamp, open, high, low, close, volume,
                       sma20, sma50, sma200, rsi, atr, macd, macd_signal, macd_histogram,
                       adx, di_plus, di_minus, bb_upper, bb_middle, bb_lower, obv, cmf, cci
                FROM market_data_multitf
                WHERE timeframe_min = ? AND index_name = ? AND timestamp <= ?
                ORDER BY timestamp DESC
                LIMIT 1
                """,
                (tf_min, index_name, timestamp),
            ).fetchone()

            if result:
                multitf[f"{tf_min}min"] = {
                    "timestamp": result[0],
                    "open": result[1],
                    "high": result[2],
                    "low": result[3],
                    "close": result[4],
                    "volume": result[5],
                    # Batch 1: Gap-Capable
                    "sma20": result[6],
                    "sma50": result[7],
                    "sma200": result[8],
                    "rsi": result[9],
                    "atr": result[10],
                    "macd": result[11],
                    "macd_signal": result[12],
                    "macd_histogram": result[13],
                    # Batch 2: Gap-Sensitive
                    "adx": result[14],
                    "di_plus": result[15],
                    "di_minus": result[16],
                    "bb_upper": result[17],
                    "bb_middle": result[18],
                    "bb_lower": result[19],
                    "obv": result[20],
                    "cmf": result[21],
                    "cci": result[22],
                }
            else:
                multitf[f"{tf_min}min"] = {
                    "timestamp": timestamp,
                    "open": None,
                    "high": None,
                    "low": None,
                    "close": None,
                    "volume": None,
                    "sma20": None,
                    "sma50": None,
                    "sma200": None,
                    "rsi": None,
                    "atr": None,
                    "macd": None,
                    "macd_signal": None,
                    "macd_histogram": None,
                    "adx": None,
                    "di_plus": None,
                    "di_minus": None,
                    "bb_upper": None,
                    "bb_middle": None,
                    "bb_lower": None,
                    "obv": None,
                    "cmf": None,
                    "cci": None,
                }

        db.close()

        return {
            "success": True,
            "timestamp": timestamp,
            "index": index_name,
            "multitf": multitf,
        }

    except Exception as e:
        return {"success": False, "message": f"Failed to snapshot multi-TF: {str(e)}"}
