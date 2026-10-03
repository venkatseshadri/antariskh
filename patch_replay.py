import re

p = "/home/trading_ceo/projects/atom/replay.py"
with open(p, "r") as f:
    text = f.read()

# Make it use orbiter_check_exit
text = text.replace("ec = phase1.check_exit(open_position, asof_reader, snap.ts)", "ec = phase1.orbiter_check_exit(open_position, asof_reader, snap, levels_state=None)")

# Fast forward start time to match live ORB formation (09:30+)
text = text.replace('snaps = reader.historical_snapshots(start, end)', 'snaps = [s for s in reader.historical_snapshots(start, end) if s.ts[11:16] > "09:30"]')

with open(p, "w") as f:
    f.write(text)

