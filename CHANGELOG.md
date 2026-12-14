# Changelog — app-endpoints

Newest first. This header used to say the file is "generated from `changes/`; do not edit by
hand" — **there is no `changes/` directory in this repository**, and nothing generates this file,
so the entry below is written here and the header now says what is true. If the generator lives
in the app-builder kit, the directory it reads still has to be created before that sentence is
true again.

## 1.1.0 — 2026-12-14

- **The directory can now ask whether its own entries still exist.** `tools/check-liveness.py`
  probes each API and writes a verdict sidecar (`data/liveness.json`); `data/apis.json` is
  generated and is never edited by it. The verdict set is closed and deliberate: **alive**
  (2xx/3xx), **gated** (401/403/429 — the host answered and wants a key, which is most of a
  directory of free APIs and must not be mistaken for dead), **gone** (404/410), **erroring**
  (5xx — down this afternoon is not an entry to delete), **unknown** (timeout, DNS, refused —
  *this machine* could not see it, which is not evidence about the host).
  - **A network outage is not a verdict.** Ten consecutive unknowns stop the run with exit 3 and
    write nothing, rather than recording 2,214 false "dead" rows.
  - Bounded by construction: 1–64 workers, a per-probe timeout, and a refusal to start with a
    worker count that could saturate the machine.
  - **webclaw is not used, and the plan's premise is recorded here:** webclaw renders pages, and
    this question needs a status code. Plain HTTP with a timeout answers it with no 30 MB binary.
- **`tools/test-liveness.py`** — 36 assertions, no dependencies, run in CI: every verdict and the
  statuses that map to them, the outage rule (exit 3, no file), the record left byte-identical,
  the bound refused, and one real probe that must come back as one of the five verdicts rather
  than raising. **Mutation-tested three ways**: 404 read as alive → 2 failures; an outage writing
  verdicts anyway → 2 failures; a timeout read as dead → 3 failures.

## 1.0.1 — 2026-11-10

- **Endpoints 1.0.0 — the directory that answers the three questions.** A new app: 2,214 public APIs, bundled offline, filterable by auth, CORS and HTTPS. The engine (`docs/play/endpoints.js`) validates every filter against a fixed vocabulary and refuses an unknown value with the vocabulary it accepts, instead of returning an empty list that cannot be told apart from "nothing matches". Ranking runs first and filtering second, so narrowing never promotes a weak hit. Pins are the only state, and a pin that cannot be written is reported as not kept.
