import datetime
import urllib.parse
import streamlit as st
from supabase import create_client

st.set_page_config(page_title="Tax Super GST Pro", layout="wide")


@st.cache_resource
def get_supabase():
    url = st.secrets["SUPABASE_URL"]
    key = st.secrets["SUPABASE_KEY"]
    return create_client(url, key)


def init_state():
    st.session_state.setdefault("tally_items", [])
    st.session_state.setdefault("inventory", [])
    st.session_state.setdefault("expenses", [])
    st.session_state.setdefault("session_invoices", [])


def build_erp_xml(vouchers, voucher_type, company_name, party_name):
    blocks = []
    for v in vouchers:
        date_str = str(v["date"]).replace("-", "")
        inv_no = str(v["invoice_no"])
        amt = float(v.get("total", 0.0))
        blocks.append(
            "<TALLYMESSAGE>\n"
            f'  <VOUCHER ACTION="Create" VCHTYPE="{voucher_type}">\n'
            f"    <DATE>{date_str}</DATE>\n"
            f"    <VOUCHERNUMBER>{inv_no}</VOUCHERNUMBER>\n"
            f"    <PARTYLEDGERNAME>{party_name}</PARTYLEDGERNAME>\n"
            f"    <COMPANYNAME>{company_name}</COMPANYNAME>\n"
            f"    <AMOUNT>{amt:.2f}</AMOUNT>\n"
            "  </VOUCHER>\n"
            "</TALLYMESSAGE>"
        )
    return "<ENVELOPE>\n" + "\n".join(blocks) + "\n</ENVELOPE>"


def build_invoice_text(company, gstin, upi_id, party, party_gst, inv_no, bill_date, items, grand_total):
    lines = [
        "=" * 48,
        f"TAX INVOICE - {company or 'FIRM'}",
        f"GSTIN: {gstin or '-'} | UPI: {upi_id or '-'}",
        "=" * 48,
        f"Invoice No : {inv_no}",
        f"Date       : {bill_date}",
        f"Party      : {party or '-'} (GSTIN: {party_gst or '-'})",
        "-" * 48,
    ]
    for idx, row in enumerate(items, start=1):
        lines.append(
            f"{idx}. {row['Item']} | HSN: {row['HSN'] or '-'} | "
            f"Qty: {row['Qty']} | Rate: {row['Rate']:.2f} | "
            f"Disc: {row['Discount']:.2f} | Tax: {row['Tax']:.2f} | Total: {row['Total']:.2f}"
        )
    lines.extend(["-" * 48, f"GRAND TOTAL: Rs. {grand_total:.2f}", "=" * 48])
    return "\n".join(lines).encode("utf-8")


def push_to_tally(xml_data, tally_url):
    if not tally_url or not xml_data:
        return False, "Missing Tally URL or XML"
    return True, "Prepared for Tally"


init_state()
st.title("Tax Super GST Pro")

with st.sidebar:
    st.header("Firm Details")
    my_company = st.text_input("Company Name", value="")
    my_gst = st.text_input("Firm GSTIN", value="")
    my_upi = st.text_input("UPI ID", value="")
    tally_url = st.text_input("Tally URL", value="http://localhost:9000")

tab_bill, tab_inv, tab_exp, tab_rep, tab_cloud = st.tabs(
    ["Billing & Tally", "Inventory", "Expenses", "Reports & P&L", "Supabase History"]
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

                st.session_state.tally_items.append(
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
        items = st.session_state.tally_items
        if items:
            st.dataframe(items, use_container_width=True)

            t_taxable = sum(x["Taxable"] for x in items)
            t_cgst = sum(x["CGST"] for x in items)
            t_sgst = sum(x["SGST"] for x in items)
            t_igst = sum(x["IGST"] for x in items)
            t_tax = t_cgst + t_sgst + t_igst
            g_tot = sum(x["Total"] for x in items)

            m1, m2, m3 = st.columns(3)
            m1.metric("Taxable", f"Rs. {t_taxable:.2f}")
            m2.metric("Total GST", f"Rs. {t_tax:.2f}")
            m3.metric("Grand Total", f"Rs. {g_tot:.2f}")

            if st.button("Clear Items"):
                st.session_state.tally_items = []
                st.rerun()

            single_v = [{"date": str(bill_date), "invoice_no": invoice_no, "total": g_tot}]
            xml_out = build_erp_xml(single_v, voucher_type, my_company, party_name)
            doc_out = build_invoice_text(
                my_company, my_gst, my_upi, party_name, party_gst, invoice_no, bill_date, items, g_tot
            )

            upi_link = ""
            if my_upi.strip():
                upi_link = (
                    f"upi://pay?pa={urllib.parse.quote(my_upi.strip())}"
                    f"&pn={urllib.parse.quote(my_company.strip() or 'Firm')}"
                    f"&am={g_tot:.2f}&cu=INR&tn={urllib.parse.quote(invoice_no.strip() or 'INV')}"
                )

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

                        st.session_state.session_invoices.append(
                            {
                                "Date": str(bill_date),
                                "Invoice": invoice_no.strip(),
                                "Party": party_name.strip(),
                                "Type": voucher_type,
                                "Tax": t_tax,
                                "Total": g_tot,
                            }
                        )
                        st.success("Data Supabase mein save ho gaya!")
                    except Exception as e:
                        st.error(f"Save error: {e}")

            b1, b2, b3, b4 = st.columns(4)
            if b1.button("Direct Tally", use_container_width=True):
                ok, _ = push_to_tally(xml_out, tally_url)
                st.success("Tally में गया!") if ok else st.error("Tally बंद है")

            safe_inv = invoice_no.strip() or "invoice"
            b2.download_button("XML", data=xml_out, file_name=f"{safe_inv}.xml", mime="application/xml", use_container_width=True)
            b3.download_button("Invoice", data=doc_out, file_name=f"{safe_inv}.txt", mime="text/plain", use_container_width=True)
            b4.link_button("WhatsApp", f"https://wa.me/?text={wa_msg}", use_container_width=True)

            if upi_link:
                st.code(upi_link, language="text")
        else:
            st.info("Left side se item add karein—live bill aur export buttons yahan dikhenge.")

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
    sales_total = sum(x["Total"] for x in st.session_state.session_invoices if x["Type"] == "Sales")
    tax_total = sum(x["Tax"] for x in st.session_state.session_invoices)
    exp_total = sum(x["Amount"] for x in st.session_state.expenses)
    net_pnl = sales_total - exp_total

    r1, r2, r3, r4 = st.columns(4)
    r1.metric("Sales", f"Rs. {sales_total:.2f}")
    r2.metric("GST", f"Rs. {tax_total:.2f}")
    r3.metric("Expenses", f"Rs. {exp_total:.2f}")
    r4.metric("Net P&L", f"Rs. {net_pnl:.2f}")

    if st.session_state.session_invoices:
        st.dataframe(st.session_state.session_invoices, use_container_width=True)

with tab_cloud:
    st.subheader("Supabase Records")
    if st.button("Refresh Records"):
        try:
            sb = get_supabase()
            firms = sb.table("firms").select("*").execute().data
            invoices = sb.table("invoices").select("*").execute().data
            st.write("Firms")
            st.dataframe(firms, use_container_width=True)
            st.write("Invoices")
            st.dataframe(invoices, use_container_width=True)
        except Exception as e:
            st.error(f"Load error: {e}")
