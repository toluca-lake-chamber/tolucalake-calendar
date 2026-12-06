#!/usr/bin/env python3
"""Build the Toluca Lake Community Calendar.

Reads the public feeds (Chamber, HOA, Neighborhood Council), the Google Sheet
(manual events and recurring rules) if configured, merges them, and writes
index.html and calendar.ics. Runs nightly in GitHub Actions; can also be run by hand.
"""
import csv, hashlib, html, io, json, os, re, sys, urllib.request, urllib.parse
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(ROOT)
LA = ZoneInfo("America/Los_Angeles")
CFG = json.load(open("data/config.json", encoding="utf-8"))
UA = "Mozilla/5.0"
TODAY = datetime.now(LA).date()
WINDOW_BACK = TODAY - timedelta(days=14)
WINDOW_FWD = TODAY + timedelta(days=548)  # about 18 months


def fetch(url, timeout=30):
    import time
    last = None
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/calendar,text/csv,*/*"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as ex:
            last = ex
            time.sleep(2 * (attempt + 1))
    raise last


def unesc(s):
    return re.sub(r"\\([,;nN\\])", lambda m: "\n" if m.group(1) in "nN" else m.group(1), s)


def parse_ics(txt, src):
    txt = txt.replace("\r\n", "\n")
    txt = re.sub(r"\n[ \t]", "", txt)
    out = []
    for blk in re.findall(r"BEGIN:VEVENT\n(.*?)\nEND:VEVENT", txt, re.S):
        f = {}
        for ln in blk.split("\n"):
            if ":" not in ln:
                continue
            k, v = ln.split(":", 1)
            f.setdefault(k.split(";")[0], (k, v))
        if "DTSTART" not in f or "SUMMARY" not in f:
            continue

        def conv(key):
            if key not in f:
                return None, None, False
            params, raw = f[key]
            raw = raw.strip()
            if "VALUE=DATE" in params or len(raw) == 8:
                d = datetime.strptime(raw[:8], "%Y%m%d").date()
                return d, None, True
            dt = datetime.strptime(raw[:15], "%Y%m%dT%H%M%S")
            if raw.endswith("Z"):
                dt = dt.replace(tzinfo=timezone.utc).astimezone(LA)
            return dt.date(), dt.strftime("%H:%M"), False

        d, t, allday = conv("DTSTART")
        de, te, _ = conv("DTEND")
        e = {
            "src": src,
            "title": unesc(f["SUMMARY"][1]).strip(),
            "date": d.isoformat(),
            "time": None if allday else t,
            "etime": None if allday else te,
            "end": de.isoformat() if de else None,
            "place": unesc(f["LOCATION"][1]).replace("\n", ", ").strip()[:120] if "LOCATION" in f else "",
            "url": unesc(f["URL"][1]).strip() if "URL" in f else "",
            "uid": f["UID"][1].strip() if "UID" in f else "",
        }
        out.append(e)
    return out


def load_feed(name, url):
    cache = f"data/cache_{name}.json"
    try:
        evs = parse_ics(fetch(url), name)
        json.dump(evs, open(cache, "w", encoding="utf-8"), indent=0)
        return evs, True
    except Exception as ex:  # keep the last good copy
        print(f"WARN feed {name} failed: {ex}", file=sys.stderr)
        try:
            return json.load(open(cache, encoding="utf-8")), False
        except Exception:
            return [], False


def nth_weekday(y, m, dow, n):
    d = date(y, m, 1)
    off = (dow - d.weekday()) % 7
    return d + timedelta(days=off + 7 * (n - 1))


def read_sheet(tab):
    sid = CFG.get("sheet_id", "")
    if not sid:
        return None
    url = f"https://docs.google.com/spreadsheets/d/{sid}/gviz/tq?tqx=out:csv&sheet={urllib.parse.quote(tab)}"
    try:
        txt = fetch(url)
        rd = csv.DictReader(io.StringIO(txt))
        if "Title" not in (rd.fieldnames or []):  # sign-in page or wrong tab, not data
            raise ValueError("sheet did not return the expected columns")
        return list(rd)
    except Exception as ex:
        print(f"WARN sheet tab {tab} failed: {ex}", file=sys.stderr)
        return None


def norm_time(s):
    s = (s or "").strip()
    if not s:
        return None
    for fmt in ("%H:%M", "%I:%M %p", "%I %p", "%I:%M%p", "%I%p", "%H:%M:%S"):
        try:
            return datetime.strptime(s.upper(), fmt).strftime("%H:%M")
        except ValueError:
            pass
    return None


def norm_date(s):
    s = (s or "").strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


GROUP_KEYS = {  # sheet group name -> page source key
    "chamber": "chamber", "toluca lake chamber": "chamber",
    "hoa": "hoa", "toluca lake hoa": "hoa",
    "gtlnc": "gtlnc", "neighborhood council": "gtlnc",
    "": "manual", "other": "manual", "other events": "manual",
}
EXTRA = []  # extra groups created from the sheet


def group_key(name):
    k = (name or "").strip().lower()
    if k in GROUP_KEYS:
        return GROUP_KEYS[k]
    slug = "g_" + re.sub(r"[^a-z0-9]+", "", k)[:20]
    if slug not in [g[0] for g in EXTRA] and len(EXTRA) < 4:
        EXTRA.append((slug, name.strip()))
    return slug if slug in [g[0] for g in EXTRA] else "manual"


def sheet_events():
    rows = read_sheet("Events")
    if rows is None:
        return None
    out = []
    for r in rows:
        title = (r.get("Title") or "").strip()
        d = norm_date(r.get("Date"))
        if not title or not d:
            continue
        if (r.get("Status") or "Approved").strip().lower() not in ("approved", "yes", "y", ""):
            continue
        t = norm_time(r.get("Start time"))
        te = norm_time(r.get("End time"))
        end = norm_date(r.get("End date")) or d
        out.append({
            "src": group_key(r.get("Group")), "title": title, "date": d.isoformat(),
            "time": t, "etime": te,
            "end": (end + timedelta(days=1)).isoformat() if not t and end != d else end.isoformat(),
            "place": (r.get("Place") or "").strip(), "url": (r.get("Link") or "").strip(),
            "featured": (r.get("Featured") or "").strip().lower() in ("yes", "y", "true", "x"),
        })
    return out


def recurring_rules():
    rows = read_sheet("Recurring")
    if rows is None:
        return json.load(open("data/recurring.json", encoding="utf-8"))
    rules = []
    wd = {"monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6}
    for r in rows:
        title = (r.get("Title") or "").strip()
        if not title or (r.get("Active") or "yes").strip().lower() in ("no", "n", "false"):
            continue
        try:
            nth = int(re.sub(r"\D", "", r.get("Which week (1-5)") or ""))
        except ValueError:
            continue
        dow = wd.get((r.get("Weekday") or "").strip().lower())
        if dow is None:
            continue
        skip = [int(x) for x in re.findall(r"\d+", r.get("Skip months (numbers)") or "")]
        rules.append({
            "src": group_key(r.get("Group")), "title": title, "nth": nth, "dow": dow,
            "time": norm_time(r.get("Start time")), "etime": norm_time(r.get("End time")),
            "place": (r.get("Place") or "").strip(), "url": (r.get("Link") or "").strip(),
            "skip": skip,
        })
    return rules


def expand(rules, existing):
    out = []
    for i in range(0, 19):
        y = TODAY.year + (TODAY.month - 1 + i) // 12
        m = (TODAY.month - 1 + i) % 12 + 1
        for r in rules:
            if m in r.get("skip", []):
                continue
            d = nth_weekday(y, m, r["dow"], r["nth"])
            if d < WINDOW_BACK or d > WINDOW_FWD:
                continue
            key = r["title"].lower()
            if any(e["src"] == r["src"] and e["date"] == d.isoformat() and ("board meeting" in e["title"].lower() or e["title"].lower() == key) for e in existing):
                continue
            out.append({"src": r["src"], "title": r["title"], "date": d.isoformat(), "time": r["time"], "etime": r["etime"],
                        "end": d.isoformat(), "place": r["place"], "url": r["url"], "recur": True})
    return out


def in_window(e):
    d = date.fromisoformat(e["end"] or e["date"])
    return WINDOW_BACK <= date.fromisoformat(e["date"]) <= WINDOW_FWD or d >= WINDOW_BACK and date.fromisoformat(e["date"]) <= WINDOW_FWD


def main():
    events, status = [], {}
    for name, url in CFG["feeds"].items():
        evs, ok = load_feed(name, url)
        status[name] = (len(evs), ok)
        events += evs
    events = [e for e in events if in_window(e)]
    seen, uniq = set(), []
    for e in events:  # drop repeats of the same event
        k = (e["src"], e["title"], e["date"], e["time"])
        if k not in seen:
            seen.add(k)
            uniq.append(e)
    events = uniq
    manual = sheet_events()
    if manual is None:
        manual = json.load(open("data/manual_fallback.json", encoding="utf-8"))
        status["sheet"] = "fallback"
    else:
        status["sheet"] = len(manual)
    events += [e for e in manual if in_window(e)]
    events += expand(recurring_rules(), events)
    ov = json.load(open("data/overrides.json", encoding="utf-8"))
    for e in events:
        o = ov.get(e.get("url") or "") or ov.get(e["title"] + "|" + e["date"])
        if o:
            e.update(o)
        e.pop("uid", None)
    events.sort(key=lambda e: (e["date"], e["time"] or "", e["title"]))
    json.dump(events, open("data/events.json", "w", encoding="utf-8"), indent=0, ensure_ascii=False)

    tpl = open("src/template.html", encoding="utf-8").read()
    tpl = tpl.replace("var EV=/*EVENTS*/[];", "var EV=" + json.dumps(events, ensure_ascii=False).replace("</", "<\\/") + ";")
    grp = ""
    for i, (k, n) in enumerate(EXTRA):
        grp += f'SRC.{k}={{n:{json.dumps(n)},c:"var(--c-x{i + 1})"}};on.{k}=true;'
    tpl = tpl.replace("/*GROUPS*/", grp)
    site = CFG["site_url"].rstrip("/") + "/"
    ics_url = site + "calendar.ics"
    tpl = tpl.replace("__ICS__", ics_url).replace("__WEBCAL__", "webcal://" + ics_url.split("://", 1)[1])
    tpl = tpl.replace("__GOOGLE__", "https://calendar.google.com/calendar/r?cid=" + urllib.parse.quote("webcal://" + ics_url.split("://", 1)[1], safe=""))
    stamp = datetime.now(LA).strftime("%B %-d, %Y")
    tpl = tpl.replace("Pulled from their public calendar feeds on December 5, 2026.", f"Updated nightly from their public calendar feeds. Last updated {stamp}.")
    noindex = '<meta name="robots" content="noindex">' if CFG.get("noindex", True) else ""
    head = ('<!doctype html>\n<html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
            'content="width=device-width,initial-scale=1,viewport-fit=cover">' + noindex +
            '<style>:root{color-scheme:light}body{margin:0}img{max-width:100%}[hidden]{display:none!important}</style>\n')
    assert tpl.count('<header class="band">') == 1
    page = head + tpl.replace('<header class="band">', '</head><body><header class="band">') + "\n</body></html>\n"
    open("index.html", "w", encoding="utf-8").write(page)
    open("calendar.ics", "w", encoding="utf-8", newline="").write(make_ics(events))
    print("built", len(events), "events", status)


def ics_esc(s):
    return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def fold(line):
    b = line.encode("utf-8")
    out, first = [], True
    while len(b) > 74:
        cut = 74 if first else 73
        while cut and (b[cut] & 0xC0) == 0x80:
            cut -= 1
        out.append(b[:cut].decode("utf-8"))
        b = b[cut:]
        first = False
    out.append(b.decode("utf-8"))
    return "\r\n ".join(out)


def make_ics(events):
    now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    names = {"chamber": "Toluca Lake Chamber", "hoa": "Toluca Lake HOA", "gtlnc": "Neighborhood Council", "manual": "Other events"}
    names.update(dict(EXTRA))
    L = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Toluca Lake Chamber of Commerce//Community Calendar//EN",
         "CALSCALE:GREGORIAN", "METHOD:PUBLISH", "X-WR-CALNAME:Toluca Lake Community Calendar", "X-WR-TIMEZONE:America/Los_Angeles"]
    for i, e in enumerate(events):
        d = date.fromisoformat(e["date"])
        L += ["BEGIN:VEVENT", "UID:" + hashlib.sha1((e["src"] + "|" + e["title"] + "|" + e["date"]).encode()).hexdigest()[:20] + "@tolucalake-calendar", f"DTSTAMP:{now}"]
        desc = [names.get(e["src"], "")]
        if e.get("time"):
            st = datetime.combine(d, datetime.strptime(e["time"], "%H:%M").time(), LA)
            en = st + timedelta(hours=1)
            if e.get("etime"):
                en = datetime.combine(date.fromisoformat(e["end"] or e["date"]), datetime.strptime(e["etime"], "%H:%M").time(), LA)
                if en <= st:
                    en = st + timedelta(hours=1)
            L += [f"DTSTART:{st.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}", f"DTEND:{en.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"]
        else:
            end = date.fromisoformat(e["end"]) if e.get("end") and e["end"] > e["date"] else d + timedelta(days=1)
            L += [f"DTSTART;VALUE=DATE:{d.strftime('%Y%m%d')}", f"DTEND;VALUE=DATE:{end.strftime('%Y%m%d')}"]
            if e.get("recur"):
                desc.append("Time to be confirmed.")
        L.append("SUMMARY:" + ics_esc(e["title"]))
        if e.get("place"):
            L.append("LOCATION:" + ics_esc(e["place"]))
        if e.get("url"):
            L.append("URL:" + e["url"])
        L.append("DESCRIPTION:" + ics_esc(" ".join(x for x in desc if x)))
        L.append("END:VEVENT")
    L.append("END:VCALENDAR")
    return "\r\n".join(fold(x) for x in L) + "\r\n"


if __name__ == "__main__":
    main()
