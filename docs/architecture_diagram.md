# Architecture Diagram

```mermaid
graph TD;
    A[ANTARIKSH Core] --> B[Modules]
    B --> phase1_atomplus
    B --> sensex_weekly_ic_backtest_costed
    B --> proton_live
    B --> check_pos
    B --> broker_manager
    B --> token_refresh_dual
    B --> test_full_scenario
    B --> cfo_auditor
    B --> format_utils
    B --> verify_sheets
```
