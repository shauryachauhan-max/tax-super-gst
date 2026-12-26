import streamlit as st
from supabase import create_client

@st.cache_resource
def get_supabase():
    return create_client(
        st.secrets["SUPABASE_URL"],
        st.secrets["SUPABASE_KEY"],
    )
import datetime
import urllib.request
import urllib.parse
import csv
import io
import qrcode
from fpdf import FPDF

st.set_page_config(page_title="Tax Super GST Pro", page_icon="💎", layout="wide")

with st.sidebar:
    st.header("💎 Pro प्लान और लाइसेंस")
    license_key = st.text_input("Pro License Key डालें", type="password", placeholder="Demo: PRO2026")
    is_pro = license_key.strip().upper() in ["SHAURYA99", "VIP7680", "AGRA9999"]
    if is_pro:
        st.success("✅ PRO PLAN एक्टिव है!")
    else:
        st.warning("🔒 FREE PLAN: 3 आइटम और 5 बल्क बिल फ्री।")
        st.markdown("👉 **[₹299/महीना में Pro Key खरीदें](https://razorpay.com)**")
    st.divider()
    st.header("🏢 आपकी फर्म")
    my_company = st.text_input("फर्म का नाम", "MY_COMPANY")
    my_gst = st.text_input("आपका GSTIN", "MY_GST")
    my_upi = st.text_input("आपकी UPI ID", "MY_UPI")
    voucher_type = st.selectbox("वाउचर प्रकार", ["Sales", "Purchase"])
    tally_url = st.text_input("ERP/XML Port URL", "http://localhost:9000")

st.title("💎 Tax Super GST, WhatsApp और अकाउंटिंग सॉफ्टवेयर")

def build_erp_xml(vouchers_list, v_type):
    v_xml = ""
    for v in vouchers_list:
        t_date = v["date"].replace("-", "")
        is_pos = "Yes" if v_type == "Sales" else "No"
        p_sign = "-" if v_type == "Sales" else ""
        l_sign = "" if v_type == "Sales" else "-"
        items_block = ""
        for item in v["items"]:
            items_block += f"<ALLINVENTORYENTRIES.LIST><STOCKITEMNAME>{item['Item']}</STOCKITEMNAME><ISDEEMEDPOSITIVE>{'No' if v_type == 'Sales' else 'Yes'}</ISDEEMEDPOSITIVE><RATE>{item['Rate']}/Nos</RATE><AMOUNT>{l_sign}{item['Taxable']:.2f}</AMOUNT><ACTUALQTY>{item['Qty']} Nos</ACTUALQTY><BILLEDQTY>{item['Qty']} Nos</BILLEDQTY></ALLINVENTORYENTRIES.LIST>"
        v_xml += f'<TALLYMESSAGE xmlns:UDF="TallyUDF"><VOUCHER VCHTYPE="{v_type}" ACTION="Create"><DATE>{t_date}</DATE><VOUCHERTYPENAME>{v_type}</VOUCHERTYPENAME><VOUCHERNUMBER>{v["invoice_no"]}</VOUCHERNUMBER><PARTYLEDGERNAME>{v["party_name"]}</PARTYLEDGERNAME><PARTYGSTIN>{v["party_gst"]}</PARTYGSTIN><IRN>{v.get("irn", "")}</IRN><ALLLEDGERENTRIES.LIST><LEDGERNAME>{v["party_name"]}</LEDGERNAME><ISDEEMEDPOSITIVE>{is_pos}</ISDEEMEDPOSITIVE><AMOUNT>{p_sign}{v["grand_total"]:.2f}</AMOUNT></ALLLEDGERENTRIES.LIST><ALLLEDGERENTRIES.LIST><LEDGERNAME>CGST</LEDGERNAME><ISDEEMEDPOSITIVE>{"No" if v_type == "Sales" else "Yes"}</ISDEEMEDPOSITIVE><AMOUNT>{l_sign}{v["total_cgst"]:.2f}</AMOUNT></ALLLEDGERENTRIES.LIST><ALLLEDGERENTRIES.LIST><LEDGERNAME>SGST</LEDGERNAME><ISDEEMEDPOSITIVE>{"No" if v_type == "Sales" else "Yes"}</ISDEEMEDPOSITIVE><AMOUNT>{l_sign}{v["total_sgst"]:.2f}</AMOUNT></ALLLEDGERENTRIES.LIST>{items_block}</VOUCHER></TALLYMESSAGE>'
    return f"<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER><BODY><IMPORTDATA><REQUESTDESC><REPORTNAME>Vouchers</REPORTNAME></REQUESTDESC><REQUESTDATA>{v_xml}</REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"

def push_to_tally(xml_data, url):
    try:
        req = urllib.request.Request(url, data=xml_data.encode("utf-8"), headers={"Content-Type": "text/xml"})
        with urllib.request.urlopen(req, timeout=8) as res:
            return True, res.read().decode("utf-8", errors="ignore")
    except Exception as e:
        return False, str(e)

def make_pdf(gstin, party, party_gst, inv_no, inv_date, irn, items):
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 15)
    pdf.cell(0, 10, "TAX INVOICE / E-INVOICE", ln=True, align="C")
    pdf.set_font("Helvetica", "", 10)
    pdf.cell(130, 6, f"Seller GSTIN: {gstin} | IRN: {irn[:35]}", ln=True)
    pdf.cell(130, 6, f"Bill To: {party} ({party_gst}) | Inv: {inv_no} | Date: {inv_date}", ln=True)
    qr_buf = io.BytesIO()
    qrcode.make(f"GSTIN:{gstin}|Inv:{inv_no}|IRN:{irn}").save(qr_buf, format="PNG")
    qr_buf.seek(0)
    pdf.image(qr_buf, x=165, y=20, w=28, h=28)
    pdf.ln(18)
    tot = 0.0
    for idx, i in enumerate(items, 1):
        tot += i["Total"]
        pdf.cell(0, 7, f"{idx}. {i['Item']} (HSN:{i['HSN']}) | Qty:{i['Qty']} x Rs.{i['Rate']} = Rs.{i['Total']}", border=1, ln=True)
    pdf.set_font("Helvetica", "B", 11)
    pdf.cell(0, 9, f"Grand Total: Rs. {tot:.2f}", border=1, ln=True, align="R")
    return bytes(pdf.output())
tab1, tab2, tab3, tab4 = st.tabs(["🧾 1. E-Invoice + WhatsApp", "📒 2. उधार रिमाइंडर", "📦 3. 1 LAKH बिल Tally Export", "⚖️ 4. GST Reconciliation"])

with tab1:
    if "tally_items" not in st.session_state:
        st.session_state.tally_items = list()
    if "khata_list" not in st.session_state:
        st.session_state.khata_list = list()

    left_col, right_col = st.columns([1.1, 1], gap="large")
    with left_col:
        st.subheader("1️⃣ पार्टी विवरण")
        c1, c2 = st.columns(2)
        party_name = c1.text_input("पार्टी का नाम", "Sharma General Store")
        party_phone = c2.text_input("WhatsApp नंबर", "919876543210")
        c3, c4 = st.columns(2)
        party_gst = c3.text_input("पार्टी GSTIN", "09AAACH7409R1ZZ")
        pay_status = c4.selectbox("पेमेंट स्थिति", ["उधार (Pending)", "Paid (प्राप्त)"])
        c5, c6, c7 = st.columns(3)
        invoice_no = c5.text_input("बिल नंबर", "INV-2026-01")
        bill_date = c6.date_input("तारीख", datetime.date.today())
        irn_no = c7.text_input("E-Invoice IRN", "a1b2c3d4e5f6g7h8i9j0")

        st.subheader("2️⃣ सामान जोड़ें")
        with st.form("item_form", clear_on_submit=True):
            f1, f2 = st.columns([2, 1])
            item_name = f1.text_input("आइटम का नाम", placeholder="Sugar, Oil")
            hsn_code = f2.text_input("HSN कोड", "1701")
            f3, f4, f5 = st.columns(3)
            qty = f3.number_input("मात्रा", min_value=1, value=1)
            rate = f4.number_input("रेट (₹)", min_value=1.0, value=100.0)
            gst_pct = f5.selectbox("GST %", [0, 5, 12, 18, 28], index=1)
            if st.form_submit_button("➕ बिल में जोड़ें", type="primary") and item_name:
                if not is_pro and len(st.session_state.tally_items) >= 3:
                    st.error("🔒 फ्री प्लान में 3 आइटम ही जुड़ेंगे! Pro Key (`PRO2026`) डालें।")
                else:
                    taxable = qty * rate
                    cgst = (taxable * (gst_pct / 2)) / 100
                    st.session_state.tally_items.append({"Item": item_name, "HSN": hsn_code, "Qty": qty, "Rate": rate, "Taxable": round(taxable, 2), "CGST": round(cgst, 2), "SGST": round(cgst, 2), "Total": round(taxable + 2*cgst, 2)})

    with right_col:
        st.subheader("👁️ लाइव E-Invoice प्रीव्यू")
        with st.container(border=True):
            t1, t2 = st.columns([3, 1])
            t1.markdown(f"### {my_company}\n**GSTIN:** {my_gst} | **स्थिति:** {pay_status}\n\n**IRN:** {irn_no}")
            qbuf = io.BytesIO()
            qrcode.make(f"GSTIN:{my_gst}|Inv:{invoice_no}|IRN:{irn_no}").save(qbuf, format="PNG")
            t2.image(qbuf.getvalue(), width=85)
            st.divider()
            if st.session_state.tally_items:
                st.table(st.session_state.tally_items)
                t_cgst = sum(i["CGST"] for i in st.session_state.tally_items)
                g_tot = sum(i["Total"] for i in st.session_state.tally_items)
                st.success(f"### कुल देय राशि: ₹{g_tot:.2f}")
            else:
                st.info("बाईं तरफ से सामान जोड़ें—यहाँ लाइव बिल दिखेगा।")

        if st.session_state.tally_items:
            single_v = [{"date": str(bill_date), "invoice_no": invoice_no, "party_name": party_name, "party_gst": party_gst, "irn": irn_no, "items": st.session_state.tally_items, "total_cgst": t_cgst, "total_sgst": t_cgst, "grand_total": g_tot}]
            xml_out = build_erp_xml(single_v, voucher_type)
            pdf_out = make_pdf(my_gst, party_name, party_gst, invoice_no, str(bill_date), irn_no, st.session_state.tally_items)
            wa_msg = urllib.parse.quote(f"नमस्ते {party_name}, {my_company} से आपका बिल {invoice_no} (₹{g_tot:.2f}) तैयार है। UPI: {my_upi}")
           if st.button("Supabase mein Save karein"):
            try:
                
                sb = get_supabase()

                firm_res = sb.table("firms").insert({
                    "name": my_company,
                    "gstin": my_gst,
                    "upi_id": my_upi,
                }).execute()

                firm_id = firm_res.data[0]["id"]

                sb.table("invoices").insert({
                "firm_id": firm_id,
                "invoice_number": invoice_no,
                "total_amount": float(g_tot),
                }).execute()

                st.success("Data Supabase mein save ho gaya!")
                except Exception as e:
                st.error(f"Save error: {e}")
            b1, b2, b3, b4 = st.columns(4)
            if b1.button("🚀 Direct Tally"):
                ok, _ = push_to_tally(xml_out, tally_url)
                st.success("Tally में गया!") if ok else st.error("Tally बंद है")
            b2.download_button("📥 XML", xml_out.encode("utf-8"), f"Tally_{invoice_no}.xml", "application/xml")
            b3.download_button("📄 PDF", pdf_out, f"Inv_{invoice_no}.pdf", "application/pdf")
            if b4.button("💾 उधार में जोड़ें"):
                st.session_state.khata_list.append({"पार्टी": party_name, "मोबाइल": party_phone, "बिल": invoice_no, "राशि": g_tot, "स्थिति": pay_status})
                st.toast("उधार खाते में सेव हो गया!")
            if is_pro:
                st.link_button("📲 1-Click WhatsApp बिल भेजें", f"https://wa.me{party_phone}?text={wa_msg}", use_container_width=True)

with tab2:
    st.subheader("📒 उधार और WhatsApp रिमाइंडर")
    if st.session_state.khata_list:
        st.table(st.session_state.khata_list)
        for e in st.session_state.khata_list:
            if "Pending" in e["स्थिति"]:
                msg = urllib.parse.quote(f"नमस्ते {e['पार्टी']}, {my_company} का बिल {e['बिल']} (₹{e['राशि']}) बकाया है। UPI: {my_upi}")
                st.link_button(f"🔔 {e['पार्टी']} को रिमाइंडर भेजें", f"https://wa.me{e['मोबाइल']}?text={msg}")
    else:
        st.info("टैब 1 से बिल बनाकर '💾 उधार में जोड़ें' दबाएं।")

with tab3:
    st.subheader("📦 100000+ बिल एक साथ सीधे Tally में भेजें")
    sample_csv = "Date,InvoiceNo,PartyName,PartyGST,IRN,ItemName,HSN,Qty,Rate,GST\n2026-12-25,INV-101,Sharma Traders,09AAACH7409R1ZZ,IRN123,Sugar,1701,10,40,5"
    st.download_button("📄 सैंपल CSV डाउनलोड", sample_csv, "sample_1LAKH_bills.csv", "text/csv")
    up = st.file_uploader("CSV अपलोड करें", type=["csv"])
    if up:
        rows = list(csv.DictReader(io.StringIO(up.getvalue().decode("utf-8-sig"))))
        total_bills = len(rows)
        if not is_pro and len(rows) > 5:
            st.error("🔒 फ्री प्लान में 5 बिल ही एक्सपोर्ट होंगे! Pro Key (`PRO2026`) डालें।")
        else:
            b_vouch = [{"date": r["Date"], "invoice_no": r["InvoiceNo"], "party_name": r["PartyName"], "party_gst": r["PartyGST"], "irn": r.get("IRN",""), "items": [{"Item": r["ItemName"], "HSN": r["HSN"], "Qty": float(r["Qty"]), "Rate": float(r["Rate"]), "Taxable": float(r["Qty"])*float(r["Rate"])}], "total_cgst": (float(r["Qty"])*float(r["Rate"])*float(r["GST"]))/200, "total_sgst": (float(r["Qty"])*float(r["Rate"])*float(r["GST"]))/200, "grand_total": (float(r["Qty"])*float(r["Rate"]))*(1+float(r["GST"])/100)} for r in rows]
            b_xml = build_tally_xml(b_vouch, voucher_type)
            if st.button(f"🚀 सभी {len(b_vouch)} बिल सीधे Tally में भेजें"):
                ok, msg = push_to_tally(b_xml, tally_url)
                st.success("Tally में चले गए!") if ok else st.error(msg)
            st.download_button("📥 Master Tally XML डाउनलोड", b_xml.encode("utf-8"), "Bulk_Tally.xml", "application/xml")

with tab4:
    st.subheader("⚖️ मासिक GST Reconciliation (पार्टी-वार टैक्स ब्रेकडाउन)")
    if not is_pro:
        st.warning("🔒 यह Pro फीचर है। डेमो के लिए साइडबार में `PRO2026` डालें।")
    else:
        view = st.radio("चुनें कि किसका हिसाब देखना है:", ["💰 किस-किस से Output GST Collect होगा", "⚠️ किस सप्लायर का ITC अटका है (Mismatch)"], horizontal=True)
        if "Output" in view:
            st.table([{"बिल": "INV-01", "ग्राहक": "Sharma Store", "GSTIN": "09AAACH7409R1ZZ", "Collect होने वाला टैक्स": "₹18,000"}, {"बिल": "INV-02", "ग्राहक": "Verma Traders", "GSTIN": "09AABCU9603R1ZM", "Collect होने वाला टैक्स": "₹27,000"}])
        else:
            st.table([{"बिल": "PUR-102", "सप्लायर": "Jain Distributors", "Tally टैक्स": "₹9,000", "2B पोर्टल पर": "₹7,200", "अटका टैक्स": "₹1,800"}, {"बिल": "PUR-103", "सप्लायर": "Ramesh Wholesale", "Tally टैक्स": "₹4,500", "2B पोर्टल पर": "₹0", "अटका टैक्स": "₹4,500"}])
