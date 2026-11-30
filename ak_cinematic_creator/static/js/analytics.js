(function () {
  "use strict";
  function csrf() {
    var m = document.querySelector('meta[name="csrf-token"]');
    return m ? m.getAttribute("content") : "";
  }
  var btn = document.getElementById("refreshMetricsBtn");
  if (btn) {
    btn.addEventListener("click", function () {
      btn.disabled = true;
      btn.textContent = "Refreshing…";
      fetch("/api/analytics/refresh", {
        method: "POST",
        credentials: "same-origin",
        headers: { "X-CSRF-Token": csrf() }
      }).then(function (r) { return r.json(); }).then(function (d) {
        alert("Metrics: " + JSON.stringify(d));
        window.location.reload();
      }).catch(function () {
        btn.disabled = false;
        btn.textContent = "Refresh metrics";
        alert("Failed.");
      });
    });
  }
})();
