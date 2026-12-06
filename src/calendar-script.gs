// Toluca Lake Community Calendar: Google Apps Script
// Runs in the cfo@ Google account. It does two jobs:
//   1. Receives event submissions from the calendar's "Add your event" form, adds them to the
//      Events tab as Pending, saves any flyer to Drive, and emails the Chamber.
//   2. Every hour, keeps a "Featured" tab listing every upcoming event, with a Yes/blank switch.
// No passwords or tokens are stored in this script.

var SHEET_ID = "1lxzRys9u9wS0tpp2CGAXh7JMxI8yDRIfvejZbrpUZ64";
var ADMIN_EMAIL = "cfo@tolucalakechamber.com";
var SITE = "https://toluca-lake-chamber.github.io/tolucalake-calendar/";
var FLYER_FOLDER_NAME = "Calendar flyers";
var MAX_PER_HOUR = 30;      // all submissions together
var MAX_PER_EMAIL_DAY = 5;  // per email address per day

var EVENT_COLS = ["Title", "Date", "Start time", "End time", "End date", "Place", "Link", "Group", "Featured", "Status",
                  "Flyer link", "Feature requested", "Submitted"];
// The Sheet is viewable by link, so names and emails are never written to it. They go in the email
// and in a separate private spreadsheet ("Calendar submissions (private)") that this script creates.

// ---------- one-time setup: run this once from the editor ----------
function setup() {
  ScriptApp.getProjectTriggers().forEach(function (t) {
    if (t.getHandlerFunction() === "syncFeatured") ScriptApp.deleteTrigger(t);
  });
  ScriptApp.newTrigger("syncFeatured").timeBased().everyHours(1).create();
  syncFeatured();
  Logger.log("Setup done. The Featured tab is built and will refresh every hour.");
}

// ---------- receiving submissions ----------
function doGet() {
  return ContentService.createTextOutput("Toluca Lake Community Calendar submissions are running.");
}

function reply(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}

function clean(v, max) {
  var s = String(v == null ? "" : v).replace(/[\u0000-\u001f]+/g, " ").trim().slice(0, max);
  if (/^[=+\-@]/.test(s)) s = "'" + s;   // stop spreadsheet formulas
  return s;
}

function doPost(e) {
  try {
    var b = JSON.parse(e.postData.contents);
    if (b.hp) return reply({ ok: true });                         // bot trap: pretend success
    var title = clean(b.t, 140), name = clean(b.name, 80), email = clean(b.email, 120);
    var dateStr = String(b.d || "");
    if (!title || !/^\d{4}-\d{2}-\d{2}$/.test(dateStr) || !name || !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) {
      return reply({ ok: false, error: "missing" });
    }
    var cache = CacheService.getScriptCache();
    var hourKey = "h" + Utilities.formatDate(new Date(), "America/Los_Angeles", "yyyyMMddHH");
    var dayKey = "e" + Utilities.formatDate(new Date(), "America/Los_Angeles", "yyyyMMdd") + email.toLowerCase();
    var hourN = Number(cache.get(hourKey) || 0), dayN = Number(cache.get(dayKey.slice(0, 200)) || 0);
    if (hourN >= MAX_PER_HOUR || dayN >= MAX_PER_EMAIL_DAY) return reply({ ok: false, error: "limit" });
    cache.put(hourKey, String(hourN + 1), 3700);
    cache.put(dayKey.slice(0, 200), String(dayN + 1), 86400);

    var link = clean(b.u, 300);
    if (link && !/^https?:\/\//i.test(link)) link = "";
    var parts = dateStr.split("-");
    var dayText = Utilities.formatDate(new Date(Date.UTC(Number(parts[0]), Number(parts[1]) - 1, Number(parts[2]), 12)), "UTC", "EEEE, MMMM d, yyyy");
    var tm = /^\d{2}:\d{2}$/.test(String(b.tm || "")) ? b.tm : "";
    var timeVal = "";
    if (tm) {
      var hh = Number(tm.slice(0, 2)), mm = tm.slice(3);
      timeVal = (hh % 12 || 12) + ":" + mm + " " + (hh < 12 ? "AM" : "PM");
    }

    var flyerLink = "";
    if (b.flyer && b.flyer.data) {
      var bytes = Utilities.base64Decode(b.flyer.data);
      if (bytes.length <= 3500000) {
        var blob = Utilities.newBlob(bytes, "image/jpeg", "flyer-" + dateStr + "-" + Date.now() + ".jpg");
        var file = flyerFolder().createFile(blob);
        file.setSharing(DriveApp.Access.ANYONE_WITH_LINK, DriveApp.Permission.VIEW);
        flyerLink = file.getUrl();
      }
    }

    var ss = SpreadsheetApp.openById(SHEET_ID);
    var sh = ss.getSheetByName("Events");
    var col = ensureHeaders(sh);
    var row = [];
    for (var i = 0; i < EVENT_COLS.length; i++) row.push("");
    function put(h, v) { row[col[h]] = v; }
    put("Title", title); put("Date", dateStr); put("Start time", timeVal);
    put("Place", clean(b.w, 200)); put("Link", link); put("Group", clean(b.g, 40) || "Other events");
    put("Status", "Pending"); put("Flyer link", flyerLink);     put("Feature requested", b.feature ? "Yes" : ""); put("Submitted", new Date());
    var width = Math.max(sh.getLastColumn(), EVENT_COLS.length);
    while (row.length < width) row.push("");
    var r = sh.getLastRow() + 1;
    sh.getRange(r, 1, 1, row.length).setValues([row]);
    sh.getRange(r, col["Date"] + 1).setNumberFormat("m/d/yyyy");
    sh.getRange(r, col["Start time"] + 1).setNumberFormat("h:mm AM/PM");
    sh.getRange(r, col["Submitted"] + 1).setNumberFormat("m/d/yyyy h:mm AM/PM");

    logPrivate([new Date(), title, dateStr, name, email, b.feature ? "Yes" : "", flyerLink, "row " + r]);
    var url = ss.getUrl() + "#gid=" + sh.getSheetId() + "&range=A" + r;
    var body = "A new event was submitted for the Toluca Lake Community Calendar.\n\n" +
      "Event: " + title + "\nDate: " + dayText +
      (timeVal ? " at " + timeVal : " (all day)") + "\nWhere: " + clean(b.w, 200) + "\nLink: " + link +
      "\nGroup: " + clean(b.g, 40) + "\nFlyer: " + (flyerLink || "none") +
      "\nSubmitted by: " + name + " <" + email + ">" + "\n" +
      (b.feature ? "\n*** They asked for this event to be featured. ***\n" : "") +
      "\nReview it in the Sheet (row " + r + "):\n" + url +
      "\n\nTo publish it, change Status to Approved. It appears on the calendar within about an hour.";
    MailApp.sendEmail({
      to: ADMIN_EMAIL, replyTo: email, name: "Calendar submissions",
      subject: "New calendar event to review: " + title + (b.feature ? " (feature requested)" : ""),
      body: body
    });
    return reply({ ok: true });
  } catch (err) {
    return reply({ ok: false, error: "server" });
  }
}

function logPrivate(row) {
  var props = PropertiesService.getScriptProperties();
  var id = props.getProperty("LOG_ID"), ss = null;
  if (id) { try { ss = SpreadsheetApp.openById(id); } catch (e) { ss = null; } }
  if (!ss) {
    ss = SpreadsheetApp.create("Calendar submissions (private)");
    props.setProperty("LOG_ID", ss.getId());
    ss.getSheets()[0].appendRow(["Submitted", "Title", "Date", "Name", "Email", "Feature requested", "Flyer link", "Where in Events tab"]);
  }
  ss.getSheets()[0].appendRow(row);
}

function flyerFolder() {
  var it = DriveApp.getFoldersByName(FLYER_FOLDER_NAME);
  return it.hasNext() ? it.next() : DriveApp.createFolder(FLYER_FOLDER_NAME);
}

// Make sure the Events tab has every column we write to. Returns {header: index}.
function ensureHeaders(sh) {
  var last = Math.max(sh.getLastColumn(), 1);
  var hdr = sh.getRange(1, 1, 1, last).getValues()[0].map(String);
  EVENT_COLS.forEach(function (h) {
    if (hdr.indexOf(h) < 0) {
      sh.getRange(1, hdr.length + 1).setValue(h)
        .setBackground("#00563f").setFontColor("#ffffff").setFontWeight("bold");
      hdr.push(h);
    }
  });
  var map = {};
  hdr.forEach(function (h, i) { if (h) map[h] = i; });
  return map;
}

// ---------- the Featured tab ----------
function key(date, title) {
  return date + "|" + String(title).trim().toLowerCase();
}

function fmt(d) {
  if (Object.prototype.toString.call(d) === "[object Date]") return Utilities.formatDate(d, "America/Los_Angeles", "yyyy-MM-dd");
  var m = String(d).match(/^(\d{4}-\d{2}-\d{2})/);
  return m ? m[1] : String(d);
}

function syncFeatured() {
  var lock = LockService.getScriptLock();
  if (!lock.tryLock(20000)) return;
  try {
    var resp = UrlFetchApp.fetch(SITE + "data/events.json?cb=" + Date.now(), { muteHttpExceptions: true });
    if (resp.getResponseCode() !== 200) return;
    var events = JSON.parse(resp.getContentText());
    var today = Utilities.formatDate(new Date(), "America/Los_Angeles", "yyyy-MM-dd");
    var names = { chamber: "Chamber", hoa: "HOA", gtlnc: "Neighborhood Council", manual: "Other events" };

    var ss = SpreadsheetApp.openById(SHEET_ID);
    var sh = ss.getSheetByName("Featured");
    if (!sh) sh = ss.insertSheet("Featured");
    var header = ["Date", "Title", "Source", "Featured", "Flyer link"];
    var old = {};
    var vals = sh.getLastRow() > 1 ? sh.getRange(2, 1, sh.getLastRow() - 1, 5).getValues() : [];
    vals.forEach(function (r) {
      if (!r[1]) return;
      old[key(fmt(r[0]), r[1])] = { date: fmt(r[0]), title: r[1], source: r[2], feat: r[3], flyer: r[4] };
    });

    var rows = [], seen = {};
    events.forEach(function (e) {
      var last = e.end && e.end > e.date ? e.end : e.date;
      if (last < today) return;
      var k = key(e.date, e.title);
      if (seen[k]) return;
      seen[k] = true;
      var o = old[k] || {};
      rows.push([e.date, e.title, names[e.src] || e.src, o.feat || "", o.flyer || ""]);
    });
    // keep a switched-on row even if the feed briefly dropped the event
    Object.keys(old).forEach(function (k) {
      var o = old[k];
      if (!seen[k] && o.date >= today && (String(o.feat).toLowerCase() === "yes" || o.flyer)) {
        rows.push([o.date, o.title, o.source, o.feat, o.flyer]);
      }
    });
    rows.sort(function (a, b) { return a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0; });

    sh.clear();
    sh.getRange(1, 1, 1, 5).setValues([header]).setBackground("#00563f").setFontColor("#ffffff").setFontWeight("bold");
    sh.setFrozenRows(1);
    sh.setColumnWidth(1, 90); sh.setColumnWidth(2, 340); sh.setColumnWidth(3, 150); sh.setColumnWidth(4, 90); sh.setColumnWidth(5, 340);
    if (rows.length) {
      sh.getRange(2, 1, rows.length, 5).setValues(rows);
      sh.getRange(2, 1, rows.length, 1).setNumberFormat("@");
      sh.getRange(2, 4, rows.length, 1).setDataValidation(
        SpreadsheetApp.newDataValidation().requireValueInList(["Yes"], true).setAllowInvalid(false).build());
    }
    sh.getRange(1, 7).setValue("How this tab works: set Featured to Yes to put an event in the Featured strip at the top of the calendar. " +
      "Clear the cell to remove it. Optional: paste a Drive link to a flyer image (shared 'Anyone with the link'). " +
      "This list refreshes every hour and keeps your choices. Do not edit the Date or Title columns.")
      .setFontStyle("italic").setWrap(true);
    sh.setColumnWidth(7, 380);
  } finally {
    lock.releaseLock();
  }
}
