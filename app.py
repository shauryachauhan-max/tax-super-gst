import csv
import datetime
import io
import urllib.parse
import streamlit as st

st.set_page_config(page_title="Tax Super GST Pro", layout="wide")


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


def init_state():
    st.session_state.setdefault("bill_items", [])
    st.session_state.setdefault("inventory", [])
    st.session_state.setdefault("expenses", [])
    st.session_state.setdefault("session_invoices", [])
    st.session_state.setdefault("tax_ledger", [])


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
    if "@" not in u:
        return ""
    q = {
        "pa": u,
        "pn": (name or "Firm").strip(),
        "am": f"{float(amt):.2f}",
        "cu": "INR",
        "tn": (inv_no or "INV").strip(),
    }
    return "upi://pay?" + urllib.parse.urlencode(q, quote_via=urllib.parse.quote)


def show_qr(upi, name, amt, inv_no):
    link = make_upi_link(upi, name, amt, inv_no)
    if not link:
        st.info("Sidebar mein valid UPI ID (jaise firm@upi) daalein.")
        return
    st.code(link, language="text")
    try:
        import qrcode

        qr = qrcode.make(link)
        buf = io.BytesIO()
        qr.save(buf, format="PNG")
        data = buf.getvalue()
        st.image(data, caption=f"Scan to Pay Rs. {amt:.2f}", width=220)
        st.download_button(
            "Download QR PNG",
            data=data,
            file_name=f"{inv_no or 'qr'}.png",
            mime="image/png",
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
st.title("Tax Super GST Pro")

with st.sidebar:
    st.header("Firm Details")
    my_company = st.text_input("Company Name", "")
    my_gst = st.text_input("Firm GSTIN", "")
    my_upi = st.text_input("UPI ID", "")

tab1, tab2, tab3, tab4, tab5, tab6 = st.tabs(
    ["Billing & Export", "Bulk Generator", "Inventory", "Expenses", "Reports & P&L", "Supabase History"]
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
        if st.button("Add Item", use_container_width=True):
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

    with c_r:
        items = st.session_state.bill_items
        if items:
            st.dataframe(items, use_container_width=True)
            t_cgst = sum(x["CGST"] for x in items)
            g_tot = sum(x["Total"] for x in items)
            st.metric("Grand Total", f"Rs. {g_tot:.2f}")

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
            show_qr(my_upi, my_company, g_tot, inv_no)
        else:
            st.info("Item add karein.")

with tab2:
    prefix = st.text_input("Prefix", "INV")
    start = st.number_input("Start", min_value=1, value=1, step=1)
    count = st.number_input("Count", min_value=1, max_value=100000, value=100000, step=1000)
    amt = st.number_input("Amount", min_value=0.0, value=100.0, step=10.0)
    csv_data = bulk_csv(prefix, start, count, datetime.date.today(), "Sales", "Bulk", amt)
    st.download_button("Download CSV", csv_data, file_name="bulk_invoices.csv", mime="text/csv")

    batch_size = st.number_input("Batch Size (Max 500)", min_value=1, max_value=500, value=200, step=50)
    if st.button("Push Batch to Supabase"):
        if not my_company.strip():
            st.warning("Sidebar mein Company Name daalein.")
        else:
            try:
                sb = get_supabase()
                f_res = (
                    sb.table("firms")
                    .insert({"name": my_company.strip(), "gstin": my_gst.strip(), "upi_id": my_upi.strip()})
                    .execute()
                )
                fid = f_res.data[0]["id"]
                rows = [
                    {
                        "firm_id": fid,
                        "invoice_number": f"{prefix.strip() or 'INV'}-{int(start) + i:06d}",
                        "total_amount": float(amt),
                    }
                    for i in range(int(batch_size))
                ]
                sb.table("invoices").insert(rows).execute()
                st.success(f"{int(batch_size)} records Supabase mein save ho gaye!")
            except Exception as e:
                st.error(f"Batch save error: {e}")

with tab3:
    n = st.text_input("Stock Name", key="sn")
    h = st.text_input("Stock HSN", key="sh")
    r = st.number_input("Stock Rate", min_value=0.0, value=0.0, key="sr")
    s = st.number_input("Stock Qty", min_value=0.0, value=0.0, key="ss")
    if st.button("Add Stock") and n.strip():
        st.session_state.inventory.append({"Name": n.strip(), "HSN": h.strip(), "Rate": r, "Stock": s})
        st.rerun()
    if st.session_state.inventory:
        st.dataframe(st.session_state.inventory, use_container_width=True)

with tab4:
    cat = st.selectbox("Category", ["Rent", "Salary", "Electricity", "Transport", "Other"])
    e_amt = st.number_input("Expense Amount", min_value=0.0, value=0.0, step=10.0)
    if st.button("Save Expense") and e_amt > 0:
        st.session_state.expenses.append({"Date": str(datetime.date.today()), "Category": cat, "Amount": e_amt})
        st.rerun()
    if st.session_state.expenses:
        st.dataframe(st.session_state.expenses, use_container_width=True)

with tab5:
    sales = sum(x["Total"] for x in st.session_state.session_invoices if x["Type"] == "Sales")
    exp = sum(x["Amount"] for x in st.session_state.expenses)
    st.metric("Net P&L", f"Rs. {sales - exp:.2f}")
    months = sorted({x["Month"] for x in st.session_state.tax_ledger})
    if months:
        m_sel = st.selectbox("Month", months)
        grouped = {}
        for row in st.session_state.tax_ledger:
            if row["Month"] == m_sel and row["Type"] == "Sales":
                k = (row["Item"], row["HSN"])
                grouped[k] = grouped.get(k, 0.0) + row["CGST"]
        st.table([{"Item": k[0], "HSN": k[1], "CGST": v} for k, v in grouped.items()])

with tab6:
    if st.button("Refresh Records"):
        try:
            sb = get_supabase()
            st.dataframe(sb.table("firms").select("*").execute().data, use_container_width=True)
            st.dataframe(sb.table("invoices").select("*").execute().data, use_container_width=True)
        except Exception as e:
            st.error(f"Load error: {e}")
