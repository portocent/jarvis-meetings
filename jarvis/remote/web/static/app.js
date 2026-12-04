// Jarvis panel: refresh when state changes, tail running logs, small helpers.
(function () {
  "use strict";
  var body = document.body;

  // Ask before destructive actions.
  document.querySelectorAll("form[data-confirm]").forEach(function (f) {
    f.addEventListener("submit", function (e) {
      var msg = f.getAttribute("data-confirm");
      if (msg && !window.confirm(msg)) e.preventDefault();
    });
  });

  // Fill a name from a voiceid suggestion.
  document.querySelectorAll("button[data-fill]").forEach(function (b) {
    b.addEventListener("click", function () {
      var input = document.querySelector('input[name="' + b.getAttribute("data-fill") + '"]');
      if (input) { input.value = b.getAttribute("data-value"); input.dispatchEvent(new Event("input")); }
    });
  });

  // Tail job logs.
  function tail(pre) {
    var id = pre.getAttribute("data-log-job"), once = pre.hasAttribute("data-once"), offset = 0, busy = false;
    function poll() {
      if (busy) return; busy = true;
      fetch("/jobs/" + id + "/log?offset=" + offset, { credentials: "same-origin" })
        .then(function (r) {
          offset = parseInt(r.headers.get("X-Offset") || offset, 10);
          var state = r.headers.get("X-Job-State");
          return r.text().then(function (t) { return [t, state]; });
        })
        .then(function (res) {
          if (res[0]) {
            var atBottom = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 30;
            pre.textContent += res[0];
            if (atBottom) pre.scrollTop = pre.scrollHeight;
          }
          busy = false;
          if (!once && (res[1] === "running" || res[1] === "queued")) setTimeout(poll, 2000);
        })
        .catch(function () { busy = false; if (!once) setTimeout(poll, 5000); });
    }
    if (once) {
      var d = pre.closest("details");
      if (d) d.addEventListener("toggle", function () { if (d.open && !pre.textContent) poll(); });
    } else { poll(); }
  }
  document.querySelectorAll("pre[data-log-job]").forEach(tail);

  // Reload the page when the server state version changes (not while typing).
  if (body.getAttribute("data-autorefresh") === "1") {
    var version = body.getAttribute("data-version");
    var dirty = false;
    document.addEventListener("input", function () { dirty = true; });
    setInterval(function () {
      if (dirty || document.hidden) return;
      if (document.activeElement && /INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) return;
      if (document.querySelector("audio:not([paused])") && Array.prototype.some.call(
          document.querySelectorAll("audio"), function (a) { return !a.paused; })) return;
      fetch("/ui/version", { credentials: "same-origin" })
        .then(function (r) { return r.json(); })
        .then(function (d) { if (String(d.version) !== version) location.reload(); })
        .catch(function () {});
    }, 4000);
  }
})();
