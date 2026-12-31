import hashlib
import json
import socket
import time
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from urllib.parse import quote_plus, urlparse

import streamlit as st
from supabase import create_client

st.set_page_config(page_title="Tax Super GST Pro — Cloud ERP Beta", layout="wide")


# ==============================================================================
# 1. MATH & GST HELPERS (Zero-Drift Decimal Engine)
# ==============================================================================
def r2(val) -> Decimal:
    return Decimal(str(val or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def compute_gst_split(taxable: float, rate: float, interstate: bool = False) -> dict:
    taxable_d = r2(taxable)
    tax_d = r2(taxable_d * r2(rate) / Decimal("100"))
    if interstate:
        cgst_d = Decimal("0.00")
        sgst_d = Decimal("0.00")
        igst_d = tax_d
    else:
        cgst_d = r2(tax_d / Decimal("2"))
        sgst_d = tax_d - cgst_d
        igst_d = Decimal("0.00")
    grand_d = taxable_d + cgst_d + sgst_d + igst_d
    return {
        "taxable": float(taxable_d),
        "cgst": float(cgst_d),
        "sgst": float(sgst_d),
        "igst": float(igst_d),
        "grand_total": float(grand_d),
    }


def make_idempotency_key(firm_id: str, inv_no: str, inv_date: str, party_name: str, grand_total: float) -> str:
    raw = f"{firm_id}|{inv_no.strip()}|{inv_date}|{party_name.strip().upper()}|{r2(grand_total)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ==============================================================================
# 2. SUPABASE CLIENT & NETWORK TELEMETRY
# ==============================================================================
@st.cache_resource
def get_supabase():
    url = st.secrets["SUPABASE_URL"]
    key = st.secrets["SUPABASE_KEY"]
    return create_client(url, key)


def ping_supabase_network() -> tuple[bool, float]:
    url = st.secrets.get("SUPABASE_URL", "")
    host = urlparse(url).hostname
    if not host:
        return False, -1.0
    t0 = time.perf_counter()
    try:
        with socket.create_connection((host, 443), timeout=3.0):
            return True, round((time.perf_counter() - t0) * 1000, 1)
    except OSError:
        return False, -1.0


# ==============================================================================
# 3. BETA TRIAL GATE & FEEDBACK LOOP (20 Testers)
# ==============================================================================
def validate_trial(sb, trial_code: str) -> tuple[bool, dict | str]:
    code = (trial_code or "").strip().upper()
    if not code:
        return False, "Trial code daalo."
    rows = sb.table("beta_trials").select("*").eq("trial_code", code).limit(1).execute().data or []
    if not rows:
        return False, "Invalid trial code."
    trial = rows[0]
    if trial.get("status") != "ACTIVE":
        return False, f"Trial status: {trial.get('status')}"
    exp = trial.get("expires_at")
    if exp:
        exp_dt = datetime.fromisoformat(exp.replace("Z", "+00:00"))
        if datetime.now(timezone.utc) > exp_dt:
            return False, "Trial expire ho chuka hai."
    return True, trial


def submit_feedback(sb, trial_code: str, firm_id: str | None, screen_name: str, severity: str, title: str, details: str, snapshot: dict):
    sb.table("beta_feedback").insert({
        "trial_code": trial_code.strip().upper(),
        "firm_id": firm_id,
        "screen_name": screen_name,
        "severity": severity,
        "title": title.strip(),
        "details": details.strip(),
        "payload_snapshot": snapshot,
    }).execute()


# ==============================================================================
# 4. EXPORTS (Tally XML, TXT, UPI)
# ==============================================================================
def build_tally_xml(inv: dict) -> str:
    date_yyyymmdd = str(inv["inv_date"]).replace("-", "")
    total = float(inv["grand_total"])
    taxable = float(inv["taxable_amount"])
    cgst = float(inv["cgst"])
    sgst = float(inv["sgst"])
    igst = float(inv["igst"])
    party = inv["party_name"]
    vno = inv["invoice_no"]

    return f"""<ENVELOPE>
  <HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>
  <BODY>
    <IMPORTDATA>
      <REQUESTDESC><REPORTNAME>Vouchers</REPORTNAME></REQUESTDESC>
      <REQUESTDATA>
        <TALLYMESSAGE xmlns:UDF="TallyUDF">
          <VOUCHER VCHTYPE="Sales" ACTION="Create">
            <DATE>{date_yyyymmdd}</DATE>
            <VOUCHERTYPENAME>Sales</VOUCHERTYPENAME>
            <VOUCHERNUMBER>{vno}</VOUCHERNUMBER>
            <PARTYLEDGERNAME>{party}</PARTYLEDGERNAME>
            <ALLLEDGERENTRIES.LIST>
              <LEDGERNAME>{party}</LEDGERNAME>
              <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
              <AMOUNT>-{total:.2f}</AMOUNT>
            </ALLLEDGERENTRIES.LIST>
            <ALLLEDGERENTRIES.LIST>
              <LEDGERNAME>Sales GST</LEDGERNAME>
              <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
              <AMOUNT>{taxable:.2f}</AMOUNT>
            </ALLLEDGERENTRIES.LIST>
            <ALLLEDGERENTRIES.LIST>
              <LEDGERNAME>CGST</LEDGERNAME>
              <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
              <AMOUNT>{cgst:.2f}</AMOUNT>
            </ALLLEDGERENTRIES.LIST>
            <ALLLEDGERENTRIES.LIST>
              <LEDGERNAME>SGST</LEDGERNAME>
              <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
              <AMOUNT>{sgst:.2f}</AMOUNT>
            </ALLLEDGERENTRIES.LIST>
            <ALLLEDGERENTRIES.LIST>
              <LEDGERNAME>IGST</LEDGERNAME>
              <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
              <AMOUNT>{igst:.2f}</AMOUNT>
            </ALLLEDGERENTRIES.LIST>
          </VOUCHER>
        </TALLYMESSAGE>
      </REQUESTDATA>
    </IMPORTDATA>
  </BODY>
</ENVELOPE>"""


# ==============================================================================
# 5. ACCOUNTING ENGINE (Accounts Lookup + Atomic Journal RPC + Invoice Sync)
# ==============================================================================
def ensure_default_accounts(sb, firm_id: str) -> dict[str, str]:
    existing = sb.table("accounts").select("id,code,name").eq("firm_id", firm_id).execute().data or []
    by_code = {r["code"]: r["id"] for r in existing}
    defaults = [
        ("1001", "Sundry Debtors", "ASSET", "Sundry Debtors", True),
        ("1002", "Cash in Hand", "ASSET", "Cash-in-Hand", True),
        ("2001", "Output CGST", "LIABILITY", "Duties & Taxes", True),
        ("2002", "Output SGST", "LIABILITY", "Duties & Taxes", True),
        ("2003", "Output IGST", "LIABILITY", "Duties & Taxes", True),
        ("4001", "Sales GST", "INCOME", "Sales Accounts", True),
    ]
    missing = [
        {
            "firm_id": firm_id,
            "code": c,
            "name": n,
            "account_type": t,
            "parent_group": g,
            "is_system": s,
        }
        for c, n, t, g, s in defaults
        if c not in by_code
    ]
    if missing:
        inserted = sb.table("accounts").insert(missing).execute().data or []
        for r in inserted:
            by_code[r["code"]] = r["id"]
    return by_code


def post_invoice_and_journal(sb, payload: dict, post_double_entry: bool = True) -> tuple[str, str | None, str | None]:
    res = sb.table("invoices").insert(payload).execute()
    row = (res.data or [{}])[0]
    inv_id = str(row.get("id") or uuid.uuid4())

    audit_warn = None
    try:
        sb.table("audit_logs").insert({
            "entity": "invoices",
            "entity_id": inv_id,
            "action": "POST_LEDGER",
            "details": json.dumps({
                "invoice_no": payload["invoice_no"],
                "party_name": payload["party_name"],
                "grand_total": payload["grand_total"],
                "trial_code": payload.get("trial_code"),
            }),
        }).execute()
    except Exception as exc:
        audit_warn = str(exc)

    journal_id = None
    if post_double_entry and payload.get("firm_id"):
        acct_map = ensure_default_accounts(sb, payload["firm_id"])
        lines = [
            {"account_id": acct_map["1001"], "debit": float(payload["grand_total"]), "credit": 0.0, "line_note": payload["party_name"]},
            {"account_id": acct_map["4001"], "debit": 0.0, "credit": float(payload["taxable_amount"]), "line_note": "Sales GST"},
        ]
        if float(payload["cgst"]) > 0:
            lines.append({"account_id": acct_map["2001"], "debit": 0.0, "credit": float(payload["cgst"]), "line_note": "CGST"})
        if float(payload["sgst"]) > 0:
            lines.append({"account_id": acct_map["2002"], "debit": 0.0, "credit": float(payload["sgst"]), "line_note": "SGST"})
        if float(payload["igst"]) > 0:
            lines.append({"account_id": acct_map["2003"], "debit": 0.0, "credit": float(payload["igst"]), "line_note": "IGST"})

        rpc_res = sb.rpc("post_balanced_journal", {
            "p_firm_id": payload["firm_id"],
            "p_voucher_no": payload["invoice_no"],
            "p_voucher_type": "SALES",
            "p_voucher_date": str(payload["inv_date"]),
            "p_narration": f"Sales Invoice {payload['invoice_no']} - {payload['party_name']}",
            "p_lines": lines,
        }).execute()
        journal_id = str(rpc_res.data)

    return inv_id, journal_id, audit_warn


# ==============================================================================
# 6. SESSION & AUTH / BETA GATE
# ==============================================================================
if "pending_queue" not in st.session_state:
    st.session_state.pending_queue = []
if "trial_session" not in st.session_state:
    st.session_state.trial_session = None

sb = get_supabase()
net_ok, latency_ms = ping_supabase_network()

with st.sidebar:
    st.title("Beta Control & Net")
    st.metric("Supabase Latency", f"{latency_ms} ms" if net_ok else "OFFLINE")

    if st.session_state.trial_session is None:
        code_in = st.text_input("Trial Code (20-Beta)", placeholder="BETA-01")
        if st.button("Unlock Beta", type="primary", use_container_width=True):
            ok, info = validate_trial(sb, code_in)
            if ok:
                st.session_state.trial_session = info
                st.rerun()
            else:
                st.error(info)
        allow_dev = st.checkbox("Dev Bypass (no trial_code)")
        if allow_dev:
            firms = sb.table("firms").select("id,name").limit(1).execute().data or []
            fid = firms[0]["id"] if firms else None
            st.session_state.trial_session = {
                "trial_code": "DEV-BYPASS",
                "tester_name": "Admin",
                "firm_id": fid,
                "status": "ACTIVE",
            }
            st.rerun()
    else:
        ts = st.session_state.trial_session
        st.success(f"{ts.get('tester_name')} ({ts.get('trial_code')})")
        st.caption(f"Firm ID: {ts.get('firm_id') or 'AUTO'}")
        if st.button("Lock / Switch Trial", use_container_width=True):
            st.session_state.trial_session = None
            st.rerun()

if st.session_state.trial_session is None:
    st.title("Tax Super GST Pro — Beta Gate")
    st.info("Sidebar mein apna **Trial Code** daal kar unlock karo.")
    st.stop()

trial_info = st.session_state.trial_session
active_firm_id = trial_info.get("firm_id")
active_trial_code = trial_info.get("trial_code", "BETA")

# ==============================================================================
# 7. MAIN WORKSPACE TABS
# ==============================================================================
st.title("Tax Super GST Pro")
tabs = st.tabs([
    "Voucher & Post",
    "Trial Balance & P&L",
    "Daybook & Audit",
    "Parties & Subs",
    "Beta Feedback",
])

# --- TAB 1: VOUCHER & POST ---
with tabs[0]:
    c1, c2, c3 = st.columns(3)
    with c1:
        inv_no = st.text_input("Invoice No", value="INV-2026-001")
        party_name = st.text_input("Party Name", value="DEMO TRADER AGRA")
        inv_date = st.date_input("Invoice Date", value=date.today())
    with c2:
        taxable = st.number_input("Taxable Amount", min_value=0.0, value=1000.0, step=50.0)
        gst_rate = st.selectbox("GST Rate %", [0.0, 5.0, 12.0, 18.0, 28.0], index=3)
        interstate = st.toggle("Interstate (IGST)", value=False)
    with c3:
        upi_id = st.text_input("UPI ID", value="7453099348@ybl")
        post_de = st.toggle("Atomic Double-Entry Journal", value=True)
        override_split = st.checkbox("Manual CGST/SGST/IGST Override")

    split = compute_gst_split(taxable, gst_rate, interstate)
    if override_split:
        oc1, oc2, oc3 = st.columns(3)
        cgst = oc1.number_input("CGST", value=split["cgst"])
        sgst = oc2.number_input("SGST", value=split["sgst"])
        igst = oc3.number_input("IGST", value=split["igst"])
        grand_total = round(float(taxable) + float(cgst) + float(sgst) + float(igst), 2)
    else:
        cgst, sgst, igst, grand_total = split["cgst"], split["sgst"], split["igst"], split["grand_total"]

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Taxable", f"Rs. {taxable:.2f}")
    m2.metric("CGST / SGST", f"{cgst:.2f} / {sgst:.2f}")
    m3.metric("IGST", f"Rs. {igst:.2f}")
    m4.metric("Grand Total", f"Rs. {grand_total:.2f}")

    idem_key = make_idempotency_key(active_firm_id or "AUTO", inv_no, str(inv_date), party_name, grand_total)
    payload = {
        "inv_no": inv_no.strip(),
        "invoice_no": inv_no.strip(),
        "inv_date": str(inv_date),
        "party_name": party_name.strip(),
        "party_id": None,
        "firm_id": active_firm_id,
        "trial_code": active_trial_code,
        "idempotency_key": idem_key,
        "taxable_amount": float(taxable),
        "cgst": float(cgst),
        "sgst": float(sgst),
        "igst": float(igst),
        "total_amount": grand_total,
        "grand_total": grand_total,
        "einv_mode": "MOCK",
        "sync_status": "POSTED",
        "items_json": json.dumps([]),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }

    if st.button("Post Ledger", type="primary", use_container_width=True):
        try:
            inv_id, j_id, warn = post_invoice_and_journal(sb, payload, post_double_entry=post_de)
            st.success(f"Posted! Invoice: {inv_id}" + (f" | Journal: {j_id}" if j_id else ""))
            if warn:
                st.warning(f"audit_logs warning: {warn}")
        except Exception as exc:
            st.session_state.pending_queue.append(payload)
            st.error(f"Cloud error: {exc}")
            st.info("Pending Queue mein save ho gaya hai.")

    if st.session_state.pending_queue:
        st.caption(f"Pending Queue: {len(st.session_state.pending_queue)}")
        if st.button("Retry Pending Queue"):
            rem, ok_cnt = [], 0
            for item in st.session_state.pending_queue:
                try:
                    post_invoice_and_journal(sb, item, post_double_entry=post_de)
                    ok_cnt += 1
                except Exception:
                    rem.append(item)
            st.session_state.pending_queue = rem
            st.success(f"Synced: {ok_cnt} | Remaining: {len(rem)}")

    d1, d2, d3 = st.columns(3)
    with d1:
        st.download_button("Export Tally XML", build_tally_xml(payload), file_name=f"{inv_no}.xml", mime="application/xml")
    with d2:
        txt = f"{inv_no} | {inv_date} | {party_name} | Total: {grand_total:.2f}"
        st.download_button("Export TXT", txt, file_name=f"{inv_no}.txt", mime="text/plain")
    with d3:
        upi_url = f"upi://pay?pa={quote_plus(upi_id)}&pn={quote_plus(party_name)}&am={grand_total:.2f}&cu=INR&tn={quote_plus(inv_no)}"
        st.link_button("Pay / Share UPI", upi_url)
    st.code(upi_url, language=None)

# --- TAB 2: TRIAL BALANCE & P&L ---
with tabs[1]:
    q = sb.table("v_trial_balance").select("*")
    if active_firm_id:
        q = q.eq("firm_id", active_firm_id)
    tb_rows = q.execute().data or []
    if tb_rows:
        st.dataframe(tb_rows, use_container_width=True)
        income = sum(r2(r["total_credit"] - r["total_debit"]) for r in tb_rows if r["account_type"] == "INCOME")
        expense = sum(r2(r["total_debit"] - r["total_credit"]) for r in tb_rows if r["account_type"] == "EXPENSE")
        st.metric("Net Profit / (Loss)", f"Rs. {income - expense:.2f}")
    else:
        st.info("Abhi journal entries nahi hain — Tab 1 se Post Ledger karo.")

# --- TAB 3: DAYBOOK & AUDIT ---
with tabs[2]:
    iq = sb.table("invoices").select("*").order("created_at", desc=True).limit(50)
    if active_firm_id:
        iq = iq.eq("firm_id", active_firm_id)
    st.subheader("Invoices")
    st.dataframe(iq.execute().data or [], use_container_width=True)

    st.subheader("Audit Logs")
    aq = sb.table("audit_logs").select("*").order("id", desc=True).limit(50)
    st.dataframe(aq.execute().data or [], use_container_width=True)

# --- TAB 4: PARTIES & SUBS ---
with tabs[3]:
    st.subheader("Parties")
    p_name = st.text_input("New Party Name")
    p_gstin = st.text_input("GSTIN (optional)")
    if st.button("Add Party") and p_name.strip():
        sb.table("parties").insert({
            "firm_id": active_firm_id,
            "name": p_name.strip(),
            "gstin": p_gstin.strip() or None,
        }).execute()
        st.success("Party added.")
    pq = sb.table("parties").select("*")
    if active_firm_id:
        pq = pq.eq("firm_id", active_firm_id)
    st.dataframe(pq.execute().data or [], use_container_width=True)

    st.subheader("Subscriptions")
    sq = sb.table("subscriptions").select("*")
    if active_firm_id:
        sq = sq.eq("firm_id", active_firm_id)
    st.dataframe(sq.execute().data or [], use_container_width=True)

# --- TAB 5: BETA FEEDBACK ---
with tabs[4]:
    sev = st.selectbox("Type", ["BUG", "MISSING_FEATURE", "UX", "GST_RULE"])
    title = st.text_input("Short Title")
    details = st.text_area("Details / Kya kami lagi")
    if st.button("Submit Feedback", type="primary") and title.strip():
        submit_feedback(
            sb,
            active_trial_code,
            active_firm_id,
            "Voucher & Post",
            sev,
            title,
            details,
            {"inv_no": inv_no, "grand_total": grand_total, "latency_ms": latency_ms},
        )
        st.success("Feedback recorded in beta_feedback!")
