import json
import os
import subprocess
import sys


def test_schedule_jobs_no_money(tmp_path):
    env = dict(os.environ, HARNESS_DB=str(tmp_path / "h.db"), HARNESS_EVENTS=str(tmp_path / "e.jsonl"),
               HARNESS_NOTES_DIR=str(tmp_path / "notes"))
    code = ("import json; from app.execute import handle_schedule as h; "
            "print(json.dumps([h('p','schedule.daily_summary',{}), h('p','schedule.nope',{})]))")
    out = json.loads(subprocess.run([sys.executable, "-c", code], env=env, capture_output=True,
                                    text=True, check=True).stdout.strip().splitlines()[-1])
    assert out[0]["status"] == "handled" and out[0]["summary"].startswith("daily summary")
    assert out[1]["status"] == "handled" and "no money moved" in out[1]["summary"]
