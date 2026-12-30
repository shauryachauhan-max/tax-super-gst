import json
import urllib.parse
from datetime import datetime, timezone
import requests
import streamlit as st

st.set_page_config(page_title="Tax Super GST Pro", layout="wide")


def get_secret(key: str, default: str = "") -> str:
    try:
        val = st.secrets.get(key, default)
        return str(val).strip() if val is not None else default
    except Exception:
        return default


def get_items() -> list[dict]:
    items = st.session_state.get("items")
    if not isinstance(items, list):
        items = []
        st.session_state["items"] = items
    return items


def get_pending() -> list[dict]:
    pending = st.session_state.get("pending_invoices")
    if not isinstance(pending, list):
        pending = []
        st.session_state["pending_invoices"] = pending
    return pending


def init_state() -> None:
    get_items()
    get_pending()
    if not isinstance(st.session_state.get("voucher_count"), int):
        st.session_state["voucher_count"] = 0
    if "last_payload" not in st.session_state:
        st.session_state["last_payload"] = None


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


def rest_insert(url: str, key: str, table: str, payload: dict) -> tuple[bool, str]:
    endpoint = f"{url.rstrip('/')}/rest/v1/{table}"
    headers = {
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "Prefer": "return=representation",
    }
    try:
        resp = requests.post(endpoint, headers=headers, json=payload, timeout=15)
        if resp.status_code in (200, 201):
            data = resp.json() if resp.text else []
            row_id = data[0].get("id") if isinstance(data, list) and data else "ok"
            return True, str(row_id)
        return False, f"HTTP {resp.status_code}: {resp.text}"
    except Exception as exc:
        return False, f"Network error: {exc}"


def post_ledger_to_cloud(record: dict) -> tuple[bool, str]:
    url = get_secret("SUPABASE_URL")
    key = get_secret("SUPABASE_KEY")
    if not url or not key:
        return False, "Secrets mein SUPABASE_URL ya SUPABASE_KEY missing hai."

    invoice_row = {
        "invoice_no": record["invoice_no"],
        "party_name": record["party_name"],
        "grand_total": record["grand_total"],
        "einv_mode": get_secret("EINV_MODE", "MOCK"),
        "items_json": json.dumps(record["items"]),
        "created_at": record["created_at"],
    }

    ok_inv, info_inv = rest_insert(url, key, "invoices", invoice_row)
    if not ok_inv:
        return False, f"invoices insert failed -> {info_inv}"

    audit_row = {
        "action": "POST_LEDGER",
        "entity": "invoices",
        "entity_id": info_inv,
        "details": f"Posted {record['invoice_no']} for {record['party_name']} (Rs. {record['grand_total']:.2f})",
        "created_at": record["created_at"],
    }
    ok_aud, info_aud = rest_insert(url, key, "audit_logs", audit_row)
    if not ok_aud:
        return True, f"Invoice saved (ID: {info_inv}), par audit_logs warning: {info_aud}"

    return True, f"Saved to Supabase! Invoice ID: {info_inv}"


init_state()
st.title("Tax Super GST Pro")

m1, m2, m3 = st.columns(3)
m1.metric("Vouchers", st.session_state["voucher_count"])
m2.metric("Pending Queue", len(get_pending()))
m3.metric("E-Invoice Mode", get_secret("EINV_MODE", "MOCK"))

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
        items = get_items()
        taxable = qty * rate
        gst_amt = taxable * (gst_pct / 100.0)
        total = taxable + gst_amt
        items.append(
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
        st.session_state["items"] = []
        st.session_state["last_payload"] = None

items = get_items()
if items:
    st.dataframe(items, use_container_width=True)
    grand_total = sum(float(x.get("total", 0.0)) for x in items)
else:
    grand_total = 0.0

st.subheader("Grand Total")
st.markdown(f"## Rs. {grand_total:.2f}")

if st.button("Post Ledger", type="primary", use_container_width=True):
    if not items:
        st.warning("Pehle kam se kam 1 item add karo.")
    else:
        record = {
            "invoice_no": invoice_no.strip() or "INV-001",
            "party_name": party_name.strip() or "DEMO TRADER",
            "grand_total": float(grand_total),
            "items": list(items),
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        st.session_state["last_payload"] = record
        ok, msg = post_ledger_to_cloud(record)
        if ok:
            st.session_state["voucher_count"] += 1
            st.success(f"Posted! {msg}")
        else:
            pending = get_pending()
            pending.append(record)
            st.error(f"Cloud error: {msg}")
            st.info("Invoice Pending Queue mein save ho gaya hai — XML/TXT/UPI abhi bhi kaam karega.")

pending = get_pending()
if pending and st.button("Retry Pending Queue"):
    remaining = []
    synced = 0
    for rec in pending:
        ok, _ = post_ledger_to_cloud(rec)
        if ok:
            synced += 1
            st.session_state["voucher_count"] += 1
        else:
            remaining.append(rec)
    st.session_state["pending_invoices"] = remaining
    st.info(f"Synced: {synced}, Still pending: {len(remaining)}")

last_payload = st.session_state.get("last_payload")
if isinstance(last_payload, dict):
    d1, d2, d3 = st.columns(3)
    d1.download_button(
        "XML",
        data=build_invoice_xml(last_payload),
        file_name=f"{last_payload['invoice_no']}.xml",
    )
    d2.download_button(
        "TXT",
        data=build_invoice_txt(last_payload),
        file_name=f"{last_payload['invoice_no']}.txt",
    )
    upi_url = build_upi_link(
        get_secret("OWNER_UPI_ID"),
        last_payload["party_name"],
        last_payload["grand_total"],
        last_payload["invoice_no"],
    )
    d3.link_button("WhatsApp / UPI", url=upi_url)
    st.code(upi_url, language="text")
