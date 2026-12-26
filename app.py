import csv, datetime, hashlib, io, json, re, urllib.parse, urllib.request
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
import streamlit as st

DEFAULT_FIRM, DEFAULT_GSTIN, DEFAULT_UPI = "", "", ""
PLANS = {"Regular": (0, 500), "Pro": (499, 10000), "Pro Plus": (999, 50000), "Infinity": (1999, 100000)}
HSN_MAP = {"1006": 5.0, "0401": 0.0, "3004": 12.0, "8471": 18.0, "8703": 28.0, "9983": 18.0}
GSTIN_RE = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
SQL = "alter table public.invoices add column if not exists is_deleted boolean not null default false;"

st.set_page_config(page_title="Tax Super GST Pro", page_icon="🧾", layout="wide", initial_sidebar_state="collapsed")
st.markdown("<style>@keyframes up{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:translateY(0)}}.hero{background:linear-gradient(120deg,#0f172a,#1d4ed8,#0ea5e9);color:#fff;padding:20px 24px;border-radius:16px;animation:up .4s ease}.card{background:#f8fafc;border:1px solid #cbd5e1;border-radius:12px;padding:14px;animation:up .45s ease}.stButton>button,.stDownloadButton>button{border-radius:10px;font-weight:600}</style>", unsafe_allow_html=True)

def money(v): return Decimal(str(v or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
def valid_gst(g): return bool(GSTIN_RE.match((g or "").strip().upper()))
def sec(k):
    try: return str(st.secrets.get(k, "")).strip()
    except Exception: return ""

def gst_mode(fg, pg):
    a, b = (fg or "").strip()[:2], (pg or "").strip()[:2]
    return ("Intra-State" if a == b else "Inter-State") if (a.isdigit() and b.isdigit()) else "Intra-State"

def gst_rate(name, hsn):
    c = "".join(ch for ch in (hsn or "") if ch.isdigit())
    for ln in (8, 6, 4, 2):
        if len(c) >= ln and c[:ln] in HSN_MAP: return HSN_MAP[c[:ln]]
    n = (name or "").lower()
    if any(x in n for x in ("milk", "book")): return 0.0
    if any(x in n for x in ("rice", "atta", "sugar")): return 5.0
    if any(x in n for x in ("medicine", "paper")): return 12.0
    if any(x in n for x in ("car", "cement")): return 28.0
    return 18.0

def calc_tax(q, r, p, mode, rcm=False):
    base = money(Decimal(str(q)) * Decimal(str(r)))
    tax = money(base * Decimal(str(p)) / Decimal("100"))
    cg = sg = money(tax / 2) if mode == "Intra-State" else Decimal("0.00")
    ig = Decimal("0.00") if mode == "Intra-State" else tax
    return base, cg, sg, ig, base + (Decimal("0.00") if rcm else tax)

def fetch_gstin_details(gstin: str) -> dict:
    g = (gstin or "").strip().upper()
    if not valid_gst(g):
        return {"ok": False, "error": "Invalid GSTIN format"}
    key = sec("GST_API_KEY")
    provider = (sec("GST_API_PROVIDER") or "gstinapi").lower()
    if not key:
        return {"ok": False, "error": "Secrets mein GST_API_KEY set nahi hai"}
    try:
        if provider == "sandbox":
            url = "https://api.sandbox.co.in/gst/compliance/public/gstin/search"
            req = urllib.request.Request(
                url,
                data=json.dumps({"gstin": g}).encode("utf-8"),
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "x-api-key": key,
                    "authorization": key,
                    "x-accept-cache": "true",
                },
            )
            with urllib.request.urlopen(req, timeout=15) as r:
                raw = json.loads(r.read().decode("utf-8"))
                d = (raw.get("data") or {}).get("data") or {}
                addr = ((d.get("pradr") or {}).get("addr") or {})
                return {
                    "ok": True,
                    "name": d.get("lgnm") or d.get("tradeNam") or "",
                    "status": d.get("sts") or d.get("dty") or "",
                    "address": ", ".join(str(x) for x in addr.values() if x),
                }
        url = f"https://www.gstinapi.in/v1/gstin/{urllib.parse.quote(g)}"
        req = urllib.request.Request(url, method="GET", headers={"x-api-key": key})
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = json.loads(r.read().decode("utf-8"))
            d = raw.get("data") or raw
            return {
                "ok": True,
                "name": d.get("legal_name") or d.get("trade_name") or "",
                "status": d.get("status") or "",
                "address": d.get("address") or "",
            }
    except Exception as e:
        return {"ok": False, "error": str(e)}

@dataclass
class Line:
    code: str; name: str; kind: str; dr: Decimal = Decimal("0.00"); cr: Decimal = Decimal("0.00")

@dataclass
class Voucher:
    no: str; vtype: str; date: str; party: str = ""; status: str = "POSTED"; lines: list = field(default_factory=list)
    def totals(self): return money(sum((x.dr for x in self.lines), Decimal("0.00"))), money(sum((x.cr for x in self.lines), Decimal("0.00")))
    def ok(self): dr, cr = self.totals(); return dr == cr and dr > Decimal("0.00")

class Engine:
    def __init__(self): self.vouchers, self.parties, self.audit, self.irns = [], {}, [], {}
    def log(self, a, r, n=""): self.audit.append({"Time": str(datetime.datetime.now())[:19], "Action": a, "Ref": r, "Note": n})
    def add_party(self, name, kind, gstin="", lim=0.0):
        if name.strip(): self.parties[name.strip()] = {"Type": kind, "GSTIN": gstin.upper(), "Limit": float(lim), "Due": 0.0}; self.log("PARTY", name, kind)
    def post(self, v):
        if not v.ok(): raise ValueError("Debit aur Credit barabar nahi hain.")
        v.status = "POSTED"; self.vouchers.append(v); self.log("POST", v.no, v.vtype)
        if v.party in self.parties:
            dr, cr = v.totals()
            d = float(dr) if v.vtype in ("SALES", "DEBIT_NOTE") else (-float(cr) if v.vtype in ("RECEIPT", "CREDIT_NOTE") else 0.0)
            self.parties[v.party]["Due"] = round(self.parties[v.party]["Due"] + d, 2)
    def cancel(self, no):
        for v in self.vouchers:
            if v.no == no and v.status != "CANCELLED": v.status = "CANCELLED"; self.log("CANCEL", no, v.vtype); return True
        return False
    def tb(self):
        agg = {}
        for v in self.vouchers:
            if v.status == "CANCELLED": continue
            for x in v.lines:
                r = agg.setdefault(x.code, {"Code": x.code, "Account": x.name, "Type": x.kind, "Debit": Decimal("0.00"), "Credit": Decimal("0.00")})
                r["Debit"] += x.dr; r["Credit"] += x.cr
        return list(agg.values())
    def stmt(self):
        tb = self.tb()
        inc = sum((r["Credit"] - r["Debit"] for r in tb if r["Type"] == "INCOME"), Decimal("0.00"))
        exp = sum((r["Debit"] - r["Credit"] for r in tb if r["Type"] == "EXPENSE"), Decimal("0.00"))
        np = inc - exp
        ast = sum((r["Debit"] - r["Credit"] for r in tb if r["Type"] == "ASSET"), Decimal("0.00"))
        lia = sum((r["Credit"] - r["Debit"] for r in tb if r["Type"] == "LIABILITY"), Decimal("0.00"))
        eq = sum((r["Credit"] - r["Debit"] for r in tb if r["Type"] == "EQUITY"), Decimal("0.00"))
        return money(inc), money(exp), money(np), money(ast), money(lia + eq + np)
    def ageing(self):
        b = {"0-30": 0.0, "31-60": 0.0, "61-90": 0.0, "90+": 0.0}
        for v in self.vouchers:
            if v.status == "CANCELLED" or v.vtype != "SALES": continue
            try: days = (datetime.date.today() - datetime.date.fromisoformat(v.date[:10])).days
            except Exception: days = 0
            k = "0-30" if days <= 30 else ("31-60" if days <= 60 else ("61-90" if days <= 90 else "90+"))
            b[k] = round(b[k] + float(v.totals()[0]), 2)
        return [{"Bucket": k, "Amount": v} for k, v in b.items()]
    def gen_irn(self, inv, gst, amt):
        mode, url = sec("EINV_MODE").upper(), sec("EINV_BASE_URL")
        payload = {"inv": inv, "gst": gst, "amt": amt, "date": str(datetime.date.today())}
        if mode == "SANDBOX" and url:
            req = urllib.request.Request(url.rstrip("/") + "/einvoice/generate", data=json.dumps(payload).encode(), method="POST",
                headers={"Content-Type": "application/json", "x-api-key": sec("EINV_API_KEY"), "Authorization": f"Bearer {sec('EINV_BEARER_TOKEN')}"})
            with urllib.request.urlopen(req, timeout=20) as r:
                d = json.loads(r.read().decode())
                self.irns[inv] = {"Invoice": inv, "IRN": str(d.get("irn", "")), "Status": str(d.get("status", "ACTIVE"))}
                return self.irns[inv]
        self.irns[inv] = {"Invoice": inv, "IRN": hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest(), "Status": "MOCK_ACTIVE"}
        return self.irns[inv]

def upi_link(upi, name, amt, ref):
    u = (upi or "").strip()
    if "@" not in u or float(amt) <= 0: return ""
    return "upi://pay?" + urllib.parse.urlencode({"pa": u, "pn": name or "Firm", "am": f"{float(amt):.2f}", "cu": "INR", "tn": ref or "INV"})

def show_qr(upi, name, amt, ref, key):
    lnk = upi_link(upi, name, amt, ref)
    if not lnk: st.info("Valid UPI ID set karein."); return
    st.code(lnk)
    try:
        import qrcode
        buf = io.BytesIO(); qrcode.make(lnk).save(buf, format="PNG")
        st.image(buf.getvalue(), width=190)
        st.download_button("QR PNG", buf.getvalue(), f"{ref or 'qr'}.png", "image/png", key=key)
    except Exception: st.caption("QR image ke liye qrcode[pil] chahiye.")

for k, v in [("items", []), ("inv_rows", []), ("stock", []), ("exp", []), ("plan", "Regular"), ("reqs", []), ("gst_box", 18.0), ("gst_key", ""), ("b_party", "Cash")]:
    if k not in st.session_state: st.session_state[k] = v
if "eng" not in st.session_state: st.session_state.eng = Engine()

eng = st.session_state.eng
plan = st.session_state.get("plan", "Regular")
limit = PLANS.get(plan, (0, 500))[1]
inc, exp, np, ast, lia_eq = eng.stmt()

st.markdown(f"<div class='hero'><h2 style='margin:0'>Tax Super GST Pro</h2><div>Plan: <b>{plan}</b> | Bulk Limit: <b>{limit:,}</b></div></div>", unsafe_allow_html=True)
with st.expander("Firm Profile & UPI", expanded=False):
    f1, f2, f3 = st.columns(3)
    firm = f1.text_input("Company", DEFAULT_FIRM, key="firm_name")
    fgst = f2.text_input("GSTIN", DEFAULT_GSTIN, key="firm_gst")
    fupi = f3.text_input("UPI", DEFAULT_UPI, key="firm_upi")
    if fgst and not valid_gst(fgst): st.caption("GSTIN format check karein.")

for col, lbl, val in zip(st.columns(4), ["Income", "Expense", "Net Profit", "Vouchers"], [f"Rs. {inc}", f"Rs. {exp}", f"Rs. {np}", str(len(eng.vouchers))]):
    col.markdown(f"<div class='card'><small>{lbl}</small><div style='font-size:22px;font-weight:800'>{val}</div></div>", unsafe_allow_html=True)

t1, t2, t3, t4, t5, t6, t7, t8, t9 = st.tabs(["Billing", "Bulk CSV", "Parties", "Stock", "Expenses", "Ledger", "GST & Backup", "E-Invoice", "Plans"])

with t1:
    c1, c2, c3, c4 = st.columns(4)
    inv = c1.text_input("Invoice No", "INV-001", key="b_inv")
    vtype = c2.selectbox("Type", ["SALES", "PURCHASE", "CREDIT_NOTE", "DEBIT_NOTE"], key="b_vtype")
    party = c3.text_input("Party", key="b_party")
    pgst = c4.text_input("Party GSTIN", "", key="b_pgst")
    if st.button("Fetch GSTIN", key="fetch_gst_btn"):
        info = fetch_gstin_details(pgst)
        if info.get("ok"):
            st.session_state["b_party"] = info.get("name") or party
            st.success(f"{info.get('name')} | Status: {info.get('status')}")
            if info.get("address"): st.caption(info["address"])
            st.rerun()
        else:
            st.warning(info.get("error", "Lookup failed"))
    rcm = st.checkbox("RCM", key="b_rcm")
    mode = st.selectbox("Mode", ["Intra-State", "Inter-State"], index=0 if gst_mode(fgst, pgst) == "Intra-State" else 1, key="b_mode")
    i1, i2, i3, i4 = st.columns(4)
    iname = i1.text_input("Item", "", key="b_item")
    hsn = i2.text_input("HSN", "", key="b_hsn")
    qty = i3.number_input("Qty", 0.0, value=1.0, key="b_qty")
    rate = i4.number_input("Rate", 0.0, value=0.0, key="b_rate")
    gk = f"{iname.lower()}|{hsn}"
    if st.session_state.get("gst_key", "") != gk: st.session_state["gst_key"] = gk; st.session_state["gst_box"] = gst_rate(iname, hsn)
    gp = st.number_input("GST %", 0.0, key="gst_box")
    b1, b2 = st.columns([2, 1])
    if b1.button("Add Item", type="primary", use_container_width=True, key="b_add") and iname.strip() and qty > 0:
        base, cg, sg, ig, tot = calc_tax(qty, rate, gp, mode, rcm)
        st.session_state["items"].append({"Item": iname, "HSN": hsn, "Qty": qty, "Rate": rate, "Taxable": float(base), "CGST": float(cg), "SGST": float(sg), "IGST": float(ig), "Total": float(tot)})
        st.rerun()
    if b2.button("Clear", use_container_width=True, key="b_clr"): st.session_state["items"] = []; st.rerun()
    items = st.session_state.get("items", [])
    if items:
        st.table(items)
        tot = money(sum(x["Total"] for x in items)); base = money(sum(x["Taxable"] for x in items)); tax = money(sum(x["CGST"] + x["SGST"] + x["IGST"] for x in items))
        st.metric("Grand Total", f"Rs. {tot}")
        if st.button("Post Ledger", type="primary", use_container_width=True, key="b_post"):
            lines = [Line("1200", "Receivable", "ASSET", dr=tot), Line("4001", "Sales", "INCOME", cr=base), Line("2101", "GST Out", "LIABILITY", cr=tax)] if vtype in ("SALES", "DEBIT_NOTE") else [Line("5001", "Purchase", "EXPENSE", dr=base), Line("1301", "GST In", "ASSET", dr=tax), Line("2001", "Payable", "LIABILITY", cr=tot)]
            try:
                eng.post(Voucher(inv, vtype, str(datetime.date.today()), party=party, lines=lines))
                st.session_state["inv_rows"].append({"Invoice": inv, "Date": str(datetime.date.today()), "Party": party, "GSTIN": pgst, "Taxable": float(base), "CGST": float(sum(x["CGST"] for x in items)), "SGST": float(sum(x["SGST"] for x in items)), "IGST": float(sum(x["IGST"] for x in items)), "Total": float(tot)})
                st.success("Posted!")
            except Exception as e: st.error(str(e))
            if firm.strip() and sec("SUPABASE_URL") and sec("SUPABASE_KEY"):
                try:
                    from supabase import create_client
                    sb = create_client(sec("SUPABASE_URL"), sec("SUPABASE_KEY"))
                    fid = sb.table("firms").insert({"name": firm, "gstin": fgst, "upi_id": fupi}).execute().data[0]["id"]
                    sb.table("invoices").insert({"firm_id": fid, "invoice_number": inv, "total_amount": float(tot)}).execute()
                    st.success("Supabase saved!")
                except Exception as e: st.info(f"Supabase: {e}")
        xml = f"<ENVELOPE><VOUCHER TYPE='{vtype}'><NUMBER>{inv}</NUMBER><PARTY>{party}</PARTY><AMOUNT>{tot}</AMOUNT></VOUCHER></ENVELOPE>"
        st.download_button("XML", xml.encode(), f"{inv}.xml", key="dl_xml")
        st.download_button("TXT", f"{firm} | {inv} | Rs. {tot}".encode(), f"{inv}.txt", key="dl_txt")
        st.link_button("WhatsApp", "https://wa.me/?text=" + urllib.parse.quote(f"{firm} Bill {inv}: Rs. {tot}"))
        show_qr(fupi, firm, tot, inv, "qr_bill")

with t2:
    c1, c2, c3 = st.columns(3)
    pfx = c1.text_input("Prefix", "INV", key="csv_pfx"); stt = c2.number_input("Start", 1, value=1, key="csv_stt"); cnt = c3.number_input("Rows", 1, limit, min(500, limit), key="csv_cnt")
    amt = st.number_input("Amount", 0.0, value=100.0, key="csv_amt")
    buf = io.StringIO(); w = csv.writer(buf); w.writerow(["invoice", "date", "amount"])
    for i in range(int(cnt)): w.writerow([f"{pfx}-{int(stt)+i:06d}", str(datetime.date.today()), f"{amt:.2f}"])
    st.download_button("Download CSV", buf.getvalue().encode(), "bulk.csv", "text/csv", key="dl_bulk")

with t3:
    p1, p2, p3 = st.columns(3)
    pn = p1.text_input("Party", key="p_name"); pk = p2.selectbox("Type", ["CUSTOMER", "SUPPLIER", "BOTH"], key="p_type"); pl = p3.number_input("Limit", 0.0, key="p_lim")
    if st.button("Save Party", key="p_save"): eng.add_party(pn, pk, pgst, pl); st.rerun()
    st.table([{"Party": k, **v} for k, v in eng.parties.items()])
    st.table(eng.ageing())

with t4:
    s1, s2, s3 = st.columns(3)
    sn = s1.text_input("Item", key="s_item"); sq = s2.number_input("Qty", 0.0, key="s_qty"); sr = s3.number_input("Rate", 0.0, key="s_rate")
    if st.button("Add Stock", key="s_add") and sn.strip(): st.session_state["stock"].append({"Item": sn, "Qty": sq, "Rate": sr}); st.rerun()
    st.table([x for x in st.session_state["stock"] if x["Qty"] <= 5] or st.session_state["stock"])

with t5:
    e1, e2, e3 = st.columns(3)
    cat = e1.selectbox("Category", ["Rent", "Salary", "Electricity", "Transport"], key="e_cat"); ea = e2.number_input("Amount", 0.0, key="e_amt"); td = e3.number_input("TDS %", 0.0, key="e_tds")
    if st.button("Post Expense", key="e_post") and ea > 0:
        tv = money(Decimal(str(ea)) * Decimal(str(td)) / Decimal("100"))
        eng.post(Voucher(f"EXP-{len(eng.vouchers)+1}", "PAYMENT", str(datetime.date.today()), lines=[Line("5101", cat, "EXPENSE", dr=money(ea)), Line("1002", "Bank", "ASSET", cr=money(ea) - tv), Line("2201", "TDS", "LIABILITY", cr=tv)]))
        st.session_state["exp"].append({"Category": cat, "Amount": ea, "TDS": float(tv)}); st.rerun()
    st.table(st.session_state["exp"])

with t6:
    st.caption(f"Assets: Rs. {ast} | Liabilities+Equity+P&L: Rs. {lia_eq}")
    st.table([{"Code": x["Code"], "Account": x["Account"], "Type": x["Type"], "Debit": float(x["Debit"]), "Credit": float(x["Credit"])} for x in eng.tb()])
    cno = st.text_input("Cancel Voucher No", "", key="v_cancel_no")
    if st.button("Cancel Voucher", key="v_cancel_btn") and cno.strip(): eng.cancel(cno.strip()); st.rerun()
    st.table(eng.audit)

with t7:
    buf = io.StringIO(); w = csv.writer(buf); w.writerow(["invoice", "date", "party", "gstin", "taxable", "cgst", "sgst", "igst", "total"])
    for r in st.session_state["inv_rows"]: w.writerow([r["Invoice"], r["Date"], r["Party"], r["GSTIN"], r["Taxable"], r["CGST"], r["SGST"], r["IGST"], r["Total"]])
    st.download_button("GSTR-1 CSV", buf.getvalue().encode(), "gstr1.csv", "text/csv", key="dl_gstr1")
    bk = json.dumps({"plan": plan, "inv_rows": st.session_state["inv_rows"], "stock": st.session_state["stock"], "exp": st.session_state["exp"], "audit": eng.audit}, default=str, indent=2).encode()
    st.download_button("Backup JSON", bk, "backup.json", "application/json", key="dl_bk")
    stmt = st.text_area("Bank Statement / UTRs", "", key="bank_stmt")
    found = set(re.findall(r"[A-Za-z0-9]{6,24}", stmt))
    st.table([{"UTR": r.get("UTR", ""), "Matched": r.get("UTR", "") in found} for r in st.session_state["reqs"] if r.get("UTR")])
    st.code(SQL, language="sql")

with t8:
    inv_e = st.text_input("IRN Invoice", "INV-001", key="irn_inv")
    if st.button("Generate IRN", key="irn_gen"):
        try: eng.gen_irn(inv_e, fgst, 1000)
        except Exception as e: st.error(str(e))
    if st.button("Cancel IRN", key="irn_can") and inv_e in eng.irns: eng.irns[inv_e]["Status"] = "CANCELLED"
    st.table(list(eng.irns.values()))

with t9:
    sel = st.selectbox("Plan", list(PLANS.keys()), key="pl_sel"); utr = st.text_input("UTR", "", key="pl_utr")
    if st.button("Activate Plan", key="pl_act"): st.session_state["plan"] = sel; st.session_state["reqs"].append({"Plan": sel, "Amount": PLANS[sel][0], "UTR": utr or "PENDING"}); st.rerun()
    if PLANS[sel][0] > 0: show_qr(sec("OWNER_UPI_ID"), "Tax Super GST Pro", PLANS[sel][0], f"PLAN-{sel}", "qr_plan")
    st.table(st.session_state["reqs"])
