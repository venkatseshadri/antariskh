from elements.broker_session import _shoonya_session
api = _shoonya_session()
res = api.place_order(
    buy_or_sell='B',
    product_type='M',
    exchange='NFO',
    tradingsymbol='NIFTY22SEP26C23850',
    quantity=65,
    discloseqty=0,
    price_type='SL-LMT',
    price=68.40,
    trigger_price=65.15,
    retention='DAY',
    remarks='HYDROGEN_NIFTY_SL'
)
print(res)
