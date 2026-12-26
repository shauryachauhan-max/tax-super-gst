import csv
import datetime
import io
import urllib.parse
import streamlit as st

st.set_page_config(page_title="Tax Super GST Pro", layout="wide")


@st.cache_resource
def get_supabase():
    try:
        from supabase import create_client
    except Exception as e:
        raise RuntimeError(f"supabase package missing: {e}")

    url = st.secrets.get("SUPABASE_URL", "")
    key = st.secrets.get("SUPABASE_KEY", "")
    if not url or not key:
        raise RuntimeError("st.secrets mein SUPABASE_URL aur SUPABASE_KEY set karein.")
    return create_client(url, key)


def init_state():
    st.session_state.setdefault("bill_items", [])
    st.session_state.setdefault("inventory", [])
    st.session_state.setdefault("expenses", [])
    st.session_state.setdefault("session_invoices", [])
    st.session_state.setdefault("tax_ledger", [])


def build_erp_xml(voucher_type, company_name, party_name, bill_date, invoice_no, total_amt):
    def esc(val):
        return (
            str(val or "")
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
        )

    date_str = str(bill_date).replace("-", "")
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
        f"          <COMPANY>{esc(company_name or 'Firm')}</COMPANY>\n"
        "        </STATICVARIABLES>\n"
        "      </REQUESTDESC>\n"
        "      <REQUESTDATA>\n"
        "        <MESSAGE>\n"
        f'          <VOUCHER TYPE="{esc(voucher_type)}" ACTION="Create">\n'
        f"            <DATE>{esc(date_str)}</DATE>\n"
        f"            <NUMBER>{esc(invoice_no or 'INV')}</NUMBER>\n"
        f"            <PARTY>{esc(party_name or 'Cash')}</PARTY>\n"
        f"            <AMOUNT>{float(total_amt):.2f}</AMOUNT>\n"
        "          </VOUCHER>\n"
        "        </MESSAGE>\n"
        "      </REQUESTDATA>\n"
        "    </IMPORTDATA>\n"
        "  </BODY>\n"
        "</ENVELOPE>"
    )


def build_invoice_text(company, gstin, upi_id, party, party_gst, inv_no, bill_date, items, grand_total):
    lines = [
        "=" * 48,
        f"TAX INVOICE - {company or 'FIRM'}",
        f"GSTIN: {gstin or '-'} | UPI: {upi_id or '-'}",
        "=" * 48,
        f"Invoice No : {inv_no or '-'}",
        f"Date       : {bill_date}",
        f"Party      : {party or '-'} (GSTIN: {party_gst or '-'})",
        "-" * 48,
    ]
    for idx, row in enumerate(items, start=1):
        lines.append(
            f"{idx}. {row['Item']} | HSN: {row['HSN'] or '-'} | "
            f"Qty: {row['Qty']} | Rate: {row['Rate']:.2f} | "
            f"Disc: {row['Discount']:.2f} | CGST: {row['CGST']:.2f} | SGST: {row['SGST']:.2f} | "
            f"IGST: {row['IGST']:.2f} | Total: {row['Total']:.2f}"
        )
    lines.extend(["-" * 48, f"GRAND TOTAL: Rs. {grand_total:.2f}", "=" * 48])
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


def render_upi_qr(upi_id: str, payee_name: str, amount: float, invoice_no: str):
    clean_upi = (upi_id or "").strip()
    if not clean_upi:
        st.info("QR code ke liye sidebar mein UPI ID daalein.")
        return

    upi_link = build_upi_link(clean_upi, payee_name, amount, invoice_no)
    if not upi_link:
        st.warning("UPI ID mein '@' hona chahiye (jaise firm@upi).")
        return

    safe_inv = (invoice_no or "invoice").strip()
    try:
        import qrcode

        qr = qrcode.QRCode(version=1, box_size=8, border=3)
        qr.add_data(upi_link)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        png_bytes = buf.getvalue()

        c1, c2 = st.columns([1, 1.4])
        with c1:
            st.image(png_bytes, caption=f"Scan to Pay • Rs. {amount:.2f}", width=220)
            st.download_button(
                "QR PNG Download",
                data=png_bytes,
                file_name=f"{safe_inv}_upi_qr.png",
                mime="image/png",
                use_container_width=True,
            )
        with c2:
            st.caption("Offline QR Ready")
            st.code(upi_link, language="text")
    except Exception:
        # Pure fallback (no external network call, no crash)
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="220" height="220" viewBox="0 0 220 220">'
            '<rect width="220" height="220" fill="#ffffff"/>'
            '<rect x="16" y="16" width="56" height="56" fill="#000000"/>'
            '<rect x="148" y="16" width="56" height="56" fill="#000000"/>'
            '<rect x="16" y="148" width="56" height="56" fill="#000000"/>'
            '<text x="110" y="116" font-size="12" text-anchor="middle" fill="#000000">UPI QR</text>'
            "</svg>"
        )
        st.warning("qrcode package install nahi hai; requirements.txt mein qrcode[pil] add karke reboot karein.")
        st.download_button(
            "QR Fallback SVG Download",
            data=svg.encode("utf-8"),
            file_name=f"{safe_inv}_upi_qr.svg",
            mime="image/svg+xml",
        )
        st.code(upi_link, language="text")


def generate_bulk_csv(prefix, start_num, count, bill_date, voucher_type, party_name, base_amount):
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["invoice_number", "date", "month", "voucher_type", "party_name", "total_amount"])
    date_str = str(bill_date)
    month_str = date_str[:7]
    for i in range(count):
        inv_no = f"{prefix}-{start_num + i:06d}"
        writer.writerow([inv_no, date_str, month_str, voucher_type, party_name, f"{base_amount:.2f}"])
    return buf.getvalue().encode("utf-8")


def build_monthly_cgst_breakdown(ledger_rows, selected_month):
    grouped = {}
    for r in ledger_rows:
        if r["Month"] != selected_month or r["Type"] != "Sales":
            continue
        key = (r["Item"], r["HSN"] or "-")
        if key not in grouped:
            grouped[key] = {
                "Item": r["Item"],
                "HSN": r["HSN"] or "-",
                "Taxable": 0.0,
                "CGST": 0.0,
                "SGST": 0.0,
                "IGST": 0.0,
            }
        grouped[key]["Taxable"] += r["Taxable"]
        grouped[key]["CGST"] += r["CGST"]
        grouped[key]["SGST"] += r["SGST"]
        grouped[key]["IGST"] += r["IGST"]
    return sorted(grouped.values(), key=lambda x: x["CGST"], reverse=True)


init_state()
st.title("Tax Super GST Pro")

with st.sidebar:
    st.header("Firm Details")
    my_company = st.text_input("Company Name", value="")
    my_gst = st.text_input("Firm GSTIN", value="")
    my_upi = st.text_input("UPI ID", value="")

tab_bill, tab_bulk, tab_inv, tab_exp, tab_rep, tab_cloud = st.tabs(
    ["Billing & Export", "Bulk Generator", "Inventory", "Expenses", "Reports & P&L", "Supabase History"]
)

with tab_bill:
    left, right = st.columns([1, 1.35])

    with left:
        st.subheader("Invoice & Party")
        c1, c2 = st.columns(2)
        invoice_no = c1.text_input("Invoice Number", value="")
        bill_date = c2.date_input("Bill Date", value=datetime.date.today())

        c3, c4 = st.columns(2)
        voucher_type = c3.selectbox("Voucher Type", ["Sales", "Purchase", "Debit Note", "Credit Note"])
        gst_mode = c4.radio("GST Mode", ["Intra-State (CGST+SGST)", "Inter-State (IGST)"], horizontal=True)

        party_name = st.text_input("Party Name", value="")
        party_gst = st.text_input("Party GSTIN", value="")

        st.divider()
        st.subheader("Add Item")
        inv_options = ["Custom"] + [x["name"] for x in st.session_state.inventory]
        selected_inv = st.selectbox("From Inventory", inv_options)

        base_hsn, base_rate, base_gst = "", 0.0, 18.0
        if selected_inv != "Custom":
            found = next((x for x in st.session_state.inventory if x["name"] == selected_inv), None)
            if found:
                base_hsn, base_rate, base_gst = found["hsn"], found["rate"], found["gst"]

        item_name = st.text_input("Item Name", value="" if selected_inv == "Custom" else selected_inv)
        i1, i2, i3 = st.columns(3)
        hsn = i1.text_input("HSN/SAC", value=base_hsn)
        qty = i2.number_input("Qty", min_value=0.0, value=1.0, step=1.0)
        rate = i3.number_input("Rate", min_value=0.0, value=float(base_rate), step=1.0)

        i4, i5 = st.columns(2)
        disc_pct = i4.number_input("Discount %", min_value=0.0, max_value=100.0, value=0.0, step=1.0)
        gst_pct = i5.number_input("GST %", min_value=0.0, value=float(base_gst), step=1.0)

        if st.button("Add Item", use_container_width=True):
            if not item_name.strip() or qty <= 0:
                st.warning("Item name aur valid Qty daalein.")
            else:
                gross = qty * rate
                disc_amt = gross * (disc_pct / 100.0)
                taxable = gross - disc_amt
                tax_amt = taxable * (gst_pct / 100.0)
                cgst = sgst = igst = 0.0
                if gst_mode.startswith("Intra"):
                    cgst = sgst = tax_amt / 2.0
                else:
                    igst = tax_amt
                total = taxable + tax_amt

                st.session_state.bill_items.append(
                    {
                        "Item": item_name.strip(),
                        "HSN": hsn.strip(),
                        "Qty": qty,
                        "Rate": rate,
                        "Discount": disc_amt,
                        "Taxable": taxable,
                        "CGST": cgst,
                        "SGST": sgst,
                        "IGST": igst,
                        "Tax": tax_amt,
                        "Total": total,
                    }
                )
                if selected_inv != "Custom" and voucher_type == "Sales":
                    for row in st.session_state.inventory:
                        if row["name"] == selected_inv:
                            row["stock"] = max(0.0, row["stock"] - qty)
                st.rerun()

    with right:
        st.subheader("Live Bill")
        items = st.session_state.bill_items
        if items:
            st.dataframe(items, use_container_width=True)

            t_taxable = sum(x["Taxable"] for x in items)
            t_cgst = sum(x["CGST"] for x in items)
            t_sgst = sum(x["SGST"] for x in items)
            t_igst = sum(x["IGST"] for x in items)
            t_tax = t_cgst + t_sgst + t_igst
            g_tot = sum(x["Total"] for x in items)

            m1, m2, m3, m4 = st.columns(4)
            m1.metric("Taxable", f"Rs. {t_taxable:.2f}")
            m2.metric("CGST", f"Rs. {t_cgst:.2f}")
            m3.metric("SGST/IGST", f"Rs. {(t_sgst + t_igst):.2f}")
            m4.metric("Grand Total", f"Rs. {g_tot:.2f}")

            if st.button("Clear Items"):
                st.session_state.bill_items = []
                st.rerun()

            xml_out = build_erp_xml(voucher_type, my_company, party_name, bill_date, invoice_no, g_tot)
            doc_out = build_invoice_text(
                my_company, my_gst, my_upi, party_name, party_gst, invoice_no, bill_date, items, g_tot
            )
            upi_link = build_upi_link(my_upi, my_company, g_tot, invoice_no)
            wa_text = (
                f"Namaste {party_name}, {my_company} se bill {invoice_no} - Rs. {g_tot:.2f}"
                + (f"\nUPI: {upi_link}" if upi_link else "")
            )
            wa_msg = urllib.parse.quote(wa_text)

            if st.button("Supabase mein Save karein", type="primary", use_container_width=True):
                if not my_company.strip() or not invoice_no.strip():
                    st.warning("Save karne se pehle Company Name aur Invoice Number daalein.")
                else:
                    try:
                        sb = get_supabase()
                        firm_res = (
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
                        firm_id = firm_res.data[0]["id"]

                        sb.table("invoices").insert(
                            {
                                "firm_id": firm_id,
                                "invoice_number": invoice_no.strip(),
                                "total_amount": float(g_tot),
                            }
                        ).execute()

                        month_key = str(bill_date)[:7]
                        st.session_state.session_invoices.append(
                            {
                                "Month": month_key,
                                "Date": str(bill_date),
                                "Invoice": invoice_no.strip(),
                                "Party": party_name.strip(),
                                "Type": voucher_type,
                                "CGST": t_cgst,
                                "SGST": t_sgst,
                                "IGST": t_igst,
                                "Tax": t_tax,
                                "Total": g_tot,
                            }
                        )
                        for it in items:
                            st.session_state.tax_ledger.append(
                                {
                                    "Month": month_key,
                                    "Date": str(bill_date),
                                    "Invoice": invoice_no.strip(),
                                    "Type": voucher_type,
                                    "Item": it["Item"],
                                    "HSN": it["HSN"],
                                    "Taxable": it["Taxable"],
                                    "CGST": it["CGST"],
                                    "SGST": it["SGST"],
                                    "IGST": it["IGST"],
                                }
                            )
                        st.success("Data Supabase mein save ho gaya!")
                    except Exception as e:
                        st.error(f"Save error: {e}")

            b1, b2, b3 = st.columns(3)
            safe_inv = (invoice_no or "invoice").strip()
            b1.download_button("XML", data=xml_out, file_name=f"{safe_inv}.xml", mime="application/xml", use_container_width=True)
            b2.download_button("Invoice", data=doc_out, file_name=f"{safe_inv}.txt", mime="text/plain", use_container_width=True)
            b3.link_button("WhatsApp", f"https://wa.me/?text={wa_msg}", use_container_width=True)

            st.divider()
            render_upi_qr(my_upi, my_company, g_tot, invoice_no)
        else:
            st.info("Left side se item add karein—live bill aur export buttons yahan dikhenge.")

with tab_bulk:
    st.subheader("Bulk Invoice Generator (Up to 1,00,000 Records)")
    b_c1, b_c2, b_c3 = st.columns(3)
    prefix = b_c1.text_input("Prefix", value="INV")
    start_num = b_c2.number_input("Start Number", min_value=1, value=1, step=1)
    bulk_count = b_c3.number_input("Total Bills", min_value=1, max_value=100000, value=100000, step=1000)

    b_c4, b_c5, b_c6 = st.columns(3)
    bulk_date = b_c4.date_input("Bulk Date", value=datetime.date.today(), key="bulk_date")
    bulk_type = b_c5.selectbox("Bulk Type", ["Sales", "Purchase"], key="bulk_type")
    bulk_amount = b_c6.number_input("Amount per Bill", min_value=0.0, value=100.0, step=10.0)
    bulk_party = st.text_input("Default Party Name", value="Bulk Customer")

    csv_bytes = generate_bulk_csv(
        prefix.strip() or "INV",
        int(start_num),
        int(bulk_count),
        bulk_date,
        bulk_type,
        bulk_party.strip() or "Customer",
        float(bulk_amount),
    )
    st.download_button(
        f"Download {int(bulk_count)} Bills CSV",
        data=csv_bytes,
        file_name=f"bulk_invoices_{int(bulk_count)}.csv",
        mime="text/csv",
        type="primary",
        use_container_width=True,
    )

    st.divider()
    batch_size = st.number_input("Batch Size (Max 500)", min_value=1, max_value=500, value=200, step=50)
    if st.button("Push Batch to Supabase"):
        if not my_company.strip():
            st.warning("Sidebar mein Company Name daalein.")
        else:
            try:
                sb = get_supabase()
                firm_res = (
                    sb.table("firms")
                    .insert({"name": my_company.strip(), "gstin": my_gst.strip(), "upi_id": my_upi.strip()})
                    .execute()
                )
                firm_id = firm_res.data[0]["id"]
                rows = [
                    {
                        "firm_id": firm_id,
                        "invoice_number": f"{prefix.strip() or 'INV'}-{int(start_num) + i:06d}",
                        "total_amount": float(bulk_amount),
                    }
                    for i in range(int(batch_size))
                ]
                sb.table("invoices").insert(rows).execute()
                st.success(f"{int(batch_size)} records Supabase mein save ho gaye!")
            except Exception as e:
                st.error(f"Batch save error: {e}")

with tab_inv:
    st.subheader("Inventory & Stock")
    c1, c2, c3, c4, c5 = st.columns(5)
    inv_name = c1.text_input("Name", key="inv_name")
    inv_hsn = c2.text_input("HSN", key="inv_hsn")
    inv_rate = c3.number_input("Rate", min_value=0.0, value=0.0, key="inv_rate")
    inv_gst = c4.number_input("GST %", min_value=0.0, value=18.0, key="inv_gst")
    inv_stock = c5.number_input("Stock", min_value=0.0, value=0.0, key="inv_stock")
    if st.button("Save Stock Item"):
        if inv_name.strip():
            st.session_state.inventory.append(
                {
                    "name": inv_name.strip(),
                    "hsn": inv_hsn.strip(),
                    "rate": inv_rate,
                    "gst": inv_gst,
                    "stock": inv_stock,
                }
            )
            st.rerun()
    if st.session_state.inventory:
        st.dataframe(st.session_state.inventory, use_container_width=True)
    else:
        st.info("Abhi koi stock item nahi hai.")

with tab_exp:
    st.subheader("Expenses")
    e1, e2, e3 = st.columns(3)
    exp_cat = e1.selectbox("Category", ["Rent", "Salary", "Electricity", "Transport", "Purchase", "Other"])
    exp_note = e2.text_input("Note")
    exp_amt = e3.number_input("Amount", min_value=0.0, value=0.0, step=10.0)
    if st.button("Save Expense"):
        if exp_amt > 0:
            st.session_state.expenses.append(
                {"Date": str(datetime.date.today()), "Category": exp_cat, "Note": exp_note.strip(), "Amount": exp_amt}
            )
            st.rerun()
    if st.session_state.expenses:
        st.dataframe(st.session_state.expenses, use_container_width=True)
    else:
        st.info("Abhi koi expense record nahi hai.")

with tab_rep:
    st.subheader("Reports & P&L")
    sales_total = sum(x["Total"] for x in st.session_state.session_invoi
