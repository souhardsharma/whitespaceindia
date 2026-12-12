"""Compare what the live site publishes with the sources, read fresh.

Runs on a GitHub runner only (both sources answer Indian routes, and neither
is ever read from the owner's machine). It uses no store, cache or report of
the nightly runs for its figures: the sources are asked again, the site is
read from its public URL, and the two are compared State by State.

  python scripts/audit/source_audit.py consent --out DIR
  python scripts/audit/source_audit.py meal --out DIR [--only states|national]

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

# Every field a published proposal takes straight from the register row.
FIELDS = ("no", "name", "agency", "sector", "cat", "status", "date", "auth", "cert")

def audit_consent(out: Path, minutes: int) -> dict:
    sys.path.insert(0, str(ROOT / "scripts" / "instruments"))
    import sync as S          # noqa: E402 - the register reader the site uses
    import build_data as B    # noqa: E402
    from privacy import scrub_contact  # noqa: E402

    fresh_site = site_json("/data/instruments/consent/freshness.json")
    index = site_json("/data/instruments/consent/index.json")
    states = index["states"]
    slugs = sorted(states)
    site_rows: dict[str, dict] = {}
    site_state_of: dict[str, str] = {}
    previous: list[dict] = []
    for slug in slugs:
        shard = site_json(f"/data/instruments/consent/projects/{slug}.json")
        f = {k: i for i, k in enumerate(shard["fields"])}
        for row in shard["rows"]:
            pid = str(row[f["id"]])
            auth = row[f["auth"]]
            site_rows[pid] = {"status": shard["statuses"][row[f["status"]]],
                              "date": row[f["date"]], "state": shard["state"],
                              "no": row[f["no"]], "name": row[f["name"]], "agency": row[f["agency"]],
                              "sector": shard["sectors"][row[f["sector"]]], "cat": row[f["cat"]],
                              "auth": shard["authorities"][auth] if auth is not None else None,
                              "cert": ("" if not row[f["cert"]] else row[f["cert"]] if "://" in row[f["cert"]]
                                       else shard["certPrefix"] + row[f["cert"]])}
            site_state_of[pid] = shard["state"]
            previous.append({"sector": shard["sectors"][row[f["sector"]]],
                             "dateOfSubmission": row[f["date"]]})

    started = dt.datetime.now(dt.timezone.utc)
    # One proposal answered by more than one record: which copy a read keeps
    # depends on where the windows were cut. Seen before the sweep folds them.
    copies: dict[str, dict] = defaultdict(dict)
    union = S._union

    def noting(parts):
        parts = [list(p) for p in parts]
        for part in parts:
            for rec in part:
                copy = {"id": rec.get("id"), "sector": rec.get("sector"), "status": rec.get("proposalStatus"),
                        "date": rec.get("dateOfSubmission"), "upd": rec.get("app_updated_on"),
                        "cert": bool(rec.get("certificate_url")), "agency": rec.get("nameOfUserAgency")}
                copies[str(rec.get("proposal_id"))][json.dumps(copy, sort_keys=True, default=str)] = copy
        return union(parts)

    S._union = noting
    records, stats = S.fetch_delta(None, deadline=time.time() + minutes * 60, previous=previous)
    S._union = union
    failed = {k: v["error"] for k, v in stats.items() if "error" in v}

    read_at = dt.datetime.fromisoformat(fresh_site["checked_at"])
    repeated = {pid: list(c.values()) for pid, c in copies.items() if len(c) > 1}
    src: dict[str, dict] = {}
    for rec in records:
        status = (rec.get("proposalStatus") or "").strip()
        if status in B.EXCLUDED_STATUSES:
            continue
        pid = str(rec.get("proposal_id"))
        cert = rec.get("certificate_url") or ""
        auth = rec.get("issuing_authority") or None
        src[pid] = {"status": status, "state": (rec.get("state") or "").strip(),
                    "date": (rec.get("dateOfSubmission") or "")[:10],
                    "upd": rec.get("app_updated_on") or "",
                    "no": rec.get("proposalNo"), "name": scrub_contact(rec.get("projectName"))[0],
                    "agency": scrub_contact(rec.get("nameOfUserAgency"))[0],
                    "sector": rec.get("sector") or "", "cat": rec.get("category"),
                    "auth": auth if auth in B.AUTHORITIES else None,
                    "cert": cert}

    def after_read(text: str) -> bool:
        try:
            when = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return False
        if when.tzinfo is None:            # app_updated_on is IST-local
            when = when.replace(tzinfo=IST)
        return when >= read_at

    per_state = defaultdict(Counter)
    field_counts: Counter = Counter()
    missing, extra, moved = [], [], []
    for pid, s in src.items():
        st = s["state"].upper()
        per_state[st]["source"] += 1
        if pid not in site_rows:
            late = after_read(s["upd"]) or s["date"] >= read_at.astimezone(IST).date().isoformat()
            per_state[st]["missing_since_read" if late else "missing"] += 1
            if not late:
                missing.append({"id": pid, **s})
        else:
            site = site_rows[pid]
            fields = [k for k in FIELDS if (site[k] or "") != (s[k] or "")]
            if site["state"].upper() != st:
                fields.append("state")
            if not fields:
                continue
            late = after_read(s["upd"])
            per_state[st]["changed_since_read" if late else "fields_differ"] += 1
            for k in fields:
                field_counts[(k, late)] += 1
            if not late:
                moved.append({"id": pid, "fields": {k: [site.get(k), s.get(k) if k != "state" else st] for k in fields},
                              "upd": s["upd"]})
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
        "fields_differ": moved[:1000], "fields_differ_count": len(moved),
        "field_counts": {f"{k}{' (changed since read)' if late else ''}": n for (k, late), n in field_counts.items()},
        "repeated_count": len(repeated),
        "repeated": dict(list(repeated.items())[:300]),
        "differ_repeated": sorted(m["id"] for m in moved if m["id"] in repeated),
    }
    lines = [f"## People & Consent against PARIVESH, read {started:%Y-%m-%d %H:%M} UTC",
             f"Site last read the register at {fresh_site['checked_at']}.",
             f"Source: {len(src):,} proposals; site: {len(site_rows):,}.",
             f"Sectors that could not be read: {len(failed)} {failed or ''}",
             f"Missing from the site (filed before its read): {len(missing)}; "
             f"on the site but not in the source: {len(extra)}; "
             f"fields differ (not explained by a later change): {len(moved)}.",
             f"Fields compared on every proposal: {', '.join(FIELDS)}, state. "
             f"Differences by field: {report['field_counts'] or 'none'}",
             f"Proposals the register answers with more than one different record: {len(repeated)}; "
             f"{len(report['differ_repeated'])} of the {len(moved)} differing proposals are among them.", "",
             "| State | source | site | missing | not in source | fields differ | newer than site's read |",
             "|---|---|---|---|---|---|---|"]
    for st, c in sorted(per_state.items()):
        lines.append(f"| {st} | {c['source']} | {c['site']} | {c['missing']} | {c['not_in_source']} | "
                     f"{c['fields_differ']} | {c['missing_since_read'] + c['changed_since_read']} |")
    write(out, "consent", report, lines)
    return report


# ---------------------------------------------------------------- meal

def audit_meal(out: Path, minutes: int, parts: tuple[str, ...] = ("states", "flags", "national"),
               shard: tuple[int, int] = (0, 1)) -> dict:
    """Compare the site with mdmhp ("states" for its tables, "flags" for the
    flagged schools) and the national AMS ("national").

    Each part can run on its own runner at the same time, and each can be
    split (`shard` i/n: States by position for "states" and "national",
    schools by code for "flags"), each runner its own address, budget and
    routes; with one part the report is written under its own name. The
    all-States tables are compared by the first slice only.
    """
    first = shard[0] == 0
    sys.path.insert(0, str(ROOT / "scripts" / "meal_claims"))
    sys.path.insert(0, str(ROOT / "scripts" / "education"))
    import reader as RD      # noqa: E402
    import sync as SY        # noqa: E402
    import ams as AMS        # noqa: E402
    import ams_sync as AS    # noqa: E402
    import build_data as BD  # noqa: E402

    samples = out / "samples"
    samples.mkdir(parents=True, exist_ok=True)
    deadline = time.time() + minutes * 60
    host = RD.Host(budget=MEAL_BUDGET, deadline=deadline, relay=SY.indian_route)
    today = dt.datetime.now(IST).date()
    days = [today - dt.timedelta(days=n) for n in (1, 2, 3)]

    site_states = site_json("/data/instruments/meal-claims/states.json")
    # Paired by the source's State code: the State table spells several
    # names its own way ("DNH & DAMAN AND DIU").
    site_by = {s["st"]: s for s in site_states["states"]}
    site_days = {s["st"]: {d[0]: d for d in s["series"]} for s in site_states["states"]}
    report: dict = {"part": "meal", "site_day": site_states["day"], "states": {}, "notes": []}

    probes: list = []
    national: dict = {}
    if "states" in parts:
        # 1. The State table, every State, three days, against the site's series
        src_states: dict[str, dict] = {}
        for day in (days + [dt.date.fromisoformat(site_states["day"])]) if first else []:
            try:
                rows = host.state_table(day)
            except Exception as e:  # noqa: BLE001 - recorded, the audit goes on
                report["notes"].append(f"state table {day}: {type(e).__name__}: {e}")
                continue
            for r in rows:
                k = r["st"] or norm(r["name"])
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
        # A State whose figures come from its district tables (Rajasthan) has
        # no row in the source's State table, and is checked district by district.
        report["states_only_on_site"] = sorted(s["name"] for k, s in site_by.items()
                                               if first and k not in src_states and not s.get("from_districts"))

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

        # 3. Every district and block table, on the day the site shows for it
        report["areas"] = compare_areas(host, site_states, deadline, shard)

    if "flags" in parts:
        # Every flag of this month against the school's own month on the source
        codes = {name: st for st, (name, _) in RD.STATES.items()}
        report["flags"] = compare_flags(host, site_states["day"], deadline, codes, shard)

    if "national" in parts:
        # 3. The national system: every State's row, and Delhi's district table
        nat = site_json("/data/instruments/meal-claims/national.json")
        # The site writes the source's names out (BD.national_name); pair on that.
        nat_days = {s["name"]: {d[0]: d for d in s["series"]} for s in nat["states"]}
        source_name: dict[str, str] = {}
        last_body: list[str] = []
        real_parse = AMS.parse

        def keep(body: str):
            last_body[:] = [body]
            return real_parse(body)
        AMS.parse = keep
        new_flow = AS.route_flows(say=lambda m: report["notes"].append(m))
        national: dict = {}
        flow = None
        for attempt in range(20):
            flow = new_flow()
            if flow is None:
                break
            try:
                # The site's own latest two days: after midnight IST the source
                # already shows a day the site has not read yet.
                site_day = dt.date.fromisoformat(nat["day"])
                for day in (site_day, site_day - dt.timedelta(days=1)):
                    top = flow.states(day)
                    for r in top["rows"]:
                        source_name[BD.national_name(r["name"])] = r["name"]
                        got = nat_days.get(BD.national_name(r["name"]), {}).get(day.isoformat())
                        national.setdefault(r["name"], {})[day.isoformat()] = {
                            "source": [r["schools"], r["reported"], r["meals"]],
                            "site": got[1:4] if got else None}
                break
            except Exception as e:  # noqa: BLE001 - a lost route: try another
                report["notes"].append(f"national attempt {attempt}: {type(e).__name__}: {e}")
        report["national"] = national if first else {}
        # Every State's district table, on the day the site shows its districts
        report["national_districts"] = {}
        flow = None
        for st in nat["states"][shard[0]::shard[1]]:
            # A State with no district table on the site is asked for the
            # latest day too: the answer says whose gap it is (Delhi's is
            # the source's error page).
            name, day = st["name"], st.get("district_day") or nat["day"]
            mine = {norm(d["name"]): d for d in st.get("districts") or []}
            # Free routes die mid-read; six tries left eight States unchecked
            # on 2026-12-11, so a State is given up only after twenty.
            for attempt in range(20):
                flow = flow or new_flow()
                if flow is None:
                    break
                try:
                    page = flow.districts(dt.date.fromisoformat(day), source_name.get(name, name.upper()))
                    diffs = []
                    for r in page["rows"]:
                        got = mine.get(norm(r["name"]))
                        want = [r[k] for k in AREA_KEYS_AMS]
                        have = [got.get(k) for k in AREA_KEYS_AMS] if got else None
                        if have != want:
                            diffs.append({"district": r["name"], "source": want, "site": have})
                    only_site = sorted(set(mine) - {norm(r["name"]) for r in page["rows"]})
                    report["national_districts"][name] = {"day": day, "districts": len(page["rows"]),
                                                          "differ": diffs, "only_on_site": only_site}
                    break
                except Exception as e:  # noqa: BLE001 - a lost route or an unreadable page
                    report["national_districts"][name] = {"day": day, "error": f"{type(e).__name__}: {e}"}
                    if last_body:
                        (samples / f"ams_{norm(name)}_unreadable.html").write_text(last_body[0], encoding="utf-8")
                    flow = None
    report["requests"] = {"mdmhp": host.sent}

    lines = [f"## Meal Claims Check against the sources, read {dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M} UTC",
             f"Site's latest day: {site_states['day']}."]
    if "states" in parts:
        lines += ["", "### mdmhp State table (schools listed, reported, meals): source / site", "",
                  "| State | " + " | ".join(d.isoformat() for d in days) + " | site's day |",
                  "|---|" + "---|" * (len(days) + 1)]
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
        lines += ["", "### Every district and block table: rows checked, rows that differ", ""]
        for name, e in sorted(report["areas"].items()):
            lines.append(f"- {name}: {e.get('districts', 0)} districts, {e.get('blocks', 0)} blocks checked; "
                         f"{len(e.get('differ', []))} differ; {e.get('errors') or e.get('error') or 'no errors'}")
            for d in e.get("differ", [])[:5]:
                lines.append(f"  - {d.get('district') or d.get('block')} {d['day']}: source {d['source']} / site {d['site']}")
    if "flags" in parts:
        fl = report["flags"]
        lines += ["", f"### Flags of {fl['month']} against each school's own month: "
                  f"{fl.get('checked', 0)} of {fl.get('schools', fl.get('flags'))} schools checked, "
                  f"{len(fl.get('differ', []))} figures differ. {fl.get('note', '')} {fl.get('errors', [])[:3]}"]
        for d in fl.get("differ", [])[:15]:
            lines.append(f"  - {d}")
    if "national" in parts:
        lines += ["", "### National system, all States: source / site", ""]
        for name, by in sorted(national.items()):
            lines.append(f"- {name}: " + "; ".join(f"{d} {c['source']} / {c['site'] or 'none'}" for d, c in sorted(by.items())))
        lines += ["", "### National district tables, every State"]
        for name, e in sorted(report["national_districts"].items()):
            lines.append(f"- {name} ({e['day']}): " + (e["error"] if "error" in e else
                         f"{e['districts']} districts, {len(e['differ'])} differ, on site only: {e['only_on_site'] or 'none'}"))
            for d in (e.get("differ") or [])[:5]:
                lines.append(f"  - {d}")
    lines += ["", f"Notes: {report['notes'][:20]}"]
    name = ("meal" if "states" in parts else "meal-national" if "national" in parts else "meal-flags")
    if shard[1] > 1:
        name += f"-{shard[0]}" if name != "meal" else f"-states-{shard[0]}"
    write(out, name, report, lines)
    return report


# Every flagged school of the month is one request: about 1,550 in December,
# with the area tables about 2,000, inside the 5,000 a night the sync may send.
MEAL_BUDGET = 2600
AREA_KEYS = ("schools", "enr_filed", "enrolled", "reported", "meals")
AREA_KEYS_AMS = ("schools", "reported", "enrolled", "meals")


def compare_areas(host, site_states: dict, deadline: float, shard: tuple[int, int] = (0, 1)) -> dict:
    """Each State's district table and each district's block table, read from
    the source for the day the site shows, compared row by row; with `shard`
    (i, n), the States at positions i modulo n."""
    out: dict = {}
    for st_row in site_states["states"][shard[0]::shard[1]]:
        st = st_row["st"]
        try:
            state = site_json(f"/data/instruments/meal-claims/state/{st}.json")
        except Exception as e:  # noqa: BLE001
            out[st_row["name"]] = {"error": f"site file: {e}"}
            continue
        entry = out.setdefault(st_row["name"], {"districts": 0, "blocks": 0, "differ": [], "errors": []})
        by_day: dict[str, list] = defaultdict(list)
        for d in state["districts"]:
            by_day[d["day"]].append(d)
        for day, mine in by_day.items():
            if time.time() > deadline:
                entry["errors"].append("out of time")
                break
            try:
                rows = {r["code"]: r for r in host.districts(st, dt.date.fromisoformat(day))}
            except Exception as e:  # noqa: BLE001
                entry["errors"].append(f"districts {day}: {type(e).__name__}: {e}")
                continue
            for d in mine:
                entry["districts"] += 1
                src = rows.get(d["dc"])
                want = [src[k] for k in AREA_KEYS] if src else None
                have = [d[k] for k in AREA_KEYS]
                if want != have:
                    entry["differ"].append({"district": d["name"], "day": day, "source": want, "site": have})
                for b_day in sorted({b["day"] for b in d["blocks"]}):
                    try:
                        brows = {r["code"]: r for r in host.blocks(st, d["dc"], dt.date.fromisoformat(b_day))}
                    except Exception as e:  # noqa: BLE001
                        entry["errors"].append(f"blocks {d['dc']} {b_day}: {type(e).__name__}: {e}")
                        continue
                    for b in d["blocks"]:
                        if b["day"] != b_day:
                            continue
                        entry["blocks"] += 1
                        src = brows.get(b["bc"])
                        want = [src[k] for k in AREA_KEYS] if src else None
                        have = [b[k] for k in AREA_KEYS]
                        if want != have:
                            entry["differ"].append({"block": f"{d['name']} / {b['name']}", "day": b_day,
                                                    "source": want, "site": have})
    return out


def compare_flags(host, site_day: str, deadline: float, codes: dict[str, str],
                  shard: tuple[int, int] = (0, 1)) -> dict:
    """The meals each flag of the site's month quotes, against the same
    school's month as the source serves it now (only the current month is
    served, so earlier months cannot be checked this way). `codes` maps a
    State's name to its code on the source: a school code's first digits are
    not it (Himachal's schools begin 20 and 21, its code is 02). `shard` (i, n)
    checks the schools whose code is i modulo n."""
    import csv
    import io
    month = site_day[:7]
    req = urllib.request.Request(f"{SITE}/data/instruments/meal-claims/flags/{month}.csv",
                                 headers={"User-Agent": "whitespace-source-audit"})
    with urllib.request.urlopen(req, timeout=120) as r:
        rows = list(csv.DictReader(io.StringIO(r.read().decode("utf-8"))))
    if dt.datetime.now(IST).strftime("%Y-%m") != month:
        return {"month": month, "note": "the source serves only the current month", "flags": len(rows)}
    by_school: dict[tuple, list] = defaultdict(list)
    for row in rows:
        if row["still_stands"] == "yes" and int(row["school_code"]) % shard[1] == shard[0]:
            by_school[(codes[row["state"]], row["school_code"], row["shift"])].append(row)
    checked, differ, errors = 0, [], []
    for (st, code, shift), flags in by_school.items():
        if time.time() > deadline or not host.can_send():
            errors.append(f"stopped with {len(by_school) - checked} schools unchecked")
            break
        try:
            m = host.school_month(st, code, shift)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{code}-{shift}: {type(e).__name__}: {e}")
            continue
        checked += 1
        for f in flags:
            day = int(f["date"][8:])
            served = m["meals"][day - 1] if day <= len(m["meals"]) else None
            if f["meals_reported"] and served != int(f["meals_reported"]):
                differ.append({"school": f"{code}-{shift}", "date": f["date"], "flag": f["flag"],
                               "site_meals": int(f["meals_reported"]), "source_meals": served})
    return {"month": month, "shard": f"{shard[0]}/{shard[1]}", "schools": len(by_school),
            "checked": checked, "differ": differ, "errors": errors[:30]}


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
    ap.add_argument("--only", choices=["states", "flags", "national"],
                    help="meal: one part only (the workflow runs them side by side)")
    ap.add_argument("--shard", default="0/1", help="meal: I/N, this runner's slice (States by position, flagged schools by code)")
    a = ap.parse_args()
    if a.part == "consent":
        audit_consent(a.out, a.minutes)
    else:
        i, n = (int(x) for x in a.shard.split("/"))
        if not 0 <= i < n:
            ap.error(f"--shard {a.shard}: I must be 0 to N-1")
        audit_meal(a.out, a.minutes, (a.only,) if a.only else ("states", "flags", "national"), (i, n))
    return 0


if __name__ == "__main__":
    sys.exit(main())
