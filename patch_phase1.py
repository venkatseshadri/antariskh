import re

p = "/home/trading_ceo/projects/atom/src/atom/phase1.py"
with open(p, "r") as f:
    text = f.read()

# 1. Modify vote_vwap_ema
old_vwap = """    if spot > vwap and spot > ema and ema > vwap:
        return 1
    if spot < vwap and spot < ema and ema < vwap:
        return -1
    return 0"""

new_vwap = """    orb_h = _f(ind.get("open_range_high"))
    orb_l = _f(ind.get("open_range_low"))

    # RULE 2: Override lagging EMA if we have pure fast intraday auction breakout vs VWAP
    if orb_h and spot > orb_h and spot > vwap:
        return 1
    if orb_l and spot < orb_l and spot < vwap:
        return -1

    if spot > vwap and spot > ema and ema > vwap:
        return 1
    if spot < vwap and spot < ema and ema < vwap:
        return -1
    return 0"""

text = text.replace(old_vwap, new_vwap)

# 2. Modify classify_regime
old_class = """    tied = [k for k, v in probs.items() if v == best]
    # exact tie (most commonly UP==DOWN on an even bull/bear split) has no honest
    # winner — default to SIDEWAYS rather than silently picking UP via dict order
    winner = tied[0] if len(tied) == 1 else "SIDEWAYS"
    return label_map[winner], round(probs[winner], 2), probs, votes"""

new_class = """    tied = [k for k, v in probs.items() if v == best]
    winner = tied[0] if len(tied) == 1 else "SIDEWAYS"
    
    # RULES 1 & 3: Breakout / ADX Override -- prevent Condor entries in runaway trend
    orb_h = _f(ind.get("open_range_high"))
    orb_l = _f(ind.get("open_range_low"))
    spot = _f(ind.get("spot"))
    adx_val = _f(ind.get("adx")) or 0.0

    if winner == "SIDEWAYS":
        # If massive trending momentum OR broke out of morning range, ban Condor
        if adx_val > 25:
             vwap = _f(ind.get("vwap"))
             if spot and vwap:
                 winner = "UP" if spot > vwap else "DOWN"
                 probs[winner] = 0.99
        elif orb_h and spot and spot > orb_h:
             winner = "UP"
             probs[winner] = 0.99
        elif orb_l and spot and spot < orb_l:
             winner = "DOWN"
             probs[winner] = 0.99
             
    conf = round(probs[winner], 2)
    return label_map[winner], conf, probs, votes"""

text = text.replace(old_class, new_class)

with open(p, "w") as f:
    f.write(text)

