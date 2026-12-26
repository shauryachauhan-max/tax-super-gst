import csv
import datetime
import io
import urllib.parse
import streamlit as st

st.set_page_config(
    page_title="Tax Super GST Pro",
    page_icon="🧾",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Clean, attractive ERP styling (no external dependencies)
st.markdown(
    """
    <style>
        .stApp {
            background: linear-gradient(180deg, #f4f7fb 0%, #ffffff 45%);
        }
        .hero-card {
            background: linear-gradient(135deg, #0f172a 0%, #1d4ed8 100%);
            color: #ffffff;
            padding: 20px 24px;
            border-radius: 14px;
            margin-bottom: 16px;
            box-shadow: 0 10px 24px rgba(15, 23, 42, 0.14);
        }
        .hero-card h1 {
            margin: 0 0 6px 0;
            font-size: 1.75rem;
            color: #ffffff;
        }
        .hero-card p {
            margin: 0;
            color: #dbeafe;
            font-size: 0.95rem;
        }
        .plan-card {
            background: #ffffff;
            border: 1px solid #cbd5e1;
            border-radius: 14px;
            padding: 18px;
            box-shadow: 0 6px 16px rgba(15, 23, 42, 0.06);
            margin-bottom: 10px;
        }
        .plan-card.featured {
            border: 2px solid #2563eb;
            box-shadow: 0 10px 24px rgba(37, 99, 235, 0.14);
        }
        .plan-price {
            font-size: 1.45rem;
            font-weight: 700;
            color: #0f172a;
            margin: 6px 0 10px 0;
        }
        .plan-badge {
            display: inline-block;
            padding: 3px 10px;
            border-radius: 999px;
            font-size: 0.78rem;
            font-weight: 600;
            background: #dbeafe;
            color: #1e40af;
            margin-bottom: 8px;
        }
        div[data-testid="stMetric"] {
            background: #ffffff;
            border: 1px solid #e2e8f0;
            padding: 12px 16px;
            border-radius: 12px;
        }
    </style>
    """,
    unsafe_allow_html=True,
)

PLAN_CONFIG = {
    "Regular": {"price": 0, "label": "Free / Starter", "bulk_limit": 500, "badge": "STARTER"},
    "Pro": {"price": 499, "label": "₹499 / mo", "bulk_limit": 10000, "badge": "POPULAR"},
    "Pro Plus": {"price": 999, "label": "₹999 / mo", "bulk_limit": 50000, "badge": "GROWTH"},
    "Infinity": {"price": 1999, "label": "₹1,999 / mo", "bulk_limit": 100000, "badge": "UNLIMITED"},
}


def esc_xml(val):
    s = "" if val is None else str(val)
    return (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


@st.cache_resource
def get_supabase():
    from supabase import create_client

    url = st.secrets.get("SUPABASE_URL", "")
    key = st.secrets.get("SUPABASE_KEY", "")
    if not url or not key:
        raise RuntimeError("Secrets mein SUPABASE_URL aur SUPABASE_KEY daalein.")
    return create_client(url, key)


def get_owner_upi():
    # Tumhare plan payments ke liye alag UPI ID (st.secrets mein OWNER_UPI_ID set kar sakte ho)
    return str(st.secrets.get("OWNER_UPI_ID", "")).strip()


def init_state():
    st.session_state.setdefault("bill_items", [])
    st.session_state.setdefault("inventory", [])
    st.session_state.setdefault("expenses", [])
    st.session_state.setdefault("session_invoices", [])
    st.session_state.setdefault("tax_ledger", [])
    st.session_state.setdefault("current_plan", "Regular")
    st.session_state.setdefault("plan_requests", [])
    st.session_state.setdefault("selected_checkout_plan", "Pro")


def build_xml(v_type, company, party, b_date, inv_no, total):
    d = str(b_date).replace("-", "")
    return (
        "<ENVELOPE><BODY><IMPORTDATA><REQUESTDATA><MESSAGE>"
        f'<VOUCHER TYPE="{esc_xml(v_type)}" ACTION="Create">'
        f"<DATE>{esc_xml(d)}</DATE>"
        f"<NUMBER>{esc_xml(inv_no or 'INV')}</NUMBER>"
        f"<PARTY>{esc_xml(party or 'Cash')}</PARTY>"
        f"<AMOUNT>{float(total):.2f}</AMOUNT>"
        "</VOUCHER>"
        "</MESSAGE></REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"
    )


def build_text(company, gstin, upi, party, p_gst, inv_no, b_date, items, total):
    out = [
        f"INVOICE: {inv_no or '-'} | DATE: {b_date}",
        f"FIRM: {company or '-'} | GSTIN: {gstin or '-'} | UPI: {upi or '-'}",
        f"PARTY: {party or '-'} | GSTIN: {p_gst or '-'}",
        "-" * 40,
    ]
    for i, r in enumerate(items, 1):
        out.append(
            f"{i}. {r['Item']} (HSN {r['HSN'] or '-'}) x{r['Qty']} @ {r['Rate']:.2f} = {r['Total']:.2f}"
        )
    out.append("-" * 40)
    out.append(f"GRAND TOTAL: Rs. {total:.2f}")
    return "\n".join(out).encode("utf-8")


def make_upi_link(upi, name, amt, inv_no):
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


def show_qr(upi, name, amt, inv_no, empty_msg="Valid UPI ID daalein.", key_suffix="bill"):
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


def bulk_csv(prefix, start, count, b_date, v_type, party, amt):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["invoice_number", "date", "month", "type", "party", "total_amount"])
    d = str(b_date)
    m = d[:7]
    for i in range(int(count)):
        w.writerow([f"{prefix}-{int(start) + i:06d}", d, m, v_type, party, f"{float(amt):.2f}"])
    return buf.getvalue().encode("utf-8")


init_state()

current_plan = st.session_state.current_plan
plan_meta = PLAN_CONFIG.get(current_plan, PLAN_CONFIG["Regular"])

st.markdown(
    f"""
    <div class="hero-card">
        <h1>Tax Super GST Pro</h1>
        <p>Independent GST Billing, Bulk Export, Offline UPI QR &amp; Subscription Workspace &nbsp;|&nbsp; Active Plan: <strong>{esc_xml(current_plan)}</strong></p>
    </div>
    """,
    unsafe_allow_html=True,
)

with st.sidebar:
    st.header("Firm Details")
    my_company = st.text_input("Company Name", "")
    my_gst = st.text_input("Firm GSTIN", "")
    my_upi = st.text_input("UPI ID (Customer Bills)", "")
    st.divider()
    st.markdown(f"**Current Plan:** `{current_plan}`")
    st.caption(f"Bulk Limit: {plan_meta['bulk_limit']:,} rows")

tab1, tab2, tab3, tab4, tab5, tab6, tab7 = st.tabs(
    [
        "Billing & Export",
        "Bulk Generator",
        "Inventory",
        "Expenses",
        "Reports & P&L",
        "Supabase History",
        "Plans & Upgrade",
    ]
)

with tab1:
    c_l, c_r = st.columns([1, 1.3])
    with c_l:
        inv_no = st.text_input("Invoice Number", "")
        b_date = st.date_input("Bill Date", datetime.date.today())
        v_type = st.selectbox("Voucher Type", ["Sales", "Purchase", "Debit Note", "Credit Note"])
        mode = st.radio("GST Mode", ["Intra-State", "Inter-State"], horizontal=True)
        party = st.text_input("Party Name", "")
        p_gst = st.text_input("Party GSTIN", "")
        st.divider()
        item_name = st.text_input("Item Name", "")
        hsn = st.text_input("HSN/SAC", "")
        qty = st.number_input("Qty", min_value=0.0, value=1.0, step=1.0)
        rate = st.number_input("Rate", min_value=0.0, value=0.0, step=1.0)
        gst_pct = st.number_input("GST %", min_value=0.0, value=18.0, step=1.0)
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

            m1, m2, m3, m4 = st.columns(4)
            m1.metric("CGST", f"₹{t_cgst:.2f}")
            m2.metric("SGST", f"₹{t_sgst:.2f}")
            m3.metric("IGST", f"₹{t_igst:.2f}")
            m4.metric("Grand Total", f"₹{g_tot:.2f}")

            if st.button("Supabase mein Save karein", type="primary", use_container_width=True):
                if not my_company.strip() or not inv_no.strip():
                    st.warning("Company Name aur Invoice Number zaroori hain.")
                else:
                    try:
                        sb = get_supabase()
                        f_res = (
                            sb.table("firms")
                            .insert({"name": my_company.strip(), "gstin": my_gst.strip(), "upi_id": my_upi.strip()})
                            .execute()
                        )
                        fid = f_res.data[0]["id"]
                        sb.table("invoices").insert(
                            {"firm_id": fid, "invoice_number": inv_no.strip(), "total_amount": float(g_tot)}
                        ).execute()
                        m_key = str(b_date)[:7]
                        st.session_state.session_invoices.append(
                            {"Month": m_key, "Invoice": inv_no.strip(), "Type": v_type, "CGST": t_cgst, "Total": g_tot}
                        )
                        for r in items:
                            st.session_state.tax_ledger.append(
                                {"Month": m_key, "Item": r["Item"], "HSN": r["HSN"] or "-", "CGST": r["CGST"], "Type": v_type}
                            )
                        st.success("Supabase mein save ho gaya!")
                    except Exception as e:
                        st.error(f"Save error: {e}")

            xml_data = build_xml(v_type, my_company, party, b_date, inv_no, g_tot)
            txt_data = build_text(my_company, my_gst, my_upi, party, p_gst, inv_no, b_date, items, g_tot)
            wa_url = "https://wa.me/?text=" + urllib.parse.quote(f"{my_company} Bill {inv_no}: Rs. {g_tot:.2f}")
            b1, b2, b3 = st.columns(3)
            b1.download_button("XML", xml_data, file_name=f"{inv_no or 'bill'}.xml", use_container_width=True)
            b2.download_button("Invoice", txt_data, file_name=f"{inv_no or 'bill'}.txt", use_container_width=True)
            b3.link_button("WhatsApp", wa_url, use_container_width=True)

            st.divider()
            st.caption("Customer Payment QR (seedha user ki sidebar UPI ID par jayega)")
            show_qr(
                my_upi,
                my_company,
                g_tot,
                inv_no,
                empty_msg="Sidebar mein valid UPI ID (jaise firm@upi) daalein.",
