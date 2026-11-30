(function () {
  "use strict";
  function post(url, csrf) {
    return fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "X-CSRF-Token": csrf }
    });
  }

  var allBtn = document.getElementById("analyzeAllBtn");
  if (allBtn) {
    allBtn.addEventListener("click", function () {
      allBtn.disabled = true;
      allBtn.textContent = "Analysing…";
      post("/api/analyze/all", allBtn.getAttribute("data-csrf"))
        .then(function (r) { return r.json(); })
        .then(function () { window.location.reload(); })
        .catch(function () { allBtn.disabled = false; allBtn.textContent = "Analyse unanalysed"; });
    });
  }

  document.querySelectorAll(".analyze-btn").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var id = btn.getAttribute("data-id");
      btn.disabled = true;
      btn.textContent = "…";
      post("/api/analyze/" + id, btn.getAttribute("data-csrf"))
        .then(function (r) { return r.json(); })
        .then(function () { window.location.reload(); })
        .catch(function () { btn.disabled = false; btn.textContent = "Re-analyse"; });
    });
  });
})();
