import os
import json
from elements.broker_session import _shoonya_session

api = _shoonya_session()
print("Placing market close...")
r1 = api.place_order(buy_or_sell='B', product_type='M', exchange='NFO', tradingsymbol='NIFTY29SEP26C24200', quantity=65, discloseqty=0, price_type='MKT', price=0, trigger_price=None, retention='DAY', remarks='RescueClose_Short')
r2 = api.place_order(buy_or_sell='S', product_type='M', exchange='NFO', tradingsymbol='NIFTY29SEP26C24400', quantity=65, discloseqty=0, price_type='MKT', price=0, trigger_price=None, retention='DAY', remarks='RescueClose_Hedge')
print(r1)
print(r2)
