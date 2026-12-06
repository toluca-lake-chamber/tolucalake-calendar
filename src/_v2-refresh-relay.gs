// Google Apps Script relay for the "Request refresh" link.
// Holds the GitHub token privately, enforces a cooldown, and starts the nightly build.
// Script property required: GH_TOKEN (fine-grained token, this repo only, Actions: read and write).
var REPO = "toluca-lake-chamber/tolucalake-calendar";
var WORKFLOW = "nightly.yml";
var COOLDOWN_MIN = 15;

function doGet() {
  var props = PropertiesService.getScriptProperties();
  var lock = LockService.getScriptLock();
  lock.waitLock(10000);
  var out;
  try {
    var now = Date.now();
    var last = Number(props.getProperty("last") || 0);
    if (now - last < COOLDOWN_MIN * 60000) {
      out = { ok: false, reason: "cooldown", waitMinutes: Math.ceil((COOLDOWN_MIN * 60000 - (now - last)) / 60000) };
    } else {
      var r = UrlFetchApp.fetch("https://api.github.com/repos/" + REPO + "/actions/workflows/" + WORKFLOW + "/dispatches", {
        method: "post",
        contentType: "application/json",
        headers: { Authorization: "Bearer " + props.getProperty("GH_TOKEN"), Accept: "application/vnd.github+json" },
        payload: JSON.stringify({ ref: "main" }),
        muteHttpExceptions: true
      });
      if (r.getResponseCode() === 204) {
        props.setProperty("last", String(now));
        out = { ok: true };
      } else {
        out = { ok: false, reason: "error" };
      }
    }
  } finally {
    lock.releaseLock();
  }
  return ContentService.createTextOutput(JSON.stringify(out)).setMimeType(ContentService.MimeType.JSON);
}
