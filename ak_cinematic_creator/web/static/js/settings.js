(function () {
  "use strict";
  function csrf() {
    var m = document.querySelector('meta[name="csrf-token"]');
    return m ? m.getAttribute("content") : "";
  }
  function post(url, body) {
    return fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf() },
      body: JSON.stringify(body || {})
    }).then(function (r) { return r.json(); });
  }

  var status = document.getElementById("notifyStatus");
  function test(channel) {
    if (status) status.textContent = "Sending…";
    post("/api/notifications/test", { channel: channel }).then(function (d) {
      if (status) status.textContent = JSON.stringify(d.results || d);
    }).catch(function () { if (status) status.textContent = "Failed."; });
  }
  var w = document.getElementById("testWinBtn");
  if (w) w.addEventListener("click", function () { test("windows"); });
  var t = document.getElementById("testTgBtn");
  if (t) t.addEventListener("click", function () { test("telegram"); });

  var pauseBtn = document.getElementById("pauseBtn");
  if (pauseBtn) pauseBtn.addEventListener("click", function () {
    post("/api/automation/pause", {}).then(function () { window.location.reload(); });
  });
  var resumeBtn = document.getElementById("resumeBtn");
  if (resumeBtn) resumeBtn.addEventListener("click", function () {
    post("/api/automation/resume", {}).then(function () { window.location.reload(); });
  });
})();
