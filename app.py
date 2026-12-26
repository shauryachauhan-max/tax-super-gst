import csv
import datetime
import io
import urllib.parse
import requests
import streamlit as st
from supabase import create_client

st.set_page_config(page_title="Tax Super GST Pro", layout="wide")


# -------------------- SUPABASE --------------------
@st.cache_resource
def get_supabase():
    url = st.secrets["SUPABASE_URL"]
    key = st.secrets["SUPABASE_KEY"]
    return create_client(url, key)


# -------------------- SESSION STATE --------------------
def init_state():
    st.session_state.setdefault("bill_items", [])
    st.session_state.setdefault("inventory", [])
    st.session_state.setdefault("expenses", [])
    st.session_state.setdefault("session_invoices", [])
    st.session_state.setdefault("tax_ledger", [])


# -------------------- HELPERS --------------------
def _xml_escape(val: str) -> str:
    return (
        str(val or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


def build_import_xml(voucher_type, company_name, party_name, bill_date, invoice_no, total_amt):
    date_str = str(bill_date).replace("-", "")
    safe_company = _xml_escape(company_name or "Firm")
    safe_party = _xml_escape(party_name or "Cash")
    safe_inv = _xml_escape(invoice_no or "INV")
    safe_type = _xml_escape(voucher_type or "Sales")
    return (
        "<ENVELOPE>\n"
        "  <HEADER>\n"
        "    <REQUEST>Import Data</REQUEST>\n"
        "  </HEADER>\n"
        "  <BODY>\n"
        "    <IMPORTDATA>\n"
        "      <REQUESTDESC>\n"
        "        <REPORTNAME>Vouchers</REPORTNAME>\n"
        "        <STATICVARIABLES>\n"
        f"          <CURRENTCOMPANY>{safe_company}</CURRENTCOMPANY>\n"
        "        </STATICVARIABLES>\n"
        "      </REQUESTDESC>\n"
        "      <REQUESTDATA>\n"
        "        <MESSAGE>\n"
        f'          <VOUCHER TYPE="{safe_type}" ACTION="Create">\n'
        f"            <DATE>{date_str}</DATE>\n"
        f"            <VOUCHERNUMBER>{safe_inv}</VOUCHERNUMBER>\n"
        f"            <PARTYNAME>{safe_party}</PARTYNAME>\n"
        f"            <AMOUNT>-{float(total_amt):.2f}</AMOUNT>\n"
        "          </VOUCHER>\n"
        "        </MESSAGE>\n"
        "      </REQUESTDATA>\n"
        "    </IMPORTDATA>\n"
        "  </BODY>\n"
        "</ENVELOPE>"
    )


def send_xml_to_endpoint(endpoint_url: str, xml_text: str):
    url = (endpoint_url or "").strip()
    if not url:
        return False, "Endpoint URL khali hai (sidebar mein URL daalein)."
    try:
        resp = requests.post(
            url,
            data=xml_text.encode("utf-8"),
            headers={"Content-Type": "application/xml; charset=utf-8"},
            timeout=8,
        )
        if 200 <= resp.status_code < 300:
            return True, f"Server response {resp.status_code}: Data bhej diya gaya."
        return False, f"Server ne reject kiya (HTTP {resp.status_code})."
    except requests.exceptions.ConnectionError:
        return False, "Connection nahi ho paaya. Cloud app se localhost nahi chalta; LAN IP ya tunnel URL chahiye."
    except Exception as e:
        return False, f"Push error: {e}"


def build_invoice_text(company, gstin, upi_id, party, party_gst, inv_no, bill_date, items, grand_total, upi_link=""):
    lines = [
        "=" * 54,
        f"TAX INVOICE - {company or 'FIRM'}",
        f"GSTIN: {gstin or '-'} | UPI: {upi_id or '-'}",
        "=" * 54,
        f"Invoice No : {inv_no}",
        f"Date       : {bill_date}",
        f"Party      : {party or '-'} (GSTIN: {party_gst or '-'})",
        "-" * 54,
    ]
    for idx, row in enumerate(items, start=1):
        lines.append(
            f"{idx}. {row['Item']} | HSN: {row['HSN'] or '-'} | "
            f"Qty: {row['Qty']} | Rate: {row['Rate']:.2f} | "
            f"Disc: {row['Discount']:.2f} | CGST: {row['CGST']:.2f} | "
            f"SGST: {row['SGST']:.2f} | IGST: {row['IGST']:.2f} | Total: {row['Total']:.2f}"
        )
    lines.extend(["-" * 54, f"GRAND TOTAL: Rs. {grand_total:.2f}"])
    if upi_link:
        lines.append(f"UPI PAY LINK: {upi_link}")
    lines.append("=" * 54)
    return "\n".join(lines).encode("utf-8")


def build_upi_link(upi_id: str, payee_name: str, amount: float, invoice_no: str) -> str:
    clean_upi = (upi_id or "").strip()
    if "@" not in clean_upi:
        return ""
    params = {
        "pa": clean_upi,
        "pn": (payee_name or "Firm").strip(),
        "am": f"{float(amount):.2f}",
        "cu": "INR",
        "tn": (invoice_no or "INV").strip(),
    }
    return "upi://pay?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)


def render_upi_qr_block(upi_id: str, payee_name: str, amount: float, invoice_no: str):
    clean_upi = (upi_id or "").strip()
    if not clean_upi:
        st.info("QR code dekhne ke liye sidebar mein UPI ID daalein.")
        return

    upi_link = build_upi_link(clean_upi, payee_name, amount, invoice_no)
    if not upi_link:
        st.warning("UPI ID sahi nahi lag rahi (example: name@okicici ya 9876543210@ybl).")
        return

    qr_bytes = None
    source_label = "Offline QR"
    try:
        import qrcode

        qr = qrcode.QRCode(version=1, box_size=8, border=3)
        qr.add_data(upi_link)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        qr_bytes = buf.getvalue()
    except Exception:
        source_label = "Fallback QR (offline ke liye requirements.txt mein qrcode[pil] rakhein)"
        qr_url = "https://api.qrserver.com/v1/create-qr-code/?size=240x240&data=" + urllib.parse.quote(upi_link)
        try:
            resp = requests.get(qr_url, timeout=6)
            if resp.status_code == 200:
                qr_bytes = resp.content
        except Exception:
            qr_bytes = None

    if qr_bytes:
        c_qr, c_info = st.columns([1, 1.4])
        with c_qr:
            st.image(qr_bytes, caption=f"Scan to Pay • ₹{amount:.2f}", width=220)
            st.download_button(
                "QR PNG Download",
                data=qr_bytes,
                file_name=f"{(invoice_no or 'invoice').strip()}_upi_qr.png",
                mime="image/png",
                use_container_width=True,
            )
        with c_info:
            st.caption(source_label)
            st.code(upi_link, language="text")
    else:
        st.error("QR image render nahi ho paayi. UPI link copy karke use karein.")
        st.code(upi_link, language="text")


def generate_bulk_invoices_csv(prefix, start_num, count, bill_date, voucher_type, party_name, base_amount):
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["invoice_number", "date", "month", "voucher_
