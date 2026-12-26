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

PLAN_CONFIG = {
    "Regular": {"price": 0, "label": "Free / Starter", "bulk_limit": 500, "tag": "STARTER"},
    "Pro": {"price": 499, "label": "Rs. 499 / mo", "bulk_limit": 10000, "tag": "POPULAR"},
    "Pro Plus": {"price": 999, "label": "Rs. 999 / mo", "bulk_limit": 50000, "tag": "GROWTH"},
    "Infinity": {"price": 1999, "label": "Rs. 1,999 / mo", "bulk_limit": 100000, "tag": "UNLIMITED"},
}

# Common HSN/SAC codes mapped to standard GST slabs (manual override hamesha allowed hai)
HSN_GST_MAP = {
    "1006": 5.0,   # Rice
    "1001": 5.0,   # Wheat
    "1101": 5.0,   # Atta / Flour
    "0401": 0.0,   # Fresh Milk
    "0402": 5.0,   # Milk Powder / Condensed
    "1701": 5.0,   # Sugar
    "1905": 18.0,  # Bakery / Biscuits
    "2106": 18.0,  # Food preparations
    "3004": 12.0,  # Medicines
    "3304": 18.0,  # Cosmetics
    "3401": 18.0,  # Soap
    "4802": 12.0,  # Paper
    "4901": 0.0,   # Books
    "6109": 5.0,   # T-shirts (basic slab)
    "6203": 12.0,  # Men's suits/trousers
    "6403": 18.0,  # Footwear
    "7308": 18.0,  # Iron/Steel structures
    "8471": 18.0,  # Computers / Laptops
    "8517": 18.0,  # Mobile phones / Telecom
    "8528": 18.0,  # Monitors / TVs
    "8703": 28.0,  # Passenger vehicles
    "9403": 18.0,  # Furniture
    "9954": 18.0,  # Construction services
    "9963": 5.0,   # Restaurant services
    "9971": 18.0,  # Financial services
    "9983": 18.0,  # IT / Professional services
}


def detect_gst_rate(item_name, hsn, default=18.0):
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


def detect_gst_mode(firm_gstin, party_gstin):
    f_code = (firm_gstin or "").strip()[:2]
    p_code = (party_gstin or "").strip()[:2]
    if f_code.isdigit() and p_code.isdigit():
        return ("Intra-State" if f_code == p_code else "Inter-State"), True
    return "Intra-State", False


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
    st.session_state.setdefault("last_auto_gst_key", "")
    st.session_state.setdefault("gst_pct_input", 18.0)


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
            f"{i}. {r['Item']} (HSN {r['HSN'] or '-'}) x{r['Qty']} @ {r['Rate']:.2f} "
            f"[GST {r.get('GST%', 0):.1f}%] = {r['Total']:.2f}"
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

st.title("Tax Super GST Pro")
st.caption(
    f"Independent GST Billing, Auto-GST, Bulk Export, Offline UPI QR & Plans  |  Active Plan: {current_plan}"
)

with st.sidebar:
    st.header("Firm Details")
    my_company = st.text_input("Company Name", "")
    my_gst = st.text_input("Firm GSTIN", "")
    my_upi = st.text_input("UPI ID (Customer Bills)", "")
    st.divider()
    st.markdown(f"**Current Plan:** {current_plan}")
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
        party = st.text_input("Party Name", "")
        p_gst = st.text_input("Party GSTIN", "")

        auto_mode, mode_detected = detect_gst_mode(my_gst, p_gst)
        mode_idx = 0 if auto_mode == "Intra-State" else 1
        mode = st.radio(
            "GST Mode",
            ["Intra-State", "Inter-State"],
            index=mode_idx,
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
        st.caption(f"Auto-GST source: {gst_source} -> {auto_gst_rate:.1f}% (zaroorat ho to edit karein)")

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

            m1, m2, m3, m4 = st.columns(4)
            m1.metric("CGST", f"Rs. {t_cgst:.2f}")
            m2.metric("SGST", f"Rs. {t_sgst:.2f}")
            m3.metric("IGST", f"Rs. {t_igst:.2f}")
            m4.metric("Grand Total", f"Rs. {g_tot:.2f}")

            if st.button("Supabase mein Save karein", type="primary", use_container_width=True):
                if not my_company.strip() or not inv_no.strip():
                    st.warning("Company Name aur Invoice Number zaroori hain.")
                else:
                    try:
                        sb = get_supabase()
                        f_res = (
                            sb.table("firms")
                            .insert(
                                {
                                    "name": my_company.strip(),
                                    "gstin": my_gst.strip(),
                                    "upi_id": my_upi.strip(),
                                }
                            )
                            .execute()
                        )
                        fid = f_res.data[0]["id"]
                        sb.table("invoices").insert(
                            {
                                "firm_id": fid,
                                "invoice_number": inv_no.strip(),
                                "total_amount": float(g_tot),
                            }
                        ).execute()
                        m_key = str(b_date)[:7]
                        st.session_state.session_invoices.append(
                            {
                                "Month": m_key,
                                "Invoice": inv_no.strip(),
                                "Type": v_type,
                                "CGST": t_cgst,
                                "Total": g_tot,
                            }
                        )
                        for r in items:
                            st.session_state.tax_ledger.append(
                                {
                                    "Month": m_key,
                                    "Item": r["Item"],
                                    "HSN": r["HSN"] or "-",
                                    "CGST": r["CGST"],
                                    "Type": v_type,
                                }
                            )
                        st.success("Supabase mein save ho gaya!")
                    except Exception as e:
                        st.error(f"Save error: {e}")

            xml_data = build_xml(v_type, my_company, party, b_date, inv_no, g_tot)
            txt_data = build_text(
                my_company, my_gst, my_upi, party, p_gst, inv_no, b_date, items, g_tot
            )
            wa_url = "https://wa.me/?text=" + urllib.parse.quote(
                f"{my_company} Bill {inv_no}: Rs. {g_tot:.2f}"
            )
            b1, b2, b3 = st.columns(3)
            b1.download_button(
                "XML", xml_data, file_name=f"{inv_no or 'bill'}.xml", use_container_width=True
            )
            b2.download_button(
                "Invoice", txt_data, file_name=f"{inv_no or 'bill'}.txt", use_container_width=True
            )
            b3.link_button("WhatsApp", wa_url, use_container_width=True)

            st.divider()
            st.caption("Customer Payment QR (seedha user ki sidebar UPI ID par jayega)")
            show_qr(
                my_upi,
                my_company,
                g_tot,
                inv_no,
                empty_msg="Sidebar mein valid UPI ID (jaise firm@upi) daalein.",
                key_suffix="customer_bill",
            )
        else:
            st.info("Item add karein.")

with tab2:
    max_bulk = plan_meta["bulk_limit"]
    st.info(
        f"Active Plan: **{current_plan}** — Max Bulk Limit: **{max_bulk:,}** records. "
        "Upgrade ke liye **Plans & Upgrade** tab dekhein."
    )

    c1, c2, c3, c4 = st.columns(4)
    prefix = c1.text_input("Prefix", "INV")
    start = c2.number_input("Start", min_value=1, value=1, step=1)
    default_count = min(1000, max_bulk)
    count = c3.number_input(
        "Count", min_value=1, max_value=max_bulk, value=default_count, step=100
    )
    amt = c4.number_input("Amount", min_value=0.0, value=100.0, step=10.0)

    csv_data = bulk_csv(prefix, start, count, datetime.date.today(), "Sales", "Bulk", amt)
    st.download_button(
        "Download CSV", csv_data, file_name="bulk_invoices.csv", mime="text/csv"
    )

    batch_size = st.number_input(
        "Batch Size (Max 500)", min_value=1, max_value=500, value=200, step=50
    )
    if st.button("Push Batch to Supabase"):
        if not my_company.strip():
            st.warning("Sidebar mein Company Name daalein.")
        else:
            try:
                sb = get_supabase()
                f_res = (
                    sb.table("firms")
                    .insert(
                        {
                            "name": my_company.strip(),
                            "gstin": my_gst.strip(),
                            "upi_id": my_upi.strip(),
                        }
                    )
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
    c1, c2, c3, c4 = st.columns(4)
    n = c1.text_input("Stock Name", key="sn")
    h = c2.text_input("Stock HSN", key="sh")
    r = c3.number_input("Stock Rate", min_value=0.0, value=0.0, key="sr")
    s = c4.number_input("Stock Qty", min_value=0.0, value=0.0, key="ss")
    if st.button("Add Stock") and n.strip():
        st.session_state.inventory.append(
            {"Name": n.strip(), "HSN": h.strip(), "Rate": r, "Stock": s}
        )
        st.rerun()
    if st.session_state.inventory:
        st.dataframe(st.session_state.inventory, use_container_width=True)

with tab4:
    c1, c2 = st.columns(2)
    cat = c1.selectbox("Category", ["Rent", "Salary", "Electricity", "Transport", "Other"])
    e_amt = c2.number_input("Expense Amount", min_value=0.0, value=0.0, step=10.0)
    if st.button("Save Expense") and e_amt > 0:
        st.session_state.expenses.append(
            {"Date": str(datetime.date.today()), "Category": cat, "Amount": e_amt}
        )
        st.rerun()
    if st.session_state.expenses:
        st.dataframe(st.session_state.expenses, use_container_width=True)

with tab5:
    sales = sum(x["Total"] for x in st.session_state.session_invoices if x["Type"] == "Sales")
    exp = sum(x["Amount"] for x in st.session_state.expenses)
    k1, k2, k3 = st.columns(3)
    k1.metric("Sales", f"Rs. {sales:.2f}")
    k2.metric("Expenses", f"Rs. {exp:.2f}")
    k3.metric("Net P&L", f"Rs. {sales - exp:.2f}")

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
            st.subheader("Firms")
            st.dataframe(sb.table("firms").select("*").execute().data, use_container_width=True)
            st.subheader("Invoices")
            st.dataframe(
                sb.table("invoices").select("*").execute().data, use_container_width=True
            )
        except Exception as e:
            st.error(f"Load error: {e}")

with tab7:
    st.subheader("Plans & Upgrade")
    st.caption(
        "Customer bills ka UPI QR user ke account mein jaata hai; plan upgrade ka payment sirf aapke OWNER_UPI_ID (secrets) par."
    )

    plan_cards = [
        ("Regular", "Rs. 0 / mo", "Billing, GST, QR, bulk up to 500"),
        ("Pro", "Rs. 499 / mo", "Bulk up to 10,000 + XML & exports"),
        ("Pro Plus", "Rs. 999 / mo", "Bulk up to 50,000 + P&L reports"),
        ("Infinity", "Rs. 1,999 / mo", "Bulk up to 1,00,000 + full access"),
    ]
    cols = st.columns(4)
    for col, (p_name, p_price, p_desc) in zip(cols, plan_cards):
        meta = PLAN_CONFIG[p_name]
        with col:
            with st.container(border=True):
                st.caption(meta["tag"])
                st.markdown(f"### {p_name}")
                st.markdown(f"**{p_price}**")
                st.write(p_desc)
                if p_name == "Regular":
                    if st.button("Activate Regular", key="btn_regular", use_container_width=True):
                        st.session_state.current_plan = "Regular"
