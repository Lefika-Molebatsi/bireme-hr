import io
from reportlab.lib.pagesizes import A4
from reportlab.lib import colors
from reportlab.pdfgen import canvas


def generate_payslip_pdf(emp: dict, payroll: dict, month_label: str, payment_date_label: str) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    width, height = A4

    # Header
    c.setFont("Helvetica-Bold", 14)
    c.drawString(40, height - 50, "BIREME LOGISTICS")
    c.setFont("Helvetica-Bold", 12)
    c.drawRightString(width - 40, height - 50, "SALARY SLIP")
    c.setFont("Helvetica", 10)
    c.drawRightString(width - 40, height - 66, month_label)
    c.setFont("Helvetica-Bold", 9)
    c.setFillColor(colors.HexColor("#7F1D1D"))
    c.drawRightString(width - 40, height - 80, "CONFIDENTIAL")
    c.setFillColor(colors.black)

    # Employee & Company Block
    y = height - 110
    c.setFont("Helvetica", 9)
    c.drawString(40, y, f"Name: {emp.get('full_name', '')}")
    c.drawString(310, y, "Company Name: BIREME LOGISTICS (PTY) LTD")
    y -= 15
    c.drawString(40, y, f"Employee ID: {emp.get('employee_id', '')}")
    c.drawString(310, y, "Trade Name:")
    y -= 15
    c.drawString(40, y, f"Occupation: {emp.get('occupation', '')}")

    # Table Header
    y -= 30
    c.setFillColor(colors.HexColor("#E5E7EB"))
    c.rect(40, y - 4, width - 80, 18, fill=1, stroke=1)
    c.setFillColor(colors.black)
    c.setFont("Helvetica-Bold", 9)
    c.drawString(46, y + 1, "Description")
    c.drawRightString(360, y + 1, "Earnings (BWP)")
    c.drawRightString(width - 46, y + 1, "Deductions (BWP)")

    # Rows (food_allowance and mobile_allowance intentionally excluded)
    rows = [
        ("Basic Salary", float(payroll.get("basic_salary", 0)), None),
        ("Leave Days", float(payroll.get("leave_days_pay", 0)), None),
        ("", float(payroll.get("other_earning", 0)) if float(payroll.get("other_earning", 0)) else None, None),
        ("Amount Per Kilometre", float(payroll.get("amount_per_km", 0)), None),
        ("Fuel Incentives", float(payroll.get("fuel_incentives", 0)), None),
        ("INCENTIVE", float(payroll.get("incentive", 0)), None),
        ("Trip Allowance Balance", None, float(payroll.get("trip_allowance_bal", 0))),
        ("Advance", None, float(payroll.get("advance", 0))),
        ("Tax (PAYE)", None, float(payroll.get("paye", 0))),
    ]

    c.setFont("Helvetica", 9)
    for label, earn, ded in rows:
        y -= 18
        c.rect(40, y - 4, width - 80, 18, fill=0, stroke=1)
        c.drawString(46, y + 1, label)
        if earn is not None:
            c.drawRightString(360, y + 1, f"{earn:,.2f}")
        if ded is not None:
            c.drawRightString(width - 46, y + 1, f"{ded:,.2f}")

    # Totals
    gross = float(payroll.get("payslip_gross", 0))
    deductions = float(payroll.get("total_deductions", 0))
    net_pay = float(payroll.get("payslip_net", 0))

    y -= 18
    c.setFont("Helvetica-Bold", 9)
    c.rect(40, y - 4, width - 80, 18, fill=0, stroke=1)
    c.drawString(46, y + 1, "Total")
    c.drawRightString(360, y + 1, f"{gross:,.2f}")
    c.drawRightString(width - 46, y + 1, f"{deductions:,.2f}")

    # Footer & Net Pay
    y -= 35
    c.setFont("Helvetica", 9)
    c.drawString(40, y, f"Payment Date: {payment_date_label}")
    c.setFont("Helvetica-Bold", 11)
    c.drawRightString(width - 40, y, f"NET PAY: BWP {net_pay:,.2f}")

    y -= 20
    c.setFont("Helvetica", 9)
    c.drawString(40, y, f"Bank Name: {emp.get('bank_name', '')}")
    y -= 15
    c.drawString(40, y, f"Branch Name: {emp.get('branch_code', '')}")
    y -= 15
    c.drawString(40, y, f"Bank Account #: {emp.get('bank_account_number', '')}")

    c.showPage()
    c.save()
    return buf.getvalue()
