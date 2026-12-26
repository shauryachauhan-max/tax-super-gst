import csv
import datetime
import hashlib
import io
import json
import urllib.parse
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
import streamlit as st

st.set_page_config(page_title="Tax Super GST Pro", page_icon="🧾", layout="wide")

PLANS = {
    "Regular": (0, 500, "Free"),
    "Pro": (499, 10000, "Rs. 499/mo"),
    "Pro Plus": (999, 50000, "Rs. 999/mo"),
    "Infinity": (1999, 100000, "Rs. 1,999/mo"),
}
HSN_MAP = {"1006": 5.0, "0401": 0.0, "3004": 12.0, "8471": 18.0, "8703": 28.0, "9983": 18.0}


def money(v):
    return Decimal(str(v or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


@dataclass
class Line:
    code: str
    name: str
    kind: str
    dr: Decimal = Decimal("0.00")
    cr: Decimal = Decimal("0.00")


@dataclass
class Voucher:
    no: str
    vtype: str
    date: str
    lines: list = field(default_factory=list)

    def ok(self):
        return sum((x.dr for x in self.lines), Decimal("0.00")) == sum(
            (x.cr for x in self.lines), Decimal("0.00")
        )


class Engine:
    def __init__(self):
        self.vouchers = []
        self.audit = []

    def post(self, v):
        if not v.ok():
            raise ValueError("Debit aur Credit barabar nahi hain.")
        self.vouchers.append(v)
        self.audit.append(
            {"time": str(datetime.datetime.now())[:19], "voucher": v.no, "type": v.vtype}
        )

    def tb(self):
        d = {}
        for v in self.vouchers:
            for x in v.lines:
                r = d.setdefault(
                    x.code,
                    {
                        "code": x.code,
                        "name": x.name,
                        "kind": x.kind,
                        "dr": Decimal("0.00"),
                        "cr": Decimal("0.00"),
                    },
                )
                r["dr"] += x.dr
                r["cr"] += x.cr
        return list(d.values())


def gst_rate(name, hsn):
    c = "".join(ch for ch in (hsn or "") if ch.isdigit())
    for k in (c[:8], c[:6], c[:4], c[:2]):
        if k in HSN_MAP:
            return HSN_MAP[k]
    n = (name or "").lower()
    if "milk" in n or "book" in n:
        return 0.0
    if "rice" in n or "atta" in n:
        return 5.0
    if "medicine" in n:
        return 12.0
    if "car" in n:
        return 28.0
    return 18.0


def gst_mode(fg, pg):
    a, b = (fg or "")[:2], (pg or "")[:2]
    return ("Intra-State" if a == b else "Inter-State") if (a.isdigit() and b.isdigit()) else "Intra-State"


def sec(k):
    try:
        return str(st.secrets.get(k, "")).strip()
    except Exception:
        return ""


def upi_qr(upi, name, amt, ref, key):
    u = (upi or "").strip()
    if "@" not in u or float(amt) <= 0:
        st.info("Valid UPI ID daalein.")
        return
    link = "upi://pay?" + urllib.parse.urlencode(
        {"pa": u, "pn": name or "Firm", "am": f"{float(amt):.2f}", "cu": "INR", "tn": ref or "INV"}
    )
    st.code(link)
    try:
        import qrcode

        buf = io.BytesIO()
        qrcode.make(link).save(buf, format="PNG")
        st.image(buf.getvalue(), width=200)
        st.download_button("QR PNG", buf.getvalue(), f"{ref or 'qr'}.png", "image/png", key=key)
    except Exception:
        st.caption("QR image ke liye qrcode[pil] chahiye.")


for k, v in [
    ("items", []),
    ("exp", []),
    ("plan", "Regular"),
    ("reqs", []),
    ("gst_box", 18.0),
    ("gst_key", ""),
]:
    if k not in st.session_state:
        st.session_state[k] = v
if "eng" not in st.session_state:
    st.session_state.eng = Engine()
eng = st.session_state.eng

with st.sidebar:
    firm = st.text_input("Company Name", "")
    fgst = st.text_input("Firm GSTIN", "")
    fupi = st.text_input("Customer UPI", "")
    cur_plan = st.session_state.get("plan", "Regular")
    st.info(f"Plan: {cur_plan} | Limit: {PLANS[cur_plan][1]:,}")

st.title("Tax Super GST Pro")
t1, t2, t3, t4, t5, t6 = st.tabs(["Billing", "Bulk CSV", "Expenses", "Ledger", "E-Invoice", "Plans"])

with t1:
    inv = st.text_input("Invoice No", "")
    party = st.text_input("Party Name", "")
    pgst = st.text_input("Party GSTIN", "")
    mode = st.selectbox(
        "Mode",
        ["Intra-State", "Inter-State"],
        index=0 if gst_mode(fgst, pgst) == "Intra-State" else 1,
    )
    c1, c2, c3, c4 = st.columns(4)
    iname = c1.text_input("Item", "")
    hsn = c2.text_input("HSN", "")
    qty = c3.number_input("Qty", 0.0, value=1.0)
    rate = c4.number_input("Rate", 0.0, value=0.0)
    k = f"{iname.strip().lower()}|{hsn.strip()}"
    if st.session_state.get("gst_key", "") != k:
        st.session_state["gst_key"] = k
        st.session_state["gst_box"] = gst_rate(iname, hsn)
    gp = st.number_input("GST %", 0.0, key="gst_box")
    if st.button("Add Item") and iname.strip() and qty > 0:
        tax = qty * rate * gp / 100
        cg = sg = tax / 2 if mode == "Intra-State" else 0.0
        ig = 0.0 if mode == "Intra-State" else tax
        st.session_state["items"].append(
            {
                "Item": iname,
                "HSN": hsn,
                "Qty": qty,
                "Rate": rate,
                "CGST": cg,
                "SGST": sg,
                "IGST": ig,
                "Total": qty * rate + tax,
            }
        )
        st.rerun()
    items = st.session_state.get("items", [])
    if items:
        st.dataframe(items, use_container_width=True)
        tot = sum(x["Total"] for x in items)
        tax_tot = sum(x["CGST"] + x["SGST"] + x["IGST"] for x in items)
        base_tot = tot - tax_tot
        st.metric("Grand Total", f"Rs. {tot:.2f}")
        if st.button("Post Ledger", type="primary"):
            try:
                eng.post(
                    Voucher(
                        inv or "INV-1",
                        "SALES",
                        str(datetime.date.today()),
                        [
                            Line("1200", "Receivable", "ASSET", dr=money(tot)),
                            Line("4001", "Sales", "INCOME", cr=money(base_tot)),
                            Line("2101", "Output GST", "LIABILITY", cr=money(tax_tot)),
                        ],
                    )
                )
                st.success("Ledger post ho gaya!")
            except Exception as e:
                st.error(str(e))
        xml = (
            f"<ENVELOPE><VOUCHER><NUMBER>{inv}</NUMBER><PARTY>{party}</PARTY>"
            f"<AMOUNT>{tot:.2f}</AMOUNT></VOUCHER></ENVELOPE>"
        )
        st.download_button("Download XML", xml.encode(), f"{inv or 'bill'}.xml")
        upi_qr(fupi, firm, tot, inv, "qr_bill")

with t2:
    lim = PLANS[st.session_state.get("plan", "Regular")][1]
    cnt = st.number_input("Rows", 1, lim, min(500, lim))
    amt = st.number_input("Amount", 0.0, value=100.0)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["invoice", "date", "amount"])
    for i in range(int(cnt)):
        w.writerow([f"INV-{i+1:06d}", str(datetime.date.today()), f"{amt:.2f}"])
    st.download_button("Download CSV", buf.getvalue().encode(), "bulk.csv", "text/csv")

with t3:
    cat = st.selectbox("Category", ["Rent", "Salary", "Electricity", "Other"])
    ea = st.number_input("Amount", 0.0, step=10.0)
    if st.button("Save Expense") and ea > 0:
        st.session_state["exp"].append(
            {"Date": str(datetime.date.today()), "Category": cat, "Amount": ea}
        )
        eng.post(
            Voucher(
                f"EXP-{len(st.session_state['exp'])}",
                "PAYMENT",
                str(datetime.date.today()),
                [
                    Line("5101", "Expense", "EXPENSE", dr=money(ea)),
                    Line("1002", "Bank/UPI", "ASSET", cr=money(ea)),
                ],
            )
        )
        st.rerun()
    if st.session_state.get("exp"):
        st.dataframe(st.session_state["exp"], use_container_width=True)

with t4:
    tb = eng.tb()
    inc = sum((x["cr"] - x["dr"] for x in tb if x["kind"] == "INCOME"), Decimal("0.00"))
    exp_s = sum((x["dr"] - x["cr"] for x in tb if x["kind"] == "EXPENSE"), Decimal("0.00"))
    st.metric("Net P&L", f"Rs. {inc - exp_s}")
    st.dataframe(
        [{"Code": x["code"], "Name": x["name"], "Dr": float(x["dr"]), "Cr": float(x["cr"])} for x in tb],
        use_container_width=True,
    )
    st.dataframe(eng.audit, use_container_width=True)

with t5:
    if st.button("Mock E-Invoice IRN"):
        raw = json.dumps({"inv": inv, "gst": fgst, "date": str(datetime.date.today())}).encode()
        st.json({"status": "MOCK_GENERATED", "irn": hashlib.sha256(raw).hexdigest()})

with t6:
    sel = st.selectbox("Choose Plan", list(PLANS.keys()))
    price = PLANS[sel][0]
    utr = st.text_input("UTR ID", "")
    if st.button("Activate Plan"):
        st.session_state["plan"] = sel
        st.session_state["reqs"].append({"Plan": sel, "Amount": price, "UTR": utr or "PENDING"})
        st.rerun()
    if price > 0:
        upi_qr(sec("OWNER_UPI_ID"), "Tax Super GST Pro", price, f"PLAN-{sel}", "qr_plan")
    if st.session_state.get("reqs"):
        st.dataframe(st.session_state["reqs"], use_container_width=True)
