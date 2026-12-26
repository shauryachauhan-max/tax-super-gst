import csv
import datetime
import hashlib
import io
import json
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Tuple

import streamlit as st

st.set_page_config(
    page_title="Tax Super GST Pro",
    page_icon="🧾",
    layout="wide",
    initial_sidebar_state="expanded",
)

PLAN_CONFIG: Dict[str, Dict[str, Any]] = {
    "Regular": {"price": 0, "label": "Free / Starter", "bulk_limit": 500, "tag": "STARTER"},
    "Pro": {"price": 499, "label": "Rs. 499 / mo", "bulk_limit": 10000, "tag": "POPULAR"},
    "Pro Plus": {"price": 999, "label": "Rs. 999 / mo", "bulk_limit": 50000, "tag": "GROWTH"},
    "Infinity": {"price": 1999, "label": "Rs. 1,999 / mo", "bulk_limit": 100000, "tag": "UNLIMITED"},
}

HSN_GST_MAP: Dict[str, float] = {
    "1006": 5.0,
    "1001": 5.0,
    "1101": 5.0,
    "0401": 0.0,
    "0402": 5.0,
    "1701": 5.0,
    "1905": 18.0,
    "2106": 18.0,
    "3004": 12.0,
    "3304": 18.0,
    "3401": 18.0,
    "4802": 12.0,
    "4901": 0.0,
    "6109": 5.0,
    "6203": 12.0,
    "6403": 18.0,
    "7308": 18.0,
    "8471": 18.0,
    "8517": 18.0,
    "8528": 18.0,
    "8703": 28.0,
    "9403": 18.0,
    "9954": 18.0,
    "9963": 5.0,
    "9971": 18.0,
    "9983": 18.0,
}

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


@dataclass
class LedgerLine:
    account_code: str
    account_name: str
    account_type: str
    debit: Decimal = Decimal("0.00")
    credit: Decimal = Decimal("0.00")


@dataclass
class Voucher:
    voucher_no: str
    voucher_type: str
    date: str
    party: str = ""
    narration: str = ""
    status: str = "POSTED"
    lines: List[LedgerLine] = field(default_factory=list)

    def totals(self) -> Tuple[Decimal, Decimal]:
        dr = sum((line.debit for line in self.lines), Decimal("0.00"))
        cr = sum((line.credit for line in self.lines), Decimal("0.00"))
        return money(dr), money(cr)

    def is_balanced(self) -> bool:
        dr, cr = self.totals()
        return dr == cr and dr > Decimal("0.00")


class AccountingEngine:
    def __init__(self) -> None:
        self.accounts: Dict[str, Tuple[str, str]] = {}
        self.vouchers: List[Voucher] = []
        self.audit_trail: List[Dict[str, str]] = []

    def add_account(self, code: str, name: str, account_type: str) -> None:
        self.accounts[code] = (name, account_type.upper())

    def post_voucher(self, voucher: Voucher, actor: str = "owner") -> None:
        if not voucher.is_balanced():
            dr, cr = voucher.totals()
            raise ValueError(f"Unbalanced voucher {voucher.voucher_no}: Dr={dr}, Cr={cr}")
        for line in voucher.lines:
            if line.account_code not in self.accounts:
                self.add_account(line.account_code, line.account_name, line.account_type)
        voucher.status = "POSTED"
        self.vouchers.append(voucher)
        self.audit_trail.append(
            {
                "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "actor": actor,
                "action": "POST_VOUCHER",
                "ref": voucher.voucher_no,
                "type": voucher.voucher_type,
            }
        )

    def trial_balance(self) -> List[Dict[str, Any]]:
        agg: Dict[str, Dict[str, Any]] = {}
        for voucher in self.vouchers:
            if voucher.status == "CANCELLED":
                continue
            for line in voucher.lines:
                row = agg.setdefault(
                    line.account_code,
                    {
                        "code": line.account_code,
                        "name": line.account_name,
                        "type": line.account_type,
                        "debit": Decimal("0.00"),
                        "credit": Decimal("0.00"),
                    },
                )
                row["debit"] += line.debit
                row["credit"] += line.credit
        return list(agg.values())

    def pnl_and_balance_sheet(self) -> Dict[str, Decimal]:
        tb = self.trial_balance()
        income = sum((r["credit"] - r["debit"] for r in tb if r["type"] == "INCOME"), Decimal("0.00"))
        expense = sum((r["debit"] - r["credit"] for r in tb if r["type"] == "EXPENSE"), Decimal("0.00"))
        net_profit = income - expense

        assets = sum((r["debit"] - r["credit"] for r in tb if r["type"] == "ASSET"), Decimal("0.00"))
        liabilities = sum((r["credit"] - r["debit"] for r in tb if r["type"] == "LIABILITY"), Decimal("0.00"))
        equity = sum((r["credit"] - r["debit"] for r in tb if r["type"] == "EQUITY"), Decimal("0.00"))

        return {
            "income": money(income),
            "expense": money(expense),
            "net_profit": money(net_profit),
            "assets": money(assets),
            "liabilities_plus_equity": money(liabilities + equity + net_profit),
        }


def detect_gst_rate(item_name: str, hsn: str, default: float = 18.0) -> Tuple[float, str]:
    code = "".join(ch for ch in (hsn or "") if ch.isdigit())
    for length in (8, 6, 4, 2):
        if len(code) >= length and code[:length] in HSN_GST_MAP:
            return HSN_GST_MAP[code[:length]], f"HSN {code[:length]}"

    name = (item_name or "").lower()
    if any(k in name for k in ("milk", "doodh", "book", "kitab", "salt", "namak")):
        return 0.0, "Item Keyword"
    if any(k in name for k in ("rice", "chawal", "wheat", "gehu", "atta", "sugar", "chini", "tea", "chai")):
        return 5.0, "Item Keyword"
    if any(k in name for k in ("medicine", "dawa", "tablet", "syrup", "paper")):
        return 12.0, "Item Keyword"
    if any(k in name for k in ("car", "luxury", "ac ", "air conditioner", "cement")):
        return 28.0, "Item Keyword"
    return default, "Default"


def detect_gst_mode(firm_gstin: str, party_gstin: str) -> Tuple[str, bool]:
    f_code = (firm_gstin or "").strip()[:2]
    p_code = (party_gstin or "").strip()[:2]
    if f_code.isdigit() and p_code.isdigit():
        return ("Intra-State" if f_code == p_code else "Inter-State"), True
    return "Intra-State", False


def esc_xml(val: Any) -> str:
    s = "" if val is None else str(val)
    return (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def get_secret(name: str, default: str = "") -> str:
    try:
        return str(st.secrets.get(name, default)).strip()
    except Exception:
        return default


@st.cache_resource
def get_supabase():
    try:
        from supabase import create_client
    except Exception as exc:
        raise RuntimeError("supabase library installed nahi hai.") from exc

    url = get_secret("SUPABASE_URL")
    key = get_secret("SUPABASE_KEY")
    if not url or not key:
        raise RuntimeError("Secrets mein SUPABASE_URL aur SUPABASE_KEY daalein.")
    return create_client(url, key)


def get_owner_upi() -> str:
    return get_secret("OWNER_UPI_ID")


def build_einvoice_payload(
    inv_no: str,
    inv_date: str,
    seller_gstin: str,
    buyer_gstin: str,
    item_name: str,
    hsn: str,
    qty: float,
    rate: float,
    gst_pct: float,
) -> Dict[str, Any]:
    taxable = round(qty * rate, 2)
    tax_amt = round(taxable * (gst_pct / 100.0), 2)
    is_inter = (
        len(seller_gstin) >= 2
        and len(buyer_gstin) >= 2
        and seller_gstin[:2] != buyer_gstin[:2]
    )
    pos = buyer_gstin[:2] if len(buyer_gstin) >= 2 and buyer_gstin[:2].isdigit() else "09"
    return {
        "Version": "1.1",
        "TranDtls": {"TaxSch": "GST", "SupTyp": "B2B"},
        "DocDtls": {"Typ": "INV", "No": inv_no or "INV-001", "Dt": inv_date},
        "SellerDtls": {"Gstin": seller_gstin or "09AAAAA0000A1Z5"},
        "BuyerDtls": {"Gstin": buyer_gstin or "09BBBBB0000B1Z5", "Pos": pos},
        "ItemList": [
            {
                "SlNo": "1",
                "PrdDesc": item_name or "Goods",
                "IsServc": "N",
                "HsnCd": hsn or "9983",
                "Qty": qty,
                "UnitPrice": rate,
                "TotAmt": taxable,
                "GstRt": gst_pct,
                "IgstAmt": tax_amt if is_inter else 0.0,
                "CgstAmt": round(tax_amt / 2.0, 2) if not is_inter else 0.0,
                "SgstAmt": round(tax_amt / 2.0, 2) if not is_inter else 0.0,
                "TotItemVal": round(taxable + tax_amt, 2),
            }
        ],
        "ValDtls": {
            "AssVal": taxable,
            "IgstVal": tax_amt if is_inter else 0.0,
            "CgstVal": round(tax_amt / 2.0, 2) if not is_inter else 0.0,
            "SgstVal": round(tax_amt / 2.0, 2) if not is_inter else 0.0,
            "TotInvVal": round(taxable + tax_amt, 2),
        },
    }


def generate_einvoice_sandbox(payload: Dict[str, Any]) -> Dict[str, Any]:
    mode = get_secret("EINV_MODE", "MOCK").upper()
    base_url = get_secret("EINV_BASE_URL")
    api_key = get_secret("EINV_API_KEY")
    bearer = get_secret("EINV_BEARER_TOKEN")

    if mode != "SANDBOX" or not base_url:
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
        return {
            "status": "MOCK_GENERATED",
            "irn": digest,
            "ack_no": "MOCK-ACK-0001",
            "signed_qr": f"MOCK_SIGNED_QR|{payload['DocDtls']['No']}|{digest[:16]}",
        }

    req = urllib.request.Request(
        url=base_url.rstrip("/") + "/einvoice/generate",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "x-api-key": api_key,
            "Authorization": f"Bearer {bearer}",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def init_state() -> None:
    st.session_state.setdefault("bill_items", [])
    st.session_state.setdefault("inventory", [])
    st.session_state.setdefault("expenses", [])
    st.session_state.setdefault("session_invoices", [])
    st.session_state.setdefault("tax_ledger", [])
    st.session_state.setdefault("current_plan", "Regular")
    st.session_state.setdefault("plan_requests", [])
    st.session_state.setdefault("selected_checkout_plan", "Pro")
    st.session_state.setdefault("last_auto_gst_key", "")
    st.session_state.setdefault("gst_pct_input", 18.0)
    st.session_state.setdefault("last_einvoice", None)

    if "engine" not in st.session_state:
        eng = AccountingEngine()
        for code, name, acc_type in [
            ("1001", "Cash in Hand", "ASSET"),
            ("1002", "Bank / UPI", "ASSET"),
            ("1200", "Accounts Receivable", "ASSET"),
            ("2001", "Accounts Payable", "LIABILITY"),
            ("2101", "Output GST Payable", "LIABILITY"),
            ("1301", "Input GST Receivable", "ASSET"),
            ("3001", "Capital Account", "EQUITY"),
            ("4001", "Sales Revenue", "INCOME"),
            ("5001", "Purchases", "EXPENSE"),
            ("5101", "Operating Expenses", "EXPENSE"),
        ]:
            eng.add_account(code, name, acc_type)
        st.session_state.engine = eng


def build_xml(v_type: str, company: str, party: str, b_date: Any, inv_no: str, total: float) -> bytes:
    d = str(b_date).replace("-", "")
    xml = (
        "<ENVELOPE><BODY><IMPORTDATA><REQUESTDATA><MESSAGE>"
        f'<VOUCHER TYPE="{esc_xml(v_type)}" ACTION="Create">'
        f"<DATE>{esc_xml(d)}</DATE>"
        f"<NUMBER>{esc_xml(inv_no or 'INV')}</NUMBER>"
        f"<PARTY>{esc_xml(party or 'Cash')}</PARTY>"
        f"<AMOUNT>{float(total):.2f}</AMOUNT>"
        "</VOUCHER>"
        "</MESSAGE></REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"
    )
    return xml.encode("utf-8")


def build_text(
    company: str,
    gstin: str,
    upi: str,
    party: str,
    p_gst: str,
    inv_no: str,
    b_date: Any,
    items: List[Dict[str, Any]],
    total: float,
) -> bytes:
    out = [
        f"INVOICE: {inv_no or '-'} | DATE: {b_date}",
        f"FIRM: {company or '-'} | GSTIN: {gstin or '-'} | UPI: {upi or '-'}",
        f"PARTY: {party or '-'} | GSTIN: {p_gst or '-'}",
        "-" * 40,
    ]
    for i, r in enumerate(items, 1):
        out.append(
            f"{i}. {r['Item']} (HSN {r['HSN'] or '-'}) x{r['Qty']} @ {r['Rate']:.2f} "
            f"[GST {r.get('GST%', 0):.1f}%] = {r['Total']:.2f}"
        )
    out.append("-" * 40)
    out.append(f"GRAND TOTAL: Rs. {total:.2f}")
    return "\n".join(out).encode("utf-8")


def make_upi_link(upi: str, name: str, amt: float, inv_no: str) -> str:
    u = (upi or "").strip()
    if "@" not in u or float(amt) <= 0:
        return ""
    q = {
        "pa": u,
        "pn": (name or "Firm").strip(),
        "am": f"{float(amt):.2f}",
        "cu": "INR",
        "tn": (inv_no or "INV").strip(),
    }
    return "upi://pay?" + urllib.parse.urlencode(q, quote_via=urllib.parse.quote)


def show_qr(
    upi: str,
    name: str,
    amt: float,
    inv_no: str,
    empty_msg: str = "Valid UPI ID daalein.",
    key_suffix: str = "bill",
) -> None:
    link = make_upi_link(upi, name, amt, inv_no)
    if not link:
        st.info(empty_msg)
        return
    st.code(link, language="text")
    try:
        import qrcode

        qr = qrcode.make(link)
        buf = io.BytesIO()
        qr.save(buf, format="PNG")
        data = buf.getvalue()
        st.image(data, caption=f"Scan to Pay Rs. {float(amt):.2f}", width=220)
        st.download_button(
            "Download QR PNG",
            data=data,
            file_name=f"{inv_no or 'qr'}.png",
            mime="image/png",
            key=f"qr_dl_{key_suffix}",
        )
    except Exception:
        st.warning("Offline QR ke liye requirements.txt mein qrcode[pil] zaroori hai.")


def bulk_csv(
    prefix: str, start: int, count: int, b_date: Any, v_type: str, party: str, amt: float
) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["invoice_number", "date", "month", "type", "party", "total_amount"])
    d = str(b_date)
    m = d[:7]
    for i in range(int(count)):
        w.writerow([f"{prefix}-{int(start) + i:06d}", d, m, v_type, party, f"{float(amt):.2f}"])
    return buf.getvalue().encode("utf-8")


init_state()

eng: AccountingEngine = st.session_state.engine
current_plan = st.session_state.current_plan
plan_meta = PLAN_CONFIG.get(current_plan, PLAN_CONFIG["Regular"])

st.title("Tax Super GST Pro")
st.caption(
    f"GST Billing, Auto-GST, Double-Entry Ledger, E-Invoice Sandbox & Plans  |  Active Plan: {current_plan}"
)

with st.sidebar:
    st.header("Firm Details")
    my_company = st.text_input("Company Name", "")
    my_gst = st.text_input("Firm GSTIN", "")
    my_upi = st.text_input("UPI ID (Customer Bills)", "")
    st.divider()
    st.markdown(f"**Current Plan:** {current_plan}")
    st.caption(f"Bulk Limit: {plan_meta['bulk_limit']:,} rows")

(
    tab1,
    tab2,
    tab3,
    tab4,
    tab5,
    tab6,
    tab7,
    tab8,
) = st.tabs(
    [
        "Billing & Export",
        "Bulk Generator",
        "Inventory",
        "Expenses",
        "Ledger & Trial Balance",
        "E-Invoice Sandbox",
        "Supabase & Backup",
        "Plans & Upgrade",
    ]
)

with tab1:
    c_l, c_r = st.columns([1, 1.3])
    with c_l:
        inv_no = st.text_input("Invoice Number", "")
        b_date = st.date_input("Bill Date", datetime.date.today())
        v_type = st.selectbox("Voucher Type", ["Sales", "Purchase", "Debit Note", "Credit Note"])
        party = st.text_input("Party Name", "")
        p_gst = st.text_input("Party GSTIN", "")

        auto_mode, mode_detected = detect_gst_mode(my_gst, p_gst)
        mode = st.radio(
            "GST Mode",
            ["Intra-State", "Inter-State"],
            index=0 if auto_mode == "Intra-State" else 1,
            horizontal=True,
        )
        if mode_detected:
            st.caption(f"Auto-detected from GSTIN state codes: {auto_mode}")

        st.divider()
        item_name = st.text_input("Item Name", "")
        hsn = st.text_input("HSN/SAC", "")

        auto_gst_rate, gst_source = detect_gst_rate(item_name, hsn, default=18.0)
        lookup_key = f"{item_name.strip().lower()}|{hsn.strip()}"
        if st.session_state.get("last_auto_gst_key") != lookup_key:
            st.session_state["last_auto_gst_key"] = lookup_key
            st.session_state["gst_pct_input"] = float(auto_gst_rate)

        qty = st.number_input("Qty", min_value=0.0, value=1.0, step=1.0)
        rate = st.number_input("Rate", min_value=0.0, value=0.0, step=1.0)
        gst_pct = st.number_input("GST % (Auto / Editable)", min_value=0.0, step=1.0, key="gst_pct_input")
        st.caption(f"Auto-GST source: {gst_source} -> {auto_gst_rate:.1f}%")

        b_add, b_clr = st.columns([2, 1])
        with b_add:
            if st.button("Add Item", use_container_width=True, type="primary"):
                if item_name.strip() and qty > 0:
                    taxable = qty * rate
                    tax = taxable * (gst_pct / 100.0)
                    cgst = sgst = tax / 2.0 if mode == "Intra-State" else 0.0
                    igst = 0.0 if mode == "Intra-State" else tax
                    st.session_state.bill_items.append(
                        {
                            "Item": item_name.strip(),
                            "HSN": hsn.strip(),
                            "Qty": qty,
                            "Rate": rate,
                            "GST%": gst_pct,
                            "CGST": cgst,
                            "SGST": sgst,
                            "IGST": igst,
                            "Total": taxable + tax,
                        }
                    )
                    st.rerun()
                else:
                    st.warning("Item name aur Qty daalein.")
        with b_clr:
            if st.button("Clear", use_container_width=True):
                st.session_state.bill_items = []
                st.rerun()

    with c_r:
        items = st.session_state.bill_items
        if items:
            st.dataframe(items, use_container_width=True)
            t_cgst = sum(x["CGST"] for x in items)
            t_sgst = sum(x["SGST"] for x in items)
            t_igst = sum(x["IGST"] for x in items)
            g_tot = sum(x["Total"] for x in items)
            t_taxable = sum(x["Qty"] * x["Rate"] for x in items)
            t_tax = t_cgst + t_sgst + t_igst

            m1, m2, m3, m4 = st.columns(4)
            m1.metric("CGST", f"Rs. {t_cgst:.2f}")
            m2.metric("SGST", f"Rs. {t_sgst:.2f}")
            m3.metric("IGST", f"Rs. {t_igst:.2f}")
            m4.metric("Grand Total", f"Rs. {g_tot:.2f}")

            if st.button("Post Ledger & Save Supabase", type="primary", use_container_width=True):
                if not my_company.strip() or not inv_no.strip():
                    st.warning("Company Name aur Invoice Number zaroori hain.")
                else:
                    try:
                        base_d = money(t_taxable)
                        tax_d = money(t_tax)
                        gross_d = money(g_tot)
                        if v_type == "Purchase":
                            lines = [
                                LedgerLine("5001", "Purchases", "EXPENSE", debit=base_d),
                                Le
