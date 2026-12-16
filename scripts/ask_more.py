"""Ask extra discovery questions for an order (logged to conversations/<order>.jsonl).
Usage: uv run python scripts/ask_more.py <order_id> 'persona|qid|question' ..."""
import asyncio, json, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from harness import discovery, events, store
from harness.world import WorldClient, WorldError


async def main(oid, items):
    o = store.get_order(oid)
    w = o["world"]
    asked = discovery.already_asked(oid)
    log = discovery._log_path(oid)
    async with WorldClient(w["mcp_url"], w["factory_token"], label=f"{oid}:factory") as c:
        for it in items:
            pid, qid, q = it.split("|", 2)
            if qid in asked:
                continue
            try:
                ans, err = discovery._answer_text(await c.call("ask_person", {"persona_id": pid, "question": q}, deadline_s=60)), None
            except WorldError as e:
                ans, err = None, e.message[:300]
            rec = {"question_id": qid, "persona_id": pid, "persona": pid, "question": q, "answer": ans, "error": err, "ts": time.time()}
            with log.open("a") as f:
                f.write(json.dumps(rec) + "\n")
            events.log("ask_person", order_id=oid, question_id=qid, persona=pid, ok=err is None)
            print(f"[{pid}] {q}\n  -> {ans or err}\n")

asyncio.run(main(sys.argv[1], sys.argv[2:]))
