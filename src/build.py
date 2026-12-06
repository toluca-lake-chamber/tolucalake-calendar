#!/usr/bin/env python3
"""Build the Toluca Lake Community Calendar.

Reads the public feeds (Chamber, HOA, Neighborhood Council), the Google Sheet
(manual events and recurring rules) if configured, merges them, and writes
index.html and calendar.ics. Runs nightly in GitHub Actions; can also be run by hand.
"""
import csv, hashlib, html, io, json, os, re, sys, urllib.request, urllib.parse, mimetypes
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
    for fmt in ("%H:%M", "%I:%M %p", "%I %p", "%I:%M%p", "%I%p", "%H:%M:%S", "%I:%M:%S %p"):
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
            "_flyer": (r.get("Flyer link") or "").strip(),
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


def drive_direct(link):
    m = re.search(r"/d/([A-Za-z0-9_-]{20,})", link) or re.search(r"[?&]id=([A-Za-z0-9_-]{20,})", link)
    return "https://drive.google.com/uc?export=download&id=" + m.group(1) if m else link


def fetch_image(link):
    """Download a flyer image into img/ once; return its relative path or None."""
    url = drive_direct(link.strip())
    name = "f_" + hashlib.sha1(url.encode()).hexdigest()[:12]
    for ext in (".jpg", ".png", ".webp", ".gif"):
        if os.path.exists("img/" + name + ext):
            return "img/" + name + ext
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=30) as r:
            ctype = r.headers.get_content_type()
            data = r.read(3_000_001)
        ext = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}.get(ctype)
        if not ext or len(data) > 3_000_000:
            raise ValueError(f"not an image under 3 MB ({ctype}, {len(data)} bytes)")
        os.makedirs("img", exist_ok=True)
        open("img/" + name + ext, "wb").write(data)
        return "img/" + name + ext
    except Exception as ex:
        print(f"WARN flyer {link[:60]} failed: {ex}", file=sys.stderr)
        return None


def apply_featured(events):
    rows = read_sheet("Featured")
    if rows is None:
        return 0
    n = 0
    for r in rows:
        title = (r.get("Title") or "").strip().lower()
        if not title:
            continue
        if "Featured" in r and (r.get("Featured") or "").strip().lower() not in ("yes", "y", "true", "x"):
            continue
        d = norm_date(r.get("Date"))
        link = (r.get("Flyer link") or "").strip()
        hits = [e for e in events if e["title"].strip().lower() == title and (d is None and e["date"] >= TODAY.isoformat() or d and e["date"] == d.isoformat())]
        if d is None:
            hits = sorted(hits, key=lambda e: e["date"])[:1]
        for e in hits:
            e["featured"] = True
            n += 1
            if link and not e.get("img"):
                img = fetch_image(link)
                if img:
                    e["img"] = img
    return n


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
    for e in events:
        fl = e.pop("_flyer", "")
        if fl and not e.get("img"):
            img = fetch_image(fl)
            if img:
                e["img"] = img
    nfeat = apply_featured(events)
    status["featured"] = nfeat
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
    digest = hashlib.sha1(json.dumps(events, sort_keys=True).encode()).hexdigest()
    try:
        st = json.load(open("data/status.json"))
    except Exception:
        st = {}
    if st.get("hash") != digest:
        st = {"hash": digest, "stamp": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        json.dump(st, open("data/status.json", "w"))
    changed = datetime.fromisoformat(st["stamp"]).astimezone(LA)
    stamp = changed.strftime("%B %-d, %Y at %-I:%M %p").replace("AM", "am").replace("PM", "pm")
    tpl = tpl.replace("Pulled from their public calendar feeds on December 5, 2026.", f"Checked every hour against their public calendar feeds. Last change {stamp} Pacific.")
    tpl = tpl.replace("__REFRESH__", CFG.get("refresh_url", ""))
    tpl = tpl.replace("__SUBMIT__", CFG.get("submit_url", "")).replace("__CONTACT__", CFG["contact_email"])
    noindex = '<meta name="robots" content="noindex">' if CFG.get("noindex", True) else ""
    head = ('<!doctype html>\n<html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
            'content="width=device-width,initial-scale=1,viewport-fit=cover">' + noindex +
            '<meta name="description" content="Events and meetings in and around Toluca Lake, California, in one place.">'
            '<meta name="theme-color" content="#00563f"><meta property="og:title" content="Toluca Lake Community Calendar">'
            '<meta property="og:description" content="Events and meetings in and around Toluca Lake, California, in one place.">'
            '<link rel="icon" href="favicon.svg" type="image/svg+xml">' +
            '<style>:root{color-scheme:light}body{margin:0}img{max-width:100%}[hidden]{display:none!important}</style>\n')
    assert tpl.count('<header class="band">') == 1
    page = head + tpl.replace('<header class="band">', '</head><body><header class="band">') + "\n</body></html>\n"
    open("index.html", "w", encoding="utf-8").write(page)
    open("calendar.ics", "w", encoding="utf-8", newline="").write(make_ics(events, st["stamp"]))
    make_pages(bool(CFG.get("noindex", True)))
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


def make_ics(events, stamp_iso):
    now = datetime.fromisoformat(stamp_iso).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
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


PAGE_CSS = """:root{--bg:#f4f6f1;--surface:#ffffff;--ink:#12251d;--muted:#52665c;--line:#d5ddd3;--accent:#00563f;--gold:#c7a867;color-scheme:light}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){--bg:#15181b;--surface:#1d2125;--ink:#eceff1;--muted:#a3aeb4;--line:#30363b;--accent:#3dcf8e;--gold:#d8bb7e;color-scheme:dark}}
:root[data-theme="dark"]{--bg:#15181b;--surface:#1d2125;--ink:#eceff1;--muted:#a3aeb4;--line:#30363b;--accent:#3dcf8e;--gold:#d8bb7e;color-scheme:dark}
body{margin:0;background:var(--bg);color:var(--ink);font:400 17px/1.6 'Public Sans',system-ui,sans-serif}
header{background:var(--surface);border-bottom:2px solid var(--gold)}
.in{max-width:760px;margin:0 auto;padding:22px max(16px,env(safe-area-inset-left,0px))}
header .in{padding-block:22px}
h1{font:700 30px/1.2 'Source Serif 4',Georgia,serif;margin:6px 0 0;text-wrap:balance}
h2{font:700 21px/1.3 'Source Serif 4',Georgia,serif;margin:30px 0 6px}
a{color:var(--accent)}
.back{font-weight:600;font-size:15px}
ul{padding-left:22px}li{margin:6px 0}
.upd{color:var(--muted);font-size:15px}
a:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
footer{border-top:1px solid var(--line);color:var(--muted);font-size:14px}
"""


def page_shell(title, body, noindex):
    robots = '<meta name="robots" content="noindex">' if noindex else ""
    return ('<!doctype html>\n<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            + robots + "<title>" + title + ' | Toluca Lake Community Calendar</title><link rel="icon" href="favicon.svg" type="image/svg+xml"><link rel="stylesheet" href="fonts/fonts.css"><style>'
            + PAGE_CSS + '</style><script>try{var t=localStorage.getItem("tlcal-theme");if(t==="dark"||t==="light")document.documentElement.setAttribute("data-theme",t)}catch(e){}</script></head><body>'
            '<header><div class="in"><a class="back" href="./">&larr; Back to the calendar</a><h1>' + title + '</h1></div></header>'
            '<main><div class="in">' + body + '</div></main>'
            '<footer><div class="in">A Project of the <a href="https://tolucalakechamber.com/">Toluca Lake Chamber of Commerce</a><br><a href="./">Calendar</a> &middot; <a href="accessibility.html">Accessibility</a> &middot; <a href="privacy.html">Privacy</a></div></footer>'
            "</body></html>\n")


def make_pages(noindex):
    em = CFG["contact_email"]
    pub = CFG["publisher"]
    today = CFG.get("pages_reviewed", "December 6, 2026")
    acc = f"""<p class="upd">Last reviewed {today}.</p>
<p>We want everyone in the community to be able to use this calendar. We are working to make it usable with a keyboard, a screen reader, a phone, and magnified text, and we aim to meet the Web Content Accessibility Guidelines (WCAG) 2.1, Level AA.</p>
<h2>What we have done</h2>
<ul>
<li>The calendar, the filters, the event details and the add-event form are built to work with a keyboard, and the item you are on is outlined.</li>
<li>Pages use headings, landmarks and labeled buttons so a screen reader can move through them.</li>
<li>Each day on the month grid is announced with its date and the number of events. On a phone, the event count is shown as text, so the colored dots are never the only signal.</li>
<li>The name of the group that posted each event is always written out. Color is never the only way to tell them apart.</li>
<li>Text and controls were checked for color contrast, in both light and dark mode.</li>
<li>The page adjusts to phone widths and to larger text, and it has a light and dark mode switch.</li>
<li>Flyer images have alt text that names the event, and the key details (date, time and place) are also given as text.</li>
<li>All fonts are served from this site.</li>
</ul>
<h2>Limits we know about</h2>
<ul>
<li>Event titles, times, places and flyers come from other organizations, such as the Chamber, the Toluca Lake HOA and the Greater Toluca Lake Neighborhood Council. We do not control their content. A flyer is an image, and some details may appear only inside the image.</li>
<li>We test with automated tools and with keyboard-only use. We have not yet had the calendar reviewed by people who use screen readers every day, and we would welcome that feedback.</li>
<li>Links to Google Maps and to the Google and Outlook calendars open other websites, which have their own accessibility.</li>
</ul>
<h2>Tell us about a problem</h2>
<p>If something on this site is hard to use, or you need an event's details in another form, please email <a href="mailto:{em}">{em}</a>. Tell us the page, what you were trying to do, and what got in the way. We aim to reply within five business days.</p>
<p>This statement describes our effort and is not a guarantee that every part of the site meets every guideline.</p>"""
    if CFG.get("submit_url"):
        sub_text = ("<p>If you use the \"Add your event\" form, we collect the event details you enter (name, date, time, place and link), your name, your email address, and a flyer image if you attach one. We use your name and email only so we can contact you about the event. They are never shown on the calendar.</p>"
                    "<p>Your submission is sent to a Google Apps Script that we run. It is stored in our Google Sheet and Google Drive and emailed to the person who reviews submissions, before anything is published. Event details and a flyer you send become public if we approve the event. Your name and email stay in a private spreadsheet. We keep submissions for as long as the calendar needs them, and you can ask us to delete yours at any time.</p>"
                    "<p>The form also has a hidden field and a per-hour limit to catch automated spam.</p>")
    else:
        sub_text = "<p>The \"Add your event\" form on this page does not send anything anywhere yet. If that changes, we will say here what is collected and why before it starts.</p>"
    prv = f"""<p class="upd">Last reviewed {today}.</p>
<p>This calendar is a community project. We collect as little information as we can.</p>
<h2>What we do not do</h2>
<ul>
<li>We do not use cookies, tracking, analytics, advertising, or user accounts.</li>
<li>We do not ask you to sign in, and we do not collect your name, email address or location.</li>
<li>The fonts are served from this site, so your browser does not contact any other company to show the page.</li>
</ul>
<h2>What stays on your device</h2>
<p>If you switch between light and dark mode, your browser remembers your choice on your own device. We never receive it.</p>
<h2>Our web host</h2>
<p>This site is hosted by GitHub Pages. Like any web host, GitHub may log technical information about visits, such as your IP address, for security and operations. We do not receive or use those logs. You can read GitHub's privacy statement at <a href="https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement">docs.github.com</a>.</p>
<h2>Links to other sites</h2>
<p>When you choose to open a map, add an event to your Google or Outlook calendar, or visit an event page, you leave this site. Those sites have their own privacy practices.</p>
<h2>Subscribing to the calendar</h2>
<p>If you subscribe in your own calendar app, your app downloads our calendar file from time to time. We do not keep a list of subscribers.</p>
<h2>Place suggestions in the event form</h2>
<p>When you type at least three characters in the "Where" box of the event form, what you typed is sent to Photon (photon.komoot.io), a free place-search service that uses OpenStreetMap data, so it can suggest addresses. Photon receives what you typed and your IP address. Nothing is sent until you start typing, and you can ignore the suggestions and type the address yourself.</p>
<h2>Submitting an event</h2>
{sub_text}
<h2>Questions</h2>
<p>Email <a href="mailto:{em}">{em}</a>.</p>"""
    open("accessibility.html", "w", encoding="utf-8").write(page_shell("Accessibility", acc, noindex))
    open("privacy.html", "w", encoding="utf-8").write(page_shell("Privacy", prv, noindex))


if __name__ == "__main__":
    main()
