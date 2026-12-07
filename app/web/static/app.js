// Job Radar - tiny helpers. HTMX does the rest.
(function () {
  "use strict";

  function currentTheme() {
    var set = document.documentElement.getAttribute("data-theme");
    if (set) return set;
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }

  document.addEventListener("click", function (ev) {
    var toggle = ev.target.closest("#theme-toggle");
    if (toggle) {
      var next = currentTheme() === "dark" ? "light" : "dark";
      document.documentElement.setAttribute("data-theme", next);
      try { localStorage.setItem("jr-theme", next); } catch (e) { /* storage unavailable: keep for this page only */ }
      return;
    }
    var copy = ev.target.closest("[data-copy-target]");
    if (copy) {
      var area = document.getElementById(copy.getAttribute("data-copy-target"));
      var status = document.getElementById("copy-status");
      var done = function (ok) { if (status) status.textContent = ok ? "Copied." : "Select the text and copy it manually."; };
      if (navigator.clipboard && window.isSecureContext) {
        navigator.clipboard.writeText(area.value).then(function () { done(true); }, function () { done(false); });
      } else {
        // Plain-HTTP LAN pages have no clipboard API: fall back to select + execCommand.
        area.focus();
        area.select();
        var ok = false;
        try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
        done(ok);
      }
    }
  });

  document.addEventListener("submit", function (ev) {
    var msg = ev.target.getAttribute && ev.target.getAttribute("data-confirm");
    if (msg && !window.confirm(msg)) ev.preventDefault();
  });
})();
