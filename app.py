import csv
import datetime
import hashlib
import io
import json
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Tuple

import streamlit as st

# ==================== EDIT HERE (DEFAULTS) ====================
DEFAULT_FIRM = ""
DEFAULT_GSTIN = ""
DEFAULT_UPI = ""
# ================================================================

st.set_page_config(
    page_title="Tax Super GST Pro",
    page_icon="🧾",
    layout="wide",
    initial_sidebar_state="collapsed",
)

st.markdown(
    """
    <style>
    @keyframes fadeSlideUp {
        from { opacity: 0; transform: translateY(12px); }
        to { opacity: 1; transform: translateY(0); }
    }
    @keyframes pulseGlow {
        0%, 100% { box-shadow: 0 12px 30px rgba(29, 78, 216, 0.22); }
        50% { box-shadow: 0 16px 38px rgba(14, 165, 233, 0.34); }
    }
    .block-container {
        padding-top: 1.4rem;
        padding-bottom: 2.5rem;
        max-width: 1380px;
    }
    .hero-banner {
        background: linear-gradient(125deg, #0f172a 0%, #1d4ed8 55%, #0ea5e9 100%);
        color: #ffffff;
        padding: 24px 28px;
        border-radius: 18px;
        animation: fadeSlideUp 0.45s ease-out, pulseGlow 4.5s ease-in-out infinite;
        margin-bottom: 16px;
    }
    .hero-title {
        font-size: 2rem;
        font-weight: 800;
        letter-spacing: -0.02em;
        margin: 0;
    }
    .hero-sub {
        font-size: 0.96rem;
        opacity: 0.94;
        margin-top: 6px;
    }
    .kpi-card {
        background: linear-gradient(180deg, #ffffff 0%, #f8fafc 100%);
        border: 1px solid #e2e8f0;
        border-radius: 16px;
        padding: 16px 18px;
        box-shadow: 0 6px 18px rgba(15, 23, 42, 0.06);
        transition: transform 0.2s ease, box-shadow 0.2s ease, border-color 0.2s ease;
        animation: fadeSlideUp 0.5s ease-out;
    }
    .kpi-card:hover {
        transform: translateY(-4px);
        box-shadow: 0 14px 28px rgba(29, 78, 216, 0.14);
        border-color: #93c5fd;
    }
    .kpi-label {
        font-size: 0.76rem;
        font-weight: 700;
        text-transform: uppercase;
        color: #64748b;
        letter-spacing: 0.05em;
    }
    .kpi-val {
        font-size: 1.5rem;
        font-weight: 800;
        color: #0f172a;
        margin-top: 4px;
    }
    .stTabs [data-baseweb="tab-list"] {
        gap: 8px;
        flex-wrap: wrap;
    }
    .stTabs [data-baseweb="tab"] {
        border-radius: 12px;
        padding: 10px 15px;
        font-weight: 600;
        background: #f1f5f9;
        transition: all 0.2s ease;
    }
    .stTabs [aria-selected="true"] {
        background: #1d4ed8 !important;
        color: #ffffff !important;
        box-shadow: 0 6px 16px rgba(29, 78, 216, 0.28);
    }
    .stButton > button, .stDownloadButton > button {
        border-radius: 11px !important;
        font-weight: 600 !important;
        transition: transform 0.16s ease, box-shadow 0.16s ease !important;
    }
    .stButton > button:hover, .stDownloadButton > button:hover {
        transform: translateY(-2px);
        box-shadow: 0 8px 18px rgba(15, 23, 42, 0.12);
    }
    [data-testid="stTable"] {
        animation: fadeSlideUp 0.35s ease-out;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

PLANS: Dict[str, Tuple[int, int, str]] = {
    "Regular": (0, 500, "Free / Starter"),
    "Pro": (499, 10000, "Rs. 499 / mo"),
    "Pro Plus": (999, 50000, "Rs. 999 / mo"),
    "Infinity": (1999, 100000, "Rs. 1,999 / mo"),
}

HSN_MAP: Dict[str, float] = {
    "1006": 5.0, "1001": 5.0, "1101": 5.0, "0401": 0.0, "0402": 5.0,
    "1701": 5.0, "1905": 18.0, "3004": 12.0, "3304": 18.0, "4802": 12.0,
    "4901": 0.0, "6109": 5.0, "6203": 12.0, "6403": 18.0, "7308": 18.0,
    "8471": 18.0, "8517": 18.0, "8703": 28.0, "9954": 18.0, "9963": 5.0,
    "9983": 18.0,
}

GSTIN_RE = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")

RECOVERY_SQL = """alter table public.invoices
  add column if not exists is_deleted boolean not null default false,
  add column if not exists deleted_at timestamptz;

create table if not exists public.audit_logs (
  id bigserial primary key,
  created_at timestamptz not null default now(),
  action text not null,
  table_name text not null,
  record_ref text,
  details jsonb
);

grant select, insert, update on table public.invoices to anon, authenticated;
grant select, insert on table public.audit_logs to anon, authenticated;"""


def money(val: Any) -> Decimal:
    return Decimal(str(val or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def valid_gstin(gstin: str) -> bool:
    return bool(GSTIN_RE.match((gstin or "").strip().upper()))


def esc_xml(val: Any) -> str:
    s = "" if val is None else str(val)
    return (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def get_secret(key: str, default: str = "") -> str:
    try:
        return str(st.secrets.get(key, default)).strip()
    except Exception:
        return default


@st.cache_resource
def get_supabase():
    from supabase import create_client

    url = get_secret("SUPABASE_URL")
    key = get_secret("SUPABASE_KEY")
    if not url or not key:
        raise RuntimeError("Secrets mein SUPABASE_URL aur SUPABASE_KEY set karein.")
    return create_client(url, key)


def gst_mode(firm_gst: str, party_gst: str) -> Tuple[str, bool]:
    a, b = (firm_gst or "").strip()[:2], (party_gst or "").strip()[:2]
    if a.isdigit() and b.isdigit():
        return ("Intra-State" if a == b else "Inter-State"), True
    return "Intra-State", False


def gst_rate(item_name: str, hsn: str, default: float = 18.0) -> Tuple[float, str]:
    code = "".join(ch for ch in (hsn or "") if ch.isdigit())
    for ln in (8, 6, 4, 2):
        if len(code) >= ln and code[:ln] in HSN_MAP:
            return HSN_MAP[code[:ln]], f"HSN {code[:ln]}"
    name = (item_name or "").lower()
    if any(k in name for k in ("milk", "doodh", "book", "kitab", "salt")):
        return 0.0, "Keyword"
    if any(k in name for k in ("rice", "chawal", "atta", "wheat", "sugar", "chai")):
        return 5.0, "Keyword"
    if any(k in name for k in ("medicine", "dawa", "tablet", "paper")):
        return 12.0, "Keyword"
    if any(k in name for k in ("car", "cement", "luxury")):
        return 28.0, "Keyword"
    return default, "Default"


def calc_tax(qty: float, rate: float, pct: float, mode: str, rcm: bool = False) -> Dict[str, Decimal]:
    taxable = money(Decimal(str(qty)) * Decimal(str(rate)))
    tax = money(taxable * Decimal(str(pct)) / Decimal("100"))
    cg = sg = money(tax / 2) if mode == "Intra-State" else Decimal("0.00")
    ig = Decimal("0.00") if mode == "Intra-State" else tax
    total = taxable + (Decimal("0.00") if rcm else tax)
    return {"taxable": taxable, "cgst": cg, "sgst": sg, "igst": ig, "tax": tax, "total": total}


def tds_amt(amt: float, pct: float) -> Decimal:
    return money(Decimal(str(amt)) * Decimal(str(pct)) / Decimal("100"))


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
    party: str = ""
    status: str = "POSTED"
    lines: List[Line] = field(default_factory=list)

    def totals(self) -> Tuple[Decimal, Decimal]:
        dr = sum((x.dr for x in self.lines), Decimal("0.00"))
        cr = sum((x.cr for x in self.lines), Decimal("0.00"))
        return money(dr), money(cr)

    def ok(self) -> bool:
        dr, cr = self.totals()
        return dr == cr and dr > Decimal("0.00")


class Engine:
    def __init__(self) -> None:
        self.vouchers: List[Voucher] = []
        self.parties: Dict[str, Dict[str, Any]] = {}
        self.audit: List[Dict[str, str]] = []
        self.irns: Dict[str, Dict[str, str]] = {}

    def log(self, act: str, ref: str, note: str = "") -> None:
        self.audit.append(
            {
                "Time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "Action": act,
                "Ref": ref,
                "Note": note,
            }
        )

    def add_party(self, name: str, kind: str, gstin: str = "", credit_limit: float = 0.0) -> None:
        key = name.strip()
        if not key:
            return
        self.parties[key] = {
            "Type": kind,
            "GSTIN": (gstin or "").strip().upper(),
            "Credit_Limit": float(credit_limit),
            "Due": 0.0,
        }
        self.log("PARTY", key, kind)

    def post(self, v: Voucher) -> None:
        if not v.ok():
            raise ValueError("Debit aur Credit barabar nahi hain.")
        v.status = "POSTED"
        self.vouchers.append(v)
        self.log("POST", v.no, v.vtype)
        if v.party in self.parties:
            dr, cr = v.totals()
            delta = (
                float(dr)
                if v.vtype in ("SALES", "DEBIT_NOTE")
                else (-float(cr) if v.vtype in ("RECEIPT", "CREDIT_NOTE") else 0.0)
            )
            self.parties[v.party]["Due"] = round(self.parties[v.party]["Due"] + delta, 2)

    def cancel(self, no: str) -> bool:
        for v in self.vouchers:
            if v.no == no and v.status != "CANCELLED":
                v.status = "CANCELLED"
                self.log("CANCEL", no, v.vtype)
                return True
        return False

    def tb(self) -> List[Dict[str, Any]]:
        agg: Dict[str, Dict[str, Any]] = {}
        for v in self.vouchers:
            if v.status == "CANCELLED":
                continue
            for x in v.lines:
                row = agg.setdefault(
                    x.code,
                    {
                        "Code": x.code,
                        "Account": x.name,
                        "Type": x.kind,
                        "Debit": Decimal("0.00"),
                        "Credit": Decimal("0.00"),
                    },
                )
                row["Debit"] += x.dr
                row["Credit"] += x.cr
        return list(agg.values())

    def statements(self) -> Dict[str, Decimal]:
        tb_rows = self.tb()
        inc = sum((r["Credit"] - r["Debit"] for r in tb_rows if r["Type"] == "INCOME"), Decimal("0.00"))
        exp = sum((r["Debit"] - r["Credit"] for r in tb_rows if r["Type"] == "EXPENSE"), Decimal("0.00"))
        np = inc - exp
        ast = sum((r["Debit"] - r["Credit"] for r in tb_rows if r["Type"] == "ASSET"), Decimal("0.00"))
        lia = sum((r["Credit"] - r["Debit"] for r in tb_rows if r["Type"] == "LIABILITY"), Decimal("0.00"))
        eq = sum((r["Credit"] - r["Debit"] for r in tb_rows if r["Type"] == "EQUITY"), Decimal("0.00"))
        return {
            "inc": money(inc),
            "exp": money(exp),
            "np": money(np),
            "ast": money(ast),
            "lia_eq": money(lia + eq + np),
        }

    def ageing(self) -> List[Dict[str, Any]]:
        buckets = {"0-30 Days": 0.0, "31-60 Days": 0.0, "61-90 Days": 0.0, "90+ Days": 0.0}
        today = datetime.date.today()
        for v in self.vouchers:
            if v.status == "CANCELLED" or v.vtype != "SALES":
                continue
            try:
                days = (today - datetime.date.fromisoformat(v.date[:10])).days
            except Exception:
                days = 0
            amt = float(v.totals()[0])
            key = (
                "0-30 Days"
                if days <= 30
                else ("31-60 Days" if days <= 60 else ("61-90 Days" if days <= 90 else "90+ Days"))
            )
            buckets[key] = round(buckets[key] + amt, 2)
        return [{"Bucket": k, "Amount": v} for k, v in buckets.items()]

    def gen_irn(self, inv: str, gst: str, amt: float) -> Dict[str, str]:
        mode = get_secret("EINV_MODE", "MOCK").upper()
        base_url = get_secret("EINV_BASE_URL")
        payload = {"inv": inv, "gst": gst, "amt": amt, "date": str(datetime.date.today())}
        if mode == "SANDBOX" and base_url:
            req = urllib.request.Request(
                url=base_url.rstrip("/") + "/einvoice/generate",
                data=json.dumps(payload).encode("utf-8"),
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "x-api-key": get_secret("EINV_API_KEY"),
                    "Authorization": f"Bearer {get_secret('EINV_BEARER_TOKEN')}",
                },
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                self.irns[inv] = {
                    "Invoice": inv,
                    "IRN": str(data.get("irn", "")),
                    "Status": str(data.get("status", "ACTIVE")),
                    "Ack": str(data.get("ack_no", "SANDBOX-ACK")),
                }
                return self.irns[inv]
        irn = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
        self.irns[inv] = {"Invoice": inv, "IRN": irn, "Status": "MOCK_ACTIVE", "Ack": "MOCK-ACK"}
        return self.irns[inv]

    def cancel_irn(self, inv: str) -> bool:
        if inv in self.irns:
            self.irns[inv]["Status"] = "CANCELLED"
            return True
        return False


def kpi_card(label: str, value: str) -> None:
    st.markdown(
        f'<div class="kpi-card"><div class="kpi-label">{label}</div><div class="kpi-val">{value}</div></div>',
        unsafe_allow_html=True,
    )


def to_xml(vtype: str, inv: str, party: str, amt: Any) -> bytes:
    xml = (
        "<ENVELOPE><BODY><IMPORTDATA><REQUESTDATA><MESSAGE>"
        f'<VOUCHER TYPE="{esc_xml(vtype)}" ACTION="Create">'
        f"<NUMBER>{esc_xml(inv or 'INV')}</NUMBER>"
        f"<PARTY>{esc_xml(party or 'Cash')}</PARTY>"
        f"<AMOUNT>{float(amt):.2f}</AMOUNT>"
        "</VOUCHER>"
        "</MESSAGE></REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"
    )
    return xml.encode("utf-8")


def to_text(firm: str, gst: str, upi: str, party: str, pgst: str, inv: str, items: List[Dict[str, Any]], total: Decimal) -> bytes:
    lines = [
        f"INVOICE: {inv or '-'} | DATE: {datetime.date.today()}",
        f"FIRM: {firm or '-'} | GSTIN: {gst or '-'} | UPI: {upi or '-'}",
        f"PARTY: {party or '-'} | GSTIN: {pgst or '-'}",
        "-" * 42,
    ]
    for i, r in enumerate(items, 1):
        lines.append(f"{i}. {r['Item']} x{r['Qty']} @ {r['Rate']:.2f} = {r['Total']:.2f}")
    lines.append("-" * 42)
    lines.append(f"GRAND TOTAL: Rs. {total:.2f}")
    return "\n".join(lines).encode("utf-8")


def gstr1_csv(rows: List[Dict[str, Any]]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["invoice", "date", "party", "gstin", "taxable", "cgst", "sgst", "igst", "total"])
    for r in rows:
        w.writerow([r["Invoice"], r["Date"], r["Party"], r["GSTIN"], r["Taxable"], r["CGST"], r["SGST"], r["IGST"], r["Total"]])
    return buf.getvalue().encode("utf-8")


def bulk_csv(prefix: str, start: int, count: int, amt: float) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["invoice", "date", "amount"])
    d = str(datetime.date.today())
    for i in range(int(count)):
        w.writerow([f"{prefix}-{int(start) + i:06d}", d, f"{float(amt):.2f}"])
    return buf.getvalue().encode("utf-8")


def match_utr(csv_text: str, utrs: List[str]) -> List[Dict[str, Any]]:
    found = set(re.findall(r"[A-Za-z0-9]{6,24}", csv_text or ""))
    return [{"UTR": u, "Matched": u in found} for u in utrs if u]


def upi_link(upi: str, name: str, amt: Any, ref: str) -> str:
    u = (upi or "").strip()
    if "@" not in u or float(amt) <= 0:
        return ""
    return "upi://pay?" + urllib.parse.urlencode(
        {"pa": u, "pn": (name or "Firm").strip(), "am": f"{float(amt):.2f}", "cu": "INR", "tn": (ref or "INV").strip()}
    )


def show_qr(upi: str, name: str, amt: Any, ref: str, key: str, empty_msg: str = "Valid UPI ID daalein.") -> None:
    link = upi_link(upi, name, amt, ref)
    if not link:
        st.info(empty_msg)
        return
    st.code(link, language="text")
    try:
        import qrcode

        buf = io.BytesIO()
        qrcode.make(link).save(buf, format="PNG")
        data = buf.getvalue()
        st.image(data, width=200)
        st.download_button("QR PNG", data, f"{ref or 'qr'}.png", "image/png", key=key)
    except Exception:
        st.caption("QR image ke liye qrcode[pil] zaroori hai.")


for k, v in [
    ("items", []), ("inv_rows", []), ("stock", []), ("exp", []),
    ("plan", "Regular"), ("reqs", []), ("gst_box", 18.0), ("gst_key", ""),
]:
    if k not in st.session_state:
        st.session_state[k] = v
if "eng" not in st.session_state:
    st.session_state.eng = Engine()

eng: Engine = st.session_state.eng
cur_plan = st.session_state.get("plan", "Regular")
plan_limit = PLANS.get(cur_plan, PLANS["Regular"])[1]

st.markdown(
    f"""
    <div class="hero-banner">
        <div class="hero-title">Tax Super GST Pro</div>
        <div class="hero-sub">Animated Accounting & GST Workspace &nbsp;|&nbsp; Plan: <b>{cur_plan}</b> &nbsp;|&nbsp; Bulk Limit: <b>{plan_limit:,}</b></div>
    </div>
    """,
    unsafe_allow_html=True,
)

with st.expander("Firm Profile & UPI Settings (Click to Expand)", expanded=False):
    f1, f2, f3 = st.columns(3)
    firm = f1.text_input("Company Name", DEFAULT_FIRM)
    fgst = f2.text_input("Firm GSTIN", DEFAULT_GSTIN)
    fupi = f3.text_input("Customer UPI", DEFAULT_UPI)
    if fgst and not valid_gstin(fgst):
        st.caption("GSTIN format check karein.")

st_res = eng.statements()
k1, k2, k3, k4 = st.columns(4)
with k1:
    kpi_card("Total Income", f"Rs. {st_res['inc']}")
with k2:
    kpi_card("Total Expense", f"Rs. {st_res['exp']}")
with k3:
    kpi_card("Net Profit", f"Rs. {st_res['np']}")
with k4:
    kpi_card("Vouchers Posted", str(len(eng.vouchers)))

st.write("")

t1, t2, t3, t4, t5, t6, t7, t8, t9 = st.tabs(
    [
        "Billing & Export",
        "Bulk Generator",
        "Parties & Dues",
        "Stock",
        "Expenses",
        "Ledger & P&L",
        "GST, Bank & Backup",
        "E-Invoice",
        "Plans",
    ]
)

with t1:
    c1, c2, c3, c4 = st.columns(4)
    inv = c1.text_input("Invoice No", "INV-001")
    vtype = c2.selectbox("Voucher", ["SALES", "PURCHASE", "CREDIT_NOTE", "DEBIT_NOTE"])
    party = c3.text_input("Party", "Cash")
    pgst = c4.text_input("Party GSTIN", "")
    rcm = st.checkbox("RCM Applicable")
    auto_mode, detected = gst_mode(fgst, pgst)
    mode = st.selectbox("Mode", ["Intra-State", "Inter-State"], index=0 if auto_mode == "Intra-State" else 1)
    if detected:
        st.caption(f"Auto-detected: {auto_mode}")

    i1, i2, i3, i4 = st.columns(4)
    iname = i1.text_input("Item", "")
    hsn = i2.text_input("HSN", "")
    qty = i3.number_input("Qty", 0.0, value=1.0)
    rate = i4.number_input("Rate", 0.0, value=0.0)
    gk = f"{iname.strip().lower()}|{hsn.strip()}"
    auto_r, r_src = gst_rate(iname, hsn)
    if st.session_state.get("gst_key", "") != gk:
        st.session_state["gst_key"] = gk
        st.session_state["gst_box"] = float(auto_r)
    gp = st.number_input("GST %", 0.0, key="gst_box")
    st.caption(f"Auto-GST: {r_src} -> {auto_r:.1f}%")

    b_add, b_clr = st.columns([2, 1])
    if b_add.button("Add Item", type="primary", use_container_width=True) and iname.strip() and qty > 0:
        tx = calc_tax(qty, rate, gp, mode, rcm)
        st.session_state["items"].append(
            {
                "Item": iname.strip(),
                "HSN": hsn.strip(),
                "Qty": qty,
                "Rate": rate,
                "Taxable": float(tx["taxable"]),
                "CGST": float(tx["cgst"]),
                "SGST": float(tx["sgst"]),
                "IGST": float(tx["igst"]),
                "Total": float(tx["total"]),
