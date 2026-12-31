import hashlib
import json
import time
from datetime import datetime, timezone
from urllib.parse import urlparse


def make_idempotency_key(firm_id: str, inv_no: str, inv_date: str, party_name: str, grand_total: float) -> str:
    raw = f"{firm_id}|{inv_no.strip()}|{inv_date}|{party_name.strip().upper()}|{grand_total:.2f}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def validate_trial_code(supabase_client, trial_code: str) -> tuple[bool, dict | str]:
    code = (trial_code or "").strip().upper()
    if not code:
        return False, "Trial code daalo."

    res = (
        supabase_client.table("beta_trials")
        .select("*")
        .eq("trial_code", code)
        .limit(1)
        .execute()
    )
    rows = res.data or []
    if not rows:
        return False, "Invalid trial code."

    trial = rows[0]
    if trial.get("status") != "ACTIVE":
        return False, f"Trial status: {trial.get('status')}"

    expires_at = trial.get("expires_at")
    if expires_at:
        exp_dt = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
        if datetime.now(timezone.utc) > exp_dt:
            return False, "Trial period expire ho chuka hai."

    return True, trial


def ping_supabase_network(supabase_url: str) -> tuple[bool, float]:
    import socket

    host = urlparse(supabase_url).hostname
    if not host:
        return False, -1.0
    t0 = time.perf_counter()
    try:
        with socket.create_connection((host, 443), timeout=3.0):
            ms = round((time.perf_counter() - t0) * 1000, 1)
            return True, ms
    except OSError:
        return False, -1.0


def submit_beta_feedback(
    supabase_client,
    trial_code: str,
    firm_id: str | None,
    screen_name: str,
    severity: str,
    title: str,
    details: str,
    payload_snapshot: dict | None = None,
):
    return (
        supabase_client.table("beta_feedback")
        .insert({
            "trial_code": trial_code.strip().upper(),
            "firm_id": firm_id,
            "screen_name": screen_name,
            "severity": severity,
            "title": title.strip(),
            "details": details.strip(),
            "payload_snapshot": payload_snapshot or {},
        })
        .execute()
    )


def post_journal_rpc(supabase_client, firm_id: str, voucher_no: str, voucher_type: str, voucher_date: str, narration: str, lines: list[dict]) -> str:
    res = supabase_client.rpc(
        "post_balanced_journal",
        {
            "p_firm_id": firm_id,
            "p_voucher_no": voucher_no,
            "p_voucher_type": voucher_type,
            "p_voucher_date": voucher_date,
            "p_narration": narration,
            "p_lines": lines,
        },
    ).execute()
    return str(res.data)
