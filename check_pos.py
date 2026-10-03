import os
from elements.broker_session import _shoonya_session

api = _shoonya_session()
positions = api.get_positions()
print(positions)
