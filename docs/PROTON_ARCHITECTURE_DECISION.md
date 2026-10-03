# Proton Architectural Evaluation (2026-08-31)

## Context
During the recent OOP generalization of `Neutron` and `Hydrogen` into `OrbiterCreditSpreadTrader`, Proton was evaluated for a potential migration into the same object model. Proton utilizes the `TraderFactory.create()` for its specific execution logic (opening and closing legs via API), but its state machine is manually maintained in a flat script (`proton_live.py`).

## Findings
Proton's strategy profile (End-of-day Theta Harvest / STBT) is structurally disjoint from the multi-gate intraday pattern of Neutron and Hydrogen. 

1. **Scheduling Paradigm**: Proton does not trigger purely based on internal state changes, but alternates based on the "other index" resolving its weekly expiry. This cross-index triggering logic is not easily represented within a single-index `OrbiterCreditSpreadTrader`.
2. **Aggregated Cross-Side Targets**: Proton incorporates a `HARVEST_50` aggregate logic which assesses PnL across active sides. The `OrbiterCreditSpreadTrader` primarily treats sides as independent directional anchors. Reconciling this inside a shared base would require deep concessions to standard Orbiter isolation rules.
3. **Morph Consolidation**: Proton's phase machine allows for reverting to a `DIRECTIONAL_ANCHOR` from `CONSOLIDATION` if only one leg is closed while the other survives. `OrbiterCreditSpreadTrader` has more rigid directional rules encoded natively for Neutron. 

## Decision
**Explicit Preservation as Functional Separation.**

Rather than shoehorning Proton into `OrbiterCreditSpreadTrader` and polluting the shared logic with Proton-specific exceptions, Proton will remain a separate script containing its own specialized loop. Its common mechanical bounds (the physical order placement and ledger tracking) are already suitably decoupled via the underlying `Elements` OOP framework (`TraderFactory.create()`). 
