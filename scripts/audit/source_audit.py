"""Compare what the live site publishes with the sources, read fresh.

Runs on a GitHub runner only (both sources answer Indian routes, and neither
is ever read from the owner's machine). It uses no store, cache or report of
the nightly runs for its figures: the sources are asked again, the site is
read from its public URL, and the two are compared State by State.

  python scripts/audit/source_audit.py consent --out DIR
  python scripts/audit/source_audit.py meal --out DIR

Each writes DIR/<part>.json (every difference found) and DIR/<part>.md (a
summary for the run page), and keeps a few raw answers under DIR/samples
for any page that could not be read. Exit 0 always: a difference is a
finding to read, not a failure of the audit.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import time
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SITE = "https://whitespaceindia.pages.dev"
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def site_json(path: str):
    req = urllib.request.Request(SITE + path, headers={"User-Agent": "whitespace-source-audit"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read().decode("utf-8"))


def norm(name: str) -> str:
    return re.sub(r"[^a-z]", "", (name or "").lower().replace("&", "and"))


# ------------------------------------------------------------- consent

def audit_consent(out: Path, minutes: int) -> dict:
    sys.path.insert(0, str(ROOT / "scripts" / "instruments"))
    import sync as S          # noqa: E402 - the register reader the site uses
    import build_data as B    # noqa: E402

    fresh_site = site_json("/data/instruments/consent/freshness.json")
    index = site_json("/data/instruments/consent/index.json")
    states = index["states"]
    slugs = sorted(set(states.values()) if isinstance(states, dict)
                   else {s["slug"] for s in states})
    site_rows: dict[str, dict] = {}
    site_state_of: dict[str, str] = {}
    previous: list[dict] = []
    for slug in slugs:
        shard = site_json(f"/data/instruments/consent/projects/{slug}.json")
        f = {k: i for i, k in enumerate(shard["fields"])}
        for row in shard["rows"]:
            pid = str(row[f["id"]])
            site_rows[pid] = {"status": shard["statuses"][row[f["status"]]],
                              "date": row[f["date"]], "state": shard["state"]}
            site_state_of[pid] = shard["state"]
            previous.append({"sector": shard["sectors"][row[f["sector"]]],
                             "dateOfSubmission": row[f["date"]]})

    started = dt.datetime.now(dt.timezone.utc)
    records, stats = S.fetch_delta(None, deadline=time.time() + minutes * 60, previous=previous)
    failed = {k: v["error"] for k, v in stats.items() if "error" in v}

    read_at = dt.datetime.fromisoformat(fresh_site["checked_at"])
    src: dict[str, dict] = {}
    for rec in records:
        status = (rec.get("proposalStatus") or "").strip()
        if status in B.EXCLUDED_STATUSES:
            continue
        pid = str(rec.get("proposal_id"))
        src[pid] = {"status": status, "state": (rec.get("state") or "").strip(),
                    "date": (rec.get("dateOfSubmission") or "")[:10],
                    "upd": rec.get("app_updated_on") or ""}

    def after_read(text: str) -> bool:
        try:
            when = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return False
        if when.tzinfo is None:            # app_updated_on is IST-local
            when = when.replace(tzinfo=IST)
        return when >= read_at

    per_state = defaultdict(Counter)
    missing, extra, moved = [], [], []
    for pid, s in src.items():
        st = s["state"].upper()
        per_state[st]["source"] += 1
        if pid not in site_rows:
            late = after_read(s["upd"]) or s["date"] >= read_at.astimezone(IST).date().isoformat()
            per_state[st]["missing_since_read" if late else "missing"] += 1
            if not late:
                missing.append({"id": pid, **s})
        elif site_rows[pid]["status"].strip().lower() != s["status"].lower():
            late = after_read(s["upd"])
            per_state[st]["status_changed_since_read" if late else "status_differs"] += 1
            if not late:
                moved.append({"id": pid, "site": site_rows[pid]["status"], **s})
    for pid, r in site_rows.items():
        per_state[r["state"].upper()]["site"] += 1
        if pid not in src and not failed:
            extra.append({"id": pid, **r})
            per_state[r["state"].upper()]["not_in_source"] += 1

    report = {
        "part": "consent", "read_started": started.isoformat(),
        "site_read_at": fresh_site["checked_at"], "sectors_failed": failed,
        "source_rows": len(src), "site_rows": len(site_rows),
        "states": {k: dict(v) for k, v in sorted(per_state.items())},
        "missing": missing[:500], "missing_count": len(missing),
        "not_in_source": extra[:500], "not_in_source_count": len(extra),
        "status_differs": moved[:500], "status_differs_count": len(moved),
    }
    lines = [f"## People & Consent against PARIVESH, read {started:%Y-%m-%d %H:%M} UTC",
             f"Site last read the register at {fresh_site['checked_at']}.",
             f"Source: {len(src):,} proposals; site: {len(site_rows):,}.",
             f"Sectors that could not be read: {len(failed)} {failed or ''}",
             f"Missing from the site (filed before its read): {len(missing)}; "
             f"on the site but not in the source: {len(extra)}; "
             f"status differs (not explained by a later change): {len(moved)}.", "",
             "| State | source | site | missing | not in source | status differs | newer than site's read |",
             "|---|---|---|---|---|---|---|"]
    for st, c in sorted(per_state.items()):
        lines.append(f"| {st} | {c['source']} | {c['site']} | {c['missing']} | {c['not_in_source']} | "
                     f"{c['status_differs']} | {c['missing_since_read'] + c['status_changed_since_read']} |")
    write(out, "consent", report, lines)
    return report


# ---------------------------------------------------------------- meal

def audit_meal(out: Path, minutes: int) -> dict:
    sys.path.insert(0, str(ROOT / "scripts" / "meal_claims"))
    sys.path.insert(0, str(ROOT / "scripts" / "education"))
    import reader as RD      # noqa: E402
    import sync as SY        # noqa: E402
    import ams as AMS        # noqa: E402
    import ams_sync as AS    # noqa: E402

    samples = out / "samples"
    samples.mkdir(parents=True, exist_ok=True)
    deadline = time.time() + minutes * 60
    host = RD.Host(budget=600, deadline=deadline, relay=SY.indian_route)
    today = dt.datetime.now(IST).date()
    days = [today - dt.timedelta(days=n) for n in (1, 2, 3)]

    site_states = site_json("/data/instruments/meal-claims/states.json")
    site_by = {norm(s["name"]): s for s in site_states["states"]}
    site_days = {norm(s["name"]): {d[0]: d for d in s["series"]} for s in site_states["states"]}
    report: dict = {"part": "meal", "site_day": site_states["day"], "states": {}, "notes": []}

    # 1. The State table, every State, three days, against the site's series
    src_states: dict[str, dict] = {}
    for day in days + [dt.date.fromisoformat(site_states["day"])]:
        try:
            rows = host.state_table(day)
        except Exception as e:  # noqa: BLE001 - recorded, the audit goes on
            report["notes"].append(f"state table {day}: {type(e).__name__}: {e}")
            continue
        for r in rows:
            k = norm(r["name"])
            src_states.setdefault(k, {"name": r["name"], "st": r["st"], "days": {}})
            src_states[k]["days"][day.isoformat()] = [r["schools"], r["reported"], r["meals"]]
    for k, s in src_states.items():
        mine = site_days.get(k, {})
        cmp = {}
        for day, (schools, reported, meals) in s["days"].items():
            got = mine.get(day)
            cmp[day] = {"source": [schools, reported, meals],
                        "site": got[1:4] if got else None}
        report["states"][s["name"]] = {"st": s["st"], "on_site": k in site_by, "days": cmp}
    report["states_only_on_site"] = sorted(s["name"] for k, s in site_by.items() if k not in src_states)

    # 2. A school's enrolment answer in each State: what does it hold?
    probes = []
    for k, s in list(src_states.items()):
        st = s["st"]
        if not st or time.time() > deadline:
            continue
        try:
            day = days[0]
            d = next(x for x in host.districts(st, day) if x["code"] and x["schools"])
            b = next(x for x in host.blocks(st, d["code"], day) if x["code"] and x["schools"])
            c = next(x for x in host.clusters(st, d["code"], b["code"], day) if x["code"] and x["schools"])
            schools = host.schools(st, d["code"], b["code"], c["code"], day)[:2]
            for sc in schools:
                body = host._send("/Home/GetSchoolEnrollmentJSON", {
                    "StateCode": st, "DisttCode": d["code"], "BlockCode": b["code"],
                    "Cluster": c["code"], "School": sc["code"], "Shift": sc["shift"]},
                    accept="application/json, text/javascript, */*; q=0.01")
                j = json.loads(body)
                months = {str(e.get("key")): str(e.get("value")) for e in (j.get("ListYearMonths") or [])}
                probes.append({"state": s["name"], "school": sc["code"], "keys": sorted(j.keys()),
                               "Year": j.get("Year"), "months": months,
                               "parsed": _try(RD.parse_enrolment, body)})
        except StopIteration:
            continue
        except Exception as e:  # noqa: BLE001
            probes.append({"state": s["name"], "error": f"{type(e).__name__}: {e}"})
    report["enrolment_probes"] = probes

    # 3. The national system: every State's row, and Delhi's district table
    nat = site_json("/data/instruments/meal-claims/national.json")
    nat_days = {norm(s["name"]): {d[0]: d for d in s["series"]} for s in nat["states"]}
    last_body: list[str] = []
    real_parse = AMS.parse

    def keep(body: str):
        last_body[:] = [body]
        return real_parse(body)
    AMS.parse = keep
    new_flow = AS.route_flows(say=lambda m: report["notes"].append(m))
    national: dict = {}
    flow = None
    for attempt in range(6):
        flow = new_flow()
        if flow is None:
            break
        try:
            for day in days[:2]:
                top = flow.states(day)
                for r in top["rows"]:
                    got = nat_days.get(norm(r["name"]), {}).get(day.isoformat())
                    national.setdefault(r["name"], {})[day.isoformat()] = {
                        "source": [r["schools"], r["reported"], r["meals"]],
                        "site": got[1:4] if got else None}
            break
        except Exception as e:  # noqa: BLE001 - a lost route: try another
            report["notes"].append(f"national attempt {attempt}: {type(e).__name__}: {e}")
    report["national"] = national
    for name in ("Delhi", "Goa", "Assam"):
        for attempt in range(4):
            flow = new_flow()
            if flow is None:
                break
            try:
                page = flow.districts(days[0], name)
                report.setdefault("national_districts", {})[name] = {
                    "rows": len(page["rows"]), "names": [r["name"] for r in page["rows"]]}
                (samples / f"ams_{norm(name)}_ok.html").write_text(last_body[0], encoding="utf-8")
                break
            except Exception as e:  # noqa: BLE001
                report.setdefault("national_districts", {})[name] = {"error": f"{type(e).__name__}: {e}"}
                if last_body:
                    (samples / f"ams_{norm(name)}_unreadable.html").write_text(last_body[0], encoding="utf-8")
    report["requests"] = {"mdmhp": host.sent}

    lines = [f"## Meal Claims Check against the sources, read {dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M} UTC",
             f"Site's latest day: {site_states['day']}.", "",
             "### mdmhp State table (schools listed, reported, meals): source / site", "",
             "| State | " + " | ".join(d.isoformat() for d in days) + " | site's day |", "|---|" + "---|" * (len(days) + 1)]
    for name, s in sorted(report["states"].items()):
        cells = []
        for day in [d.isoformat() for d in days] + [site_states["day"]]:
            c = s["days"].get(day)
            cells.append("-" if not c else f"{c['source']} / {c['site'] or 'none'}")
        lines.append(f"| {name}{'' if s['on_site'] else ' (NOT ON SITE)'} | " + " | ".join(cells) + " |")
    lines += ["", f"States on the site but not in the source: {report['states_only_on_site'] or 'none'}", "",
              "### Enrolment answers", ""]
    for p in probes:
        lines.append(f"- {p.get('state')}: {p.get('error') or ('Year=' + repr(p['Year']) + ', months ' + json.dumps(p['months'])[:120] + ', parsed: ' + str(p['parsed'])[:80])}")
    lines += ["", "### National system, all States: source / site", ""]
    for name, by in sorted(national.items()):
        lines.append(f"- {name}: " + "; ".join(f"{d} {c['source']} / {c['site'] or 'none'}" for d, c in sorted(by.items())))
    lines += ["", f"National district tables: {json.dumps(report.get('national_districts', {}))[:1500]}",
              "", f"Notes: {report['notes'][:20]}"]
    write(out, "meal", report, lines)
    return report


def _try(fn, body):
    try:
        return fn(body)
    except Exception as e:  # noqa: BLE001
        return f"unreadable: {e}"


def write(out: Path, part: str, report: dict, lines: list[str]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{part}.json").write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    (out / f"{part}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("part", choices=["consent", "meal"])
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--minutes", type=int, default=60)
    a = ap.parse_args()
    (audit_consent if a.part == "consent" else audit_meal)(a.out, a.minutes)
    return 0


if __name__ == "__main__":
    sys.exit(main())
