import urllib.parse


def build_whatsapp_summary_url(
    mobile_number: str,
    full_name: str,
    leave_balance: float,
    rest_day_balance: int,
    food_allowance: float,
    status_note: str = "",
) -> str:
    clean_phone = "".join(ch for ch in str(mobile_number) if ch.isdigit())
    lines = [
        f"Hi {full_name}, here is your BIREME HR update:",
        f"- Annual Leave Balance: {leave_balance:.2f} days",
        f"- Rest Days Balance: {rest_day_balance} days",
        f"- Food Allowance (paid outside payslip): BWP {food_allowance:,.2f}",
    ]
    if status_note:
        lines.append(f"- Note: {status_note}")
    text = urllib.parse.quote("\n".join(lines))
    return f"https://wa.me/{clean_phone}?text={text}"
