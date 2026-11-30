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

  var fetchBtn = document.getElementById("fetchBtn");
  if (fetchBtn) {
    fetchBtn.addEventListener("click", function () {
      var url = document.getElementById("fetchUrl").value;
      var st = document.getElementById("fetchStatus");
      if (st) st.textContent = "Fetching…";
      post("/api/research/fetch", { url: url }).then(function (d) {
        if (st) st.textContent = d.ok ? ("Fetched: " + d.title + " — " + (d.hashtags || []).length + " hashtags. Saved as note #" + d.note_id + ".") : ("Failed: " + d.error);
        if (d.ok) setTimeout(function () { window.location.reload(); }, 800);
      }).catch(function () { if (st) st.textContent = "Request failed."; });
    });
  }

  var noteForm = document.getElementById("noteForm");
  if (noteForm) {
    noteForm.addEventListener("submit", function (e) {
      e.preventDefault();
      var fd = new FormData(noteForm);
      var body = {};
      fd.forEach(function (v, k) { body[k] = v; });
      var st = document.getElementById("noteStatus");
      if (st) st.textContent = "Saving…";
      post("/api/research/notes", body).then(function (d) {
        if (st) st.textContent = d.ok ? "Saved." : "Failed.";
        if (d.ok) setTimeout(function () { window.location.reload(); }, 600);
      }).catch(function () { if (st) st.textContent = "Request failed."; });
    });
  }

  document.querySelectorAll(".del-note").forEach(function (btn) {
    btn.addEventListener("click", function () {
      if (!confirm("Delete this note?")) return;
      btn.disabled = true;
      post("/api/research/notes/" + btn.getAttribute("data-id") + "/delete", {}).then(function (d) {
        if (d.ok) window.location.reload();
        else btn.disabled = false;
      });
    });
  });
})();
