import os
import json
import uuid
from datetime import datetime, date, timedelta, timezone
from typing import Optional, Dict, List, Any
import gspread
from google.oauth2.service_account import Credentials

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

# Passwordless testing schema (re-add auth/lockout/reset columns when moving to Reflex)
SCHEMA = {
    "users": [
        "user_id", "mobile_number", "role", "full_name", "is_active", "created_at"
    ],
    "employees": [
        "employee_id", "user_id", "full_name", "mobile_number", "omang_or_passport",
        "job_title", "department", "start_date", "basic_salary_bwp",
        "bank_name", "branch_code", "account_number", "next_of_kin_name",
        "next_of_kin_phone", "status", "created_at"
    ],
    "leave_records": [
        "leave_id", "employee_id", "employee_name", "leave_type", "start_date",
        "end_date", "days_requested", "reason", "status", "approved_by",
        "approved_at", "created_at"
    ],
    "rest_days": [
        "rest_id", "employee_id", "employee_name", "rest_date", "days_taken",
        "notes", "recorded_by", "created_at"
    ],
    "payroll": [
        "payroll_id", "employee_id", "employee_name", "pay_period", "payment_date",
        "basic_salary", "overtime_pay", "trip_bonus", "other_taxable_earnings",
        "paye_tax", "other_deductions", "payslip_gross", "payslip_deductions",
        "payslip_net", "food_allowance_internal", "mobile_allowance_internal",
        "total_cash_disbursed", "whatsapp_sent", "created_by", "created_at"
    ],
    "audit_logs": [
        "log_id", "timestamp", "actor_user_id", "actor_name", "action",
        "target_entity", "target_id", "details"
    ],
    "leave_ledger": [
        "ledger_id", "employee_id", "date", "leave_type",
        "amount", "reason", "created_by"
    ],
    "rest_day_ledger": [
        "ledger_id", "employee_id", "date", "amount", "reason", "created_by"
    ],
}

TAB_ALIASES = {
    "leave_requests": ("leave_requests", "leave_records"),
    "leave_records": ("leave_records", "leave_requests"),
    "rest_day_requests": ("rest_day_requests", "rest_days"),
    "rest_days": ("rest_days", "rest_day_requests"),
    "payroll_items": ("payroll_items", "payroll"),
    "payroll": ("payroll", "payroll_items"),
    "audit_log": ("audit_log", "audit_logs"),
    "audit_logs": ("audit_logs", "audit_log"),
}


def _load_config() -> tuple[str, Dict[str, Any]]:
    sheet_id = os.getenv("BIREME_SHEET_ID", "")
    sa_info: Optional[Dict[str, Any]] = None

    try:
        import streamlit as st
        if "BIREME_SHEET_ID" in st.secrets:
            sheet_id = st.secrets["BIREME_SHEET_ID"]
        if "gcp_service_account" in st.secrets:
            sa_info = dict(st.secrets["gcp_service_account"])
    except Exception:
        pass

    if not sa_info and os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON"):
        raw = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
        if raw.startswith("{"):
            sa_info = json.loads(raw)
        elif os.path.exists(raw):
            with open(raw, "r", encoding="utf-8") as f:
                sa_info = json.load(f)

    if not sheet_id or not sa_info:
        raise RuntimeError(
            "Missing BIREME_SHEET_ID or gcp_service_account configuration in Streamlit Secrets."
        )
    return str(sheet_id).strip(), sa_info


def _parse_iso_date(raw_val: Any) -> date:
    s = str(raw_val or "").strip()
    if not s:
        return date.today()
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        for fmt in ("%Y/%m/%d", "%d/%m/%Y", "%d-%m-%Y"):
            try:
                return datetime.strptime(s, fmt).date()
            except ValueError:
                continue
        return date.today()


class BiremeSheetsRepo:
    def __init__(self):
        self.sheet_id, sa_info = _load_config()
        creds = Credentials.from_service_account_info(sa_info, scopes=SCOPES)
        self.client = gspread.authorize(creds)
        self.spreadsheet = self.client.open_by_key(self.sheet_id)

    def _ws(self, name: str) -> gspread.Worksheet:
        candidates = TAB_ALIASES.get(name, (name,))
        existing_titles = {ws.title: ws for ws in self.spreadsheet.worksheets()}
        for candidate in candidates:
            if candidate in existing_titles:
                return existing_titles[candidate]
        # Fallback to gspread lookup (raises WorksheetNotFound if truly missing)
        return self.spreadsheet.worksheet(name)

    def _has_ws(self, name: str) -> bool:
        candidates = TAB_ALIASES.get(name, (name,))
        existing_titles = {ws.title for ws in self.spreadsheet.worksheets()}
        return any(c in existing_titles for c in candidates)

    def _safe_records(self, name: str) -> List[Dict[str, Any]]:
        if not self._has_ws(name):
            return []
        try:
            return self._ws(name).get_all_records()
        except Exception:
            return []

    def _now_iso(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    def _log_audit(
        self,
        actor_user_id: str,
        action: str,
        target_table: str,
        target_id: str,
        before: Any,
        after: Any,
        reason: str = "",
    ) -> None:
        if not self._has_ws("audit_logs") and not self._has_ws("audit_log"):
            return
        ws = self._ws("audit_logs")
        headers = [h.strip() for h in ws.row_values(1)]
        now_iso = self._now_iso()
        data_map = {
            "log_id": f"AUD-{uuid.uuid4().hex[:8].upper()}",
            "timestamp": now_iso,
            "actor_user_id": actor_user_id,
            "actor_name": actor_user_id,
            "action": action,
            "target_entity": target_table,
            "target_table": target_table,
            "target_id": target_id,
            "before_json": json.dumps(before, default=str),
            "after_json": json.dumps(after, default=str),
            "details": reason or json.dumps({"before": before, "after": after}, default=str),
            "reason": reason,
        }
        row = [data_map.get(h, "") for h in headers]
        ws.append_row(row, value_input_option="USER_ENTERED")

    def initialize_and_seed(self) -> str:
        """Creates missing tabs/headers and seeds passwordless test users if users tab is empty."""
        now_iso = self._now_iso()
        existing = {ws.title: ws for ws in self.spreadsheet.worksheets()}

        for tab_name, headers in SCHEMA.items():
            if tab_name not in existing:
                ws = self.spreadsheet.add_worksheet(title=tab_name, rows=500, cols=len(headers))
                ws.append_row(headers, value_input_option="RAW")
                ws.freeze(rows=1)
            else:
                ws = existing[tab_name]
                if not ws.row_values(1):
                    ws.append_row(headers, value_input_option="RAW")
                    ws.freeze(rows=1)

        users_ws = self._ws("users")
        if len(users_ws.get_all_values()) <= 1:
            users_ws.append_rows([
                ["USR-001", "26777802828", "SUPER_ADMIN", "Ramzi (Super Admin)", "TRUE", now_iso],
                ["USR-002", "26771000002", "ADMIN", "HR Admin", "TRUE", now_iso],
                ["USR-003", "26774615100", "EMPLOYEE", "Kabo Modise", "TRUE", now_iso],
            ], value_input_option="USER_ENTERED")

            emp_ws = self._ws("employees")
            if len(emp_ws.get_all_values()) <= 1:
                self.create_employee(
                    "SYSTEM",
                    "26774615100",
                    "employee",
                    {
                        "employee_id": "EMP-001",
                        "user_id": "USR-003",
                        "full_name": "Kabo Modise",
                        "occupation": "Heavy Duty Truck Driver",
                        "department": "Logistics & Fleet",
                        "start_date": "2026-01-15",
                        "basic_salary": 6500.00,
                        "food_allowance": 600.00,
                        "mobile_allowance": 150.00,
                        "bank_name": "First National Bank Botswana",
                        "branch_code": "282267",
                        "bank_account_number": "62800011223",
                        "status": "ACTIVE",
                    },
                    skip_user_insert=True,
                )

            self._log_audit(
                "SYSTEM", "SEED_INIT", "ALL", "INIT",
                {}, {"users": 3, "employees": 1}, "Seeded passwordless BIREME HR test data"
            )
            return "Seeded passwordless test tabs and demo accounts."

        return "Tabs verified; existing data preserved."

    def list_users(self) -> List[Dict[str, Any]]:
        return self._safe_records("users")

    def list_employees(self, include_inactive: bool = False) -> List[Dict[str, Any]]:
        rows = self._safe_records("employees")
        if include_inactive:
            return rows
        return [
            r for r in rows
            if str(r.get("status", "active")).strip().lower() in ("active", "true", "")
        ]

    def get_employee_by_user_id(self, user_id: str) -> Optional[Dict[str, Any]]:
        for emp in self._safe_records("employees"):
            if str(emp.get("user_id", "")).strip() == str(user_id).strip():
                return emp
        return None

    def create_employee(
        self,
        actor_user_id: str,
        mobile_number: str,
        role: str,
        emp_data: Dict[str, Any],
        skip_user_insert: bool = False,
    ) -> Dict[str, str]:
        mobile_clean = str(mobile_number).strip()
        role_norm = str(role).strip().upper()
        now_iso = self._now_iso()

        users_ws = self._ws("users")
        existing_users = self._safe_records("users")
        user_id = str(emp_data.get("user_id") or "").strip()

        if not skip_user_insert:
            if any(str(u.get("mobile_number", "")).strip() == mobile_clean for u in existing_users):
                raise ValueError("Mobile number already exists.")
            user_id = f"USR-{uuid.uuid4().hex[:6].upper()}"
            user_headers = [h.strip() for h in users_ws.row_values(1)]
            user_map = {
                "user_id": user_id,
                "mobile_number": mobile_clean,
                "role": role_norm,
                "full_name": emp_data["full_name"],
                "is_active": "TRUE",
                "created_at": now_iso,
            }
            if user_headers:
                users_ws.append_row([user_map.get(h, "") for h in user_headers], value_input_option="USER_ENTERED")
            else:
                users_ws.append_row(
                    [user_id, mobile_clean, role_norm, emp_data["full_name"], "TRUE", now_iso],
                    value_input_option="USER_ENTERED",
                )

        emp_id = str(emp_data.get("employee_id") or f"EMP-{uuid.uuid4().hex[:6].upper()}").strip()
        emp_ws = self._ws("employees")
        emp_headers = [h.strip() for h in emp_ws.row_values(1)]
        basic_val = float(emp_data.get("basic_salary") or emp_data.get("basic_salary_bwp") or 0)
        emp_map = {
            "employee_id": emp_id,
            "user_id": user_id,
            "full_name": emp_data["full_name"],
            "mobile_number": mobile_clean,
            "omang_or_passport": str(emp_data.get("omang_or_passport", "")),
            "job_title": emp_data.get("occupation") or emp_data.get("job_title", "Heavy Duty Driver"),
            "occupation": emp_data.get("occupation") or emp_data.get("job_title", "Heavy Duty Driver"),
            "department": emp_data.get("department", "Operations"),
            "start_date": str(emp_data.get("start_date") or date.today().isoformat()),
            "basic_salary_bwp": basic_val,
            "basic_salary": basic_val,
            "food_allowance": float(emp_data.get("food_allowance", 0)),
            "mobile_allowance": float(emp_data.get("mobile_allowance", 0)),
            "bank_name": emp_data.get("bank_name", ""),
            "branch_code": emp_data.get("branch_code", ""),
            "account_number": str(emp_data.get("bank_account_number") or emp_data.get("account_number") or ""),
            "bank_account_number": str(emp_data.get("bank_account_number") or emp_data.get("account_number") or ""),
            "next_of_kin_name": emp_data.get("next_of_kin_name", ""),
            "next_of_kin_phone": str(emp_data.get("next_of_kin_phone", "")),
            "status": str(emp_data.get("status", "ACTIVE")).upper(),
            "created_at": now_iso,
        }
        if emp_headers:
            emp_ws.
