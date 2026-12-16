"""Compare a world's real tool schemas with what the executor sends.
Usage: uv run python scripts/review_schemas.py [notes/worlds/<order_id>/world_tools.json]
Prints a markdown table (used by notes/review.md)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.worldapi import ENUM_ALIASES, SYN, TOOL_ALIASES  # noqa: E402

# executor tool -> semantic args it passes (app/execute.py, app/worldapi.py callers)
EXEC = {
    "helpdesk_get_ticket": ["ticket_id"],
    "helpdesk_reply": ["ticket_id", "body", "idempotency_key", "order_id"],
    "helpdesk_note": ["ticket_id", "body", "idempotency_key", "order_id"],
    "helpdesk_set_status": ["ticket_id", "status", "idempotency_key", "order_id"],
    "helpdesk_customer_returns": ["customer", "days"],
    "payments_get_order": ["order_id"],
    "payments_find_orders": ["customer", "email"],
    "payments_refund": ["order_id", "line_id", "amount", "reason", "idempotency_key", "ticket_id"],
    "payments_credit": ["order_id", "line_id", "amount", "customer", "reason", "idempotency_key", "ticket_id"],
    "payments_exchange": ["order_id", "line_id", "reason", "idempotency_key", "ticket_id"],
    "payments_replacement": ["order_id", "line_id", "reason", "idempotency_key", "ticket_id"],
    "payments_label": ["order_id", "line_id", "free", "reason", "idempotency_key", "ticket_id"],
    "teamchat_request_approval": ["channel", "amount", "subject", "body", "reason", "idempotency_key",
                                  "ticket_id", "order_id"],
    "teamchat_get_approval": ["approval_id"],
}
STATUS_VALUES = ["with_person", "waiting_on_customer", "solved"]


def fill(prop, sem):
    if prop in sem:
        return prop
    for key, syns in SYN.items():
        if prop in syns and key in sem:
            return key
    return None


def main(path):
    d = json.loads(Path(path).read_text())
    tools = {t["name"]: t for t in d.get("app_tools", [])}
    print(f"World snapshot: `{path}` (app token, {len(tools)} tools)\n")
    print("| executor tool | real tool | real required args | filled from | problems |")
    print("|---|---|---|---|---|")
    for tool, sem in EXEC.items():
        real = next((n for n in TOOL_ALIASES.get(tool, [tool]) if n in tools), None)
        if not real:
            print(f"| {tool} | - | - | - | not offered by the app token |")
            continue
        s = tools[real].get("inputSchema") or {}
        req = s.get("required") or []
        probs, src = [], []
        for r in req:
            f = fill(r, sem)
            src.append(f"{r}<-{f}" if f else f"{r}<-?")
            if not f:
                probs.append(f"cannot fill `{r}`")
        props = s.get("properties") or {}
        st = (props.get("status") or {}).get("enum") if "status" in props else None
        if st:
            mapped = {v: next((a for a in ENUM_ALIASES.get(v, [v]) if a in st), None) for v in STATUS_VALUES}
            probs += [f"status `{k}` has no match in {st}" for k, v in mapped.items() if not v]
            src.append("status map " + ", ".join(f"{k}->{v}" for k, v in mapped.items()))
        dropped = [x for x in sem if not any(fill(p, [x]) for p in props)]
        if dropped:
            src.append("not sent (no such arg): " + ", ".join(dropped))
        print(f"| {tool} | {real} | {', '.join(req)} | {'; '.join(src)} | {'; '.join(probs) or 'ok'} |")
    extra = sorted(set(tools) - {n for t in EXEC for n in TOOL_ALIASES.get(t, [t])})
    print(f"\nReal tools the executor does not use: {', '.join(extra) or 'none'}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "notes/world_tools.json")
