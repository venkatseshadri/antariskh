import re

p = "/home/trading_ceo/projects/neutron/trader.py"
with open(p, "r") as f:
    code = f.read()

new_class = """class NeutronTrader(DynamicLeggingCondorTrader):
    EXPIRY_CADENCE = 'MONTHLY'
    STRIKE_METHOD = 'WING_COUNT'
    WING_STRIKES = WING_STRIKES
    
    # Custom config override for Monthly DTE macro-structure
    @property
    def ORBITER_CFG(self):
        from elements.legacy_orbiter import ORBITER_CFG as base_cfg
        cfg = base_cfg.copy()
        # Monthly strategies have 30 days to absorb 1-day option skew noise.
        # Widen the standard [0.75, 1.25] directional block logic to [0.65, 1.35].
        # The extreme aborts [0.40, 1.80] remain intact for genuine tail risks.
        cfg["gate3.pcr.bull_div_thr"] = 0.65
        cfg["gate3.pcr.bear_div_thr"] = 1.35
        return cfg

    TIER_TAG = "NEUTRON" """

code = re.sub(r'class NeutronTrader\(DynamicLeggingCondorTrader\):\n    EXPIRY_CADENCE = \'MONTHLY\'\n    STRIKE_METHOD = \'WING_COUNT\'\n    WING_STRIKES = WING_STRIKES\n    ORBITER_CFG = ORBITER_CFG\n\n    TIER_TAG = "NEUTRON"', new_class, code)

with open(p, "w") as f:
    f.write(code)

print("Updated NeutronTrader ORBITER_CFG property.")
