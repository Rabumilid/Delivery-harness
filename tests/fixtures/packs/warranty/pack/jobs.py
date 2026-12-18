def daily_summary(view):
    rows = view.history
    n_status = lambda s: sum(1 for r in rows if r["status"] == s)  # noqa: E731
    vouchers = sum(r["money"].get("voucher", 0) for r in rows)
    body = view.render("daily_summary", date=view.period, n=len(rows), approved=n_status("approved"),
                       declined=n_status("declined"), to_person=n_status("with_agent"), vouchers=vouchers)
    return {"effects": [{"effect": "post_summary", "args": {"body": body}}],
            "summary": f"daily summary {view.period}: {len(rows)} claims"}


jobs = {"daily_summary": daily_summary}
