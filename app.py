import hashlib
import hmac
import os
import pandas as pd
import streamlit as st
from db.sheets_repo import BiremeSheetsRepo
from core.pdf_payslip import generate_payslip_pdf
from core.whatsapp import build_whatsapp_summary_url

st.set_page_config(page_title="BIREME HR", layout="wide")

SPREADSHEET_ID = "1UJ38Z9Wkg6o63buVHuJ4v_-v1IeG0Fp6nZzW1Wpdws0"

# Default passwords for current accounts (used only if password_hash cell is blank)
DEFAULT_PASSWORDS = {
    "USR-001": "Ramzi2026!",
    "USR-002": "Admin2026!",
    "USR-003": "Kabo2026!",
    "USR-004": "Bireme2026!",
    "USR-B94EA0": "Bireme2026!",
}


@st.cache_resource
def get_repo() -> BiremeSheetsRepo:
    return BiremeSheetsRepo()


def _safe_records(repo: BiremeSheetsRepo, *tab_names: str) -> list[dict]:
    """Read records from the first matching worksheet name without crashing if empty."""
    for name in tab_names:
        try:
            return repo._ws(name).get_all_records()
        except Exception:
            continue
    return []


def hash_password(password: str, salt_hex: str | None = None) -> str:
    """Hash a plain password with PBKDF2-HMAC-SHA256 using built-in Python stdlib."""
    if not salt_hex:
        salt_hex = os.urandom(16).hex()
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        bytes.fromhex(salt_hex),
        100_000,
    )
    return f"{salt_hex}:{dk.hex()}"


def verify_password(plain_password: str, stored_hash: str) -> bool:
    """Verify plain password against a salt:hash string."""
    if not stored_hash or ":" not in str(stored_hash):
        return False
    salt_hex, _ = str(stored_hash).split(":", 1)
    return hmac.compare_digest(hash_password(plain_password, salt_hex), str(stored_hash))


def save_user_password_hash(repo: BiremeSheetsRepo, user_id: str, plain_password: str) -> None:
    """Ensure password_hash column exists on users tab and write the hashed password."""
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
            return


def _normalize_role(role_val: object) -> str:
    return str(role_val or "employee").strip().lower()


def require_login(repo: BiremeSheetsRepo, active_users: list[dict]) -> dict:
    """Render login screen and return authenticated user dict."""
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


def main():
    st.title("BIREME HR")

    try:
        repo = get_repo()
    except Exception as exc:
        st.error(f"Configuration error: {exc}")
        st.stop()

    sheet_users = _safe_records(repo, "users")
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
        if st.button("Sign out", use_container_width=True):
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

    # ADMIN / SUPER ADMIN VIEW
    if role in ("super_admin", "admin"):
        tabs = st.tabs([
            "Dashboard", "Employees", "Leave", "Rest Days", "Payroll & Payslips", "Setup / Seed"
        ])

        employees = repo.list_employees(include_inactive=False)
        emp_map = {e["employee_id"]: e for e in employees}

        with tabs[0]:
            st.subheader("Overview")
            leave_reqs = _safe_records(repo, "leave_records", "leave_requests")
            rest_reqs = _safe_records(repo, "rest_days", "rest_day_requests")
            payroll_rows = _safe_records(repo, "payroll", "payroll_items")

            c1, c2, c3, c4 = st.columns(4)
            c1.metric("Active Employees", len(employees))
            c2.metric("Pending Leave", sum(1 for r in leave_reqs if str(r.get("status", "")).lower() == "pending"))
            c3.metric("Pending Rest Days", sum(1 for r in rest_reqs if str(r.get("status", "")).lower() == "pending"))
            c4.metric("Payroll Net Total (BWP)", f"{sum(float(r.get('payslip_net') or 0) for r in payroll_rows):,.2f}")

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
                start_date = st.text_input("Start Date (YYYY-MM-DD)", value="2026-12-01")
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
                                "start_date": start_date,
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
                        st.success(f"Created {res['employee_id']} ({full_name}) with login password '{temp_password.strip()}'.")
                        st.rerun()
                    except Exception as exc:
                        st.error(str(exc))

        with tabs[2]:
            st.subheader("Leave Management")
            for e in employees:
                try:
                    bal_val = repo.get_leave_balance(e["employee_id"])
                except Exception:
                    bal_val = 0.0
                st.write(f"- **{e['full_name']}** ({e['employee_id']}): **{bal_val:.2f}** annual leave days")

            reqs = _safe_records(repo, "leave_records", "leave_requests")
            for r in reqs:
                if str(r.get("status", "")).lower() == "pending":
                    emp = emp_map.get(r["employee_id"], {})
                    curr_bal = repo.get_leave_balance(r["employee_id"])
                    days_val = float(r.get("days_requested") or r.get("days") or 0)
                    projected = round(curr_bal - days_val, 2)
                    req_id = r.get("leave_id") or r.get("request_id")
                    st.markdown(f"**{req_id}** — {emp.get('full_name', r['employee_id'])} | {r['leave_type']} | {days_val} days ({r['start_date']} to {r['end_date']})")
                    if str(r.get("leave_type", "")).lower() == "annual" and projected < 0:
                        st.warning(f"Approving brings balance to {projected:.2f} days (tracked only; never deducted from pay).")
                    col_a, col_b = st.columns(2)
                    if col_a.button("Approve", key=f"l_app_{req_id}"):
                        repo.decide_leave_request(user["user_id"], req_id, "approved")
                        st.rerun()
                    if col_b.button("Decline", key=f"l_dec_{req_id}"):
                        repo.decide_leave_request(user["user_id"], req_id, "declined")
                        st.rerun()

        with tabs[3]:
            st.subheader("Rest Days (No Negative Balance)")
            for e in employees:
                try:
                    r_bal_val = repo.get_rest_day_balance(e["employee_id"])
                except Exception:
                    r_bal_val = 0
                st.write(f"- **{e['full_name']}** ({e['employee_id']}): **{r_bal_val}** rest days")

            r_reqs = _safe_records(repo, "rest_days", "rest_day_requests")
            for r in r_reqs:
                if str(r.get("status", "")).lower() == "pending":
                    emp = emp_map.get(r["employee_id"], {})
                    req_id = r.get("rest_id") or r.get("request_id")
                    days_val = r.get("days_taken") or r.get("days")
                    st.markdown(f"**{req_id}** — {emp.get('full_name', r['employee_id'])} | {days_val} days ({r.get('rest_date', r.get('start_date', ''))})")
                    col_a, col_b = st.columns(2)
                    if col_a.button("Approve Rest", key=f"r_app_{req_id}"):
                        try:
                            repo.decide_rest_day_request(user["user_id"], req_id, "approved")
                            st.rerun()
                        except Exception as exc:
                            st.error(str(exc))
                    if col_b.button("Decline Rest", key=f"r_dec_{req_id}"):
                        repo.decide_rest_day_request(user["user_id"], req_id, "declined")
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
                    basic = c1.number_input("Basic Salary", value=float(sel_emp.get("basic_salary_bwp") or sel_emp.get("basic_salary") or 0), step=50.0)
                    leave_pay = c1.number_input("Leave Days Pay", value=0.0, step=50.0)
                    other_earn = c1.number_input("Other Earning (Unlabelled Row)", value=0.0, step=50.0)
                    amt_km = c1.number_input("Amount Per Kilometre", value=0.0, step=50.0)
                    fuel_inc = c1.number_input("Fuel Incentives", value=0.0, step=50.0)
                    incentive = c1.number_input("Incentive", value=0.0, step=50.0)

                    trip_bal = c2.number_input("Trip Allowance Balance (Ded.)", value=0.0, step=50.0)
                    advance = c2.number_input("Advance (Ded.)", value=0.0, step=50.0)
                    paye = c2.number_input("Tax / PAYE (Ded.)", value=0.0, step=10.0)
                    food_all = c2.number_input("Food Allowance (Outside Payslip & PAYE)", value=float(sel_emp.get("food_allowance") or 600.0), step=50.0)
                    mob_all = c2.number_input("Mobile Allowance (Outside Payslip & PAYE)", value=float(sel_emp.get("mobile_allowance") or 150.0), step=50.0)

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
                    st.success(f"Saved {saved['payroll_id']}")

                pdf_bytes = generate_payslip_pdf(sel_emp, {**fields_dict, **live_totals}, month_str, pay_date_str)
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
                    repo.get_leave_balance(sel_emp["employee_id"]),
                    repo.get_rest_day_balance(sel_emp["employee_id"]),
                    food_all,
                    f"Payroll updated for {month_str}",
                )
                st.link_button("Send WhatsApp Summary", wa_url)

        with tabs[5]:
            st.subheader("First-Time Sheet Setup")
            if st.button("Initialize Tabs & Seed Sample Data"):
                msg = repo.initialize_and_seed()
                st.success(msg)

    # EMPLOYEE VIEW
    else:
        emp = repo.get_employee_by_user_id(user["user_id"])
        if not emp:
            employees = repo.list_employees(include_inactive=True)
            emp = next(
                (e for e in employees if str(e.get("mobile_number", "")).strip() == str(user.get("mobile_number", "")).strip()),
                None,
            )
        if not emp:
            st.error("Employee profile not linked. Sign in as Admin/Super Admin and enrol this employee first.")
            return

        t1, t2, t3 = st.tabs(["My Leave", "My Rest Days", "My Payslip"])

        with t1:
            try:
                bal = repo.get_leave_balance(emp["employee_id"])
            except Exception as exc:
                st.warning(f"Check employee start_date format (YYYY-MM-DD): {exc}")
                bal = 0.0
            st.metric("Annual Leave Balance", f"{bal:.2f} days")
            with st.form("emp_leave_form"):
                l_type = st.selectbox("Leave Type", ["annual", "sick"])
                s_date = st.text_input("Start Date (YYYY-MM-DD)", value="2026-12-15")
                e_date = st.text_input("End Date (YYYY-MM-DD)", value="2026-12-16")
                days = st.number_input("Days", min_value=0.5, step=0.5, value=1.0)
                att_url = st.text_input("Sick Note Link / Reference (Optional)")
                sub_l = st.form_submit_button("Request Leave")
            if sub_l:
                req_id = repo.submit_leave_request(user["user_id"], emp["employee_id"], l_type, s_date, e_date, days, att_url)
                st.success(f"Submitted {req_id}")

        with t2:
            try:
                r_bal = repo.get_rest_day_balance(emp["employee_id"])
            except Exception as exc:
                st.warning(f"Check employee start_date format (YYYY-MM-DD): {exc}")
                r_bal = 0
            st.metric("Rest Days Balance", f"{r_bal} days")
            with st.form("emp_rest_form"):
                rs_date = st.text_input("Start Date (YYYY-MM-DD)", value="2026-12-20")
                re_date = st.text_input("End Date (YYYY-MM-DD)", value="2026-12-20")
                r_days = st.number_input("Rest Days Requested", min_value=1, step=1, value=1)
                sub_r = st.form_submit_button("Request Rest Days")
            if sub_r:
                try:
                    req_id = repo.submit_rest_day_request(user["user_id"], emp["employee_id"], rs_date, re_date, int(r_days))
                    st.success(f"Submitted {req_id}")
                except Exception as exc:
                    st.error(str(exc))

        with t3:
            p_rows = [
                r for r in _safe_records(repo, "payroll", "payroll_items")
                if r.get("employee_id") == emp["employee_id"]
            ]
            if not p_rows:
                st.info("No payslip records available yet.")
            else:
                latest = p_rows[-1]
                period_label = latest.get("pay_period") or latest.get("month", "")
                st.write(f"**Month:** {period_label} | **Payslip Net Pay:** BWP {float(latest.get('payslip_net') or 0):,.2f}")
                food_val = float(latest.get("food_allowance_internal") or latest.get("food_allowance") or 0)
                mob_val = float(latest.get("mobile_allowance_internal") or latest.get("mobile_allowance") or 0)
                st.info(
                    f"Food Allowance (Paid separately — outside payslip & PAYE): BWP {food_val:,.2f} | "
                    f"Mobile Allowance: BWP {mob_val:,.2f}"
                )
                pdf_bytes = generate_payslip_pdf(emp, latest, period_label, "27th of Month")
                st.download_button(
                    "Download My Payslip PDF",
                    data=pdf_bytes,
                    file_name=f"my_payslip_{period_label}.pdf",
                    mime="application/pdf",
                )


if __name__ == "__main__":
    main()
