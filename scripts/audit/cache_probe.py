"""Does PARIVESH answer a repeated register window from a cache?

The nightly sweep asks nearly the same window URLs every night. On 2026-12-10
its read missed status changes the register dates to the day before, which a
later read with different window edges saw. This asks three windows the
nightly plan uses, each as the sweep asks it and again with an extra query
parameter, and prints the status each answer gives a few proposals. Runner
only: PARIVESH is never read from the owner's machine.

  python scripts/audit/cache_probe.py --out DIR
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "instruments"))
import sync as S  # noqa: E402

# (sector id, start, end, proposals whose status changed on 9-10 Dec)
WINDOWS = [
    (3, "2024-09-13", "2024-10-11", ["109055408"]),
    (6, "2025-02-01", "2025-07-17", ["111546716"]),
    (3, "2026-08-13", "2026-10-11", ["1243678295", "1243665910"]),
]


def statuses(url: str, ids: list[str]) -> dict:
    body = S.fetch(url, timeout=S.WINDOW_TIMEOUT, backoff=S.WINDOW_BACKOFF)
    rows = json.loads(body.decode("utf-8", "replace")).get("data") or []
    by_id = {str(r.get("proposal_id")): r for r in rows}
    return {"rows": len(rows), "bytes": len(body),
            **{i: (by_id.get(i) or {}).get("proposalStatus") for i in ids}}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", type=Path, required=True)
    out = ap.parse_args().out
    results = []
    for sid, start, end, ids in WINDOWS:
        plain = S.PARIVESH_SEARCH.format(sector=sid) + f"&startDate={start}&endDate={end}"
        for label, url in (("as the sweep asks", plain),
                           ("with an extra parameter", f"{plain}&_={int(time.time())}"),
                           ("one day wider", S.PARIVESH_SEARCH.format(sector=sid)
                            + f"&startDate={S._next_day(start, -1)}&endDate={end}"),
                           ("as the sweep asks, again", plain)):
            try:
                got = statuses(url, ids)
            except Exception as e:  # noqa: BLE001 - recorded, the probe goes on
                got = {"error": f"{type(e).__name__}: {e}"[:200]}
            results.append({"sector": sid, "window": f"{start}..{end}", "asked": label, **got})
            print(json.dumps(results[-1]))
    out.mkdir(parents=True, exist_ok=True)
    (out / "cache_probe.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
    lines = ["## Register window cache probe", "", "| sector | window | asked | rows | statuses |", "|---|---|---|---|---|"]
    for r in results:
        st = {k: v for k, v in r.items() if k not in ("sector", "window", "asked", "rows", "bytes")}
        lines.append(f"| {r['sector']} | {r['window']} | {r['asked']} | {r.get('rows', '-')} | {json.dumps(st)} |")
    (out / "cache_probe.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
