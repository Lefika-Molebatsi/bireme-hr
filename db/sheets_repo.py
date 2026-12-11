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
        "ledger_id", "employee_id", "date", "days_delta", "reason", "created_by"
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
    if isinstance(val := raw_val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    if isinstance(val, (int, float)):
        return date(1899, 12, 30) + timedelta(days=int(val))
    s = str(val or "").strip()
    if not s:
        return date.today()
    if s.isdigit():
        return date(1899, 12, 30) + timedelta(days=int(s))
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        for fmt in ("%Y/%m/%d", "%d/%m/%Y", "%d-%m-%Y"):
            try:
                return datetime.strptime(s, fmt).date()
            except ValueError:
                continue
        return date.today()


def _safe_num(raw_val: Any, default: float = 0.0) -> float:
    if raw_val is None:
        return default
    s = str(raw_val).strip().replace(",", "")
    if not s or s.startswith("="):
        return default
    try:
        return float(s)
    except ValueError:
        return default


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
            emp_ws.append_row([emp_map.get(h, "") for h in emp_headers], value_input_option="USER_ENTERED")
        else:
            emp_ws.append_row(list(emp_map.values()), value_input_option="USER_ENTERED")

        self._log_audit(
            actor_user_id, "CREATE_EMPLOYEE", "employees", emp_id,
            {}, {"full_name": emp_data["full_name"], "role": role_norm}, "Enrolled employee (test mode)"
        )
        return {"user_id": user_id, "employee_id": emp_id, "temp_code": "N/A (TEST MODE)"}

    def get_leave_balance(self, employee_id: str, as_of: Optional[date] = None) -> float:
        as_of = as_of or date.today()
        emp_id = str(employee_id).strip()
        emp = next(
            (e for e in self.list_employees(include_inactive=True) if str(e.get("employee_id", "")).strip() == emp_id),
            None,
        )
        if not emp:
            return 0.0
        start = _parse_iso_date(emp.get("start_date"))
        if as_of < start:
            months_elapsed = 0
        else:
            months_elapsed = (as_of.year - start.year) * 12 + (as_of.month - start.month)
            if start.day == 1:
                months_elapsed += 1
        accrued = round(months_elapsed * 1.25, 2)

        adj = 0.0
        for r in self._safe_records("leave_ledger"):
            if str(r.get("employee_id", "")).strip() != emp_id:
                continue
            if "leave_type" in r and str(r.get("leave_type", "")).strip():
                if str(r.get("leave_type", "")).strip().lower() != "annual":
                    continue
            raw_val = r.get("days_delta") if "days_delta" in r else r.get("amount")
            num = _safe_num(raw_val, default=float("nan"))
            if num == num:
                adj += num
            else:
                adj += _safe_num(r.get("reason"), 0.0)
        return round(accrued + adj, 2)

    def get_rest_day_balance(self, employee_id: str, as_of: Optional[date] = None) -> int:
        as_of = as_of or date.today()
        emp_id = str(employee_id).strip()
        emp = next(
            (e for e in self.list_employees(include_inactive=True) if str(e.get("employee_id", "")).strip() == emp_id),
            None,
        )
        if not emp:
            return 0
        start = _parse_iso_date(emp.get("start_date"))
        if as_of < start:
            sundays = 0
        else:
            days_until_sunday = (6 - start.weekday()) % 7
            first_sunday = start + timedelta(days=days_until_sunday)
            sundays = ((as_of - first_sunday).days // 7) + 1 if first_sunday <= as_of else 0

        adj = 0
        for r in self._safe_records("rest_day_ledger"):
            if str(r.get("employee_id", "")).strip() != emp_id:
                continue
            raw_delta = r.get("days_delta") if "days_delta" in r else r.get("amount")
            adj += int(_safe_num(raw_delta, 0.0))
        return max(0, sundays + adj)

    def submit_leave_request(
        self, actor_user_id: str, employee_id: str, leave_type: str,
        start_date: str, end_date: str, days: float, attachment_url: str = ""
    ) -> str:
        req_id = f"LVE-{uuid.uuid4().hex[:6].upper()}"
        ws = self._ws("leave_requests")
        headers = [h.strip() for h in ws.row_values(1)]
        emp_id = str(employee_id).strip()
        emp = next(
            (e for e in self.list_employees(include_inactive=True) if str(e.get("employee_id", "")).strip() == emp_id),
            {},
        )
        row_map = {
            "request_id": req_id,
            "leave_id": req_id,
            "employee_id": emp_id,
            "employee_name": emp.get("full_name", ""),
            "leave_type": leave_type,
            "start_date": start_date,
            "end_date": end_date,
            "days": float(days),
            "days_requested": float(days),
            "attachment_url": attachment_url,
            "reason": attachment_url,
            "status": "pending",
            "decided_by": "",
            "approved_by": "",
            "decided_at": "",
            "approved_at": "",
            "created_at": self._now_iso(),
        }
        ws.append_row([row_map.get(h, "") for h in headers], value_input_option="USER_ENTERED")
        self._log_audit(actor_user_id, "SUBMIT_LEAVE", "leave_requests", req_id, {}, {"days": days, "type": leave_type}, "Leave request created")
        return req_id

    def decide_leave_request(self, actor_user_id: str, request_id: str, decision: str) -> None:
        ws = self._ws("leave_requests")
        headers = [h.strip() for h in ws.row_values(1)]
        records = ws.get_all_records()
        for idx, req in enumerate(records, start=2):
            rid = req.get("request_id") or req.get("leave_id")
            if rid == request_id:
                for col_name, val in [
                    ("status", decision),
                    ("decided_by", actor_user_id),
                    ("approved_by", actor_user_id),
                    ("decided_at", self._now_iso()),
                    ("approved_at", self._now_iso()),
                ]:
                    if col_name in headers:
                        ws.update_cell(idx, headers.index(col_name) + 1, val)
                if decision == "approved" and str(req.get("leave_type", "")).lower() == "annual":
                    days_val = float(req.get("days") or req.get("days_requested") or 0)
                    if self._has_ws("leave_ledger"):
                        ledger_ws = self._ws("leave_ledger")
                        ledger_headers = [h.strip() for h in ledger_ws.row_values(1)]
                        ledger_id = f"LLG-{uuid.uuid4().hex[:6].upper()}"
                        reason_txt = f"Approved leave {request_id}"
                        ledger_map = {
                            "ledger_id": ledger_id,
                            "employee_id": req["employee_id"],
                            "date": date.today().isoformat(),
                            "leave_type": "annual",
                            "days_delta": -days_val,
                            "amount": -days_val,
                            "reason": reason_txt,
                            "created_by": actor_user_id,
                        }
                        if ledger_headers:
                            ledger_row = [ledger_map.get(h, "") for h in ledger_headers]
                            ledger_ws.append_row(ledger_row, value_input_option="USER_ENTERED")
                        else:
                            ledger_ws.append_row(
                                [ledger_id, req["employee_id"], date.today().isoformat(), -days_val, reason_txt, actor_user_id],
                                value_input_option="USER_ENTERED",
                            )
                self._log_audit(actor_user_id, f"LEAVE_{decision.upper()}", "leave_requests", request_id, {}, {"status": decision}, "Leave decision recorded")
                return

    def submit_rest_day_request(
        self, actor_user_id: str, employee_id: str, start_date: str, end_date: str, days: int
    ) -> str:
        emp_id = str(employee_id).strip()
        days_int = int(days)
        bal = self.get_rest_day_balance(emp_id)
        if days_int <= 0 or bal - days_int < 0:
            raise ValueError(f"Rest days cannot go negative. Current balance: {bal}, requested: {days_int}.")
        req_id = f"RST-{uuid.uuid4().hex[:6].upper()}"
        ws = self._ws("rest_day_requests")
        headers = [h.strip() for h in ws.row_values(1)]
        emp = next(
            (e for e in self.list_employees(include_inactive=True) if str(e.get("employee_id", "")).strip() == emp_id),
            {},
        )
        row_map = {
            "request_id": req_id,
            "rest_id": req_id,
            "employee_id": emp_id,
            "employee_name": emp.get("full_name", ""),
            "start_date": start_date,
            "rest_date": start_date,
            "end_date": end_date,
            "days": days_int,
            "days_taken": days_int,
            "status": "pending",
            "notes": "",
            "decided_by": "",
            "recorded_by": actor_user_id,
            "decided_at": "",
            "created_at": self._now_iso(),
        }
        ws.append_row([row_map.get(h, "") for h in headers], value_input_option="USER_ENTERED")
        self._log_audit(
            actor_user_id, "SUBMIT_REST_DAYS", "rest_day_requests", req_id, {}, {"days": days_int}, "Rest day request submitted"
        )
        return req_id

    def decide_rest_day_request(self, actor_user_id: str, request_id: str, decision: str) -> None:
        ws = self._ws("rest_day_requests")
        headers = [h.strip() for h in ws.row_values(1)]
        for idx, req in enumerate(ws.get_all_records(), start=2):
            rid = req.get("request_id") or req.get("rest_id")
            if rid == request_id:
                days = int(float(req.get("days") or req.get("days_taken") or 0))
                if decision == "approved":
                    bal = self.get_rest_day_balance(req["employee_id"])
                    if bal - days < 0:
                        raise ValueError(f"Insufficient rest days ({bal}) for {days} requested.")
                    if self._has_ws("rest_day_ledger"):
                        ledger_ws = self._ws("rest_day_ledger")
                        ledger_headers = [h.strip() for h in ledger_ws.row_values(1)]
                        ledger_id = f"RLG-{uuid.uuid4().hex[:6].upper()}"
                        reason_txt = f"Approved rest days {request_id}"
                        ledger_map = {
                            "ledger_id": ledger_id,
                            "employee_id": req["employee_id"],
                            "date": date.today().isoformat(),
                            "days_delta": -days,
                            "amount": -days,
                            "reason": reason_txt,
                            "created_by": actor_user_id,
                        }
                        if ledger_headers:
                            ledger_ws.append_row([ledger_map.get(h, "") for h in ledger_headers], value_input_option="USER_ENTERED")
                        else:
                            ledger_ws.append_row(
                                [ledger_id, req["employee_id"], date.today().isoformat(), -days, reason_txt, actor_user_id],
                                value_input_option="USER_ENTERED",
                            )
                for col_name, val in [
                    ("status", decision),
                    ("decided_by", actor_user_id),
                    ("decided_at", self._now_iso()),
                ]:
                    if col_name in headers:
                        ws.update_cell(idx, headers.index(col_name) + 1, val)
                self._log_audit(actor_user_id, f"REST_{decision.upper()}", "rest_day_requests", request_id, {}, {"status": decision}, "Rest day decision recorded")
                return

    def adjust_rest_days(self, actor_user_id: str, employee_id: str, delta: int, reason: str) -> int:
        current_bal = self.get_rest_day_balance(employee_id)
        if current_bal + int(delta) < 0:
            raise ValueError(f"Rest day balance cannot go below 0 (current: {current_bal}, adjustment: {delta}).")
        ledger_ws = self._ws("rest_day_ledger")
        ledger_headers = [h.strip() for h in ledger_ws.row_values(1)]
        ledger_id = f"RLG-{uuid.uuid4().hex[:6].upper()}"
        ledger_map = {
            "ledger_id": ledger_id,
            "employee_id": employee_id,
            "date": date.today().isoformat(),
            "days_delta": int(delta),
            "amount": int(delta),
            "reason": reason,
            "created_by": actor_user_id,
        }
        if ledger_headers:
            ledger_ws.append_row([ledger_map.get(h, "") for h in ledger_headers], value_input_option="USER_ENTERED")
        else:
            ledger_ws.append_row([ledger_id, employee_id, date.today().isoformat(), int(delta), reason, actor_user_id], value_input_option="USER_ENTERED")
        new_bal = self.get_rest_day_balance(employee_id)
        self._log_audit(actor_user_id, "ADJUST_REST_DAYS", "rest_day_ledger", employee_id, {"before": current_bal}, {"after": new_bal}, reason)
        return new_bal

    @staticmethod
    def calculate_payroll_totals(fields: Dict[str, float]) -> Dict[str, float]:
        payslip_gross = round(
            float(fields.get("basic_salary", 0))
            + float(fields.get("leave_days_pay", 0))
            + float(fields.get("other_earning", 0))
            + float(fields.get("amount_per_km", 0))
            + float(fields.get("fuel_incentives", 0))
            + float(fields.get("incentive", 0)),
            2,
        )
        total_deductions = round(
            float(fields.get("trip_allowance_bal", 0))
            + float(fields.get("advance", 0))
            + float(fields.get("paye", 0)),
            2,
        )
        payslip_net = round(payslip_gross - total_deductions, 2)
        return {
            "payslip_gross": payslip_gross,
            "total_deductions": total_deductions,
            "payslip_net": payslip_net,
            "food_allowance": round(float(fields.get("food_allowance", 0)), 2),
            "mobile_allowance": round(float(fields.get("mobile_allowance", 0)), 2),
        }

    def upsert_payroll_item(self, actor_user_id: str, employee_id: str, month: str, fields: Dict[str, float]) -> Dict[str, Any]:
        totals = self.calculate_payroll_totals(fields)
        ws = self._ws("payroll_items")
        headers = [h.strip() for h in ws.row_values(1)]
        now_iso = self._now_iso()
        emp = next((e for e in self.list_employees(include_inactive=True) if e.get("employee_id") == employee_id), {})

        existing_records = ws.get_all_records()
        existing_id = ""
        existing_row_idx = None
        for idx, item in enumerate(existing_records, start=2):
            item_period = item.get("month") or item.get("pay_period")
            if item.get("employee_id") == employee_id and item_period == month:
                existing_id = item.get("payroll_id", "")
                existing_row_idx = idx
                break

        payroll_id = existing_id or f"PAY-{month.replace('-', '')}-{uuid.uuid4().hex[:4].upper()}"
        data_map = {
            "payroll_id": payroll_id,
            "employee_id": employee_id,
            "employee_name": emp.get("full_name", ""),
            "month": month,
            "pay_period": month,
            "payment_date": date.today().isoformat(),
            "basic_salary": float(fields.get("basic_salary", 0)),
            "leave_days_pay": float(fields.get("leave_days_pay", 0)),
            "other_earning": float(fields.get("other_earning", 0)),
            "amount_per_km": float(fields.get("amount_per_km", 0)),
            "fuel_incentives": float(fields.get("fuel_incentives", 0)),
            "incentive": float(fields.get("incentive", 0)),
            "overtime_pay": float(fields.get("leave_days_pay", 0)),
            "trip_bonus": float(fields.get("amount_per_km", 0)) + float(fields.get("fuel_incentives", 0)) + float(fields.get("incentive", 0)),
            "other_taxable_earnings": float(fields.get("other_earning", 0)),
            "mobile_allowance": totals["mobile_allowance"],
            "mobile_allowance_internal": totals["mobile_allowance"],
            "food_allowance": totals["food_allowance"],
            "food_allowance_internal": totals["food_allowance"],
            "trip_allowance_bal": float(fields.get("trip_allowance_bal", 0)),
            "advance": float(fields.get("advance", 0)),
            "other_deductions": float(fields.get("trip_allowance_bal", 0)) + float(fields.get("advance", 0)),
            "paye": float(fields.get("paye", 0)),
            "paye_tax": float(fields.get("paye", 0)),
            "payslip_gross": totals["payslip_gross"],
            "payslip_deductions": totals["total_deductions"],
            "total_deductions": totals["total_deductions"],
            "payslip_net": totals["payslip_net"],
            "total_cash_disbursed": round(totals["payslip_net"] + totals["food_allowance"] + totals["mobile_allowance"], 2),
            "whatsapp_sent": "NO",
            "created_by": actor_user_id,
            "updated_at": now_iso,
            "created_at": now_iso,
        }

        row_values = [data_map.get(h, "") for h in headers]
        if existing_row_idx is not None:
            end_col = gspread.utils.rowcol_to_a1(existing_row_idx, len(headers))
            ws.update(f"A{existing_row_idx}:{end_col}", [row_values], value_input_option="USER_ENTERED")
            self._log_audit(actor_user_id, "UPDATE_PAYROLL", "payroll_items", payroll_id, {}, data_map, f"Updated {month}")
        else:
            ws.append_row(row_values, value_input_option="USER_ENTERED")
            self._log_audit(actor_user_id, "CREATE_PAYROLL", "payroll_items", payroll_id, {}, data_map, f"Created {month}")

        return {**data_map, **dict(zip(headers, row_values))}
