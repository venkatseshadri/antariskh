import os
from elements.broker_session import _shoonya_session

api = _shoonya_session()
ords = api.get_order_book()
print([o for o in ords if o.get('status') == 'TRIGGER_PENDING'])
