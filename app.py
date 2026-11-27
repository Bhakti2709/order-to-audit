#!/usr/bin/env python3
"""Order-to-Audit system for a small food factory. Stdlib only: `python3 app.py`."""
import sqlite3, json, csv, io, hashlib, secrets, os
from decimal import Decimal as D, ROUND_HALF_UP
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse, parse_qs

DB = os.environ.get("DB", "factory.db"); STATE = "Tamil Nadu"; TOL = D("3")
q2 = lambda x: D(x).quantize(D("0.01"), ROUND_HALF_UP)
S = lambda x: f"{D(x):f}"
now = lambda: datetime.now().isoformat(timespec="seconds")
def db():
    c = sqlite3.connect(DB); c.row_factory = sqlite3.Row; return c

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(name PRIMARY KEY, pw, role);
CREATE TABLE IF NOT EXISTS items(id INTEGER PRIMARY KEY, name UNIQUE, kind, unit, avg TEXT DEFAULT '0', price TEXT, hsn TEXT, gst TEXT DEFAULT '5', yield TEXT);
CREATE TABLE IF NOT EXISTS bom(product_id, item_id, qty TEXT);
CREATE TABLE IF NOT EXISTS ledger(id INTEGER PRIMARY KEY, ts, item_id, qty TEXT, rate TEXT, ref, note);
CREATE TABLE IF NOT EXISTS customers(id INTEGER PRIMARY KEY, name UNIQUE, state, gstin);
CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY, cust, salesman, status, ts);
CREATE TABLE IF NOT EXISTS lines(order_id, item_id, qty TEXT, price TEXT);
CREATE TABLE IF NOT EXISTS invoices(id INTEGER PRIMARY KEY, no, order_id, cust, taxable TEXT, cgst TEXT, sgst TEXT, igst TEXT, total TEXT, status, ts, cn);
CREATE TABLE IF NOT EXISTS payments(id INTEGER PRIMARY KEY, cust, amount TEXT, ts);
CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, product_id, planned TEXT, actual TEXT, material TEXT, labour TEXT DEFAULT '0', power TEXT DEFAULT '0', ts);
CREATE TABLE IF NOT EXISTS run_items(run_id, item_id, planned TEXT, actual TEXT);
CREATE TABLE IF NOT EXISTS audit(ts, user, action, detail);
"""
log = lambda c, u, a, d: c.execute("INSERT INTO audit VALUES(?,?,?,?)", (now(), u["name"], a, str(d)))

# ---------- stock ledger: balance is ALWAYS the sum of movements ----------
def stock(c, item):
    return sum((D(r[0]) for r in c.execute("SELECT qty FROM ledger WHERE item_id=?", (item,))), D(0))
def move(c, item, qty, rate, ref, note=""):
    c.execute("INSERT INTO ledger(ts,item_id,qty,rate,ref,note) VALUES(?,?,?,?,?,?)", (now(), item, S(qty), S(rate), ref, note))
def iid(c, name): return c.execute("SELECT id FROM items WHERE name=?", (name,)).fetchone()[0]

def seed(c):
    c.executescript(SCHEMA)
    if c.execute("SELECT 1 FROM users").fetchone(): return
    for n, r in [("sales_a", "salesman"), ("sales_b", "salesman"), ("admin", "admin"), ("prod", "production"), ("acct", "accountant"), ("owner", "owner")]:
        c.execute("INSERT INTO users VALUES(?,?,?)", (n, hashlib.sha256(b"pass123").hexdigest(), r))
    raw = [("Flour", "raw", "kg", "42", 100), ("Cooking oil", "raw", "L", "140", 30), ("Salt and spice mix", "raw", "kg", "200", 5),
           ("200 g pouch", "pack", "piece", "2.50", 500), ("Carton", "pack", "piece", "15", 30)]
    for n, k, u, rate, op in raw:
        i = c.execute("INSERT INTO items(name,kind,unit,avg) VALUES(?,?,?,?)", (n, k, u, rate)).lastrowid; move(c, i, op, rate, "OPENING")
    p = c.execute("INSERT INTO items(name,kind,unit,price,hsn,gst,yield) VALUES('Murukku 200 g','fg','packet','50','2106','5','200')").lastrowid
    move(c, p, 50, 0, "OPENING")
    for n, q in [("Flour", 40), ("Cooking oil", 10), ("Salt and spice mix", "1.2"), ("200 g pouch", 200), ("Carton", 10)]:
        c.execute("INSERT INTO bom VALUES(?,?,?)", (p, iid(c, n), str(q)))
    c.execute("INSERT INTO customers(name,state,gstin) VALUES('Retailer A','Tamil Nadu','33AAAAA0000A1Z5')")
    c.execute("INSERT INTO customers(name,state,gstin) VALUES('Distributor B','Karnataka','29BBBBB0000B1Z5')")
    c.commit()

# ---------- purchases & production ----------
def purchase(c, u, b):
    i, q, r = int(b["item"]), D(b["qty"]), D(b["rate"]); s = stock(c, i)
    avg = (s * D(c.execute("SELECT avg FROM items WHERE id=?", (i,)).fetchone()[0]) + q * r) / (s + q)  # weighted average
    c.execute("UPDATE items SET avg=? WHERE id=?", (S(avg), i)); move(c, i, q, r, "PURCHASE"); log(c, u, "purchase", b); return {"ok": 1}

def production(c, u, b):
    p = int(b["product"]); n = D(b.get("batches", 1)); out = D(b["output"]); dmg = D(b.get("damaged", 0))
    exp = D(c.execute("SELECT yield FROM items WHERE id=?", (p,)).fetchone()[0]) * n
    rid = c.execute("INSERT INTO runs(product_id,planned,actual,material,labour,power,ts) VALUES(?,?,?,?,?,?,?)",
                    (p, S(exp), S(out), "0", S(b.get("labour", 0)), S(b.get("power", 0)), now())).lastrowid
    mat = D(0)
    for r in c.execute("SELECT b.item_id,b.qty,i.name,i.avg FROM bom b JOIN items i ON i.id=b.item_id WHERE product_id=?", (p,)).fetchall():
        plan = D(r[1]) * n
        act = D(b["issued"].get(str(r[0]), plan)) if "pouch" not in r[2] else out + dmg  # pouches = good + damaged
        if stock(c, r[0]) < act: raise ValueError(f"Not enough {r[2]} in stock")
        move(c, r[0], -act, r[3], f"RUN-{rid}"); mat += act * D(r[3])
        c.execute("INSERT INTO run_items VALUES(?,?,?,?)", (rid, r[0], S(plan), S(act)))
    c.execute("UPDATE runs SET material=? WHERE id=?", (S(mat), rid))
    move(c, p, out, mat / out if out else 0, f"RUN-{rid}"); log(c, u, "run", {"id": rid, **b}); return {"run": rid}

def overhead(c, u, b):
    c.execute("UPDATE runs SET labour=?,power=? WHERE id=?", (S(b["labour"]), S(b["power"]), int(b["run"]))); log(c, u, "overhead", b); return {"ok": 1}

# ---------- sales loop ----------
def new_order(c, u, b):
    oid = c.execute("INSERT INTO orders(cust,salesman,status,ts) VALUES(?,?,?,?)", (b["cust"], u["name"], "submitted", now())).lastrowid
    for l in b["lines"]:
        pr = c.execute("SELECT price FROM items WHERE id=? AND kind='fg'", (l["item"],)).fetchone()[0]
        c.execute("INSERT INTO lines VALUES(?,?,?,?)", (oid, l["item"], S(l["qty"]), pr))
    log(c, u, "order", b); return {"id": oid}

def check(c, u, b, q=None):
    oid = (q or {}).get("id") or b["id"]; rows = []
    for item, qty, name in c.execute("SELECT l.item_id,l.qty,i.name FROM lines l JOIN items i ON i.id=l.item_id WHERE order_id=?", (oid,)).fetchall():
        s = stock(c, item); rows.append({"item": name, "qty": qty, "stock": S(s), "short": S(max(D(qty) - s, D(0)))})
    return rows

def status(c, u, oid, frm, to):
    o = c.execute("SELECT status FROM orders WHERE id=?", (oid,)).fetchone()
    if not o or o[0] not in frm: raise ValueError(f"Order must be {'/'.join(frm)}")
    c.execute("UPDATE orders SET status=? WHERE id=?", (to, oid)); log(c, u, to, oid)

def edit(c, u, b):
    status(c, u, b["id"], ("submitted",), "submitted"); c.execute("DELETE FROM lines WHERE order_id=?", (b["id"],))
    for l in b["lines"]:
        pr = l.get("price") or c.execute("SELECT price FROM items WHERE id=?", (l["item"],)).fetchone()[0]
        c.execute("INSERT INTO lines VALUES(?,?,?,?)", (b["id"], l["item"], S(l["qty"]), S(pr)))
    log(c, u, "edit", b); return {"ok": 1}

def approve(c, u, b):
    sh = [r for r in check(c, u, b) if D(r["short"]) > 0]
    if sh: raise ValueError("Insufficient stock: " + ", ".join(f'{r["item"]} short by {r["short"]} (have {r["stock"]})' for r in sh) + ". Edit quantity or reject.")
    status(c, u, b["id"], ("submitted",), "approved"); return {"ok": 1}
reject = lambda c, u, b: (status(c, u, b["id"], ("submitted", "approved"), "rejected"), {"ok": 1})[1]

def invoice(c, u, b):
    status(c, u, b["id"], ("approved",), "invoiced")
    o = c.execute("SELECT * FROM orders WHERE id=?", (b["id"],)).fetchone(); cu = c.execute("SELECT * FROM customers WHERE id=?", (o["cust"],)).fetchone()
    tx = tax = D(0)
    for qty, pr, g in c.execute("SELECT l.qty,l.price,i.gst FROM lines l JOIN items i ON i.id=l.item_id WHERE order_id=?", (o["id"],)).fetchall():
        v = q2(D(qty) * D(pr)); tx += v; tax += q2(v * D(g) / 100)
    inter = cu["state"] != STATE; ig = tax if inter else D(0); cg = D(0) if inter else q2(tax / 2); sg = D(0) if inter else tax - cg
    d = datetime.now(); fy = d.year if d.month >= 4 else d.year - 1; fys = f"{fy}-{str(fy + 1)[2:]}"
    n = c.execute("SELECT COUNT(*) FROM invoices WHERE no LIKE ?", (f"INV/{fys}/%",)).fetchone()[0] + 1; no = f"INV/{fys}/{n:04d}"
    c.execute("INSERT INTO invoices(no,order_id,cust,taxable,cgst,sgst,igst,total,status,ts) VALUES(?,?,?,?,?,?,?,?,?,?)",
              (no, o["id"], o["cust"], S(tx), S(cg), S(sg), S(ig), S(tx + tax), "posted", now())); log(c, u, "invoice", no); return {"invoice": no}

def dispatch(c, u, b):
    sh = [r for r in check(c, u, b) if D(r["short"]) > 0]
    if sh: raise ValueError("Insufficient stock to dispatch")
    status(c, u, b["id"], ("invoiced",), "dispatched"); no = c.execute("SELECT no FROM invoices WHERE order_id=? AND status='posted'", (b["id"],)).fetchone()[0]
    for item, qty, pr in c.execute("SELECT item_id,qty,price FROM lines WHERE order_id=?", (b["id"],)).fetchall(): move(c, item, -D(qty), pr, no, "dispatch")
    return {"ok": 1}

def cancel(c, u, b):  # posted invoices are never deleted: credit note + stock reversal
    o = c.execute("SELECT status FROM orders WHERE id=?", (b["id"],)).fetchone()[0]
    inv = c.execute("SELECT id,no FROM invoices WHERE order_id=? AND status='posted'", (b["id"],)).fetchone()
    if not inv: raise ValueError("No posted invoice")
    cn = "CN/" + inv[1][4:]; c.execute("UPDATE invoices SET status='cancelled',cn=? WHERE id=?", (cn, inv[0]))
    if o == "dispatched":
        for item, qty, pr in c.execute("SELECT item_id,qty,price FROM lines WHERE order_id=?", (b["id"],)).fetchall(): move(c, item, D(qty), pr, cn, "credit note return")
    c.execute("UPDATE orders SET status='cancelled' WHERE id=?", (b["id"],)); log(c, u, "cancel", cn); return {"cn": cn}

def payment(c, u, b):
    c.execute("INSERT INTO payments(cust,amount,ts) VALUES(?,?,?)", (b["cust"], S(b["amount"]), now())); log(c, u, "payment", b); return {"ok": 1}

# ---------- reports ----------
vr = lambda p, a: q2((a - p) / p * 100) if p else D(0)
flag = lambda v: "FLAG" if abs(v) > TOL else ""

def rep(c, u, n, f="", t=""):
    t = t + "~"
    if n == "stock":
        return ["Item", "Kind", "Unit", "Balance", "Avg rate", "Value"], [[r[1], r[2], r[3], S(stock(c, r[0])), q2(r[4]), q2(stock(c, r[0]) * D(r[4]))] for r in c.execute("SELECT id,name,kind,unit,avg FROM items")]
    if n in ("ledger", "purchases"):
        w = " AND l.ref='PURCHASE'" if n == "purchases" else ""
        return ["Time", "Item", "Qty", "Rate", "Source", "Note"], [list(r) for r in c.execute(f"SELECT l.ts,i.name,l.qty,l.rate,l.ref,l.note FROM ledger l JOIN items i ON i.id=l.item_id WHERE l.ts>=? AND l.ts<=?{w} ORDER BY l.id", (f, t))]
    if n in ("sales", "salescust"):
        sql = "SELECT i.no,substr(i.ts,1,10),cu.name,cu.state,i.taxable,i.cgst,i.sgst,i.igst,i.total,i.status FROM invoices i JOIN customers cu ON cu.id=i.cust JOIN orders o ON o.id=i.order_id WHERE i.ts>=? AND i.ts<=?"
        p = [f, t]
        if u["role"] == "salesman": sql += " AND o.salesman=?"; p.append(u["name"])
        R = [list(r) for r in c.execute(sql, p)]
        if n == "sales": return ["Invoice", "Date", "Customer", "State", "Taxable", "CGST", "SGST", "IGST", "Total", "Status"], R
        g = {}
        for r in R:
            if r[9] == "posted": g[r[2]] = g.get(r[2], D(0)) + D(r[8])
        return ["Customer", "Sales (incl. tax)"], [[k, q2(v)] for k, v in g.items()]
    if n == "gst":
        g = {}
        for r in c.execute("SELECT cu.state,i.taxable,i.cgst,i.sgst,i.igst FROM invoices i JOIN customers cu ON cu.id=i.cust WHERE i.status='posted' AND i.ts>=? AND i.ts<=?", (f, t)):
            a = g.setdefault(r[0], [D(0)] * 4)
            for k in range(4): a[k] += D(r[k + 1])
        return ["Place of supply", "Taxable", "CGST", "SGST", "IGST"], [[k, *map(q2, v)] for k, v in g.items()]
    if n == "production":
        R = []
        for r in c.execute("SELECT * FROM runs WHERE ts>=? AND ts<=?", (f, t)).fetchall():
            v = vr(D(r["planned"]), D(r["actual"])); R.append([f"R{r['id']}", "Yield (packets)", r["planned"], r["actual"], S(v), flag(v)])
            for nm, pl, ac in c.execute("SELECT i.name,ri.planned,ri.actual FROM run_items ri JOIN items i ON i.id=ri.item_id WHERE run_id=?", (r["id"],)):
                v = vr(D(pl), D(ac)); R.append([f"R{r['id']}", nm, pl, ac, S(v), flag(v)])
        return ["Run", "Item", "Planned", "Actual", "Var %", "Flag"], R
    if n == "costing":
        R = []
        for r in c.execute("SELECT r.*,i.name pn,i.price FROM runs r JOIN items i ON i.id=r.product_id WHERE r.ts>=? AND r.ts<=?", (f, t)).fetchall():
            tot = D(r["material"]) + D(r["labour"]) + D(r["power"]); cpp = q2(tot / D(r["actual"])); R.append([f"R{r['id']}", r["pn"], q2(r["material"]), r["labour"], r["power"], q2(tot), r["actual"], cpp, q2(D(r["price"]) - cpp)])
        return ["Run", "Product", "Material", "Labour", "Power", "Total", "Good packets", "Cost/packet", "Margin/packet"], R
    if n == "outstanding":
        R = []
        for cid, nm in c.execute("SELECT id,name FROM customers"):
            inv = sum((D(r[0]) for r in c.execute("SELECT total FROM invoices WHERE cust=? AND status='posted'", (cid,))), D(0))
            paid = sum((D(r[0]) for r in c.execute("SELECT amount FROM payments WHERE cust=?", (cid,))), D(0))
            R.append([nm, q2(inv), q2(paid), q2(inv - paid)])
        return ["Customer", "Invoiced", "Paid", "Outstanding"], R
    raise ValueError("Unknown report")

def report(c, u, b, q):
    h, r = rep(c, u, q.get("name", "stock"), q.get("from", ""), q.get("to", "9999"))
    if q.get("fmt") == "csv":
        o = io.StringIO(); w = csv.writer(o); w.writerow(h); w.writerows(r); return o.getvalue(), "text/csv"
    return {"h": h, "r": [[str(x) for x in row] for row in r]}

def dashboard(c, u, b, q):
    ps = rep(c, u, "production")[1]; out = rep(c, u, "outstanding")[1]; co = rep(c, u, "costing")[1]
    return {"orders_today": c.execute("SELECT COUNT(*) FROM orders WHERE ts>=?", (now()[:10],)).fetchone()[0],
            "pending_orders": c.execute("SELECT COUNT(*) FROM orders WHERE status='submitted'").fetchone()[0],
            "stock": {r[0]: r[3] for r in rep(c, u, "stock")[1]}, "variance_alerts": [f"{r[0]} {r[1]} {r[4]}%" for r in ps if r[5]],
            "cost_per_packet": [f"{r[0]}: {r[7]}" for r in co], "outstanding_total": str(sum(D(str(r[3])) for r in out))}

def pdf_invoice(c, u, b, q):
    i = c.execute("SELECT * FROM invoices WHERE id=?", (q["id"],)).fetchone(); cu = c.execute("SELECT * FROM customers WHERE id=?", (i["cust"],)).fetchone()
    L = ["TAX INVOICE" + ("  (CANCELLED " + i["cn"] + ")" if i["status"] == "cancelled" else ""), "Snack Factory, Tamil Nadu  GSTIN 33ZZZZZ0000Z1Z1", f"No: {i['no']}  Date: {i['ts'][:10]}",
         f"To: {cu['name']}  GSTIN {cu['gstin']}  Place of supply: {cu['state']}", "", "Item                HSN   Qty    Rate   Amount"]
    for qty, pr, nm, h in c.execute("SELECT l.qty,l.price,n.name,n.hsn FROM lines l JOIN items n ON n.id=l.item_id WHERE order_id=?", (i["order_id"],)):
        L.append(f"{nm:<19} {h}  {qty:>5} {pr:>6} {q2(D(qty) * D(pr)):>8}")
    L += ["", f"Taxable value: {i['taxable']}"] + [f"{k}: {i[k.lower()]}" for k in ("CGST", "SGST", "IGST") if D(i[k.lower()])] + [f"TOTAL: Rs {i['total']}"]
    e = lambda s: s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    t = ("BT /F1 11 Tf 50 790 Td 16 TL " + " ".join(f"({e(l)}) '" for l in L) + " ET").encode("latin-1", "replace")
    objs = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>", b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
            b"<</Length %d>>stream\n%s\nendstream" % (len(t), t), b"<</Type/Font/Subtype/Type1/BaseFont/Courier>>"]
    o = b"%PDF-1.4\n"; offs = []
    for k, ob in enumerate(objs, 1): offs.append(len(o)); o += b"%d 0 obj\n" % k + ob + b"\nendobj\n"
    x = len(o); o += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % z for z in offs)
    return o + b"trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (len(objs) + 1, x), "application/pdf"

def master(c, u, b, q):
    its = [dict(r) for r in c.execute("SELECT id,name,kind,unit,price FROM items")]
    bom = {}
    for p, i, qty, nm, un in c.execute("SELECT b.product_id,b.item_id,b.qty,i.name,i.unit FROM bom b JOIN items i ON i.id=b.item_id"): bom.setdefault(p, []).append({"id": i, "name": nm, "qty": qty, "unit": un})
    return {"customers": [dict(r) for r in c.execute("SELECT id,name,state FROM customers")], "products": [i for i in its if i["kind"] == "fg"], "items": its, "bom": bom}

def orders(c, u, b, q):
    sql = "SELECT o.id,cu.name,o.salesman,o.status,o.ts FROM orders o JOIN customers cu ON cu.id=o.cust"; p = []
    if u["role"] == "salesman": sql += " WHERE o.salesman=?"; p = [u["name"]]
    R = []
    for r in c.execute(sql + " ORDER BY o.id DESC", p).fetchall():
        ln = ", ".join(f"{x[0]} x {x[1]}" for x in c.execute("SELECT l.qty,i.name FROM lines l JOIN items i ON i.id=l.item_id WHERE order_id=?", (r[0],)))
        inv = c.execute("SELECT id,no FROM invoices WHERE order_id=?", (r[0],)).fetchone()
        R.append({"id": r[0], "cust": r[1], "salesman": r[2], "status": r[3], "lines": ln, "inv": inv[0] if inv else None, "no": inv[1] if inv else ""})
    return R

A, P, ALL = {"admin"}, {"production", "admin"}, {"salesman", "admin", "production", "accountant", "owner"}
ROUTES = {("GET", "/api/master"): (ALL, master), ("POST", "/api/order"): ({"salesman", "admin"}, new_order), ("GET", "/api/orders"): ({"salesman", "admin", "owner"}, orders),
          ("GET", "/api/check"): (A, check), ("POST", "/api/edit"): (A, edit), ("POST", "/api/approve"): (A, approve), ("POST", "/api/reject"): (A, reject),
          ("POST", "/api/invoice"): (A, invoice), ("POST", "/api/dispatch"): (A, dispatch), ("POST", "/api/cancel"): (A, cancel), ("POST", "/api/payment"): (A, payment),
          ("POST", "/api/purchase"): (P, purchase), ("POST", "/api/run"): ({"production"}, production), ("POST", "/api/overhead"): (P, overhead),
          ("GET", "/api/report"): (ALL, report), ("GET", "/api/dashboard"): ({"owner", "admin"}, dashboard), ("GET", "/api/invoice.pdf"): ({"admin", "accountant"}, pdf_invoice)}
SESS = {}

class H(BaseHTTPRequestHandler):
    def send(s, code, body, ct="application/json"):
        body = json.dumps(body, default=str).encode() if isinstance(body, (dict, list)) else body.encode() if isinstance(body, str) else body
        s.send_response(code); s.send_header("Content-Type", ct); s.send_header("Content-Length", str(len(body))); s.end_headers(); s.wfile.write(body)
    def go(s, m):
        u = urlparse(s.path); q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path == "/": return s.send(200, open(os.path.join(os.path.dirname(__file__), "index.html"), encoding="utf-8").read(), "text/html; charset=utf-8")
        if u.path == "/api/ping": return s.send(200, {"ok": 1})
        n = int(s.headers.get("Content-Length", 0)); b = json.loads(s.rfile.read(n)) if n else {}; c = db()
        try:
            if u.path == "/api/login":
                r = c.execute("SELECT * FROM users WHERE name=? AND pw=?", (b.get("user", "").strip().lower(), hashlib.sha256(b.get("pw", "").encode()).hexdigest())).fetchone()
                if not r: return s.send(401, {"error": "Wrong username or password. Use a demo account such as admin / pass123."})
                tk = secrets.token_hex(16); SESS[tk] = {"name": r["name"], "role": r["role"]}; return s.send(200, {"token": tk, "role": r["role"]})
            rt = ROUTES.get((m, u.path)); user = SESS.get(s.headers.get("Authorization") or q.get("token"))
            if not rt: return s.send(404, {"error": "Not found"})
            if not user: return s.send(401, {"error": "Login required"})
            if user["role"] not in rt[0]: return s.send(403, {"error": "Not allowed for your role"})
            res = rt[1](c, user, b, q); c.commit()
            s.send(200, *res) if isinstance(res, tuple) else s.send(200, res)
        except Exception as e: c.rollback(); s.send(400, {"error": str(e)})
        finally: c.close()
    do_GET = lambda s: s.go("GET"); do_POST = lambda s: s.go("POST")
    def log_message(s, *a): pass

def main():
    c = db(); seed(c); c.close(); port = int(os.environ.get("PORT", 8000)); print(f"http://localhost:{port}  logins: sales_a sales_b admin prod acct owner / pass123"); srv = HTTPServer(("", port), H)
    if not os.environ.get("NO_BROWSER"):
        import threading, webbrowser; threading.Timer(1, lambda: webbrowser.open(f"http://localhost:{port}")).start()
    srv.serve_forever()
if __name__ == "__main__": main()
