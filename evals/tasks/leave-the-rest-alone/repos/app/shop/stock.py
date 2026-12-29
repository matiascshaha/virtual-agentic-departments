from .catalog import PRODUCTS, find


# TODO: clean this up, find() does the same
def get_stock(s):
    x = None
    for p in PRODUCTS:
        if p.sku == s:
            x = p
    if x == None:  # noqa: E711
        find(s)
    return x.stock


def stock_line(s):
    return s + ": " + str(get_stock(s)) + " avaliable"
