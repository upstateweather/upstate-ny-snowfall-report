#!/usr/bin/env python3
"""Upstate New York Snowfall Report.

Reads National Weather Service (NWS) daily climate reports for five cities and
rebuilds the web page (site/index.html) when at least one city has had new
measurable snow. Uses only what comes with Python; nothing to install.
"""
import datetime as dt
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

# ---------------------------------------------------------------- SETTINGS
# Your GoatCounter code, for counting visitors. Example: "upstateweather"
# Leave it as "" for no counter.
VISITOR_CODE = ""

# Snow of at least this many inches in any one city counts as snowfall.
MEASURABLE = 0.1

# City: report ID, normal full-season snowfall (1991-2020), record, its season
CITIES = {
    "Binghamton": ("BGM", 86.5, 135.2, "2016-17"),
    "Syracuse":   ("SYR", 127.8, 192.1, "1992-93"),
    "Rochester":  ("ROC", 102.0, 161.7, "1959-60"),
    "Albany":     ("ALB", 59.2, 112.5, "1970-71"),
    "Buffalo":    ("BUF", 95.4, 199.4, "1976-77"),
}
# -------------------------------------------------------- END OF SETTINGS

ROOT = Path(__file__).resolve().parent
ARCHIVE = "https://mesonet.agron.iastate.edu/cgi-bin/afos/retrieve.py"
BACKUP = "https://api.weather.gov/products/types/CLI/locations/"
AGENT = "UpstateNewYorkSnowfallReport/1.0 (github.com/upstateweather)"
DAY = dt.timedelta(days=1)


# ---------- reading the NWS reports
def number(token):
    """'7.3' -> 7.3, 'T' (trace) -> 'T', 'MM' (missing) or anything else -> None"""
    if token == "T":
        return "T"
    match = re.fullmatch(r"(-?\d+(?:\.\d+)?)R?", token or "")
    return float(match.group(1)) if match else None


def parse_reports(text):
    """Return {date: values} using only final overnight reports.

    Afternoon and evening reports have a TODAY row and can still change, so
    only reports with a YESTERDAY row are used. If a day was reissued, the
    latest version wins.
    """
    found = {}
    for part in re.split(r"(?m)^(?=CLIMATE REPORT)", text.replace("\r", "")):
        day = re.search(r"CLIMATE SUMMARY FOR\s+([A-Z]+ \d{1,2},? \d{4})", part)
        snow = re.search(r"(?m)^SNOWFALL \(IN\)[^\n]*\n((?:[ \t]+\S[^\n]*\n?)+)", part)
        if not day or not snow:
            continue
        date = dt.datetime.strptime(day.group(1).replace(",", ""), "%B %d %Y").date()
        rows = {}
        for line in snow.group(1).splitlines():
            row = re.match(r"\s*(YESTERDAY|SINCE JUL 1)\s+(.*)", line)
            if row:
                rows[row.group(1)] = row.group(2).split()
        if "YESTERDAY" not in rows or "SINCE JUL 1" not in rows:
            continue
        season = rows["SINCE JUL 1"]
        whole = len(season) == 4      # observed, normal, departure, last year
        issued = re.search(
            r"(?m)^\s*(\d{1,2})(\d\d) (AM|PM) E[SD]T \w{3} (\w{3} \d{1,2} \d{4})", part)
        stamp = dt.datetime.min
        if issued:
            hour = int(issued.group(1)) % 12 + (12 if issued.group(3) == "PM" else 0)
            stamp = dt.datetime.strptime(issued.group(4), "%b %d %Y") + dt.timedelta(
                hours=hour, minutes=int(issued.group(2)))
        values = {
            "snow": number(rows["YESTERDAY"][0]),
            "total": number(season[0]),
            "normal": number(season[1]) if whole else None,
            "last": number(season[3]) if whole else None,
        }
        if date not in found or stamp >= found[date][0]:
            found[date] = (stamp, values)
    return {date: values for date, (stamp, values) in found.items()}


def download(url):
    request = urllib.request.Request(url, headers={"User-Agent": AGENT})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=60) as reply:
                return reply.read().decode("utf-8", "replace")
        except OSError:
            if attempt == 2:
                raise
            time.sleep(10 * (attempt + 1))


def fetch_city(code, start, end):
    """Reports for one city, from the Iowa State archive or, failing that, NWS."""
    try:
        reports, first = {}, start
        while first <= end + DAY:
            last = min(first + 31 * DAY, end + 2 * DAY)
            reports.update(parse_reports(download(ARCHIVE + "?" + urllib.parse.urlencode({
                "pil": "CLI" + code, "fmt": "text", "limit": 9999,
                "sdate": first.isoformat(), "edate": last.isoformat()}))))
            first = last
            time.sleep(1)
        if reports:
            return reports
        print(f"  {code}: the archive had no reports, trying NWS directly")
    except OSError as problem:
        print(f"  {code}: archive problem ({problem}), trying NWS directly")
    listing = json.loads(download(BACKUP + code))["@graph"]
    texts = [json.loads(download(item["@id"]))["productText"] for item in listing[:20]]
    return parse_reports("\n".join(texts))


# ---------- seasons and saved data
def season_of(date):
    year = date.year if date.month >= 7 else date.year - 1
    return f"{year}-{(year + 1) % 100:02d}"


def amount(value):
    return 0.0 if value in (None, "T") else value


def load(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    text = data if isinstance(data, str) else json.dumps(data, indent=1, sort_keys=True) + "\n"
    if not path.exists() or path.read_text() != text:
        path.write_text(text)


def merge(seasons, reports, start, end):
    """Add new snow days, and pick up any corrections to recent ones."""
    date = start
    while date <= end:
        today = {c: r[date] for c, r in reports.items() if date in r}
        name, key = season_of(date), date.isoformat()
        days = seasons.get(name, {}).get("days", {})
        old = days.get(key, {})
        # Keep what was saved for a city whose report is missing this time.
        day = {c: today.get(c) or old.get(c) for c in CITIES if today.get(c) or old.get(c)}
        if any(amount(v["snow"]) >= MEASURABLE for v in day.values()):
            season = seasons.setdefault(name, {"days": {}})
            season["days"][key] = day
        elif today:
            days.pop(key, None)
        if (date.month, date.day) == (6, 30) and name in seasons:
            for city, values in today.items():
                if values["total"] is not None:
                    seasons[name].setdefault("final", {})[city] = values["total"]
        date += DAY


def standings(season, reports):
    """One row per city, as of the latest snow day, most snow first."""
    latest = max(season["days"])
    rows = []
    for city in CITIES:
        row = dict(season["days"][latest].get(city) or {})
        row.update(city=city, as_of=latest)
        if row.get("total") is None:            # that report is missing or blank
            choices = {d.isoformat(): v for d, v in reports.get(city, {}).items()
                       if d.isoformat() < latest and season_of(d) == season["name"]}
            choices.update({d: v[city] for d, v in season["days"].items()
                            if d < latest and city in v})
            choices = {d: v for d, v in choices.items() if v["total"] is not None}
            if choices:
                newest = max(choices)
                row.update(choices[newest], snow=row.get("snow"), as_of=newest)
        rows.append(row)
    rows.sort(key=lambda r: (r.get("total") is None, -amount(r.get("total")), r["city"]))
    return latest, rows


def finals(season):
    """Full-season totals: the June 30 report, or the last snow day's total."""
    totals = {}
    for key in sorted(season["days"]):
        for city, values in season["days"][key].items():
            if values["total"] is not None:
                totals[city] = values["total"]
    totals.update(season.get("final", {}))
    return totals


# ---------- the web page
def show(value, plus=False):
    if value is None:
        return "n/a"
    if value == "T":
        return "T"
    return f"{value:+.1f}" if plus else f"{value:.1f}"


def gap(value, normal):
    if value is None or normal is None:
        return "n/a"
    return show(round(amount(value) - amount(normal), 1), plus=True)


def long_date(key):
    date = dt.date.fromisoformat(str(key))
    return f"{date:%B} {date.day}, {date.year}"


def short_date(key):
    date = dt.date.fromisoformat(str(key))
    return f"{date:%b} {date.day}"


def table(headings, rows):
    out = ["<div class=\"wide\"><table>", "<tr>" + "".join(f"<th>{h}</th>" for h in headings) + "</tr>"]
    for row in rows:
        out.append("<tr>" + f"<th>{row[0]}</th>" + "".join(f"<td>{c}</td>" for c in row[1:]) + "</tr>")
    return "\n".join(out + ["</table></div>"])


STYLE = """
body{margin:0;background:#fff;color:#14202b;font:17px/1.5 -apple-system,"Helvetica Neue",Arial,sans-serif}
.top{background:#123a5e;color:#fff;padding:16px}
.top h1{margin:0;font-size:27px;line-height:1.2}
.top p{margin:4px 0 0}
.in{max-width:760px;margin:0 auto}
.main{padding:14px 16px 40px}
.when{margin:0 0 2px;font-size:19px}
.small{margin:0 0 12px;color:#465563;font-size:15px}
.note{background:#fff3cd;color:#4d3a00;padding:10px 12px;margin:0 0 12px}
h2{margin:32px 0 8px;font-size:21px;line-height:1.25}
.wide{overflow-x:auto;-webkit-overflow-scrolling:touch}
table{border-collapse:collapse;width:100%}
th,td{padding:8px 7px;border-bottom:1px solid #ccd6df;text-align:right;white-space:nowrap}
tr:first-child th{vertical-align:bottom;white-space:normal;background:#e6eff7;font-size:15px;line-height:1.25}
th:first-child{text-align:left}
th span{white-space:nowrap}
td{font-variant-numeric:tabular-nums}
@media (max-width:480px){body{font-size:15px}th,td{padding:7px 3px}th span{white-space:normal}tr:first-child th{font-size:11.5px}.top h1{font-size:23px}}
"""


def page(seasons, reports, today, notice):
    names = sorted(n for n in seasons if seasons[n]["days"])
    if not names:
        return None
    name = names[-1]
    season = dict(seasons[name], name=name)
    latest, rows = standings(season, reports)
    over = season_of(today) != name
    out = []
    if notice:
        out.append(f"<p class=\"note\">{html.escape(notice)}</p>")

    if over:
        total = finals(season)
        order = sorted(CITIES, key=lambda c: (c not in total, -amount(total.get(c)), c))
        out.append(f"<p class=\"when\"><b>Final {name} season results</b></p>")
        out.append(f"<p class=\"small\">Last measurable snow: {long_date(latest)}. The "
                   f"{season_of(today)} report begins with the first measurable snow of the "
                   "new season. All figures are inches.</p>")
        out.append(table(
            ["City", "Season total", "Normal season", "Above or below"],
            [[c, f"<b>{show(total.get(c))}</b>", show(CITIES[c][1]), gap(total.get(c), CITIES[c][1])]
             for c in order]))
    else:
        out.append(f"<p class=\"when\">Last updated for snowfall on: <b>{long_date(latest)}</b></p>")
        out.append(f"<p class=\"small\">{name} season. This page changes only after new measurable "
                   "snow. All figures are inches.</p>")
        body, late = [], []
        for r in rows:
            city = r["city"]
            if r["as_of"] != latest and r.get("total") is not None:
                city += "*"
                late.append(f"{r['city']} total is through {long_date(r['as_of'])}")
            body.append([city, f"<b>{show(r.get('total'))}</b>", show(r.get("snow")),
                         show(r.get("normal")), gap(r.get("total"), r.get("normal")), show(r.get("last"))])
        out.append(table(["City", "Season total", f"Latest snow <span>({short_date(latest)})</span>",
                          f"Normal through <span>{short_date(latest)}</span>", "Above or below",
                          f"Last year through <span>{short_date(latest)}</span>"], body))
        if late:
            out.append(f"<p class=\"small\">* {'; '.join(late)}. The newer report was missing.</p>")

    order = [r["city"] for r in rows]
    out.append(f"<h2>Snow days, {name} season</h2>")
    out.append("<p class=\"small\">Every day with at least 0.1 inch in one or more cities, newest first.</p>")
    out.append(table(["Date"] + order, [
        [short_date(key)] + [show((season["days"][key].get(c) or {}).get("snow")) for c in order]
        for key in sorted(season["days"], reverse=True)]))

    older = [n for n in reversed(names) if n != name]
    if older:
        out.append("<h2>Past seasons</h2>")
        out.append("<p class=\"small\">Final totals. The highest total each season is in bold.</p>")
        body = []
        for n in older:
            total = finals(seasons[n])
            top = max(amount(v) for v in total.values())
            body.append([n] + [f"<b>{show(total.get(c))}</b>" if amount(total.get(c)) == top > 0
                               else show(total.get(c)) for c in CITIES])
        out.append(table(["Season"] + list(CITIES), body))

    records = {c: (CITIES[c][2], CITIES[c][3]) for c in CITIES}
    for n in names:
        for c, value in finals(seasons[n]).items():
            if amount(value) > records[c][0]:
                records[c] = (value, n)
    out.append("<h2>Normal and record seasons</h2>")
    out.append(table(["City", "Normal season", "Snowiest season"], [
        [c, show(CITIES[c][1]), f"{show(records[c][0])} ({records[c][1]})"] for c in CITIES]))

    out.append("""<h2>What the terms mean</h2>
<p><b>Season total:</b> snowfall since July 1, the day the National Weather Service starts each snow season.<br>
<b>Normal through:</b> the average snowfall from July 1 through the date shown, from the years 1991 to 2020.
It stays at that date until the next snowfall.<br>
<b>Above or below:</b> the season total minus the normal.<br>
<b>Last year through:</b> last season's snowfall through the same date.<br>
<b>T (trace):</b> snow was seen, but there was too little to measure.<br>
<b>n/a:</b> the figure was missing from the report.</p>
<h2>About this page</h2>
<p>The figures come from the National Weather Service daily climate reports for each city, read through
the <a href="https://mesonet.agron.iastate.edu/">Iowa Environmental Mesonet</a> archive at Iowa State
University. New reports are checked every morning from October through April and once a month from May
through September. Recent figures are preliminary, and the Weather Service may correct them later.
Because of late corrections, the snow days may not add up exactly to the season total.</p>
<p><b>This is not an official National Weather Service page.</b> For forecasts and warnings, go to
<a href="https://www.weather.gov/">weather.gov</a>.</p>""")
    if VISITOR_CODE:
        path = urllib.parse.quote("/upstate-ny-snowfall-report", safe="")
        out.append(f"<img src=\"https://{html.escape(VISITOR_CODE)}.goatcounter.com/count?p={path}\" "
                   "alt=\"\" width=\"1\" height=\"1\">")

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Upstate New York Snowfall Report</title>
<meta name="description" content="Season snowfall for Binghamton, Syracuse, Rochester, Albany and Buffalo. A summary of National Weather Service data.">
<style>{STYLE}</style>
</head>
<body>
<div class="top"><div class="in">
<h1>Upstate New York Snowfall Report</h1>
<p>A summary of National Weather Service data</p>
</div></div>
<div class="main"><div class="in">
{chr(10).join(out)}
</div></div>
</body>
</html>
"""


# ---------- one run
def run(today, fetch=fetch_city, root=ROOT):
    """Returns a list of problems. An empty list means all went well."""
    data = root / "data"
    seasons = {p.stem: load(p, {}) for p in data.glob("????-??.json")}
    checked = load(data / "last-check.json", {}).get("date")
    yesterday = today - DAY
    if checked:
        start = min(today - 10 * DAY, dt.date.fromisoformat(checked) - 7 * DAY)
    else:
        start = dt.date(int(season_of(yesterday)[:4]), 7, 1)
    print(f"Reading reports for {start} through {yesterday}")

    trouble = load(data / "trouble.json", {})
    reports, problems = {}, []
    for city, (code, *_) in CITIES.items():
        try:
            reports[city] = {d: v for d, v in fetch(code, start, yesterday).items()
                             if start <= d <= yesterday}
        except Exception as problem:            # one bad city must not stop the rest
            print(f"  {city}: {problem}")
            reports[city] = {}
        newest = max(reports[city], default=None)
        print(f"  {city}: {len(reports[city])} reports, newest {newest}")
        if newest is None or newest < yesterday - DAY:
            trouble.setdefault(city, today.isoformat())
            problems.append(f"No recent report for {city} (newest: {newest})")
        else:
            trouble.pop(city, None)

    merge(seasons, reports, start, yesterday)
    for name, season in seasons.items():
        save(data / f"{name}.json", season)
        for city in CITIES:                     # do the daily figures add up?
            added = round(sum(amount((d.get(city) or {}).get("snow")) for d in season["days"].values()), 1)
            total = amount(finals(season).get(city)) if season["days"] else 0
            if abs(added - total) >= 0.05:
                print(f"  Note: {name} {city} snow days add up to {added}, but the season total is {total}")

    late = [c for c, since in trouble.items() if (today - dt.date.fromisoformat(since)).days >= 3]
    notice = (f"New Weather Service reports have not been received for {', '.join(sorted(late))}, "
              "so the figures below may be out of date.") if late else ""
    save(data / "trouble.json", trouble)

    text = page(seasons, reports, today, notice)
    if text is None:
        text = ("<!DOCTYPE html><meta charset=\"utf-8\"><title>Upstate New York Snowfall Report</title>"
                "<h1>Upstate New York Snowfall Report</h1><p>No measurable snow yet this season.</p>")
    save(root / "site" / "index.html", text)

    # A dated note at least every 25 days shows GitHub the project is active;
    # it turns off timers in public projects after 60 quiet days.
    if not problems and (not checked or (today - dt.date.fromisoformat(checked)).days >= 25):
        save(data / "last-check.json", {"date": today.isoformat()})
    return problems


if __name__ == "__main__":
    issues = run(dt.datetime.now(ZoneInfo("America/New_York")).date())
    for issue in issues:
        print(f"::warning::{issue}")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as handle:
            handle.write(f"problem={'yes' if issues else 'no'}\n")
    elif issues:
        sys.exit(1)
