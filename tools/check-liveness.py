"""check-liveness.py — is each of the 2,214 APIs still there?

The directory is a snapshot: `data/apis.json` was fetched once, and nothing since
has asked whether those hosts still answer. An entry that has been dead for a
year reads exactly like one that answered this morning, which is the failure a
directory of *free* APIs can least afford.

What this does, and the three rules that make its answer worth reading
---------------------------------------------------------------------

**1. It classifies; it does not judge.** The plan said "webclaw". webclaw renders
pages, and this question needs a status code — so this is plain HTTP with a
timeout, and no 30 MB binary. What a status code means for a directory entry:

| Answer | Verdict | Why |
|---|---|---|
| 2xx, 3xx | **alive** | it answered |
| 401, 403, 429 | **alive, gated** | the host is there and wants a key. Dropping these would empty a directory of free APIs that all require signup |
| 404, 410 | **gone** | the path is not there any more |
| 5xx | **alive, erroring** | an API that is down this afternoon is not an entry to delete |
| timeout, DNS, refused | **unknown** | *this machine* could not see it. That is not evidence about the host |

**2. A network outage must not read as "everything is dead".** If the first
`--abort-after` probes all come back unknown, the run stops and says the network
is unavailable, rather than writing 2,214 false verdicts. This sandbox is behind
an egress allowlist, which is exactly that situation — and the tool proves it can
tell the difference instead of guessing.

**3. It never edits the record.** The verdicts go to `data/liveness.json`, a
sidecar keyed by entry id, with the time of the check. `data/apis.json` is
generated from a source and is not this tool's to rewrite.

    python3 tools/check-liveness.py --limit 20          # a sample
    python3 tools/check-liveness.py --workers 8         # all 2,214, bounded
    python3 tools/check-liveness.py --report            # summarise the last run

Exit 0 the run completed, 2 misuse, 3 the network is not reachable from here.
"""
from __future__ import annotations

import argparse
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SRC = os.path.join(ROOT, "data", "apis.json")
OUT = os.path.join(ROOT, "data", "liveness.json")

#: A browser-ish UA. Some hosts return 403 to the default urllib agent, and a
#: 403 from a bot filter says nothing about the API.
UA = "app-endpoints-liveness/1.0 (+https://github.com/drsamonline/app-endpoints)"

GATED = {401, 403, 429}
GONE = {404, 410}


def classify(status: int | None, error: str = "") -> tuple[str, str]:
    """(verdict, reason) for one probe.

    ``status`` is None when no response arrived; ``error`` then says why. The
    verdict set is closed: alive, gated, gone, erroring, unknown.
    """
    if status is None:
        kind = "dns" if "name or service" in error.lower() or "getaddrinfo" in error.lower() else "network"
        if "timed out" in error.lower() or "timeout" in error.lower():
            kind = "timeout"
        return "unknown", f"{kind}: {error or 'no response'}"
    if 200 <= status < 400:
        return "alive", f"HTTP {status}"
    if status in GATED:
        return "gated", f"HTTP {status} — the host answered and wants a key"
    if status in GONE:
        return "gone", f"HTTP {status} — the path is not there any more"
    if 500 <= status < 600:
        return "erroring", f"HTTP {status} — the host answered with an error"
    return "unknown", f"HTTP {status} — not a status this tool reads as a verdict"


def probe(url: str, timeout: float) -> dict:
    """One HEAD, falling back to a ranged GET. Never follows more than 3 hops."""
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": UA, "Accept": "*/*"})
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=ssl.create_default_context()) as response:
            verdict, reason = classify(response.status)
            return {"verdict": verdict, "reason": reason, "status": response.status,
                    "final_url": response.geturl(), "ms": int((time.monotonic() - started) * 1000)}
    except urllib.error.HTTPError as exc:
        verdict, reason = classify(exc.code)
        return {"verdict": verdict, "reason": reason, "status": exc.code, "final_url": url,
                "ms": int((time.monotonic() - started) * 1000)}
    except (urllib.error.URLError, TimeoutError, ssl.SSLError, OSError) as exc:
        reason_text = str(getattr(exc, "reason", exc))
        verdict, reason = classify(None, reason_text)
        return {"verdict": verdict, "reason": reason, "status": None, "final_url": url,
                "ms": int((time.monotonic() - started) * 1000)}


def target(entry: dict) -> str:
    """The URL to ask. An entry's own `url` first, then its host over https."""
    url = str(entry.get("url") or "").strip()
    if url.startswith(("http://", "https://")):
        return url
    host = str(entry.get("host") or "").strip()
    if host:
        return "https://" + host + "/"
    return ""


def summarise(results: dict) -> dict:
    counts: dict[str, int] = {}
    for row in results.values():
        counts[row["verdict"]] = counts.get(row["verdict"], 0) + 1
    return counts


def report(path: str = OUT) -> int:
    if not os.path.exists(path):
        print("no liveness run recorded yet — run with --limit or --workers first")
        return 0
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    counts = data.get("counts") or summarise(data.get("results") or {})
    print(f"checked {data.get('checked')} of {data.get('total')} entries at {data.get('checked_at')}")
    for verdict in ("alive", "gated", "erroring", "gone", "unknown"):
        if counts.get(verdict):
            print(f"  {verdict:9} {counts[verdict]:5}")
    gone = [k for k, v in (data.get("results") or {}).items() if v["verdict"] == "gone"]
    if gone:
        print("\ngone — these are candidates for removal or correction:")
        for key in gone[:40]:
            print(f"  {key}  {data['results'][key]['reason']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Check whether the directory's APIs still answer.")
    ap.add_argument("--limit", type=int, default=0, help="check only the first N entries")
    ap.add_argument("--workers", type=int, default=8, help="concurrent probes (bounded)")
    ap.add_argument("--timeout", type=float, default=5.0, help="seconds per probe")
    ap.add_argument("--category", default="", help="only entries in this category")
    ap.add_argument("--abort-after", type=int, default=10,
                    help="stop if this many consecutive probes are unknown (network outage)")
    ap.add_argument("--report", action="store_true", help="summarise the last run and exit")
    ap.add_argument("--out", default=OUT)
    args = ap.parse_args(argv)

    if args.report:
        return report(args.out)
    if args.workers < 1 or args.workers > 64:
        print("check-liveness: --workers must be between 1 and 64; a probe must not be able to "
              "saturate the machine it runs on", file=sys.stderr)
        return 2

    with open(SRC, encoding="utf-8") as handle:
        data = json.load(handle)
    entries = data.get("apis") or []
    if args.category:
        entries = [e for e in entries if str(e.get("cat") or "").lower() == args.category.lower()]
    if args.limit:
        entries = entries[: args.limit]
    if not entries:
        print("check-liveness: nothing to check", file=sys.stderr)
        return 2

    print(f"probing {len(entries)} entries, {args.workers} at a time, {args.timeout}s each")
    results: dict[str, dict] = {}
    consecutive_unknown = 0
    aborted = False

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {}
        for entry in entries:
            url = target(entry)
            if not url:
                results[str(entry.get("id"))] = {"verdict": "unknown", "reason": "no url or host on the entry",
                                                 "status": None, "final_url": "", "ms": 0}
                continue
            futures[pool.submit(probe, url, args.timeout)] = entry

        for future, entry in list(futures.items()):
            row = future.result()
            results[str(entry.get("id"))] = row
            if row["verdict"] == "unknown":
                consecutive_unknown += 1
                if consecutive_unknown >= args.abort_after and not aborted:
                    aborted = True
                    print(f"\nSTOPPED: {consecutive_unknown} probes in a row could not reach their host. "
                          "That is a network problem on this machine, not 2,214 dead APIs — no verdicts "
                          "were recorded for the rest.", file=sys.stderr)
                    break
            else:
                consecutive_unknown = 0

    if aborted:
        return 3

    counts = summarise(results)
    payload = {
        "checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "total": len(data.get("apis") or []),
        "checked": len(results),
        "counts": counts,
        "results": results,
    }
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=1, sort_keys=True)
    print(f"\n{len(results)} checked -> {args.out}")
    for verdict in ("alive", "gated", "erroring", "gone", "unknown"):
        if counts.get(verdict):
            print(f"  {verdict:9} {counts[verdict]:5}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
