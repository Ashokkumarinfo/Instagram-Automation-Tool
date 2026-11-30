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
    });
  }

  document.querySelectorAll(".approve-btn").forEach(function (btn) {
    btn.addEventListener("click", function () {
      if (!confirm("Approve this post for publishing?")) return;
      btn.disabled = true;
      post("/api/approve/" + btn.getAttribute("data-id"), {}).then(function (r) {
        if (r.ok) window.location.reload();
        else btn.disabled = false;
      });
    });
  });
  document.querySelectorAll(".reject-btn").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var note = prompt("Rejection note (optional):") || "";
      btn.disabled = true;
      post("/api/reject/" + btn.getAttribute("data-id"), { note: note, skip: false }).then(function (r) {
        if (r.ok) window.location.reload();
        else btn.disabled = false;
      });
    });
  });
  document.querySelectorAll(".skip-btn").forEach(function (btn) {
    btn.addEventListener("click", function () {
      btn.disabled = true;
      post("/api/reject/" + btn.getAttribute("data-id"), { note: "skipped", skip: true }).then(function (r) {
        if (r.ok) window.location.reload();
        else btn.disabled = false;
      });
    });
  });
  document.querySelectorAll(".resched-btn").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var id = btn.getAttribute("data-id");
      var input = document.getElementById("sched-" + id);
      var val = input ? input.value : "";
      if (!val) { alert("Pick a date/time first."); return; }
      // convert local datetime-local to ISO with TZ offset
      var iso = new Date(val).toISOString();
      btn.disabled = true;
      post("/api/reschedule/" + id, { scheduled_at: iso }).then(function (r) {
        btn.disabled = false;
        if (r.ok) alert("Rescheduled.");
      });
    });
  });
})();
