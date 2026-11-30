/* Dashboard scan polling. */
(function () {
  "use strict";
  var btn = document.getElementById("scanBtn");
  if (!btn) return;
  var statusEl = document.getElementById("scanStatus");
  var watcherEl = document.getElementById("watcherState");
  var csrf = btn.getAttribute("data-csrf");
  var polling = null;

  function setStatus(text) {
    if (statusEl) statusEl.textContent = text;
  }

  function poll() {
    fetch("/api/scan/status", { credentials: "same-origin" })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (!data.running) {
          if (polling) { clearInterval(polling); polling = null; }
          btn.disabled = false;
          btn.textContent = "Rescan folder";
          setStatus("Scan finished — reloading…");
          setTimeout(function () { window.location.reload(); }, 600);
        } else {
          setStatus("Scanning…");
        }
      })
      .catch(function () { /* keep polling */ });
  }

  btn.addEventListener("click", function () {
    btn.disabled = true;
    btn.textContent = "Scanning…";
    setStatus("Starting scan…");
    fetch("/api/scan", {
      method: "POST",
      credentials: "same-origin",
      headers: { "X-CSRF-Token": csrf }
    }).then(function (r) {
      if (r.status === 409) {
        setStatus("A scan is already running.");
        polling = setInterval(poll, 1500);
        return;
      }
      // 202 (async) or 200 (sync)
      if (r.status === 200) {
        return r.json().then(function (data) {
          setStatus("Scan finished — reloading…");
          setTimeout(function () { window.location.reload(); }, 400);
        });
      }
      if (!r.ok) throw new Error("Scan failed");
      polling = setInterval(poll, 1500);
    }).catch(function () {
      btn.disabled = false;
      btn.textContent = "Rescan folder";
      setStatus("Scan request failed.");
    });
  });

  document.querySelectorAll(".publish-btn").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var label = btn.textContent;
      if (!confirm(label + "?")) return;
      btn.disabled = true;
      btn.textContent = "Publishing…";
      fetch("/api/publish/" + btn.getAttribute("data-id"), {
        method: "POST",
        credentials: "same-origin",
        headers: { "X-CSRF-Token": btn.getAttribute("data-csrf") }
      }).then(function (r) { return r.json(); }).then(function (d) {
        if (d.ok) {
          alert(d.demo ? "Demo publish succeeded." : "Published: " + (d.ig_media_id || ""));
        } else {
          alert("Publish failed: " + (d.reason || "unknown"));
        }
        window.location.reload();
      }).catch(function () {
        btn.disabled = false;
        btn.textContent = label;
        alert("Request failed.");
      });
    });
  });
})();
