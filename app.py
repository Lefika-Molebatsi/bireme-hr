import hashlib
import hmac
import os
import time
from datetime import date, datetime, timedelta
import pandas as pd
import streamlit as st
from db.sheets_repo import BiremeSheetsRepo
from core.pdf_payslip import generate_payslip_pdf
from core.whatsapp import build_whatsapp_summary_url

st.set_page_config(page_title="BIREME HR", layout="wide")

SPREADSHEET_ID = "1UJ38Z9Wkg6o63buVHuJ4v_-v1IeG0Fp6nZzW1Wpdws0"

DEFAULT_PASSWORDS = {
    "USR-001": "Ramzi2026!",
    "USR-002": "Admin2026!",
    "USR-003": "Kabo2026!",
    "USR-004": "Bireme2026!",
    "USR-B94EA0": "Bireme2026!",
}

CACHE_TTL_SECONDS = 45


@st.cache_resource
def get_repo() -> BiremeSheetsRepo:
    return BiremeSheetsRepo()


def _safe_float(val: object, default: float | None = 0.0) -> float | None:
    if val is None:
        return default
    s = str(val).strip().replace(",", "")
    if not s or s.startswith("="):
        return default
    try:
        return float(s)
    except ValueError:
        return default


def _parse_date(val: object, fallback: date) -> date:
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    if isinstance(val, (int, float)):
        return date(1899, 12, 30) + timedelta(days=int(val))
    s = str(val or "").strip()
    if not s:
        return fallback
    if s.isdigit():
        return date(1899, 12, 30) + timedelta(days=int(s))
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return fallback


def _fmt_date(val: object) -> str:
    if val is None or str(val).strip() == "":
        return ""
    if isinstance(val, datetime):
        return val.date().isoformat()
    if isinstance(val, date):
        return val.isoformat()
    if isinstance(val, (int, float)):
        return (date(1899, 12, 30) + timedelta(days=int(val))).isoformat()
    s = str(val).strip()
    if s.isdigit():
        return (date(1899, 12, 30) + timedelta(days=int(s))).isoformat()
    return s[:10]


def _invalidate_cache() -> None:
    st.session_state.pop("sheet_cache", None)


def _load_snapshot(repo: BiremeSheetsRepo, force: bool = False) -> dict:
    """Read worksheets once per TTL window to avoid Google Sheets 429 quota errors."""
    now = time.time()
    cached = st.session_state.get("sheet_cache")
    if not force and cached and (now - cached["ts"]) < CACHE_TTL_SECONDS:
        return cached["data"]

    def read_tab(*names: str) -> list[dict]:
        for name in names:
            try:
                ws = repo._ws(name)
                return ws.get_all_records(expected_headers=None, value_render_option="UNFORMATTED_VALUE")
            except TypeError:
                try:
                    return repo._ws(name).get_all_records()
                except Exception:
                    continue
            except Exception:
                continue
        return []

    data = {
        "users": read_tab("users"),
        "employees": read_tab("employees"),
        "leave_records": read_tab("leave_records", "leave_requests"),
        "rest_days": read_tab("rest_days", "rest_day_requests"),
        "payroll": read_tab("payroll", "payroll_items"),
        "leave_ledger": read_tab("leave_ledger"),
        "rest_ledger": read_tab("rest_day_ledger"),
    }
    st.session_state["sheet_cache"] = {"ts": now, "data": data}
    return data


def _calc_leave_balance(emp: dict, leave_ledger: list[dict]) -> float:
    emp_id = str(emp.get("employee_id", "")).strip()
    start_dt = _parse_date(emp.get("start_date"), date.today())
    today = date.today()

    if today < start_dt:
        months_worked = 0
    else:
        months_worked = (today.year - start_dt.year) * 12 + (today.month - start_dt.month)
        if start_dt.day == 1:
            months_worked += 1

    accrued = round(months_worked * 1.25, 2)

    deltas = 0.0
    for r in leave_ledger:
        if str(r.get("employee_id", "")).strip() != emp_id:
            continue
        raw_delta = r.get("days_delta") if "days_delta" in r else r.get("amount")
        val = _safe_float(raw_delta, None)
        if val is None:
            reason_val = _safe_float(r.get("reason"), 0.0) or 0.0
            deltas += reason_val
        else:
            deltas += val
    return round(accrued + deltas, 2)


def _calc_rest_balance(emp: dict, rest_ledger: list[dict]) -> int:
    emp_id = str(emp.get("employee_id", "")).strip()
    start_dt = _parse_date(emp.get("start_date"), date.today())
    today = date.today()

    sundays = 0
    if start_dt <= today:
        days_to_first_sunday = (6 - start_dt.weekday()) % 7
        first_sunday = start_dt + timedelta(days=days_to_first_sunday)
        if first_sunday <= today:
            sundays = ((today - first_sunday).days // 7) + 1

    deltas = sum(
        (_safe_float(r.get("days_delta") if "days_delta" in r else r.get("amount"), 0.0) or 0.0)
        for r in rest_ledger
        if str(r.get("employee_id", "")).strip() == emp_id
    )
    return int(round(sundays + deltas))


def _sanitize_payroll_for_pdf(row: dict, emp: dict) -> dict:
    basic = _safe_float(row.get("basic_salary"), _safe_float(emp.get("basic_salary_bwp"), 0.0) or 0.0) or 0.0
    overtime = _safe_float(row.get("overtime_pay"), 0.0) or 0.0
    trip_bonus = _safe_float(row.get("trip_bonus"), 0.0) or 0.0
    other_earn = _safe_float(row.get("other_taxable_earnings"), _safe_float(row.get("other_earning"), 0.0) or 0.0) or 0.0
    paye = _safe_float(row.get("paye_tax"), _safe_float(row.get("paye"), 0.0) or 0.0) or 0.0
    other_ded = _safe_float(row.get("other_deductions"), 0.0) or 0.0

    gross = _safe_float(row.get("payslip_gross"), basic + overtime + trip_bonus + other_earn) or 0.0
    deductions = _safe_float(row.get("payslip_deductions"), paye + other_ded) or 0.0
    net = _safe_float(row.get("payslip_net"), gross - deductions) or 0.0

    food_internal = _safe_float(row.get("food_allowance_internal"), _safe_float(row.get("food_allowance"), 600.0) or 600.0) or 600.0
    mob_internal = _safe_float(row.get("mobile_allowance_internal"), _safe_float(row.get("mobile_allowance"), 150.0) or 150.0) or 150.0

    cleaned = dict(row)
    cleaned.update({
        "basic_salary": basic,
        "overtime_pay": overtime,
        "trip_bonus": trip_bonus,
        "other_taxable_earnings": other_earn,
        "paye_tax": paye,
        "other_deductions": other_ded,
        "payslip_gross": gross,
        "payslip_deductions": deductions,
        "total_deductions": deductions,
        "payslip_net": net,
        "food_allowance_internal": food_internal,
        "mobile_allowance_internal": mob_internal,
        "total_cash_disbursed": _safe_float(row.get("total_cash_disbursed"), net + food_internal + mob_internal) or 0.0,
    })
    return cleaned


def hash_password(password: str, salt_hex: str | None = None) -> str:
    if not salt_hex:
        salt_hex = os.urandom(16).hex()
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), 100_000)
    return f"{salt_hex}:{dk.hex()}"


def verify_password(plain_password: str, stored_hash: str) -> bool:
    if not stored_hash or ":" not in str(stored_hash):
        return False
    salt_hex, _ = str(stored_hash).split(":", 1)
    return hmac.compare_digest(hash_password(plain_password, salt_hex), str(stored_hash))


def save_user_password_hash(repo: BiremeSheetsRepo, user_id: str, plain_password: str) -> None:
    ws = repo._ws("users")
    headers = ws.row_values(1)
    if not headers:
        return
    if "password_hash" not in headers:
        col_idx = len(headers) + 1
        ws.update_cell(1, col_idx, "password_hash")
    else:
        col_idx = headers.index("password_hash") + 1

    uid_col = headers.index("user_id") + 1 if "user_id" in headers else 1
    uid_values = ws.col_values(uid_col)
    for row_idx, val in enumerate(uid_values[1:], start=2):
        if str(val).strip() == str(user_id).strip():
            ws.update_cell(row_idx, col_idx, hash_password(plain_password))
            _invalidate_cache()
            return


def _normalize_role(role_val: object) -> str:
    return str(role_val or "employee").strip().lower()


def require_login(repo: BiremeSheetsRepo, active_users: list[dict]) -> dict:
    if "user" in st.session_state and st.session_state.user:
        st.session_state.user["role"] = _normalize_role(st.session_state.user.get("role"))
        return st.session_state.user

    st.subheader("Sign in")
    st.caption(f"Connected database: BIREME_HR_DB (`{SPREADSHEET_ID}`)")

    labels = [
        f"{u.get('full_name') or 'User'} — {_normalize_role(u.get('role')).replace('_', ' ').title()} ({u.get('mobile_number', '')})"
        for u in active_users
    ]

    with st.form("login_form"):
        selected_idx = st.selectbox("Account", range(len(labels)), format_func=lambda i: labels[i])
        password = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Sign in", type="primary")

    if submitted:
        candidate = dict(active_users[selected_idx])
        uid = str(candidate.get("user_id", "")).strip()
        stored_hash = str(candidate.get("password_hash", "")).strip()
        role_norm = _normalize_role(candidate.get("role"))

        if stored_hash:
            ok = verify_password(password, stored_hash)
        else:
            default_pw = DEFAULT_PASSWORDS.get(uid, "Bireme2026!")
            ok = hmac.compare_digest(password, default_pw)
            if ok and uid:
                try:
                    save_user_password_hash(repo, uid, password)
                except Exception:
                    pass

        if ok:
            candidate["role"] = role_norm
            st.session_state.user = candidate
            st.rerun()
        else:
            st.error("Incorrect password.")

    st.stop()


def _render_employee_self_service(
    repo: BiremeSheetsRepo,
    user: dict,
    emp: dict,
    leave_ledger: list[dict],
    rest_ledger: list[dict],
    leave_reqs: list[dict],
    payroll_rows: list[dict],
    prefix: str = "emp",
) -> None:
    t1, t2, t3 = st.tabs(["My Leave", "My Rest Days", "My Payslip"])

    with t1:
        bal = _calc_leave_balance(emp, leave_ledger)
        st.metric("Annual Leave Balance", f"{bal:.2f} days")

        st.markdown("#### Request Leave")
        l_type = st.selectbox("Leave Type", ["annual", "sick"], key=f"{prefix}_lv_type")

        def _sync_leave_days() -> None:
            s_val = st.session_state.get(f"{prefix}_lv_start")
            e_val = st.session_state.get(f"{prefix}_lv_end")
            if isinstance(s_val, date) and isinstance(e_val, date) and e_val >= s_val:
                st.session_state[f"{prefix}_lv_days_input"] = float((e_val - s_val).days + 1)

        if f"{prefix}_lv_days_input" not in st.session_state:
            st.session_state[f"{prefix}_lv_days_input"] = 4.0

        c_d1, c_d2 = st.columns(2)
        s_date = c_d1.date_input("Start Date", value=date(2026, 12, 16), key=f"{prefix}_lv_start", on_change=_sync_leave_days)
        e_date = c_d2.date_input("End Date", value=date(2026, 12, 19), key=f"{prefix}_lv_end", on_change=_sync_leave_days)

        days = st.number_input("Days (Auto-calculated from dates)", min_value=0.5, step=0.5, key=f"{prefix}_lv_days_input")
        att_url = st.text_input("Sick Note Link / Reference (Optional)", key=f"{prefix}_lv_att")
        if st.button("Request Leave", type="primary", key=f"{prefix}_lv_submit"):
            if e_date < s_date:
                st.error("End date cannot be earlier than start date.")
            else:
                req_id = repo.submit_leave_request(
                    user["user_id"], emp["employee_id"], l_type, s_date.isoformat(), e_date.isoformat(), float(days), att_url
                )
                _invalidate_cache()
                st.success(f"Submitted {req_id}")
                st.rerun()

        st.markdown("#### My Leave Status & Notifications")
        my_leaves = [r for r in leave_reqs if str(r.get("employee_id", "")).strip() == str(emp["employee_id"]).strip()]
        if my_leaves:
            for lr in reversed(my_leaves[-10:]):
                status = str(lr.get("status", "PENDING")).upper()
                req_code = lr.get("leave_id") or lr.get("request_id")
                start_lbl = _fmt_date(lr.get("start_date"))
                end_lbl = _fmt_date(lr.get("end_date"))
                raw_days = lr.get("days_requested") if lr.get("days_requested") not in (None, "") else lr.get("days")
                days_lbl = f"{_safe_float(raw_days, 0.0) or 0.0:g}d" if raw_days not in (None, "") else "days unrecorded"
                if status == "APPROVED":
                    msg = f"Leave for **{start_lbl} to {end_lbl}** ({days_lbl}) was **approved**."
                elif status == "DECLINED":
                    msg = f"Leave for **{start_lbl} to {end_lbl}** ({days_lbl}) was **declined**."
                else:
                    msg = f"Leave for **{start_lbl} to {end_lbl}** ({days_lbl}) is **pending** approval."
                st.write(f"- **{req_code}** ({lr.get('leave_type')}): {msg}")
        else:
            st.caption("No leave requests yet.")

    with t2:
        r_bal = _calc_rest_balance(emp, rest_ledger)
        st.metric("Rest Days Balance", f"{r_bal} days")

        st.markdown("#### Request Rest Days")

        def _sync_rest_days() -> None:
            s_val = st.session_state.get(f"{prefix}_rst_start")
            e_val = st.session_state.get(f"{prefix}_rst_end")
            if isinstance(s_val, date) and isinstance(e_val, date) and e_val >= s_val:
                st.session_state[f"{prefix}_rst_days_input"] = int((e_val - s_val).days + 1)

        if f"{prefix}_rst_days_input" not in st.session_state:
            st.session_state[f"{prefix}_rst_days_input"] = 3

        rc1, rc2 = st.columns(2)
        rs_date = rc1.date_input("Start Date", value=date(2026, 12, 22), key=f"{prefix}_rst_start", on_change=_sync_rest_days)
        re_date = rc2.date_input("End Date", value=date(2026, 12, 24), key=f"{prefix}_rst_end", on_change=_sync_rest_days)

        r_days = st.number_input("Rest Days Requested (Auto-calculated from dates)", min_value=1, step=1, key=f"{prefix}_rst_days_input")
        if st.button("Request Rest Days", type="primary", key=f"{prefix}_rst_submit"):
            if re_date < rs_date:
                st.error("End date cannot be earlier than start date.")
            else:
                try:
                    req_id = repo.submit_rest_day_request(
                        user["user_id"], emp["employee_id"], rs_date.isoformat(), re_date.isoformat(), int(r_days)
                    )
                    _invalidate_cache()
                    st.success(f"Submitted {req_id}")
                    st.rerun()
                except Exception as exc:
                    st.error(str(exc))

    with t3:
        p_rows = [
            r for r in payroll_rows
            if str(r.get("employee_id", "")).strip() == str(emp["employee_id"]).strip()
        ]
        if not p_rows:
            st.info("No payslip records available yet.")
        else:
            latest_raw = p_rows[-1]
            latest = _sanitize_payroll_for_pdf(latest_raw, emp)
            period_label = str(latest.get("pay_period") or latest.get("month") or "Current")

            st.markdown(f"#### Payslip Summary — {period_label}")
            m1, m2, m3 = st.columns(3)
            m1.metric("Gross Pay (BWP)", f"{latest['payslip_gross']:,.2f}")
            m2.metric("Deductions (BWP)", f"{latest['payslip_deductions']:,.2f}")
            m3.metric("Net Pay (BWP)", f"{latest['payslip_net']:,.2f}")

            breakdown = pd.DataFrame([
                {"Line Item": "Basic Salary", "Amount (BWP)": latest["basic_salary"]},
                {"Line Item": "Overtime Pay", "Amount (BWP)": latest["overtime_pay"]},
                {"Line Item": "Trip Bonus", "Amount (BWP)": latest["trip_bonus"]},
                {"Line Item": "Other Taxable Earnings", "Amount (BWP)": latest["other_taxable_earnings"]},
                {"Line Item": "PAYE Tax", "Amount (BWP)": -latest["paye_tax"]},
                {"Line Item": "Other Deductions", "Amount (BWP)": -latest["other_deductions"]},
                {"Line Item": "Payslip Net Pay", "Amount (BWP)": latest["payslip_net"]},
            ])
            st.dataframe(breakdown, use_container_width=True, hide_index=True)

            st.info(
                f"Paid separately (outside payslip & PAYE): Food Allowance BWP {latest['food_allowance_internal']:,.2f} | "
                f"Mobile Allowance BWP {latest['mobile_allowance_internal']:,.2f}"
            )
            pdf_bytes = generate_payslip_pdf(emp, latest, period_label, "27th of Month")
            st.download_button(
                "Download My Payslip PDF",
                data=pdf_bytes,
                file_name=f"my_payslip_{period_label}.pdf",
                mime="application/pdf",
                key=f"{prefix}_pdf_dl",
            )


def main():
    st.title("BIREME HR")

    try:
        repo = get_repo()
        snap = _load_snapshot(repo)
    except Exception as exc:
        st.error(f"Google Sheets read error (likely quota/rate limit — wait a few seconds and retry): {exc}")
        if st.button("Retry Now"):
            _invalidate_cache()
            st.rerun()
        st.stop()

    sheet_users = snap["users"]
    active_users = [
        u for u in sheet_users
        if str(u.get("is_active", "TRUE")).strip().upper() != "FALSE"
    ]
    if not active_users:
        active_users = [
            {"user_id": "USR-001", "mobile_number": "26777802828", "role": "SUPER_ADMIN", "full_name": "Ramzi (Super Admin)"},
            {"user_id": "USR-002", "mobile_number": "26771000002", "role": "ADMIN", "full_name": "HR Admin"},
            {"user_id": "USR-003", "mobile_number": "26774615100", "role": "EMPLOYEE", "full_name": "Kabo Modise"},
            {"user_id": "USR-004", "mobile_number": "26779999991", "role": "EMPLOYEE", "full_name": "Smoke Test User"},
            {"user_id": "USR-B94EA0", "mobile_number": "75443322", "role": "EMPLOYEE", "full_name": "Jego Kopi"},
        ]

    user = require_login(repo, active_users)
    role = _normalize_role(user.get("role"))

    with st.sidebar:
        st.write(f"**User:** {user.get('full_name', '')}")
        st.write(f"**Mobile:** `{user.get('mobile_number', '')}`")
        st.write(f"**Role:** `{role}`")
        col_s1, col_s2 = st.columns(2)
        if col_s1.button("Refresh", use_container_width=True):
            _invalidate_cache()
            st.rerun()
        if col_s2.button("Sign out", use_container_width=True):
            st.session_state.pop("user", None)
            st.rerun()

        st.divider()
        with st.expander("Change My Password"):
            with st.form("change_pw_form"):
                new_pw = st.text_input("New Password", type="password")
                confirm_pw = st.text_input("Confirm New Password", type="password")
                save_pw = st.form_submit_button("Update Password")
            if save_pw:
                if len(new_pw) < 4:
                    st.error("Password must be at least 4 characters.")
                elif new_pw != confirm_pw:
                    st.error("Passwords do not match.")
                else:
                    try:
                        save_user_password_hash(repo, str(user.get("user_id", "")), new_pw)
                        st.success("Password updated in Google Sheet.")
                    except Exception as exc:
                        st.error(f"Could not save password: {exc}")

    employees = [
        e for e in snap["employees"]
        if str(e.get("status", "ACTIVE")).strip().upper() != "INACTIVE"
    ]
    emp_map = {str(e.get("employee_id", "")).strip(): e for e in employees}
    leave_ledger = snap["leave_ledger"]
    rest_ledger = snap["rest_ledger"]
    leave_reqs = snap["leave_records"]
    rest_reqs = snap["rest_days"]
    payroll_rows = snap["payroll"]

    # ADMIN / SUPER ADMIN VIEW
    if role in ("super_admin", "admin"):
        tabs = st.tabs([
            "Dashboard", "Employees", "Leave", "Rest Days", "Payroll & Payslips", "Setup / Seed", "My Self-Service"
        ])

        with tabs[0]:
            st.subheader("Overview")
            c1, c2, c3, c4 = st.columns(4)
            c1.metric("Active Employees", len(employees))
            c2.metric("Pending Leave", sum(1 for r in leave_reqs if str(r.get("status", "")).lower() == "pending"))
            c3.metric("Pending Rest Days", sum(1 for r in rest_reqs if str(r.get("status", "")).lower() == "pending"))
            c4.metric("Payroll Net Total (BWP)", f"{sum((_safe_float(r.get('payslip_net'), 0.0) or 0.0) for r in payroll_rows):,.2f}")

        with tabs[1]:
            st.subheader("Employees & Bank Details")
            if employees:
                st.dataframe(pd.DataFrame(employees), use_container_width=True)

            st.markdown("#### Enrol Employee / User")
            with st.form("enroll_form"):
                full_name = st.text_input("Full Name")
                mobile_num = st.text_input("Mobile Number (Unique)")
                temp_password = st.text_input("Initial Login Password", value="Bireme2026!")
                occupation = st.text_input("Occupation", value="Heavy Duty Driver")
                start_date = st.date_input("Start Date", value=date(2026, 12, 1))
                role_choices = ["employee", "admin", "super_admin"] if role == "super_admin" else ["employee", "admin"]
                new_role = st.selectbox("Role", role_choices)
                basic_sal = st.number_input("Basic Salary (BWP)", min_value=0.0, step=100.0, value=4000.0)
                food_all = st.number_input("Food Allowance (BWP)", min_value=0.0, step=50.0, value=600.0)
                mob_all = st.number_input("Mobile Allowance (BWP)", min_value=0.0, step=50.0, value=150.0)
                bank_name = st.text_input("Bank Name", value="FNB")
                branch_code = st.text_input("Branch Code", value="288267")
                acct_num = st.text_input("Bank Account Number")
                create_btn = st.form_submit_button("Create Account")

            if create_btn:
                if not temp_password.strip():
                    st.error("Enter an initial login password for the new user.")
                else:
                    try:
                        res = repo.create_employee(
                            user["user_id"],
                            mobile_num,
                            new_role.upper(),
                            {
                                "full_name": full_name,
                                "occupation": occupation,
                                "start_date": start_date.isoformat(),
                                "basic_salary": basic_sal,
                                "food_allowance": food_all,
                                "mobile_allowance": mob_all,
                                "bank_name": bank_name,
                                "branch_code": branch_code,
                                "bank_account_number": acct_num,
                            },
                        )
                        if res.get("user_id"):
                            save_user_password_hash(repo, res["user_id"], temp_password.strip())
                        _invalidate_cache()
                        st.success(f"Created {res['employee_id']} ({full_name}).")
                        st.rerun()
                    except Exception as exc:
                        st.error(str(exc))

        with tabs[2]:
            st.subheader("Leave Management")
            for e in employees:
                bal_val = _calc_leave_balance(e, leave_ledger)
                st.write(f"- **{e['full_name']}** ({e['employee_id']}): **{bal_val:.2f}** annual leave days")

            st.markdown("#### Adjust Leave Balance (Opening Balance / Correction)")
            if employees:
                adj_labels = {f"{e['full_name']} ({e['employee_id']})": e for e in employees}
                adj_sel = st.selectbox("Employee", list(adj_labels.keys()), key="adj_lv_emp")
                adj_emp = adj_labels[adj_sel]
                current_calc = _calc_leave_balance(adj_emp, leave_ledger)
                st.caption(f"Current calculated balance for {adj_emp['full_name']}: **{current_calc:.2f}** days")

                with st.form("adj_leave_form"):
                    target_bal = st.number_input(
                        "Target Annual Leave Balance (days)",
                        min_value=-30.0,
                        step=0.25,
                        value=float(current_calc),
                        key=f"adj_target_{adj_emp['employee_id']}",
                    )
                    adj_reason = st.text_input("Reason", value="Opening / HR balance adjustment")
                    adj_submit = st.form_submit_button("Apply Balance Adjustment")

                if adj_submit:
                    fresh_calc = _calc_leave_balance(adj_emp, leave_ledger)
                    delta = round(float(target_bal) - fresh_calc, 2)
                    if delta == 0.0:
                        st.info("Balance is already at that value (delta = 0.00).")
                    else:
                        try:
                            ledger_ws = repo._ws("leave_ledger")
                            ledger_headers = [h.strip() for h in ledger_ws.row_values(1)]
                            ledger_id = f"LL-{os.urandom(3).hex().upper()}"
                            row_map = {
                                "ledger_id": ledger_id,
                                "employee_id": adj_emp["employee_id"],
                                "date": date.today().isoformat(),
                                "leave_type": "annual",
                                "days_delta": delta,
                                "amount": delta,
                                "reason": adj_reason.strip() or "HR balance adjustment",
                                "created_by": user["user_id"],
                            }
                            if ledger_headers:
                                ledger_ws.append_row([row_map.get(h, "") for h in ledger_headers], value_input_option="USER_ENTERED")
                            else:
                                ledger_ws.append_row(
                                    [ledger_id, adj_emp["employee_id"], date.today().isoformat(), delta, row_map["reason"], user["user_id"]],
                                    value_input_option="USER_ENTERED",
                                )
                            _invalidate_cache()
                            st.success(f"Added {ledger_id} ({delta:+.2f} days) for {adj_emp['full_name']}.")
                            st.rerun()
                        except Exception as exc:
                            st.error(f"Failed to write to leave_ledger: {exc}")

            pending_leave = [r for r in leave_reqs if str(r.get("status", "")).lower() == "pending"]
            if not pending_leave:
                st.info("No pending leave requests.")
            for r in pending_leave:
                emp = emp_map.get(str(r.get("employee_id", "")).strip(), {})
                curr_bal = _calc_leave_balance(emp, leave_ledger) if emp else 0.0
                days_val = _safe_float(r.get("days_requested") or r.get("days"), 0.0) or 0.0
                projected = round(curr_bal - days_val, 2)
                req_id = r.get("leave_id") or r.get("request_id")
                st.markdown(f"**{req_id}** — {emp.get('full_name', r.get('employee_id'))} | {r.get('leave_type')} | {days_val} days ({_fmt_date(r.get('start_date'))} to {_fmt_date(r.get('end_date'))})")
                if str(r.get("leave_type", "")).lower() == "annual" and projected < 0:
                    st.warning(f"Approving brings balance to {projected:.2f} days (tracked only; never deducted from pay).")
                col_a, col_b = st.columns(2)
                if col_a.button("Approve", key=f"l_app_{req_id}"):
                    repo.decide_leave_request(user["user_id"], req_id, "approved")
                    _invalidate_cache()
                    st.rerun()
                if col_b.button("Decline", key=f"l_dec_{req_id}"):
                    repo.decide_leave_request(user["user_id"], req_id, "declined")
                    _invalidate_cache()
                    st.rerun()

        with tabs[3]:
            st.subheader("Rest Days (Accrues +1 Every Sunday From Start Date)")
            for e in employees:
                r_bal_val = _calc_rest_balance(e, rest_ledger)
                st.write(f"- **{e['full_name']}** ({e['employee_id']}): **{r_bal_val}** rest days")

            pending_rest = [r for r in rest_reqs if str(r.get("status", "")).lower() == "pending"]
            if not pending_rest:
                st.info("No pending rest day requests.")
            for r in pending_rest:
                emp = emp_map.get(str(r.get("employee_id", "")).strip(), {})
                req_id = r.get("rest_id") or r.get("request_id")
                days_val = r.get("days_taken") or r.get("days")
                st.markdown(f"**{req_id}** — {emp.get('full_name', r.get('employee_id'))} | {days_val} days ({_fmt_date(r.get('rest_date') or r.get('start_date'))})")
                col_a, col_b = st.columns(2)
                if col_a.button("Approve Rest", key=f"r_app_{req_id}"):
                    try:
                        repo.decide_rest_day_request(user["user_id"], req_id, "approved")
                        _invalidate_cache()
                        st.rerun()
                    except Exception as exc:
                        st.error(str(exc))
                if col_b.button("Decline Rest", key=f"r_dec_{req_id}"):
                    repo.decide_rest_day_request(user["user_id"], req_id, "declined")
                    _invalidate_cache()
                    st.rerun()

        with tabs[4]:
            st.subheader("Payroll & Payslip PDF")
            if employees:
                emp_labels = {f"{e['full_name']} ({e['employee_id']})": e for e in employees}
                sel_label = st.selectbox("Employee", list(emp_labels.keys()))
                sel_emp = emp_labels[sel_label]
                month_str = st.text_input("Pay Month (YYYY-MM)", value="2026-12")
                pay_date_str = st.text_input("Payment Date Label", value="December 27, 2026")

                with st.form("payroll_form"):
                    c1, c2 = st.columns(2)
                    basic = c1.number_input("Basic Salary", value=_safe_float(sel_emp.get("basic_salary_bwp"), 0.0) or 0.0, step=50.0)
                    leave_pay = c1.number_input("Leave Days Pay", value=0.0, step=50.0)
                    other_earn = c1.number_input("Other Earning (Unlabelled Row)", value=0.0, step=50.0)
                    amt_km = c1.number_input("Amount Per Kilometre", value=0.0, step=50.0)
                    fuel_inc = c1.number_input("Fuel Incentives", value=0.0, step=50.0)
                    incentive = c1.number_input("Incentive", value=0.0, step=50.0)

                    trip_bal = c2.number_input("Trip Allowance Balance (Ded.)", value=0.0, step=50.0)
                    advance = c2.number_input("Advance (Ded.)", value=0.0, step=50.0)
                    paye = c2.number_input("Tax / PAYE (Ded.)", value=0.0, step=10.0)
                    food_all = c2.number_input("Food Allowance (Outside Payslip & PAYE)", value=600.0, step=50.0)
                    mob_all = c2.number_input("Mobile Allowance (Outside Payslip & PAYE)", value=150.0, step=50.0)

                    save_pay = st.form_submit_button("Save Payroll")

                fields_dict = {
                    "basic_salary": basic,
                    "leave_days_pay": leave_pay,
                    "other_earning": other_earn,
                    "amount_per_km": amt_km,
                    "fuel_incentives": fuel_inc,
                    "incentive": incentive,
                    "trip_allowance_bal": trip_bal,
                    "advance": advance,
                    "paye": paye,
                    "food_allowance": food_all,
                    "mobile_allowance": mob_all,
                }
                live_totals = repo.calculate_payroll_totals(fields_dict)
                st.info(
                    f"Payslip Gross: BWP {live_totals['payslip_gross']:,.2f} | "
                    f"Payslip Deductions: BWP {live_totals['total_deductions']:,.2f} | "
                    f"Payslip Net Pay: BWP {live_totals['payslip_net']:,.2f}"
                )

                if save_pay:
                    saved = repo.upsert_payroll_item(user["user_id"], sel_emp["employee_id"], month_str, fields_dict)
                    _invalidate_cache()
                    st.success(f"Saved {saved['payroll_id']}")

                safe_pay = _sanitize_payroll_for_pdf({**fields_dict, **live_totals}, sel_emp)
                pdf_bytes = generate_payslip_pdf(sel_emp, safe_pay, month_str, pay_date_str)
                st.download_button(
                    label="Download Payslip PDF",
                    data=pdf_bytes,
                    file_name=f"payslip_{sel_emp['employee_id']}_{month_str}.pdf",
                    mime="application/pdf",
                )

                emp_user = next((u for u in sheet_users if u.get("user_id") == sel_emp.get("user_id")), {})
                wa_url = build_whatsapp_summary_url(
                    emp_user.get("mobile_number", sel_emp.get("mobile_number", "")),
                    sel_emp["full_name"],
                    _calc_leave_balance(sel_emp, leave_ledger),
                    _calc_rest_balance(sel_emp, rest_ledger),
                    food_all,
                    f"Payroll updated for {month_str}",
                )
                st.link_button("Send WhatsApp Summary", wa_url)

        with tabs[5]:
            st.subheader("First-Time Sheet Setup")
            if st.button("Initialize Tabs & Seed Sample Data"):
                msg = repo.initialize_and_seed()
                _invalidate_cache()
                st.success(msg)

        with tabs[6]:
            st.subheader("My Self-Service")
            self_emp = next(
                (e for e in snap["employees"] if str(e.get("user_id", "")).strip() == str(user.get("user_id", "")).strip()),
                None,
            )
            if not self_emp:
                self_emp = next(
                    (e for e in snap["employees"] if str(e.get("mobile_number", "")).strip() == str(user.get("mobile_number", "")).strip()),
                    None,
                )
            if not self_emp:
                st.info(
                    f"Add a row in the **employees** tab with `user_id` = `{user.get('user_id')}` "
                    f"and `mobile_number` = `{user.get('mobile_number')}` to enable leave, rest days, and payslips for this account."
                )
            else:
                _render_employee_self_service(
                    repo, user, self_emp, leave_ledger, rest_ledger, leave_reqs, payroll_rows, prefix="admin_self"
                )

    # EMPLOYEE VIEW
    else:
        emp = next(
            (e for e in snap["employees"] if str(e.get("user_id", "")).strip() == str(user.get("user_id", "")).strip()),
            None,
        )
        if not emp:
            emp = next(
                (e for e in snap["employees"] if str(e.get("mobile_number", "")).strip() == str(user.get("mobile_number", "")).strip()),
                None,
            )
        if not emp:
            st.error("Employee profile not linked. Sign in as Admin/Super Admin and enrol this employee first.")
            return

        _render_employee_self_service(
            repo, user, emp, leave_ledger, rest_ledger, leave_reqs, payroll_rows, prefix="emp"
        )


if __name__ == "__main__":
    main()
