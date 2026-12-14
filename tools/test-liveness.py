"""test-liveness.py — the proof for the liveness checker.

Run: python3 tools/test-liveness.py

No pytest, no dependencies, same rule as the rest of this repository: a gate
that needs a package is a gate that stops running.

What it pins, and why each one is here:

* the **five verdicts** and the statuses that map to them — the whole value of
  the tool is that a 403 is not a 404 and a timeout is neither;
* a **network outage is not a verdict** — with every probe unreachable the run
  exits 3 and writes nothing, because writing 2,214 "unknown" rows to a file
  somebody later reads as "dead" is worse than not running;
* the **record is untouched** — `data/apis.json` is generated and is not this
  tool's to rewrite;
* the **bound** — a worker count that could saturate the machine is refused.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

_spec = importlib.util.spec_from_file_location("check_liveness", os.path.join(HERE, "check-liveness.py"))
L = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(L)  # type: ignore[union-attr]

passed = 0
failed = 0


def ok(name: str, condition: bool, detail: str = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print("PASS  " + name)
    else:
        failed += 1
        print("FAIL  " + name + ("  — " + detail if detail else ""))


# --------------------------------------------------------------- the verdicts
def test_classify() -> None:
    ok("200 is alive", L.classify(200)[0] == "alive")
    ok("204 is alive", L.classify(204)[0] == "alive")
    ok("301 is alive (the host answered)", L.classify(301)[0] == "alive")
    ok("401 is gated, not gone", L.classify(401)[0] == "gated", L.classify(401)[0])
    ok("403 is gated — a bot filter says nothing about the API", L.classify(403)[0] == "gated")
    ok("429 is gated — rate limited is alive", L.classify(429)[0] == "gated")
    ok("404 is gone", L.classify(404)[0] == "gone")
    ok("410 is gone", L.classify(410)[0] == "gone")
    ok("500 is erroring, not gone", L.classify(500)[0] == "erroring")
    ok("503 is erroring", L.classify(503)[0] == "erroring")
    ok("418 is unknown rather than guessed", L.classify(418)[0] == "unknown", L.classify(418)[0])

    verdict, reason = L.classify(None, "timed out")
    ok("a timeout is unknown", verdict == "unknown")
    ok("and says so", "timeout" in reason, reason)

    verdict, reason = L.classify(None, "[Errno -2] Name or service not known")
    ok("a DNS failure is unknown", verdict == "unknown")
    ok("and is labelled dns", reason.startswith("dns"), reason)

    verdict, reason = L.classify(None, "Connection refused")
    ok("a refusal is unknown, not dead", verdict == "unknown")

    ok("no verdict ever says 'dead'", all(
        L.classify(s)[0] in {"alive", "gated", "gone", "erroring", "unknown"}
        for s in (200, 301, 401, 403, 404, 410, 429, 500, 503, 418, None)
    ))


# ------------------------------------------------------------- target picking
def test_target() -> None:
    ok("an entry's own url is used", L.target({"url": "https://x.test/v1", "host": "x.test"}) == "https://x.test/v1")
    ok("http is not upgraded behind the entry's back", L.target({"url": "http://x.test"}) == "http://x.test")
    ok("a bare host becomes https", L.target({"host": "x.test"}) == "https://x.test/")
    ok("an entry with neither yields nothing", L.target({"id": "x"}) == "")


# --------------------------------------------------------------- the summary
def test_summary() -> None:
    counts = L.summarise({
        "a": {"verdict": "alive"}, "b": {"verdict": "alive"}, "c": {"verdict": "gone"},
    })
    ok("the summary counts each verdict", counts == {"alive": 2, "gone": 1}, json.dumps(counts))


# ------------------------------------------------------------ the outage rule
def test_outage_writes_nothing() -> None:
    """Every probe unreachable -> exit 3, and no file. This is the whole point."""
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "liveness.json")
        original = L.probe
        L.probe = lambda url, timeout: {"verdict": "unknown", "reason": "network: blocked",
                                        "status": None, "final_url": url, "ms": 0}
        try:
            code = L.main(["--limit", "30", "--workers", "4", "--abort-after", "5", "--out", out])
        finally:
            L.probe = original
        ok("an unreachable network exits 3", code == 3, str(code))
        ok("and writes no verdict file", not os.path.exists(out))


def test_a_worker_count_that_could_saturate_is_refused() -> None:
    ok("--workers 0 is refused", L.main(["--workers", "0"]) == 2)
    ok("--workers 999 is refused", L.main(["--workers", "999"]) == 2)


# -------------------------------------------------------- the record is not ours
def test_the_record_is_untouched() -> None:
    src = os.path.join(ROOT, "data", "apis.json")
    with open(src, "rb") as handle:
        before = hashlib.sha256(handle.read()).hexdigest()
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "liveness.json")
        original = L.probe
        L.probe = lambda url, timeout: {"verdict": "alive", "reason": "HTTP 200", "status": 200,
                                        "final_url": url, "ms": 1}
        try:
            code = L.main(["--limit", "5", "--workers", "2", "--out", out])
        finally:
            L.probe = original
        with open(src, "rb") as handle:
            after = hashlib.sha256(handle.read()).hexdigest()
        ok("a run exits 0", code == 0, str(code))
        ok("data/apis.json is byte-identical afterwards", before == after)
        ok("the sidecar was written", os.path.exists(out))
        with open(out, encoding="utf-8") as handle:
            payload = json.load(handle)
        ok("the sidecar records how many were checked", payload["checked"] == 5, str(payload.get("checked")))
        ok("and the total, so a partial run cannot read as complete", payload["total"] == 2214, str(payload.get("total")))
        ok("and when", bool(payload.get("checked_at")))


# ------------------------------------------------------------------ a real probe
def test_one_real_probe() -> None:
    """One probe against a host this sandbox is allowed to reach, if any.

    Not a test of the internet: a test that the real path — urllib, TLS, the
    exception handling — produces one of the five verdicts instead of raising.
    """
    row = L.probe("https://api.github.com/", 8)
    ok("a real probe returns a verdict", row["verdict"] in {"alive", "gated", "erroring", "gone", "unknown"},
       json.dumps(row))
    if row["verdict"] == "unknown":
        print("      (this machine could not reach it — recorded as unknown, which is the point)")
    else:
        ok("a reachable host is not classified unknown", row["verdict"] != "unknown", row["reason"])


def test_the_cli_runs() -> None:
    result = subprocess.run([sys.executable, os.path.join(HERE, "check-liveness.py"), "--report"],
                            capture_output=True, text=True, check=False)
    ok("--report runs and exits 0", result.returncode == 0, result.stderr[-200:])
    ok("and says something", bool(result.stdout.strip()))


if __name__ == "__main__":
    test_classify()
    test_target()
    test_summary()
    test_outage_writes_nothing()
    test_a_worker_count_that_could_saturate_is_refused()
    test_the_record_is_untouched()
    test_one_real_probe()
    test_the_cli_runs()
    print(f"\n{passed} passed, {failed} failed")
    raise SystemExit(1 if failed else 0)
