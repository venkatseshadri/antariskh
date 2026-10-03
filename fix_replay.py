import re

p = "/home/trading_ceo/projects/atom/replay.py"
with open(p, "r") as f:
    text = f.read()

text = text.replace(
    'new_state, decision, order = phase1.cycle(fsm_state, snap)',
    'new_state, decision, order = phase1.cycle(fsm_state, snap, im=None)'
)
text = text.replace(
    'intent, structure = decide(fsm_state, regime, conf, snap.ts)',
    'intent, structure = decide(fsm_state, regime, conf, snap.ts, allow_sideways_entry=True)'
)
with open(p, "w") as f:
    f.write(text)

p2 = "/home/trading_ceo/projects/atom/src/atom/phase1.py"
with open(p2, "r") as f:
    t2 = f.read()
t2 = t2.replace(
    'intent, structure = decide(fsm_state, regime, conf, snap.ts)',
    'intent, structure = decide(fsm_state, regime, conf, snap.ts, allow_sideways_entry=True)'
)
with open(p2, "w") as f:
    f.write(t2)
