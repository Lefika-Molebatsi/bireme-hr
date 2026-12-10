import os
import json
import uuid
import secrets
from datetime import datetime, date, timedelta, timezone
from typing import Optional, Dict, List, Any
import gspread
from google.oauth2.service_account import Credentials
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

SCHEMA = {
    "users": [
        "user_id", "mobile_number", "password_hash", "role",
        "is_active", "must_change_password", "failed_attempts", "locked_until"
    ],
    "employees": [
        "employee_id", "user_id", "full_name", "occupation", "start_date",
        "basic_salary", "food_allowance", "mobile_allowance",
        "bank_name", "branch_code", "bank_account_number", "status"
    ],
    "leave_ledger": [
        "ledger_id", "employee_id", "date", "leave_type",
        "amount", "reason", "created_by"
    ],
    "leave_requests": [
        "request_id", "employee_id", "leave_type", "start_date",
        "end_date", "days", "attachment_url", "status", "decided_by", "decided_at"
    ],
    "rest_day_ledger": [
        "ledger_id", "employee_id", "date", "amount", "reason", "created_by"
    ],
    "rest_day_requests": [
        "request_id", "employee_id", "start_date", "end_date",
        "days", "status", "decided_by", "decided_at"
    ],
    "payroll_items": [
        "payroll_id", "employee_id", "month", "basic_salary", "leave_days_pay",
        "other_earning", "amount_per_km", "fuel_incentives", "incentive",
        "mobile_allowance", "food_allowance", "trip_allowance_bal",
        "advance", "paye", "payslip_gross", "total_deductions",
        "payslip_net", "updated_at"
    ],
    "payslips": [
        "payslip_id", "employee_id", "month", "pdf_drive_url", "whatsapp_sent_at"
    ],
    "audit_log": [
        "log_id", "timestamp", "actor_user_id", "action",
        "target_table", "target_id", "before_json", "after_json", "reason"
    ],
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
    return sheet_id, sa_info


class BiremeSheetsRepo:
    def __init__(self):
        self.sheet_id, sa_info = _load_config()
        creds = Credentials.from_service_account_info(sa_info, scopes=SCOPES)
        self.client = gspread.authorize(creds)
        self.spreadsheet = self.client.open_by_key(self.sheet_id)
        self.ph = PasswordHasher()

    def _ws(self, name: str) -> gspread.Worksheet:
        return self.spreadsheet.worksheet(name)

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
        row = [
            f"AUD-{uuid.uuid4().hex[:8].upper()}",
            self._now_iso(),
            actor_user_id,
            action,
            target_table,
            target_id,
            json.dumps(before, default=str),
            json.dumps(after, default=str),
            reason,
        ]
        self._ws("audit_log").append_row(row, value_input_option="RAW")

    def initialize_and_seed(self) -> str:
        """Creates missing tabs/headers and seeds initial sample data if users tab is empty."""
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
            default_hash = self.ph.hash("Bireme@2026")
            users_ws.append_rows([
                ["USR-001", "26771000001", default_hash, "super_admin", "TRUE", "FALSE", 0, ""],
                ["USR-002", "26771000002", default_hash, "admin", "TRUE", "FALSE", 0, ""],
                ["USR-003", "26772000101", default_hash, "employee", "TRUE", "FALSE", 0, ""],
            ], value_input_option="RAW")

            self._ws("employees").append_rows([
                [
                    "EMP-000101", "USR-003", "Kabelo Motsumi", "Heavy Duty Driver",
                    "2026-06-01", 4000.00, 600.00, 150.00,
                    "FNB", "288267", "62000011223", "active"
                ]
            ], value_input_option="RAW")

            self._ws("payroll_items").append_row([
                "PAY-202611-001", "EMP-000101", "2026-11",
                4000.00, 0.00, 0.00, 4691.00, 0.00, 400.00,
                150.00, 600.00, 0.00, 0.00, 411.38,
                9091.00, 411.38, 8679.62, now_iso
            ], value_input_option="RAW")

            self._log_audit(
                "SYSTEM", "SEED_INIT", "ALL", "INIT",
                {}, {"users": 3, "employees": 1}, "Seeded initial BIREME HR data"
            )
            return "Seeded initial tabs and demo accounts (default password: Bireme@2026)."

        return "Tabs verified; existing data preserved."

    def authenticate(self, mobile_number: str, password: str) -> Dict[str, Any]:
        ws = self._ws("users")
        records = ws.get_all_records()
        for idx, user in enumerate(records, start=2):
            if str(user["mobile_number"]).strip() == str(mobile_number).strip():
                if str(user["is_active"]).upper() != "TRUE":
                    raise PermissionError("Account is inactive.")
                if user.get("locked_until"):
                    if datetime.now(timezone.utc) < datetime.fromisoformat(user["locked_until"]):
                        raise PermissionError("Account temporarily locked after failed login attempts.")
                try:
                    self.ph.verify(user["password_hash"], password)
                    ws.update_cell(idx, 7, 0)
                    ws.update_cell(idx, 8, "")
                    return user
                except VerifyMismatchError:
                    attempts = int(user.get("failed_attempts") or 0) + 1
                    ws.update_cell(idx, 7, attempts)
                    if attempts >= 5:
                        lock_until = (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat()
                        ws.update_cell(idx, 8, lock_until)
                    raise ValueError("Invalid mobile number or password.")
        raise ValueError("Invalid mobile number or password.")

    def set_new_password(self, user_id: str, new_password: str) -> None:
        ws = self._ws("users")
        for idx, user in enumerate(ws.get_all_records(), start=2):
            if user["user_id"] == user_id:
                ws.update_cell(idx, 3, self.ph.hash(new_password))
                ws.update_cell(idx, 6, "FALSE")
                self._log_audit(user_id, "PASSWORD_CHANGED", "users", user_id, {}, {"must_change_password": "FALSE"}, "User set password")
                return
        raise KeyError("User not found.")

    def reset_user_password(self, actor_user_id: str, target_user_id: str) -> str:
        ws = self._ws("users")
        for idx, user in enumerate(ws.get_all_records(), start=2):
            if user["user_id"] == target_user_id:
                temp_code = f"{secrets.randbelow(900000) + 100000}"
                ws.update_cell(idx, 3, self.ph.hash(temp_code))
                ws.update_cell(idx, 6, "TRUE")
                ws.update_cell(idx, 7, 0)
                ws.update_cell(idx, 8, "")
                self._log_audit(actor_user_id, "PASSWORD_RESET", "users", target_user_id, {}, {"must_change_password": "TRUE"}, "Temporary reset code generated")
                return temp_code
        raise KeyError("User not found.")

    def list_employees(self, include_inactive: bool = False) -> List[Dict[str, Any]]:
        rows = self._ws("employees").get_all_records()
        return rows if include_inactive else [r for r in rows if r.get("status") == "active"]

    def get_employee_by_user_id(self, user_id: str) -> Optional[Dict[str, Any]]:
        for emp in self._ws("employees").get_all_records():
            if emp["user_id"] == user_id:
                return emp
        return None

    def create_employee(self, actor_user_id: str, mobile_number: str, role: str, emp_data: Dict[str, Any]) -> Dict[str, str]:
        users_ws = self._ws("users")
        if any(str(u["mobile_number"]).strip() == str(mobile_number).strip() for u in users_ws.get_all_records()):
            raise ValueError("Mobile number already exists.")

        user_id = f"USR-{uuid.uuid4().hex[:6].upper()}"
        emp_id = f"EMP-{uuid.uuid4().hex[:6].upper()}"
        temp_code = f"{secrets.randbelow(900000) + 100000}"

        users_ws.append_row([
            user_id, str(mobile_number).strip(), self.ph.hash(temp_code),
            role, "TRUE", "TRUE", 0, ""
        ], value_input_option="RAW")

        self._ws("employees").append_row([
            emp_id, user_id, emp_data["full_name"], emp_data.get("occupation", "Heavy Duty Driver"),
            emp_data["start_date"], float(emp_data.get("basic_salary", 0)),
            float(emp_data.get("food_allowance", 0)), float(emp_data.get("mobile_allowance", 0)),
            emp_data.get("bank_name", ""), emp_data.get("branch_code", ""),
            str(emp_data.get("bank_account_number", "")), "active"
        ], value_input_option="RAW")

        self._log_audit(actor_user_id, "CREATE_EMPLOYEE", "employees", emp_id, {}, {"full_name": emp_data["full_name"], "role": role}, "Enrolled employee")
        return {"user_id": user_id, "employee_id": emp_id, "temp_code": temp_code}

    def get_leave_balance(self, employee_id: str, as_of: Optional[date] = None) -> float:
        as_of = as_of or date.today()
        emp = next((e for e in self.list_employees(include_inactive=True) if e["employee_id"] == employee_id), None)
        if not emp:
            return 0.0
        start = date.fromisoformat(str(emp["start_date"]))
        if as_of < start:
            months_elapsed = 0
        else:
            months_elapsed = (as_of.year - start.year) * 12 + (as_of.month - start.month)
            if start.day == 1:
                months_elapsed += 1
        accrued = round(months_elapsed * 1.25, 2)
        adj = sum(
            float(r["amount"]) for r in self._ws("leave_ledger").get_all_records()
            if r["employee_id"] == employee_id and r.get("leave_type") == "annual"
        )
        return round(accrued + adj, 2)

    def get_rest_day_balance(self, employee_id: str, as_of: Optional[date] = None) -> int:
        as_of = as_of or date.today()
        emp = next((e for e in self.list_employees(include_inactive=True) if e["employee_id"] == employee_id), None)
        if not emp:
            return 0
        start = date.fromisoformat(str(emp["start_date"]))
        if as_of < start:
            sundays = 0
        else:
            days_until_sunday = (6 - start.weekday()) % 7
            first_sunday = start + timedelta(days=days_until_sunday)
            sundays = ((as_of - first_sunday).days // 7) + 1 if first_sunday <= as_of else 0
        adj = sum(
            int(float(r["amount"])) for r in self._ws("rest_day_ledger").get_all_records()
            if r["employee_id"] == employee_id
        )
        return sundays + adj

    def submit_leave_request(self, actor_user_id: str, employee_id: str, leave_type: str, start_date: str, end_date: str, days: float, attachment_url: str = "") -> str:
        req_id = f"LVE-{uuid.uuid4().hex[:6].upper()}"
        self._ws("leave_requests").append_row([
            req_id, employee_id, leave_type, start_date, end_date, float(days), attachment_url, "pending", "", ""
        ], value_input_option="RAW")
        self._log_audit(actor_user_id, "SUBMIT_LEAVE", "leave_requests", req_id, {}, {"days": days, "type": leave_type}, "Leave request created")
        return req_id

    def decide_leave_request(self, actor_user_id: str, request_id: str, decision: str) -> None:
        ws = self._ws("leave_requests")
        for idx, req in enumerate(ws.get_all_records(), start=2):
            if req["request_id"] == request_id:
                ws.update_cell(idx, 8, decision)
                ws.update_cell(idx, 9, actor_user_id)
                ws.update_cell(idx, 10, self._now_iso())
                if decision == "approved" and req.get("leave_type") == "annual":
                    self._ws("leave_ledger").append_row([
                        f"LLG-{uuid.uuid4().hex[:6].upper()}",
                        req["employee_id"], date.today().isoformat(), "annual",
                        -float(req["days"]), f"Approved leave {request_id}", actor_user_id
                    ], value_input_option="RAW")
                self._log_audit(actor_user_id, f"LEAVE_{decision.upper()}", "leave_requests", request_id, {}, {"status": decision}, "Leave decision recorded")
                return

    def submit_rest_day_request(self, actor_user_id: str, employee_id: str, start_date: str, end_date: str, days: int) -> str:
        bal = self.get_rest_day_balance(employee_id)
        if days <= 0 or bal - days < 0:
            raise ValueError(f"Rest days cannot go negative. Current balance: {bal}, requested: {days}.")
        req_id = f"RST-{uuid.uuid4().hex[:6].upper()}"
        self._ws("rest_day_requests").append_row([
            req_id, employee_id, start_date, end_date, int(days), "pending", "", ""
        ], value_input_option="RAW")
        self._log_audit(actor_user_id, "SUBMIT_REST_DAYS", "rest_day_requests", req_id, {}, {"days": days}, "Rest day request submitted")
        return req_id

    def decide_rest_day_request(self, actor_user_id: str, request_id: str, decision: str) -> None:
        ws = self._ws("rest_day_requests")
        for idx, req in enumerate(ws.get_all_records(), start=2):
            if req["request_id"] == request_id:
                days = int(req["days"])
                if decision == "approved":
                    bal = self.get_rest_day_balance(req["employee_id"])
                    if bal - days < 0:
                        raise ValueError(f"Insufficient rest days ({bal}) for {days} requested.")
                    self._ws("rest_day_ledger").append_row([
                        f"RLG-{uuid.uuid4().hex[:6].upper()}",
                        req["employee_id"], date.today().isoformat(), -days,
                        f"Approved rest days {request_id}", actor_user_id
                    ], value_input_option="RAW")
                ws.update_cell(idx, 6, decision)
                ws.update_cell(idx, 7, actor_user_id)
                ws.update_cell(idx, 8, self._now_iso())
                self._log_audit(actor_user_id, f"REST_{decision.upper()}", "rest_day_requests", request_id, {}, {"status": decision}, "Rest day decision recorded")
                return

    def adjust_rest_days(self, actor_user_id: str, employee_id: str, delta: int, reason: str) -> int:
        current_bal = self.get_rest_day_balance(employee_id)
        if current_bal + int(delta) < 0:
            raise ValueError(f"Rest day balance cannot go below 0 (current: {current_bal}, adjustment: {delta}).")
        self._ws("rest_day_ledger").append_row([
            f"RLG-{uuid.uuid4().hex[:6].upper()}",
            employee_id, date.today().isoformat(), int(delta), reason, actor_user_id
        ], value_input_option="RAW")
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
        now_iso = self._now_iso()
        row_values = [
            "", employee_id, month,
            float(fields.get("basic_salary", 0)),
            float(fields.get("leave_days_pay", 0)),
            float(fields.get("other_earning", 0)),
            float(fields.get("amount_per_km", 0)),
            float(fields.get("fuel_incentives", 0)),
            float(fields.get("incentive", 0)),
            totals["mobile_allowance"],
            totals["food_allowance"],
            float(fields.get("trip_allowance_bal", 0)),
            float(fields.get("advance", 0)),
            float(fields.get("paye", 0)),
            totals["payslip_gross"],
            totals["total_deductions"],
            totals["payslip_net"],
            now_iso,
        ]
        for idx, item in enumerate(ws.get_all_records(), start=2):
            if item["employee_id"] == employee_id and item["month"] == month:
                row_values[0] = item["payroll_id"]
                ws.update(f"A{idx}:R{idx}", [row_values], value_input_option="RAW")
                self._log_audit(actor_user_id, "UPDATE_PAYROLL", "payroll_items", item["payroll_id"], item, dict(zip(ws.row_values(1), row_values)), f"Updated {month}")
                return dict(zip(ws.row_values(1), row_values))

        payroll_id = f"PAY-{month.replace('-', '')}-{uuid.uuid4().hex[:4].upper()}"
        row_values[0] = payroll_id
        ws.append_row(row_values, value_input_option="RAW")
        self._log_audit(actor_user_id, "CREATE_PAYROLL", "payroll_items", payroll_id, {}, dict(zip(ws.row_values(1), row_values)), f"Created {month}")
        return dict(zip(ws.row_values(1), row_values))
