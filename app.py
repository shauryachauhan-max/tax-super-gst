import json
import urllib.parse
from datetime import datetime, timezone
import streamlit as st
from supabase import Client, create_client

st.set_page_config(page_title="Tax Super GST Pro", layout="wide")


def get_secret(key: str, default: str = "") -> str:
    try:
        val = st.secrets.get(key, default)
        return str(val).strip() if val is not None else default
    except Exception:
        return default


@st.cache_resource
def get_supabase_client() -> Client | None:
    url = get_secret("SUPABASE_URL")
    key = get_secret("SUPABASE_KEY")
    if not url or not key:
        return None
    return create_client(url, key)


def init_state() -> None:
    if "items" not in st.session_state:
        st.session_state.items = []
    if "voucher_count" not in st.session_state:
        st.session_state.voucher_count = 0
    if "last_payload" not in st.session_state:
        st.session_state.last_payload = None


def build_upi_link(upi_id: str, payee_name: str, amount: float, invoice_no: str) -> str:
    params = {
        "pa": upi_id or "DEMO@UPI",
        "pn": payee_name or "DEMO TRADER",
        "am": f"{amount:.2f}",
        "cu": "INR",
        "tn": invoice_no or "INV-001",
    }
    return "upi://pay?" + urllib.parse.urlencode(params)


def build_invoice_xml(record: dict) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Invoice>
  <InvoiceNo>{record["invoice_no"]}</InvoiceNo>
  <PartyName>{record["party_name"]}</PartyName>
  <GrandTotal>{record["grand_total"]:.2f}</GrandTotal>
  <CreatedAt>{record["created_at"]}</CreatedAt>
</Invoice>
"""


def build_invoice_txt(record: dict) -> str:
    lines = [
        f"Invoice No : {record['invoice_no']}",
        f"Party      : {record['party_name']}",
        f"Grand Total: Rs. {record['grand_total']:.2f}",
        f"Date (UTC) : {record['created_at']}",
        "Items:",
    ]
    for it in record["items"]:
        lines.append(
            f"  - {it['item']} (HSN {it['hsn']}) x {it['qty']} @ {it['rate']:.2f} = {it['total']:.2f}"
        )
    return "\n".join(lines)


def post_to_supabase(record: dict) -> tuple[bool, str]:
    supabase = get_supabase_client()
    if supabase is None:
        return False, "Missing SUPABASE_URL or SUPABASE_KEY in Streamlit Secrets."

    invoice_row = {
        "invoice_no": record["invoice_no"],
        "party_name": record["party_name"],
        "grand_total": record["grand_total"],
        "einv_mode": get_secret("EINV_MODE", "MOCK"),
        "items_json": json.dumps(record["items"]),
        "created_at": record["created_at"],
    }

    try:
        res = supabase.table("invoices").insert(invoice_row).execute()
        inserted_id = None
        if getattr(res, "data", None):
            inserted_id = res.data[0].get("id")

        audit_row = {
            "action": "POST_LEDGER",
            "entity": "invoices",
            "entity_id": str(inserted_id or record["invoice_no"]),
            "details": f"Posted {record['invoice_no']} for {record['party_name']} (Rs. {record['grand_total']:.2f})",
            "created_at": record["created_at"],
        }
        supabase.table("audit_logs").insert(audit_row).execute()
        return True, f"Saved to Supabase (invoices & audit_logs). ID: {inserted_id or 'ok'}"
    except Exception as exc:
        return False, f"Supabase error: {exc}"


init_state()
st.title("Tax Super GST Pro")

col_m1, col_m2 = st.columns(2)
col_m1.metric("Vouchers", st.session_state.voucher_count)
col_m2.metric("E-Invoice Mode", get_secret("EINV_MODE", "MOCK"))

with st.expander("Party & Invoice Details", expanded=True):
    c1, c2 = st.columns(2)
    party_name = c1.text_input("Party Name", value="DEMO TRADER AGRA")
    invoice_no = c2.text_input("Invoice No", value="INV-001")

with st.expander("Add Item", expanded=True):
    i1, i2, i3, i4, i5 = st.columns([3, 1.5, 1.5, 1.5, 1.5])
    item_name = i1.text_input("Item", value="DEMO PACKAGING BOX")
    hsn = i2.text_input("HSN", value="4819")
    qty = i3.number_input("Qty", min_value=0.0, value=1.0, step=1.0)
    rate = i4.number_input("Rate", min_value=0.0, value=100.0, step=10.0)
    gst_pct = i5.number_input("GST %", min_value=0.0, value=0.0, step=5.0)

    b1, b2 = st.columns([1, 1])
    if b1.button("Add Item", type="primary"):
        taxable = qty * rate
        gst_amt = taxable * (gst_pct / 100.0)
        total = taxable + gst_amt
        st.session_state.items.append(
            {
                "item": item_name.strip() or "ITEM",
                "hsn": hsn.strip() or "0000",
                "qty": float(qty),
                "rate": float(rate),
                "taxable": float(taxable),
                "cgst": float(gst_amt / 2.0),
                "sgst": float(gst_amt / 2.0),
                "igst": 0.0,
                "total": float(total),
            }
        )
    if b2.button("Clear"):
        st.session_state.items = []
        st.session_state.last_payload = None

if st.session_state.items:
    st.dataframe(st.session_state.items, use_container_width=True)
    grand_total = sum(x["total"] for x in st.session_state.items)
else:
    grand_total = 0.0

st.subheader("Grand Total")
st.markdown(f"## Rs. {grand_total:.2f}")

if st.button("Post Ledger", type="primary", use_container_width=True):
    if not st.session_state.items:
        st.warning("Pehle kam se kam 1 item add karo.")
    else:
        record = {
            "invoice_no": invoice_no.strip() or "INV-001",
            "party_name": party_name.strip() or "DEMO TRADER",
            "grand_total": float(grand_total),
            "items": list(st.session_state.items),
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        ok, msg = post_to_supabase(record)
        st.session_state.last_payload = record
        if ok:
            st.session_state.voucher_count += 1
            st.success(f"Posted! {msg}")
        else:
            st.error(msg)

if st.session_state.last_payload:
    rec = st.session_state.last_payload
    d1, d2, d3 = st.columns(3)
    d1.download_button("XML", data=build_invoice_xml(rec), file_name=f"{rec['invoice_no']}.xml")
    d2.download_button("TXT", data=build_invoice_txt(rec), file_name=f"{rec['invoice_no']}.txt")
    upi_url = build_upi_link(
        get_secret("OWNER_UPI_ID"),
        rec["party_name"],
        rec["grand_total"],
        rec["invoice_no"],
    )
    d3.link_button("WhatsApp / UPI", url=upi_url)
    st.code(upi_url, language="text")
