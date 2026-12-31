#!/usr/bin/env python3
"""Bấm lần lượt các lượt hpfn-bench trong LIST: lượt này xong mới bấm lượt sau.

    python bench/tu_dong.py xem         đọc GitHub rồi nói sẽ làm gì, không bấm
    python bench/tu_dong.py chay        như trên, và bấm lượt kế tiếp nếu đến lúc
    python bench/tu_dong.py canh        làm như chay, 5 phút một lần, cho tới khi chuỗi dừng hoặc xong. Workflow tu-dong dùng lệnh này

GitHub chỉ cho một job sống 6 giờ, nên sau 5 giờ canh tự gọi lại workflow tu-dong rồi thoát. Lịch cron của GitHub có khi nhiều giờ mới
gọi một lần, nên nó chỉ để dự phòng khi job canh chết giữa chừng.
    python bench/tu_dong.py selftest

Không lưu trạng thái ở đâu cả. Số lượt đã bấm = số lượt hpfn-bench do github-actions[bot] tạo, nên đừng xóa lượt nào khi chuỗi chưa
xong. Lượt người bấm tay không tính vào chuỗi, nhưng chuỗi vẫn đợi nó xong.

Lượt lỗi thì đi tiếp. Chuỗi dừng khi lượt cuối bị hủy, hoặc lỗi trong SOON phút đầu (lỗi chung, lượt sau cũng sẽ lỗi). Bấm tay
workflow tu-dong một lần nữa để bỏ qua lượt đó và đi tiếp. Muốn làm lại chính lượt đó thì dùng "Re-run all jobs" của nó.
"""
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta

REPO = os.environ.get("GITHUB_REPOSITORY", "PhucLeDS/nesting-lab")
BOT = "github-actions[bot]"
# The commit that each branch must still be at, so that all runs of a plan test the same code.
HEADS = {"engine-10": "7a07e0cc07815cfe120b0e0f7bb8e364d3c850fa", "dot8": "a99cd21650621ee27091f15cf23e66e554b1bca2"}
LOC8 = [("dot8", f"plan_loc8{x}_4cpu") for x in "abcd"]
LIST = [("engine-10", "plan_engine10_1000")] * 4 + [("engine-10", "plan_engine10_muc")] * 5 + LOC8[1:] + LOC8 * 2
SOON = 60
WATCH = timedelta(hours=5)


def when(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def decide(runs, presses, heads):
    """runs: all runs of hpfn-bench. presses: when tu-dong was started by hand. Returns the index in LIST to start, or None, and why."""
    ours = sorted((r for r in runs if r["actor"] == BOT and r["event"] == "workflow_dispatch"), key=lambda r: r["created_at"])
    k = len(ours)
    if not presses:
        return None, "Chuỗi chưa bắt đầu: chưa ai bấm tay workflow tu-dong."
    for i, (run, (branch, plan)) in enumerate(zip(ours, LIST), 1):
        # Runs of dot8 have the plan as their title, those of engine-10 do not.
        if run["head_branch"] != branch or run["title"] not in ("hpfn-bench", plan):
            return None, f"DỪNG: lượt {i} là {run['title']} ở nhánh {run['head_branch']}, danh sách ghi {plan}. Có lượt nào đã bị xóa không?"
    busy = [r["id"] for r in runs if r["status"] != "completed"]
    if busy:
        return None, f"Đợi: còn lượt chưa xong {busy}. Đã bấm {k}/{len(LIST)}."
    if k >= len(LIST):
        return None, f"XONG cả {len(LIST)} lượt. Có thể tắt workflow tu-dong."
    if ours and max(presses) <= when(ours[-1]["updated_at"]):
        last, name = ours[-1], f"lượt {k} ({LIST[k - 1][1]}, {ours[-1]['id']})"
        if last["conclusion"] == "cancelled":
            return None, f"DỪNG: {name} bị hủy. Bấm tay workflow tu-dong để đi tiếp."
        took = when(last["updated_at"]) - when(last["run_started_at"])
        if last["conclusion"] != "success" and took < timedelta(minutes=SOON):
            return None, f"DỪNG: {name} lỗi sau {took.seconds // 60} phút. Xem lỗi, rồi bấm tay workflow tu-dong để đi tiếp."
    branch, plan = LIST[k]
    if not heads[branch].startswith(HEADS[branch]):
        return None, f"DỪNG: nhánh {branch} đang ở {heads[branch][:7]}, chuỗi này dành cho {HEADS[branch][:7]}."
    return k, f"Bấm lượt {k + 1}/{len(LIST)}: {plan} trên nhánh {branch}."


def api(path, *more):
    out = subprocess.run(["gh", "api", f"repos/{REPO}/{path}", *more], check=True, stdout=subprocess.PIPE, text=True, encoding="utf-8", timeout=120).stdout
    return [json.loads(x) for x in out.splitlines()]


def listed(workflow, only=""):
    """All runs of a workflow. An answer that is not complete stops the script, as the number of runs says which one is next."""
    keys = "id,event,status,conclusion,head_branch,created_at,run_started_at,updated_at,title:.display_title,actor:.actor.login"
    pages = api(f"actions/workflows/{workflow}/runs?per_page=100{only}", "--paginate", "--jq", "{n:.total_count,runs:[.workflow_runs[]|{%s}]}" % keys)
    runs = {r["id"]: r for p in pages for r in p["runs"]}
    if len(runs) != pages[0]["n"]:
        raise RuntimeError(f"{workflow}: GitHub báo {pages[0]['n']} lượt nhưng chỉ đưa {len(runs)}")
    return list(runs.values())


def step(press):
    """One look at GitHub. Starts the next run if press is set and it is time. Returns what it did or would do."""
    runs = listed("hpfn-bench.yml")
    presses = listed("tu-dong.yml", "&event=workflow_dispatch")
    # The list may not have the press that this very run comes from.
    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        presses += api(f"actions/runs/{os.environ['GITHUB_RUN_ID']}", "--jq", "{run_started_at,actor:.actor.login}")
    # The time of a press is not that of its job, which may have waited for hours. The bot also starts tu-dong, see `watch`.
    presses = [when(r["run_started_at"]) for r in presses if r["actor"] != BOT]
    k, why = decide(runs, presses, {b: api(f"git/ref/heads/{b}", "--jq", "{sha:.object.sha}")[0]["sha"] for b in HEADS})
    if k is None or not press:
        return why
    branch, plan = LIST[k]
    api("actions/workflows/hpfn-bench.yml/dispatches", "--silent", "-f", f"ref={branch}", "-f", f"inputs[plan]={plan}",
        "-f", "inputs[ref_commit]=hpfn-orig", "-f", "inputs[codes]=all")
    # The next look must see this run, or it would start it once more.
    known = {r["id"] for r in runs}
    for _ in range(30):
        time.sleep(10)
        new = [r["id"] for r in listed("hpfn-bench.yml") if r["id"] not in known and r["actor"] == BOT]
        if new:
            return f"{why} Đã có lượt {new[0]}: https://github.com/{REPO}/actions/runs/{new[0]}"
    raise RuntimeError("Đã bấm nhưng sau 5 phút chưa thấy lượt mới")


def watch():
    """Steps until the list stops or ends. An error of GitHub does not end the watch: the next look starts from what is there."""
    end, said, bad = time.monotonic() + WATCH.total_seconds(), None, False
    while time.monotonic() < end:
        try:
            if api("actions/workflows/tu-dong.yml", "--jq", "{state}")[0]["state"] != "active":
                return print("TẠM DỪNG: workflow tu-dong đang tắt. Bật lại rồi bấm Run workflow để đi tiếp.")
            text, bad = step(True), False
        except Exception as e:
            text, bad = f"LỖI, 5 phút nữa thử lại: {e}", True
        if text != said:
            print(f"{datetime.now():%d/%m %H:%M} UTC  {text}\n", flush=True)
        said = text
        if not bad and not text.startswith(("Đợi", "Bấm")):
            return
        time.sleep(300)
    for left in range(9, -1, -1):
        try:
            api("actions/workflows/tu-dong.yml/dispatches", "--silent", "-f", "ref=main")
            break
        except Exception:
            if not left:
                raise
            time.sleep(60)
    print("Hết giờ của job này, đã gọi job canh kế tiếp.")
    sys.exit(bad)


def selftest():
    start = datetime.fromisoformat("2027-01-01T00:00:00+00:00")
    heads = {b: (s + "0" * 40)[:40] for b, s in HEADS.items()}
    text = lambda t: t.isoformat().replace("+00:00", "Z")

    def run(i, conclusion="success", minutes=900, actor=BOT, branch=None, status="completed"):
        t = start + timedelta(days=i)
        return {"id": i, "actor": actor, "event": "workflow_dispatch", "status": status, "conclusion": conclusion, "created_at": text(t),
                "run_started_at": text(t), "updated_at": text(t + timedelta(minutes=minutes)), "head_branch": branch or LIST[i][0],
                "title": LIST[i][1] if "loc8" in LIST[i][1] else "hpfn-bench"}

    def want(k, word, runs, presses=(start - timedelta(hours=1),), heads=heads):
        got = decide(runs, list(presses), heads)
        assert got[0] == k and word in got[1], (k, word, got)

    count = [p for _, p in LIST]
    assert len(LIST) == 20 and count[:9] == ["plan_engine10_1000"] * 4 + ["plan_engine10_muc"] * 5
    assert "".join(p[9] for p in count[9:]) == "bcd" + "abcd" * 2 and all((b == "dot8") == ("loc8" in p) for b, p in LIST)
    done = [run(i) for i in range(len(LIST))]
    want(None, "chưa bắt đầu", [], presses=())
    for k in range(len(LIST)):
        want(k, f"{k + 1}/20: {LIST[k][1]} ", done[:k])
        want(k, "Bấm lượt", done[:k][::-1])
        want(None, "Đợi", done[:k] + [run(k, None, status="in_progress")])
        want(None, "Đợi", done[:k] + [run(k, None, actor="someone", status="queued")])
    want(None, "XONG", done)
    for status in ("queued", "in_progress", "waiting", "pending", "requested"):
        want(None, "Đợi", [run(0, None, status=status)])
    # Runs that a person started do not count, whatever became of them.
    want(0, "1/20", [run(0, "cancelled", actor="someone", branch="dot3")])
    want(1, "2/20", [done[0], run(1, "failure", 5, actor="someone", branch="dot3")])
    # A run that failed late goes on, a cancelled or early one stops, and a press after it goes on.
    want(1, "2/20", [run(0, "failure")])
    want(1, "2/20", [run(0, "failure", SOON)])
    want(1, "2/20", [run(0, "success", 5)])
    for bad in (run(0, "cancelled"), run(0, "failure", SOON - 1), run(0, "startup_failure", 0)):
        want(None, "DỪNG", [bad])
        want(None, "DỪNG", [bad], presses=[start + timedelta(minutes=0)])
        want(1, "2/20", [bad], presses=[start, start + timedelta(hours=20)])
    want(2, "3/20", [run(0, "cancelled"), run(1)])
    # A deleted run or a branch that moved.
    want(None, "bị xóa", done[:3] + done[4:12])
    want(None, "bị xóa", done[:10] + done[11:13])
    want(None, "nhánh dot8 đang ở fffffff", done[:9], heads={**heads, "dot8": "f" * 40})
    want(8, "9/20", done[:8], heads={**heads, "dot8": "f" * 40})
    print("tu_dong: OK")


if __name__ == "__main__":
    what = sys.argv[1] if len(sys.argv) == 2 else ""
    if what not in ("xem", "chay", "canh", "selftest"):
        sys.exit(__doc__)
    if what in ("xem", "chay"):
        print(step(what == "chay"))
    else:
        watch() if what == "canh" else selftest()
