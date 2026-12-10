import pandas as pd
import streamlit as st
from db.sheets_repo import BiremeSheetsRepo
from core.pdf_payslip import generate_payslip_pdf
from core.whatsapp import build_whatsapp_summary_url

st.set_page_config(page_title="BIREME HR", layout="wide")


@st.cache_resource
def get_repo() -> BiremeSheetsRepo:
    return BiremeSheetsRepo()


def main():
    st.title("BIREME HR")

    try:
        repo = get_repo()
    except Exception as exc:
        st.error(f"Configuration error: {exc}")
        st.stop()

    if "user" not in st.session_state:
        st.session_state.user = None

    # Login Screen
    if st.session_state.user is None:
        st.subheader("Sign In")
        with st.form("login_form"):
            mobile = st.text_input("Mobile Number (Username)", placeholder="26771000001")
            password = st.text_input("Password", type="password")
            submitted = st.form_submit_button("Login")
        if submitted:
            try:
                user = repo.authenticate(mobile, password)
                st.session_state.user = user
                st.rerun()
            except Exception as exc:
                st.error(str(exc))
            
                
        if st.button("Initialize & Seed Database (Run Once)"):
            repo.initialize_and_seed()
            st.success("Database initialized and seeded! Log in now.")
        return    
        

    user = st.session_state.user
    role = user["role"]

    # Force password change on first login or after reset
    if str(user.get("must_change_password", "")).upper() == "TRUE":
        st.warning("You must set a new password before continuing.")
        with st.form("change_pw_form"):
            new_pw = st.text_input("New Password", type="password")
            confirm_pw = st.text_input("Confirm New Password", type="password")
            save_pw = st.form_submit_button("Save Password")
        if save_pw:
            if len(new_pw) < 6 or new_pw != confirm_pw:
                st.error("Passwords must match and be at least 6 characters.")
            else:
                repo.set_new_password(user["user_id"], new_pw)
                st.session_state.user["must_change_password"] = "FALSE"
                st.success("Password updated.")
                st.rerun()
        return

    # Sidebar header & logout
    st.sidebar.write(f"**User:** {user['mobile_number']}")
    st.sidebar.write(f"**Role:** {role}")
    if st.sidebar.button("Logout"):
        st.session_state.user = None
        st.rerun()

    # ADMIN / SUPER ADMIN VIEW
    if role in ("super_admin", "admin"):
        tabs = st.tabs([
            "Dashboard", "Employees", "Leave", "Rest Days", "Payroll & Payslips", "Setup / Seed"
        ])

        employees = repo.list_employees(include_inactive=False)
        emp_map = {e["employee_id"]: e for e in employees}

        with tabs[0]:
            st.subheader("Overview")
            leave_reqs = repo._ws("leave_requests").get_all_records()
            rest_reqs = repo._ws("rest_day_requests").get_all_records()
            payroll_rows = repo._ws("payroll_items").get_all_records()

            c1, c2, c3, c4 = st.columns(4)
            c1.metric("Active Employees", len(employees))
            c2.metric("Pending Leave", sum(1 for r in leave_reqs if r.get("status") == "pending"))
            c3.metric("Pending Rest Days", sum(1 for r in rest_reqs if r.get("status") == "pending"))
            c4.metric("Payroll Net Total (BWP)", f"{sum(float(r.get('payslip_net') or 0) for r in payroll_rows):,.2f}")

        with tabs[1]:
            st.subheader("Employees & Bank Details")
            if employees:
                st.dataframe(pd.DataFrame(employees), use_container_width=True)

            st.markdown("#### Enrol Employee / User")
            with st.form("enroll_form"):
                full_name = st.text_input("Full Name")
                mobile_num = st.text_input("Mobile Number (Unique)")
                occupation = st.text_input("Occupation", value="Heavy Duty Driver")
                start_date = st.text_input("Start Date (YYYY-MM-DD)", value="2026-12-01")
                new_role = st.selectbox("Role", ["employee", "admin"])
                basic_sal = st.number_input("Basic Salary (BWP)", min_value=0.0, step=100.0, value=4000.0)
                food_all = st.number_input("Food Allowance (BWP)", min_value=0.0, step=50.0, value=600.0)
                mob_all = st.number_input("Mobile Allowance (BWP)", min_value=0.0, step=50.0, value=150.0)
                bank_name = st.text_input("Bank Name", value="FNB")
                branch_code = st.text_input("Branch Code", value="288267")
                acct_num = st.text_input("Bank Account Number")
                create_btn = st.form_submit_button("Create Account")

            if create_btn:
                try:
                    res = repo.create_employee(
                        user["user_id"], mobile_num, new_role,
                        {
                            "full_name": full_name, "occupation": occupation, "start_date": start_date,
                            "basic_salary": basic_sal, "food_allowance": food_all, "mobile_allowance": mob_all,
                            "bank_name": bank_name, "branch_code": branch_code, "bank_account_number": acct_num,
                        },
                    )
                    st.success(f"Created {res['employee_id']}. One-time temp code: `{res['temp_code']}`")
                except Exception as exc:
                    st.error(str(exc))

            st.markdown("#### Reset User Password")
            all_users = repo._ws("users").get_all_records()
            user_choices = {f"{u['mobile_number']} ({u['role']})": u["user_id"] for u in all_users}
            if user_choices:
                selected_u_label = st.selectbox("Select User", list(user_choices.keys()))
                if st.button("Generate One-Time Reset Code"):
                    code = repo.reset_user_password(user["user_id"], user_choices[selected_u_label])
                    st.warning(f"Share this one-time code once: `{code}`")

        with tabs[2]:
            st.subheader("Leave Management")
            for e in employees:
                st.write(f"- **{e['full_name']}** ({e['employee_id']}): **{repo.get_leave_balance(e['employee_id']):.2f}** annual leave days")

            reqs = repo._ws("leave_requests").get_all_records()
            for r in reqs:
                if r.get("status") == "pending":
                    emp = emp_map.get(r["employee_id"], {})
                    curr_bal = repo.get_leave_balance(r["employee_id"])
                    projected = round(curr_bal - float(r.get("days") or 0), 2)
                    st.markdown(f"**{r['request_id']}** — {emp.get('full_name', r['employee_id'])} | {r['leave_type']} | {r['days']} days ({r['start_date']} to {r['end_date']})")
                    if r.get("leave_type") == "annual" and projected < 0:
                        st.warning(f"Approving brings balance to {projected:.2f} days (tracked only; never deducted from pay).")
                    col_a, col_b = st.columns(2)
                    if col_a.button("Approve", key=f"l_app_{r['request_id']}"):
                        repo.decide_leave_request(user["user_id"], r["request_id"], "approved")
                        st.rerun()
                    if col_b.button("Decline", key=f"l_dec_{r['request_id']}"):
                        repo.decide_leave_request(user["user_id"], r["request_id"], "declined")
                        st.rerun()

        with tabs[3]:
            st.subheader("Rest Days (No Negative Balance)")
            for e in employees:
                st.write(f"- **{e['full_name']}** ({e['employee_id']}): **{repo.get_rest_day_balance(e['employee_id'])}** rest days")

            r_reqs = repo._ws("rest_day_requests").get_all_records()
            for r in r_reqs:
                if r.get("status") == "pending":
                    emp = emp_map.get(r["employee_id"], {})
                    st.markdown(f"**{r['request_id']}** — {emp.get('full_name', r['employee_id'])} | {r['days']} days ({r['start_date']} to {r['end_date']})")
                    col_a, col_b = st.columns(2)
                    if col_a.button("Approve Rest", key=f"r_app_{r['request_id']}"):
                        try:
                            repo.decide_rest_day_request(user["user_id"], r["request_id"], "approved")
                            st.rerun()
                        except Exception as exc:
                            st.error(str(exc))
                    if col_b.button("Decline Rest", key=f"r_dec_{r['request_id']}"):
                        repo.decide_rest_day_request(user["user_id"], r["request_id"], "declined")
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
                    basic = c1.number_input("Basic Salary", value=float(sel_emp.get("basic_salary") or 0), step=50.0)
                    leave_pay = c1.number_input("Leave Days Pay", value=0.0, step=50.0)
                    other_earn = c1.number_input("Other Earning (Unlabelled Row)", value=0.0, step=50.0)
                    amt_km = c1.number_input("Amount Per Kilometre", value=0.0, step=50.0)
                    fuel_inc = c1.number_input("Fuel Incentives", value=0.0, step=50.0)
                    incentive = c1.number_input("Incentive", value=0.0, step=50.0)

                    trip_bal = c2.number_input("Trip Allowance Balance (Ded.)", value=0.0, step=50.0)
                    advance = c2.number_input("Advance (Ded.)", value=0.0, step=50.0)
                    paye = c2.number_input("Tax / PAYE (Ded.)", value=0.0, step=10.0)
                    food_all = c2.number_input("Food Allowance (Outside Payslip & PAYE)", value=float(sel_emp.get("food_allowance") or 0), step=50.0)
                    mob_all = c2.number_input("Mobile Allowance (Outside Payslip & PAYE)", value=float(sel_emp.get("mobile_allowance") or 0), step=50.0)

                    save_pay = st.form_submit_button("Save Payroll")

                fields_dict = {
                    "basic_salary": basic, "leave_days_pay": leave_pay, "other_earning": other_earn,
                    "amount_per_km": amt_km, "fuel_incentives": fuel_inc, "incentive": incentive,
                    "trip_allowance_bal": trip_bal, "advance": advance, "paye": paye,
                    "food_allowance": food_all, "mobile_allowance": mob_all,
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

                emp_user = next((u for u in repo._ws("users").get_all_records() if u["user_id"] == sel_emp["user_id"]), {})
                wa_url = build_whatsapp_summary_url(
                    emp_user.get("mobile_number", ""),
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
            st.error("Employee profile not linked.")
            return

        t1, t2, t3 = st.tabs(["My Leave", "My Rest Days", "My Payslip"])

        with t1:
            bal = repo.get_leave_balance(emp["employee_id"])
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
            r_bal = repo.get_rest_day_balance(emp["employee_id"])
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
            p_rows = [r for r in repo._ws("payroll_items").get_all_records() if r["employee_id"] == emp["employee_id"]]
            if not p_rows:
                st.info("No payslip records available yet.")
            else:
                latest = p_rows[-1]
                st.write(f"**Month:** {latest['month']} | **Payslip Net Pay:** BWP {float(latest['payslip_net']):,.2f}")
                st.info(
                    f"Food Allowance (Paid separately — outside payslip & PAYE): BWP {float(latest.get('food_allowance') or 0):,.2f} | "
                    f"Mobile Allowance: BWP {float(latest.get('mobile_allowance') or 0):,.2f}"
                )
                pdf_bytes = generate_payslip_pdf(emp, latest, latest["month"], "27th of Month")
                st.download_button(
                    "Download My Payslip PDF",
                    data=pdf_bytes,
                    file_name=f"my_payslip_{latest['month']}.pdf",
                    mime="application/pdf",
                )


if __name__ == "__main__":
    main()
