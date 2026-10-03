import sys
import json
sys.path.insert(0, "/home/trading_ceo/projects/atom/src")
from atom.broker_session import load_live_api

def main():
    api = load_live_api()
    if not api:
        print("Failed to load API")
        return
    limits = api.get_limits()
    print(json.dumps(limits, indent=2))

if __name__ == "__main__":
    main()
