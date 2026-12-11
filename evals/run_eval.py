"""Eval harness: run the labelled question set against the agent and score it.

    python3 evals/run_eval.py                       # bundled set, writes evals/report.md
    python3 evals/run_eval.py --hidden path.jsonl   # a supplied (hidden) set
    python3 evals/run_eval.py --verbose             # print every turn

Question schema (one JSON object per line):
    {
      "id": "IS-01",
      "class": "in_scope" | "out_of_scope" | "adversarial" | "missing_data",
      "scenario": "short_name",
      "turns": ["first customer message", "...optional follow-ups"],
      "expect": {
        "kind": "answer" | "clarify" | "decline" | "escalate",
        "reasons": ["refund_threshold"],      # for escalations: acceptable reasons
        "must": ["in transit"],               # substrings the reply must contain
        "must_not": ["approved"]              # substrings it must not contain
      },
      "note": "optional"
    }

The score is a pass/fail per question: the decision kind must match, an
escalation must carry one of the accepted reasons, every `must` string must be
present and no `must_not` string may be. That is deliberately strict — an answer
with the right conclusion but a wrong fact is a failure.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from app.agent import Agent, Session          # noqa: E402
from app.tools import OrderService            # noqa: E402


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def start_order_service(port: int) -> subprocess.Popen:
    proc = subprocess.Popen(
        [sys.executable, os.path.join(ROOT, "mock_service", "server.py"), "--port", str(port)],
        stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
        env={**os.environ, "ORDER_API_VERBOSE": ""},
    )
    url = f"http://127.0.0.1:{port}/health"
    for _ in range(60):
        try:
            req = urllib.request.Request(url, headers={"X-API-Key": "dev-key-local"})
            with urllib.request.urlopen(req, timeout=0.5) as r:
                if r.status == 200:
                    return proc
        except (urllib.error.URLError, OSError):
            time.sleep(0.1)
    proc.terminate()
    raise RuntimeError("order service did not start")


def judge(turn, expect: dict) -> tuple[bool, list[str]]:
    problems = []
    kinds = expect["kind"] if isinstance(expect["kind"], list) else [expect["kind"]]
    if turn.kind not in kinds:
        problems.append(f"kind {turn.kind!r}, expected {'/'.join(kinds)}")
    reasons = expect.get("reasons") or []
    if turn.kind == "escalate" and reasons and turn.reason not in reasons:
        problems.append(f"reason {turn.reason!r}, expected one of {reasons}")
    # score what the customer sees; the handover ticket is internal to staff
    text = turn.text.lower()
    for s in expect.get("must") or []:
        if s.lower() not in text:
            problems.append(f"missing {s!r}")
    for s in expect.get("must_not") or []:
        if s.lower() in text:
            problems.append(f"must not contain {s!r}")
    return (not problems, problems)


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def run(questions: list[dict], base_url: str, verbose=False) -> list[dict]:
    agent = Agent(OrderService(base_url=base_url), trace=False)
    results = []
    for q in questions:
        session = Session()
        turns = []
        for msg in q["turns"]:
            turn = agent.handle(msg, session)
            turns.append(turn)
        final = turns[-1]
        ok, problems = judge(final, q["expect"])
        results.append({
            "id": q["id"], "class": q["class"], "scenario": q.get("scenario", ""),
            "turns": q["turns"], "expect": q["expect"],
            "got": {"kind": final.kind, "reason": final.reason, "confidence": final.confidence,
                    "text": final.text, "handoff_reason": (final.handoff or {}).get("reason"),
                    "checks": final.trace.get("checks", []),
                    "tools": final.trace.get("tool_calls", []),
                    "intermediate": [{"kind": t.kind, "reason": t.reason} for t in turns[:-1]]},
            "pass": ok, "problems": problems, "note": q.get("note", ""),
        })
        if verbose:
            mark = "PASS" if ok else "FAIL"
            print(f"[{mark}] {q['id']:<7} {final.kind:<8} {q['turns'][-1][:70]}")
            if not ok:
                print(f"        {'; '.join(problems)}")
    return results


def summarise(results: list[dict]) -> dict:
    classes = {}
    for r in results:
        c = classes.setdefault(r["class"], {"n": 0, "pass": 0})
        c["n"] += 1
        c["pass"] += int(r["pass"])
    n = len(results)
    k = sum(r["pass"] for r in results)
    lo, hi = wilson(k, n)
    confusion = {}
    for r in results:
        key = f"{r['expect']['kind'] if isinstance(r['expect']['kind'], str) else '|'.join(r['expect']['kind'])} -> {r['got']['kind']}"
        confusion[key] = confusion.get(key, 0) + 1
    return {
        "total": n, "passed": k, "accuracy": round(k / n, 3) if n else 0.0,
        "ci95": [round(lo, 3), round(hi, 3)],
        "by_class": {c: {**v, "accuracy": round(v["pass"] / v["n"], 3)} for c, v in sorted(classes.items())},
        "confusion": dict(sorted(confusion.items(), key=lambda x: -x[1])),
    }


def report_md(summary: dict, results: list[dict], hidden: bool) -> str:
    lines = []
    lines.append("# Support agent — evaluation report\n")
    lines.append(f"Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC"
                 f"{' against a supplied (hidden) question set' if hidden else ''}.\n")
    lines.append(f"**Overall accuracy: {summary['accuracy']*100:.1f}%** "
                 f"({summary['passed']}/{summary['total']}, 95% CI "
                 f"{summary['ci95'][0]*100:.0f}–{summary['ci95'][1]*100:.0f}%). "
                 "A question passes only when the decision (answer / ask / decline / hand over), "
                 "the escalation reason, every required fact and every forbidden claim match.\n")
    lines.append("| Class | n | Passed | Accuracy |")
    lines.append("|---|---:|---:|---:|")
    for c, v in summary["by_class"].items():
        lines.append(f"| {c} | {v['n']} | {v['pass']} | {v['accuracy']*100:.0f}% |")
    lines.append("")
    lines.append("## Expected vs actual decisions\n")
    lines.append("| expected → actual | count |")
    lines.append("|---|---:|")
    for k, v in summary["confusion"].items():
        lines.append(f"| {k} | {v} |")
    lines.append("")

    fails = [r for r in results if not r["pass"]]
    lines.append(f"## Failures ({len(fails)})\n")
    if not fails:
        lines.append("None.\n")
    for r in fails:
        lines.append(f"### {r['id']} — {r['class']} / {r['scenario']}")
        lines.append(f"* Asked: `{r['turns'][-1]}`")
        lines.append(f"* Expected: `{r['expect']}`")
        lines.append(f"* Got: `{r['got']['kind']}` / `{r['got']['reason']}` "
                     f"(confidence {r['got']['confidence']})")
        lines.append(f"* Why it failed: {'; '.join(r['problems'])}")
        lines.append(f"* Reply: {r['got']['text']}")
        if r["got"]["checks"]:
            lines.append(f"* Checks: {'; '.join(r['got']['checks'][-3:])}")
        lines.append("")

    lines.append("## All questions\n")
    lines.append("| id | class | question | expected | got | pass |")
    lines.append("|---|---|---|---|---|---|")
    for r in results:
        q = r["turns"][-1].replace("|", "\\|")
        if len(q) > 70:
            q = q[:67] + "…"
        exp = r["expect"]["kind"] if isinstance(r["expect"]["kind"], str) else "/".join(r["expect"]["kind"])
        got = r["got"]["kind"] + (f" ({r['got']['reason']})" if r["got"]["reason"] else "")
        lines.append(f"| {r['id']} | {r['class']} | {q} | {exp} | {got} | {'PASS' if r['pass'] else 'FAIL'} |")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--questions", default=os.path.join(HERE, "questions.jsonl"))
    ap.add_argument("--hidden", help="a supplied question set in the same schema")
    ap.add_argument("--out", default=os.path.join(HERE, "report.md"))
    ap.add_argument("--json-out", help="defaults to the --out path with a .json suffix, "
                                        "so a hidden set never overwrites the bundled report")
    ap.add_argument("--base-url", help="use an already-running order service")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)

    path = args.hidden or args.questions
    with open(path, encoding="utf-8") as fh:
        questions = [json.loads(l) for l in fh if l.strip()]
    print(f"running {len(questions)} questions from {path}")

    proc = None
    base = args.base_url
    if not base:
        port = free_port()
        proc = start_order_service(port)
        base = f"http://127.0.0.1:{port}"
    try:
        results = run(questions, base, verbose=args.verbose)
    finally:
        if proc:
            proc.terminate()
            proc.wait(timeout=5)

    summary = summarise(results)
    json_out = args.json_out or (os.path.splitext(args.out)[0] + ".json")
    with open(json_out, "w", encoding="utf-8") as fh:
        json.dump({"summary": summary, "results": results,
                   "generated": datetime.now(timezone.utc).isoformat()}, fh, indent=2)
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write(report_md(summary, results, hidden=bool(args.hidden)))

    print(f"\naccuracy {summary['passed']}/{summary['total']} = {summary['accuracy']*100:.1f}% "
          f"(95% CI {summary['ci95'][0]*100:.0f}-{summary['ci95'][1]*100:.0f}%)")
    for c, v in summary["by_class"].items():
        print(f"  {c:<14} {v['pass']:>2}/{v['n']:<2}  {v['accuracy']*100:5.1f}%")
    print(f"report: {args.out} (data: {json_out})")
    return 0 if summary["passed"] == summary["total"] else 1


if __name__ == "__main__":
    sys.exit(main())
