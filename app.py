import csv
import datetime
import hashlib
import io
import json
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Tuple

import streamlit as st

# ==================== EDIT HERE (DEFAULTS) ====================
DEFAULT_FIRM = ""
DEFAULT_GSTIN = ""
DEFAULT_UPI = ""
# ================================================================

st.set_page_config(
    page_title="Tax Super GST Pro",
    page_icon="🧾",
    layout="wide",
    initial_sidebar_state="collapsed",
)

st.markdown(
    """
    <style>
    @keyframes fadeSlideUp {
        from { opacity: 0; transform: translateY(12px); }
        to { opacity: 1; transform: translateY(0); }
    }
    .block-container {
        padding-top: 1.6rem;
        padding-bottom: 2.5rem;
        max-width: 1360px;
    }
    .hero-banner {
        background: linear-gradient(125deg, #0f172a 0%, #1d4ed8 55%, #0ea5e9 100%);
        color: #ffffff;
        padding: 24px 28px;
        border-radius: 18px;
        box-shadow: 0 14px 34px rgba(15, 23, 42, 0.22);
        animation: fadeSlideUp 0.45s ease-out;
        margin-bottom: 18px;
    }
    .hero-title {
        font-size: 2rem;
        font-weight: 800;
        letter-spacing: -0.02em;
        margin: 0;
    }
    .hero-sub {
        font-size: 0.98rem;
        opacity: 0.92;
        margin-top: 6px;
    }
    .kpi-card {
        background: linear-gradient(180deg, #ffffff 0%, #f8fafc 100%);
        border: 1px solid #e2e8f0;
        border-radius: 16px;
        padding: 16px 18px;
        box-shadow: 0 6px 18px rgba(15, 23, 42, 0.06);
        transition: transform 0.2s ease, box-shadow 0.2s ease, border-color 0.2s ease;
        animation: fadeSlideUp 0.5s ease-out;
    }
    .kpi-card:hover {
        transform: translateY(-4px);
        box-shadow: 0 14px 28px rgba(29, 78, 216, 0.14);
        border-color: #93c5fd;
    }
    .kpi-label {
        font-size: 0.78rem;
        font-weight: 700;
        text-transform: uppercase;
        color: #64748b;
        letter-spacing: 0.05em;
    }
    .kpi-val {
        font-size: 1.55rem;
        font-weight: 800;
        color: #0f172a;
        margin-top: 4px;
    }
    .stTabs [data-baseweb="tab-list"] {
        gap: 8px;
        flex-wrap: wrap;
    }
    .stTabs [data-baseweb="tab"] {
        border-radius: 12px;
        padding: 10px 16px;
        font-weight: 600;
        background: #f1f5f9;
        transition: all 0.2s ease;
    }
    .stTabs [aria-selected="true"] {
        background: #1d4ed8 !important;
        color: #ffffff !important;
        box-shadow: 0 6px 16px rgba(29, 78, 216, 0.28);
    }
    .stButton > button, .stDownloadButton > button {
        border-radius: 11px !important;
        font-weight: 600 !important;
        transition: transform 0.16s ease, box-shadow 0.16s ease !important;
    }
    .stButton > button:hover, .stDownloadButton > button:hover {
        transform: translateY(-2px);
        box-shadow: 0 8px 18px rgba(15, 23, 42, 0.12);
    }
    [data-testid="stDataFrame"] {
        border-radius: 14px;
        overflow: hidden;
        border: 1px solid #e2e8f0;
        animation: fadeSlideUp 0.4s ease-out;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

PLANS: Dict[str, Tuple[int, int, str]] = {
    "Regular": (0, 500, "Free / Starter"),
    "Pro": (499, 10000, "Rs. 499 / mo"),
    "Pro Plus": (999, 50000, "Rs. 999 / mo"),
    "Infinity": (1999, 100000, "Rs. 1,999 / mo"),
}

HSN_MAP: Dict[str, float] = {
    "1006": 5.0, "1001": 5.0, "1101": 5.0, "0401": 0.0, "0402": 5.0,
    "1701": 5.0, "1905": 18.0, "3004": 12.0, "3304": 18.0, "4802": 12.0,
    "4901": 0.0, "6109": 5.0, "6203": 12.0, "6403": 18.0, "7308": 18.0,
    "8471": 18.0, "8517": 18.0, "8703": 28.0, "9954": 18.0, "9963": 5.0,
    "9983": 18.0,
}

GSTIN_RE = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")

RECOVERY_SQL = """alter table public.invoices
  add column if not exists is_deleted boolean not null default false,
  add column if not exists deleted_at timestamptz;

create table if not exists public.audit_logs (
  id bigserial primary key,
  created_at timestamptz not null default now(),
  action text not null,
  table_name text not null,
  record_ref text,
  details jsonb
);"""


def money(val: Any) -> Decimal:
    return Decimal(str(val or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def valid_gstin(gstin: str) -> bool:
    return bool(GSTIN_RE.match((gstin or "").strip().upper()))


def esc_xml(val: Any) -> str:
    s = "" if val is None else str(val)
    return (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def get_secret(key: str, default: str = "") -> str:
    try:
        return str(st.secrets.get(key, default)).strip()
    except Exception:
        return default


@st.cache_resource
def get_supabase():
    from supabase import create_client

    url = get_secret("SUPABASE_URL")
    key = get_secret("SUPABASE_KEY")
    if not url or not key:
        raise RuntimeError("Secrets mein SUPABASE_URL aur SUPABASE_KEY set karein.")
    return create_client(url, key)


def gst_mode(firm_gst: str, party_gst: str) -> Tuple[str, bool]:
    a, b = (firm_gst or "").strip()[:2], (party_gst or "").strip()[:2]
    if a.isdigit() and b.isdigit():
        return ("Intra-State" if a == b else "Inter-State"), True
    return "Intra-State", False


def gst_rate(item_name: str, hsn: str, default: float = 18.0) -> Tuple[float, str]:
    code = "".join(ch for ch in (hsn or "") if ch.isdigit())
    for ln in (8, 6, 4, 2):
        if len(code) >= ln and code[:ln] in HSN_MAP:
            return HSN_MAP[code[:ln]], f"HSN {code[:ln]}"
    name = (item_name or "").lower()
    if any(k in name for k in ("milk", "doodh", "book", "kitab", "salt")):
        return 0.0, "Keyword"
    if any(k in name for k in ("rice", "chawal", "atta", "wheat", "sugar", "chai")):
        return 5.0, "Keyword"
    if any(k in name for k in ("medicine", "dawa", "tablet", "paper")):
        return 12.0, "Keyword"
    if any(k in name for k in ("car", "cement", "luxury")):
        return 28.0, "Keyword"
    return default, "Default"


def calc_tax(qty: float, rate: float, pct: float, mode: str, rcm: bool = False) -> Dict[str, Decimal]:
    taxable = money(Decimal(str(qty)) * Decimal(str(rate)))
    tax = money(taxable * Decimal(str(pct)) / Decimal("100"))
    cg = sg = money(tax / 2) if mode == "Intra-State" else Decimal("0.00")
    ig = Decimal("0.00") if mode == "Intra-State" else tax
    total = taxable + (Decimal("0.00") if rcm else tax)
    return {"taxable": taxable, "cgst": cg, "sgst": sg, "igst": ig, "tax": tax, "total": total}


def tds_amt(amt: float, pct: float) -> Decimal:
    return money(Decimal(str(amt)) * Decimal(str(pct)) / Decimal("100"))


@dataclass
class Line:
    code: str
    name: str
    kind: str
    dr: Decimal = Decimal("0.00")
    cr: Decimal = Decimal("0.00")


@dataclass
class Voucher:
    no: str
    vtype: str
    date: str
    party: str = ""
    status: str = "POSTED"
    lines: List[Line] = field(default_factory=list)

    def totals(self) -> Tuple[Decimal, Decimal]:
        dr = sum((x.dr for x in self.lines), Decimal("0.00"))
        cr = sum((x.cr for x in self.lines), Decimal("0.00"))
        return money(dr), money(cr)

    def ok(self) -> bool:
        dr, cr = self.totals()
        return dr == cr and dr > Decimal("0.00")


class Engine:
    def __init__(self) -> None:
        self.vouchers: List[Voucher] = []
        self.parties: Dict[str, Dict[str, Any]] = {}
        self.audit: List[Dict[str, str]] = []
        self.irns: Dict[str, Dict[str, str]] = {}

    def log(self, act: str, ref: str, note: str = "") -> None:
        self.audit.append(
            {
                "Time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "Action": act,
                "Ref": ref,
                "Note": note,
            }
        )

    def add_party(self, name: str, kind: str, gstin: str = "", credit_limit: float = 0.0) -> None:
        key = name.strip()
        if not key:
            return
        self.parties[key] = {
            "Type": kind,
            "GSTIN": (gstin or "").strip().upper(),
            "Credit_Limit": float(credit_limit),
            "Due": 0.0,
        }
        self.log("PARTY", key, kind)

    def post(self, v: Voucher) -> None:
        if not v.ok():
            raise ValueError("Debit aur Credit barabar nahi hain.")
        v.status = "POSTED"
        self.vouchers.append(v)
        self.log("POST", v.no, v.vtype)
        if v.party in self.parties:
            dr, cr = v.totals()
            delta = (
                float(dr)
                if v.vtype in ("SALES", "DEBIT_NOTE")
                else (-float(cr) if v.vtype in ("RECEIPT", "CREDIT_NOTE") else 0.0)
            )
            self.parties[v.party]["Due"] = round(self.parties[v.party]["Due"] + delta, 2)

    def cancel(self, no: str) -> bool:
        for v in self.vouchers:
            if v.no == no and v.status != "CANCELLED":
                v.status = "CANCELLED"
                self.log("CANCEL", no, v.vtype)
                return True
        return False

    def tb(self) -> List[Dict[str, Any
