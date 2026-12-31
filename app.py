import hashlib
import json
import socket
import time
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from urllib.parse import quote_plus, urlparse
from xml.sax.saxutils import escape

import streamlit as st
from supabase import Client, create_client

st.set_page_config(page_title="Tax Super GST Pro - Cloud ERP Beta", layout="wide")

DEFAULT_FIRM_ID = "35a8fedd-2490-464b-9db7-09f54992d8a0"
DEFAULT_UPI_ID = "7453099348@ybl"
RPC_JOURNAL_FN = "post_balanced_journal"


def _d(val) -> Decimal:
    try:
        return Decimal(str(val if val is not None else "0")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    except Exception:
        return Decimal("0.00")


def _xml_esc(val) -> str:
    return escape(str(val or ""), {"'": "&apos;", '"': "&quot;"})


def _ping_supabase(url: str) -> float | None:
    try:
        host = urlparse(url).hostname
        if not host:
            return None
        t0 = time.perf_counter()
        with socket.create_connection((host, 443), timeout=4):
            pass
        return round((time.perf_counter() - t0) * 1000.0, 1)
    except Exception:
        return None


@st.cache_resource
def get_supabase_client() -> tuple[Client | None, str | None]:
    url = ""
    key = ""
    try:
        url = str(st.secrets.get("SUPABASE_URL", "")).strip()
        key = str(st.secrets.get("SUPABASE_ANON_KEY", "")).strip()
    except Exception:
        url, key = "", ""

    if not url or not key:
        return None, "Missing SUPABASE_URL or SUPABASE_ANON_KEY in .streamlit/secrets.toml"

    try:
        return create_client(url, key), None
    except Exception as exc:
        return None, str(exc)


def init_session() -> None:
    st.session_state.setdefault("unlocked", False)
    st.session_state.setdefault("auth_mode", "LOCKED")
    st.session_state.setdefault("trial_code", "")
    st.session_state.setdefault("firm_id", DEFAULT_FIRM_ID)
    st.session_state.setdefault("pending_queue", [])
    st.session_state.setdefault("last_invoice", None)


def calc_gst(
    taxable: Decimal,
    rate: Decimal,
    interstate: bool,
    manual_override: bool = False,
    manual_cgst: Decimal = Decimal("0.00"),
    manual_sgst: Decimal = Decimal("0.00"),
    manual_igst: Decimal = Decimal("0.00"),
) -> dict[str, Decimal]:
    taxable = _d(taxable)
    if manual_override:
        cgst = _d(manual_cgst)
        sgst = _d(manual_sgst)
        igst = _d(manual_igst)
    else:
        total_tax = (taxable * _d(rate) / Decimal("100")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        if interstate:
            cgst, sgst, igst = Decimal("0.00"), Decimal("0.00"), total_tax
        else:
            cgst = (total_tax / Decimal("2")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            sgst = _d(total_tax - cgst)
            igst = Decimal("0.00")

    grand_total = _d(taxable + cgst + sgst + igst)
    return {
        "taxable": taxable,
        "cgst": cgst,
        "sgst": sgst,
        "igst": igst,
        "grand_total": grand_total,
    }


def make_idempotency_key(firm_id: str, inv_no: str, inv_date: date, party: str, total: Decimal) -> str:
    raw = f"{firm_id}|{inv_no.strip()}|{inv_date.isoformat()}|{party.strip()}|{total:.2f}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def validate_trial(sb: Client, code: str) -> tuple[bool, dict | None, str]:
    clean = code.strip()
    if not clean:
        return False, None, "Enter a trial code."
    res = sb.table("beta_trials").select("*").eq("trial_code", clean).limit(1).execute()
    rows = res.data or []
    if not rows:
        return False, None, "Invalid trial code."
    row = rows[0]
    status = str(row.get("status", "ACTIVE")).upper()
    if status != "ACTIVE":
        return False, None, f"Trial code status: {status}"
    return True, row, "Unlocked."


def ensure_default_accounts(sb: Client, firm_id: str) -> dict[str, str]:
    defaults = [
        ("1001", "Sundry Debtors", "ASSET", "Current Assets", True),
        ("2001", "Output CGST", "LIABILITY", "Duties & Taxes", True),
        ("2002", "Output SGST", "LIABILITY", "Duties & Taxes", True),
        ("2003", "Output IGST", "LIABILITY", "Duties & Taxes", True),
        ("4001", "Sales GST", "INCOME", "Sales Accounts", True),
    ]
    existing = sb.table("accounts").select("id,code").eq("firm_id", firm_id).execute().data or []
    by_code = {str(r["code"]): str(r["id"]) for r in existing}

    missing = [
        {
            "firm_id": firm_id,
            "code": code,
            "name": name,
            "account_type": atype,
            "parent_group": group,
            "is_system": is_sys,
        }
        for code, name, atype, group, is_sys in defaults
        if code not in by_code
    ]
    if missing:
        sb.table("accounts").insert(missing).execute()
        refreshed = sb.table("accounts").select("id,code").eq("firm_id", firm_id).execute().data or []
        by_code = {str(r["code"]): str(r["id"]) for r in refreshed}
    return by_code


def build_tally_xml(inv: dict) -> str:
    vno = _xml_esc(inv.get("invoice_no", ""))
    vdate = _xml_esc(str(inv.get("inv_date", "")).replace("-", ""))
    party = _xml_esc(inv.get("party_name", ""))
    taxable = _d(inv.get("taxable_amount", 0))
    cgst = _d(inv.get("cgst", 0))
    sgst = _d(inv.get("sgst", 0))
    igst = _d(inv.get("igst", 0))
    grand = _d(inv.get("grand_total", taxable + cgst + sgst + igst))

    entries = [
        (
            f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>{party}</LEDGERNAME>"
            f"<ISDEEMEDPOSITIVE>YES</ISDEEMEDPOSITIVE><AMOUNT>-{grand:.2f}</AMOUNT></ALLLEDGERENTRIES.LIST>"
        ),
        (
            f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>Sales GST</LEDGERNAME>"
            f"<ISDEEMEDPOSITIVE>NO</ISDEEMEDPOSITIVE><AMOUNT>{taxable:.2f}</AMOUNT></ALLLEDGERENTRIES.LIST>"
        ),
    ]
    if cgst > 0:
        entries.append(
            f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>Output CGST</LEDGERNAME>"
            f"<ISDEEMEDPOSITIVE>NO</ISDEEMEDPOSITIVE><AMOUNT>{cgst:.2f}</AMOUNT></ALLLEDGERENTRIES.LIST>"
        )
    if sgst > 0:
        entries.append(
            f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>Output SGST</LEDGERNAME>"
            f"<ISDEEMEDPOSITIVE>NO</ISDEEMEDPOSITIVE><AMOUNT>{sgst:.2f}</AMOUNT></ALLLEDGERENTRIES.LIST>"
        )
    if igst > 0:
        entries.append(
            f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>Output IGST</LEDGERNAME>"
            f"<ISDEEMEDPOSITIVE>NO</ISDEEMEDPOSITIVE><AMOUNT>{igst:.2f}</AMOUNT></ALLLEDGERENTRIES.LIST>"
        )

    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>"
        "<BODY><IMPORTDATA><REQUESTDESC><REPORTNAME>Vouchers</REPORTNAME></REQUESTDESC>"
        "<REQUESTDATA><TALLYMESSAGE>"
        f'<VOUCHER VCHTYPE="Sales" ACTION="Create"><DATE>{vdate}</DATE>'
        f"<VOUCHERNUMBER>{vno}</VOUCHERNUMBER><PARTYLEDGERNAME>{party}</PARTYLEDGERNAME>"
        + "".join(entries)
        + "</VOUCHER></TALLYMESSAGE></REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"
    )


def build_txt_receipt(inv: dict) -> str:
    return "\n".join(
        [
            "TAX SUPER GST PRO - VOUCHER RECEIPT",
            f"Invoice No : {inv.get('invoice_no', '')}",
            f"Date       : {inv.get('inv_date', '')}",
            f"Party      : {inv.get('party_name', '')}",
            f"GSTIN      : {inv.get('party_gstin') or '-'}",
            f"Taxable    : {_d(inv.get('taxable_amount', 0)):.2f}",
            f"CGST       : {_d(inv.get('cgst', 0)):.2f}",
            f"SGST       : {_d(inv.get('sgst', 0)):.2f}",
            f"IGST       : {_d(inv.get('igst', 0)):.2f}",
            f"Grand Total: {_d(inv.get('grand_total', 0)):.2f}",
        ]
    )


def build_upi_uri(upi_id: str, payee_name: str, amount: Decimal, note: str) -> str:
    return (
        f"upi://pay?pa={quote_plus(str(upi_id or '').strip())}"
        f"&pn={quote_plus(str(payee_name or '').strip())}"
        f"&am={_d(amount):.2f}&cu=INR"
        f"&tn={quote_plus(str(note or '').strip())}"
    )


def post_invoice_payload(sb: Client, payload: dict, use_journal: bool = True) -> tuple[bool, str]:
    firm_id = str(payload["firm_id"])
    inv_no = str(payload["invoice_no"])
    inv_date = str(payload["inv_date"])
    party_name = str(payload["party_name"])
    taxable = _d(payload["taxable_amount"])
    cgst = _d(payload["cgst"])
    sgst = _d(payload["sgst"])
    igst = _d(payload["igst"])
    grand = _d(payload["grand_total"])

    row = {
        "inv_no": inv_no,
        "invoice_no": inv_no,
        "inv_date": inv_date,
        "party_name": party_name,
        "firm_id": firm_id,
        "trial_code": payload.get("trial_code"),
        "idempotency_key": payload["idempotency_key"],
        "taxable_amount": float(taxable),
        "cgst": float(cgst),
        "sgst": float(sgst),
        "igst": float(igst),
        "total_amount": float(grand),
        "grand_total": float(grand),
        "einv_mode": "MOCK",
        "sync_status": "POSTED",
        "items_json": "[]",
    }
    inv_res = sb.table("invoices").insert(row).execute()
    inv_id = inv_res.data[0]["id"] if inv_res.data else str(uuid.uuid4())

    journal_id = None
    if use_journal:
        acct = ensure_default_accounts(sb, firm_id)
        lines = [
            {
                "account_id": acct["1001"],
                "debit": float(grand),
                "credit": 0.0,
                "line_note": f"Invoice {inv_no} - {party_name}",
            },
            {
                "account_id": acct["4001"],
                "debit": 0.0,
                "credit": float(taxable),
                "line_note": f"Taxable Sales {inv_no}",
            },
        ]
        if cgst > 0:
            lines.append(
                {
                    "account_id": acct["2001"],
                    "debit": 0.0,
                    "credit": float(cgst),
                    "line_note": f"Output CGST {inv_no}",
                }
            )
        if sgst > 0:
            lines.append(
                {
                    "account_id": acct["2002"],
                    "debit": 0.0,
                    "credit": float(sgst),
                    "line_note": f"Output SGST {inv_no}",
                }
            )
        if igst > 0:
            lines.append(
                {
                    "account_id": acct["2003"],
                    "debit": 0.0,
                    "credit": float(igst),
                    "line_note": f"Output IGST {inv_no}",
                }
            )

        rpc_res = sb.rpc(
            RPC_JOURNAL_FN,
            {
                "p_firm_id": firm_id,
                "p_voucher_no": inv_no,
                "p_voucher_type": "SALES",
                "p_voucher_date": inv_date,
                "p_narration": f"Sales Invoice {inv_no} to {party_name}",
                "p_lines": lines,
            },
        ).execute()
        journal_id = rpc_res.data

    sb.table("audit_logs").insert(
        {
            "entity": "invoices",
            "entity_id": str(inv_id),
            "action": "POST_LEDGER",
            "details": json.dumps(
                {
                    "invoice_no": inv_no,
                    "party_name": party_name,
                    "grand_total": float(grand),
                    "journal_id": str(journal_id) if journal_id else None,
                    "actor": st.session_state.get("auth_mode"),
                    "ts": datetime.now(timezone.utc).isoformat(),
                }
            ),
        }
    ).execute()
    return True, f"Posted! Invoice: {inv_no} | Journal: {journal_id}"


init_session()
sb, sb_err = get_supabase_client()

with st.sidebar:
    st.header("Beta Control & Net")
    url_val = ""
    try:
        url_val = str(st.secrets.get("SUPABASE_URL", "")).strip()
    except Exception:
        url_val = ""
    latency = _ping_supabase(url_val) if url_val else None
    st.caption("Supabase Latency")
    st.subheader(f"{latency} ms" if latency is not None else "Offline")

    if sb_err:
        st.error(sb_err)

    if not st.session_state["unlocked"]:
        code_input = st.text_input("Trial Code (20-Beta)", value="20-BETA")
        if st.button("Unlock Beta", use_container_width=True):
            if not sb:
                st.error("Supabase client not initialized.")
            else:
                ok, info, msg = validate_trial(sb, code_input)
                if ok and info:
                    st.session_state["unlocked"] = True
                    st.session_state["auth_mode"] = "TRIAL"
                    st.session_state["trial_code"] = code_input.strip()
                    if info.get("firm_id"):
                        st.session_state["firm_id"] = str(info["firm_id"])
                    st.rerun()
                else:
                    st.error(msg)

        dev_bypass = st.checkbox("Dev Bypass (no trial_code)", value=False)
        if dev_bypass:
            st.session_state["unlocked"] = True
            st.session_state["auth_mode"] = "DEV-BYPASS"
            st.session_state["trial_code"] = None
            st.rerun()
    else:
        st.success(f"Admin ({st.session_state['auth_mode']})")
        st.caption(f"Firm ID: {st.session_state['firm_id']}")
        if st.button("Lock / Switch Trial", use_container_width=True):
            st.session_state["unlocked"] = False
            st.session_state["auth_mode"] = "LOCKED"
            st.rerun()

st.title("Tax Super GST Pro")

if not st.session_state["unlocked"]:
    st.info("Sidebar se Trial Code unlock karein ya Dev Bypass on karein.")
    st.stop()

if not sb:
    st.error("Supabase connection unavailable.")
    st.stop()

tab1, tab2, tab3, tab4, tab5 = st.tabs(
    [
        "Voucher & Post",
        "Trial Balance & P&L",
        "Daybook & Audit",
        "Parties & Subs",
        "Beta Feedback",
    ]
)

with tab1:
    c1, c2, c3 = st.columns(3)
    inv_no = c1.text_input("Invoice No", value="INV-2026-031")
    party_name = c2.text_input("Party Name", value="DEMO TRADER AGRA")
    inv_date = c3.date_input("Invoice Date", value=date.today())

    c4, c5, c6 = st.columns(3)
    party_gstin = c4.text_input("Party GSTIN (optional)", value="")
    taxable_in = c5.number_input("Taxable Amount", min_value=0.0, value=1000.0, step=100.0)
    gst_rate = c6.selectbox("GST Rate (%)", [0.0, 5.0, 12.0, 18.0, 28.0], index=3)

    c7, c8 = st.columns(2)
    interstate = c7.toggle("Interstate (IGST)", value=False)
    manual_override = c8.checkbox("Manual CGST/SGST/IGST override", value=False)

    m_cgst = m_sgst = m_igst = Decimal("0.00")
    if manual_override:
        mc1, mc2, mc3 = st.columns(3)
        m_cgst = _d(mc1.number_input("Manual CGST", min_value=0.0, value=0.0, step=10.0))
        m_sgst = _d(mc2.number_input("Manual SGST", min_value=0.0, value=0.0, step=10.0))
        m_igst = _d(mc3.number_input("Manual IGST", min_value=0.0, value=0.0, step=10.0))

    calc = calc_gst(
        _d(taxable_in),
        _d(gst_rate),
        interstate=interstate,
        manual_override=manual_override,
        manual_cgst=m_cgst,
        manual_sgst=m_sgst,
        manual_igst=m_igst,
    )
    use_journal = st.checkbox("Atomic Double-Entry Journal", value=True)

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Taxable", f"Rs. {calc['taxable']:.2f}")
    m2.metric("CGST / SGST", f"{calc['cgst']:.2f} / {calc['sgst']:.2f}")
    m3.metric("IGST", f"Rs. {calc['igst']:.2f}")
    m4.metric("Grand Total", f"Rs. {calc['grand_total']:.2f}")

    payload = {
        "firm_id": st.session_state["firm_id"],
        "trial_code": st.session_state.get("trial_code"),
        "invoice_no": inv_no.strip(),
        "inv_date": inv_date.isoformat(),
        "party_name": party_name.strip(),
        "party_gstin": party_gstin.strip(),
        "taxable_amount": calc["taxable"],
        "cgst": calc["cgst"],
        "sgst": calc["sgst"],
        "igst": calc["igst"],
        "grand_total": calc["grand_total"],
        "idempotency_key": make_idempotency_key(
            st.session_state["firm_id"], inv_no, inv_date, party_name, calc["grand_total"]
        ),
    }

    if st.button("Post Ledger", use_container_width=True):
        try:
            ok, msg = post_invoice_payload(sb, payload, use_journal=use_journal)
            st.session_state["last_invoice"] = payload
            st.success(msg)
        except Exception as exc:
            st.error(f"Cloud error: {exc}")
            st.session_state["pending_queue"].append(payload)
            st.info("Pending Queue mein save ho gaya hai.")

    q_len = len(st.session_state["pending_queue"])
    if q_len:
        st.caption(f"Pending Queue: {q_len}")
        if st.button("Retry Pending Queue"):
            remaining = []
            synced = 0
            for item in st.session_state["pending_queue"]:
                try:
                    post_invoice_payload(sb, item, use_journal=use_journal)
                    synced += 1
                except Exception:
                    remaining.append(item)
            st.session_state["pending_queue"] = remaining
            st.info(f"Synced: {synced} | Remaining: {len(remaining)}")

    export_inv = st.session_state.get("last_invoice") or payload
    e1, e2, e3 = st.columns(3)
    e1.download_button(
        "Export Tally XML",
        data=build_tally_xml(export_inv).encode("utf-8"),
        file_name=f"{export_inv['invoice_no'] or 'voucher'}.xml",
        mime="application/xml",
        use_container_width=True,
    )
    e2.download_button(
        "Export TXT",
        data=build_txt_receipt(export_inv).encode("utf-8"),
        file_name=f"{export_inv['invoice_no'] or 'voucher'}.txt",
        mime="text/plain",
        use_container_width=True,
    )
    upi_id_in = e3.text_input("UPI ID", value=DEFAULT_UPI_ID)
    st.code(
        build_upi_uri(
            upi_id_in,
            export_inv["party_name"],
            _d(export_inv["grand_total"]),
            export_inv["invoice_no"],
        ),
        language="text",
    )

with tab2:
    try:
        tb_rows = (
            sb.table("v_trial_balance")
            .select("*")
            .eq("firm_id", st.session_state["firm_id"])
            .execute()
            .data
            or []
        )
        st.dataframe(tb_rows, use_container_width=True)
        net_profit = sum(_d(r.get("balance", 0)) for r in tb_rows)
        st.caption("Net Profit / (Loss)")
        st.subheader(f"Rs. {net_profit:.2f}")
    except Exception as exc:
        st.error(f"Trial Balance error: {exc}")

with tab3:
    st.subheader("Invoices")
    try:
        inv_rows = (
            sb.table("invoices")
            .select("*")
            .eq("firm_id", st.session_state["firm_id"])
            .order("created_at", desc=True)
            .limit(50)
            .execute()
            .data
            or []
        )
        st.dataframe(inv_rows, use_container_width=True)
    except Exception as exc:
        st.error(f"Invoices error: {exc}")

    st.subheader("Audit Logs")
    try:
        aud_rows = (
            sb.table("audit_logs")
            .select("*")
            .order("created_at", desc=True)
            .limit(50)
            .execute()
            .data
            or []
        )
        st.dataframe(aud_rows, use_container_width=True)
    except Exception as exc:
        st.error(f"Audit Logs error: {exc}")

with tab4:
    st.subheader("Parties")
    p_name = st.text_input("New Party Name")
    p_gstin = st.text_input("GSTIN (optional)")
    if st.button("Add Party"):
        if p_name.strip():
            try:
                sb.table("parties").insert(
                    {
                        "firm_id": st.session_state["firm_id"],
                        "name": p_name.strip(),
                        "gstin": p_gstin.strip() or None,
                    }
                ).execute()
                st.success("Party added.")
            except Exception as exc:
                st.error(f"Party error: {exc}")

    try:
        p_rows = (
            sb.table("parties")
            .select("*")
            .eq("firm_id", st.session_state["firm_id"])
            .execute()
            .data
            or []
        )
        st.dataframe(p_rows if p_rows else [{"status": "empty"}], use_container_width=True)
    except Exception as exc:
        st.error(f"Parties list error: {exc}")

    st.subheader("Subscriptions")
    try:
        s_rows = (
            sb.table("subscriptions")
            .select("*")
            .eq("firm_id", st.session_state["firm_id"])
            .execute()
            .data
            or []
        )
        st.dataframe(s_rows if s_rows else [{"status": "empty"}], use_container_width=True)
    except Exception as exc:
        st.error(f"Subscriptions error: {exc}")

with tab5:
    f_type = st.selectbox("Type", ["BUG", "FEATURE", "UI", "OTHER"])
    f_title = st.text_input("Short Title")
    f_details = st.text_area("Details / Kya kami lagi")
    if st.button("Submit Feedback"):
        if f_title.strip():
            try:
                sb.table("beta_feedback").insert(
                    {
                        "trial_code": st.session_state.get("trial_code"),
                        "firm_id": st.session_state["firm_id"],
                        "screen_name": "main",
                        "severity": f_type,
                        "title": f_title.strip(),
                        "details": f_details.strip(),
                    }
                ).execute()
                st.success("Feedback submitted.")
            except Exception as exc:
                st.error(f"Feedback error: {exc}")
