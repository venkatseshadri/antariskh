"""Pluggable indicator registry — extension point for new indicator
computations without editing instrument_enricher.py's core logic. Added
2026-08-07, inert until something registers a plugin (empty registry by
default — changes nothing for the live/cron-driven enricher processes
today, across every instrument: NIFTY, SENSEX, and each MCX commodity).

This is shared infrastructure, not tier-specific — instrument_enricher.py
feeds one market_data_enriched table that ATOM (intraday), the overnight
tiers (NEUTRON+/HYDROGEN+/PROTON+, mostly via coarser RV/ADX/ATR signals),
and any future MCX-futures tier all read from. The registry doesn't know or
care which consumer eventually uses a given plugin's output — in practice
new granular indicators (Alligator, anything else) matter most for
intraday/MCX futures decisions, since the overnight tiers mostly consume
structural signals, not indicator-level detail.

Register a new indicator as a plain function:

    from enrichers.lib.indicator_plugins import register

    def alligator(buf, bar, spot, row):
        ...compute jaw/teeth/lips from buf's OHLC history...
        return {"jaw": jaw, "teeth": teeth, "lips": lips}

    register("alligator", alligator)

instrument_enricher.py's enrich_bar() calls compute_all(buf, bar, spot, row)
once per bar, AFTER building its own row from the existing compute_* calls
(pivots/fibs/smc/etc. — all unchanged). Every registered plugin's returned
dict gets JSON-serialized into ONE `plugin_indicators` column (added to
ENRICHED_COLUMNS as a one-time schema change) — adding any number of future
plugins never needs another schema/ALTER TABLE step, only a new plugin
function + a register() call, which can live in its own file.

Each plugin runs in its own try/except — one broken plugin logs and
contributes nothing, rather than crashing the live enrichment process for
every instrument. This is basic fault isolation, not a policy gate;
deliberate review/approval before a plugin's output feeds real trading
decisions is a separate, not-yet-built concern (see antariksh CLAUDE.md /
ELEMENTS_OOP_ARCHITECTURE.md's Extension Points section for the same
caveat on elements.py's HookRegistry)."""
import logging

log = logging.getLogger("enricher")

_REGISTRY: dict = {}


def register(name: str, fn) -> None:
    _REGISTRY[name] = fn


def unregister(name: str) -> None:
    _REGISTRY.pop(name, None)


def registered() -> list:
    return list(_REGISTRY.keys())


def compute_all(buf, bar: dict, spot: float, row: dict) -> dict:
    """Runs every registered plugin, merges results into one dict keyed by
    plugin name. A plugin that raises is logged and skipped — never
    propagates to the caller (enrich_bar runs live, per-bar, for every
    instrument; one bad plugin must not take the whole enrichment process
    down). Empty registry -> empty dict, every call, until something
    registers."""
    result = {}
    for name, fn in _REGISTRY.items():
        try:
            out = fn(buf, bar, spot, row)
            if out:
                result[name] = out
        except Exception as e:
            log.warning(f"Indicator plugin '{name}' failed: {e}")
    return result
