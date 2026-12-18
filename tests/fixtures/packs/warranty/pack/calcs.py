from harness.kernel.calcs import CalcRegistry

calcs = CalcRegistry()


@calcs.register("voucher")
def voucher(c):
    est = c.path("device.repair_estimate_cents")
    left = c.path("device.coverage_left_cents")
    amt = min(est * c.param("voucher_pct") // 100, left)
    return {"lines": [{"line": c.path("device.device_id"), "amount": amt, "name": c.path("device.model")}],
            "total": amt, "cite": ["W4", "W6"] if amt == left else ["W4"]}
