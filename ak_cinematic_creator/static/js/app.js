/* Small progressive enhancements only - no framework. */
(function () {
  "use strict";

  // Live clock in IST (the dashboard is IST-first by design).
  var clock = document.getElementById("clock");
  if (clock) {
    var fmt = new Intl.DateTimeFormat("en-IN", {
      hour: "2-digit",
      minute: "2-digit",
      hour12: true,
      timeZone: "Asia/Kolkata"
    });
    var tick = function () {
      clock.textContent = fmt.format(new Date()).toUpperCase();
    };
    tick();
    setInterval(tick, 15000);
  }

  // Mobile sidebar toggle.
  var toggle = document.getElementById("navToggle");
  var sidebar = document.getElementById("sidebar");
  if (toggle && sidebar) {
    toggle.addEventListener("click", function () {
      sidebar.classList.toggle("is-open");
    });
    document.addEventListener("click", function (event) {
      if (
        sidebar.classList.contains("is-open") &&
        !sidebar.contains(event.target) &&
        event.target !== toggle
      ) {
        sidebar.classList.remove("is-open");
      }
    });
  }
})();
