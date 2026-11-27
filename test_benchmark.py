import os, tempfile
os.environ["DB"] = os.path.join(tempfile.mkdtemp(), "t.db")
import app
from decimal import Decimal as D
c = app.db(); app.seed(c)
U = lambda n, r: {"name": n, "role": r}; adm, prod, sa, sb = U("admin", "admin"), U("prod", "production"), U("sales_a", "salesman"), U("sales_b", "salesman")
I = lambda n: app.iid(c, n); st = lambda n: app.stock(c, I(n)); FG = I("Murukku 200 g")
app.purchase(c, prod, {"item": I("Flour"), "qty": 60, "rate": 45})
r = app.production(c, prod, {"product": FG, "output": 188, "damaged": 6, "issued": {str(I("Flour")): 40, str(I("Cooking oil")): "10.5", str(I("Salt and spice mix")): "1.2", str(I("Carton")): 9}})
assert st("Flour") == 120 and st("Cooking oil") == D("19.5") and st("200 g pouch") == 306 and st("Carton") == 21 and st("Murukku 200 g") == 238
o = app.new_order(c, sa, {"cust": 1, "lines": [{"item": FG, "qty": 150}]})["id"]
app.approve(c, adm, {"id": o}); inv = app.invoice(c, adm, {"id": o}); app.dispatch(c, adm, {"id": o}); assert st("Murukku 200 g") == 88
row = c.execute("SELECT * FROM invoices").fetchone(); assert (row["taxable"], row["cgst"], row["sgst"], row["igst"], row["total"]) == ("7500.00", "187.50", "187.50", "0", "7875.00"), dict(row)
b = app.new_order(c, sb, {"cust": 2, "lines": [{"item": FG, "qty": 120}]})["id"]
assert app.check(c, adm, {"id": b})[0]["short"] == "32"
try: app.approve(c, adm, {"id": b}); assert 0
except ValueError as e: assert "short by 32" in str(e)
app.edit(c, adm, {"id": b, "lines": [{"item": FG, "qty": 30}]}); app.approve(c, adm, {"id": b}); app.invoice(c, adm, {"id": b})
assert c.execute("SELECT igst,cgst FROM invoices WHERE order_id=?", (b,)).fetchone()[:] == ("75.00", "0")
app.payment(c, adm, {"cust": 1, "amount": 4000}); assert {r[0]: r[3] for r in app.rep(c, adm, "outstanding")[1]}["Retailer A"] == D("3875.00")
app.overhead(c, prod, {"run": r["run"], "labour": 1200, "power": 600})
pr = {x[1]: x for x in app.rep(c, adm, "production")[1]}; assert pr["Yield (packets)"][4] == "-6.00" and pr["Yield (packets)"][5] == "FLAG" and pr["Cooking oil"][4] == "5.00" and pr["Cooking oil"][5] == "FLAG"
cost = app.rep(c, adm, "costing")[1][0]; print("cost/packet", cost[7], "margin", cost[8], "total", cost[5])
assert app.pdf_invoice(c, adm, {}, {"id": 1})[0].startswith(b"%PDF"); print("ALL BENCHMARK CHECKS PASS")
