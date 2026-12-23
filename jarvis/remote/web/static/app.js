// Jarvis panel: refresh when state changes, tail running logs, small helpers.
(function () {
  "use strict";
  var body = document.body;

  // Meeting notes: a transcript time plays both tracks from there, and the
  // two tracks play, pause and seek together.
  var tracks = Array.prototype.slice.call(document.querySelectorAll("audio[data-sync]"));
  function playFrom(a, t) {
    function go() { a.currentTime = t; a.play().catch(function () {}); }
    if (a.readyState >= 1) { go(); return; }
    a.addEventListener("loadedmetadata", go, { once: true });
    a.preload = "metadata";
    a.load();
  }
  document.querySelectorAll("a.ts[data-t]").forEach(function (link) {
    link.addEventListener("click", function (e) {
      e.preventDefault();
      var t = parseFloat(link.getAttribute("data-t"));
      tracks.forEach(function (a) { playFrom(a, t); });
    });
  });
  tracks.forEach(function (a) {
    ["play", "pause", "seeked"].forEach(function (ev) {
      a.addEventListener(ev, function () {
        tracks.forEach(function (b) {
          if (b === a) return;
          if (ev === "pause") { b.pause(); return; }
          // 0.3 s of slack, so the other track's own event does not bounce back.
          if (Math.abs(b.currentTime - a.currentTime) > 0.3) b.currentTime = a.currentTime;
          if (ev === "play" && b.paused) b.play().catch(function () {});
        });
      });
    });
  });

  // Share a meeting (session page): copy the formatted message as rich text,
  // alone or before opening a mail draft (a mailto: link carries no HTML).
  var shareDoc = document.getElementById("share-doc");
  if (shareDoc) {
    var shareMsg = document.getElementById("share-msg");
    var withTr = document.getElementById("share-with-transcript");
    if (withTr) {
      withTr.addEventListener("change", function () {
        var old = shareDoc.querySelector("[data-share-transcript]");
        if (old) old.remove();
        if (withTr.checked) shareDoc.appendChild(document.getElementById("share-transcript").content.cloneNode(true));
      });
    }
    // Selecting and copying works on the plain-http panel too, where the clipboard API is off.
    var copyDoc = function () {
      var sel = window.getSelection(), range = document.createRange();
      range.selectNodeContents(shareDoc);
      sel.removeAllRanges();
      sel.addRange(range);
      var ok = false;
      try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
      sel.removeAllRanges();
      return ok;
    };
    document.getElementById("share-copy").addEventListener("click", function () {
      shareMsg.textContent = copyDoc() ? "Copiado con formato." : "Selecciónalo y cópialo a mano (Ctrl+C).";
    });
    document.getElementById("share-mail").addEventListener("click", function () {
      shareMsg.textContent = copyDoc() ? "Copiado: pégalo en el correo con Ctrl+V (⌘V en el Mac)."
        : "No se pudo copiar: selecciónalo, cópialo y pégalo en el correo.";
    });
  }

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

  // People picker (organize page): chips backed by a hidden comma list.
  // Names resolve to the catalog like the server does (canonical/alias,
  // then a first name that belongs to exactly one person), so "calen"
  // becomes "Calen Tilling" instead of a duplicate. Unknown names stay,
  // marked "nueva".
  var catalogEl = document.getElementById("people-catalog");
  var catalog = [];
  try { catalog = catalogEl ? JSON.parse(catalogEl.textContent) : []; } catch (e) { catalog = []; }
  function fold(x) { return (x || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase().trim(); }
  function matchPerson(name) {
    var k = fold(name);
    if (!k) return "";
    for (var i = 0; i < catalog.length; i++) {
      var p = catalog[i];
      if (fold(p.name) === k) return p.name;
      for (var j = 0; j < (p.aliases || []).length; j++) if (fold(p.aliases[j]) === k) return p.name;
    }
    if (k.indexOf(" ") >= 0) return "";
    var hits = catalog.filter(function (p) { return fold(p.name.split(/\s+/)[0]) === k; });
    return hits.length === 1 ? hits[0].name : "";
  }
  document.querySelectorAll("[data-people-input]").forEach(function (box) {
    var hidden = box.querySelector("input[type=hidden]");
    var list = box.querySelector(".chips");
    var adder = box.querySelector("input.adder");
    var names = hidden.value.split(",").map(function (x) { return x.trim(); }).filter(Boolean);
    function sync() {
      hidden.value = names.join(", ");
      list.innerHTML = "";
      names.forEach(function (n, i) {
        var known = !!matchPerson(n) && matchPerson(n) === n;
        var li = document.createElement("li");
        if (!known) li.className = "new";
        var label = document.createElement("span");
        label.textContent = n;
        li.appendChild(label);
        if (!known) {
          var tag = document.createElement("span");
          tag.className = "tag"; tag.textContent = "nueva";
          li.appendChild(tag);
        }
        var x = document.createElement("button");
        x.type = "button"; x.textContent = "×"; x.setAttribute("aria-label", "Quitar " + n);
        x.addEventListener("click", function () { names.splice(i, 1); sync(); adder.focus(); });
        li.appendChild(x);
        list.appendChild(li);
      });
    }
    function add(raw) {
      raw.split(",").forEach(function (part) {
        var v = part.trim();
        if (!v) return;
        var name = matchPerson(v) || v;
        if (names.some(function (n) { return fold(n) === fold(name); })) return;
        names.push(name);
      });
      adder.value = "";
      sync();
    }
    adder.addEventListener("keydown", function (e) {
      if (e.key === "Enter" || e.key === ",") { e.preventDefault(); add(adder.value); }
      else if (e.key === "Backspace" && !adder.value && names.length) { names.pop(); sync(); }
    });
    // Picking from the datalist fires "input" with the full value.
    adder.addEventListener("input", function (e) {
      if (e.inputType === "insertReplacementText" || (!e.inputType && catalog.some(function (p) { return p.name === adder.value; }))) add(adder.value);
    });
    adder.addEventListener("blur", function () { if (adder.value.trim()) add(adder.value); });
    var form = box.closest("form");
    if (form) form.addEventListener("submit", function () { if (adder.value.trim()) add(adder.value); });
    names = names.map(function (n) { return matchPerson(n) || n; });
    sync();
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

  // Keep <details> (logs, fragments) open across the auto-refresh below:
  // remember which ones were open (by position on this page) and reopen them
  // after the reload. Reopening fires "toggle", so a log loads again.
  var OPEN_KEY = "jarvis-open:" + location.pathname;
  function openDetails() {
    var out = [];
    document.querySelectorAll("details").forEach(function (d, i) { if (d.open) out.push(i); });
    return out;
  }
  try {
    var saved = JSON.parse(sessionStorage.getItem(OPEN_KEY) || "null");
    sessionStorage.removeItem(OPEN_KEY);
    if (saved) {
      var all = document.querySelectorAll("details");
      for (var i = 0; i < all.length; i++) {
        var want = saved.indexOf(i) >= 0;
        if (all[i].open !== want) all[i].open = want;
      }
    }
  } catch (e) { /* storage blocked: details just start closed */ }
  function reloadKeepingOpen() {
    try { sessionStorage.setItem(OPEN_KEY, JSON.stringify(openDetails())); } catch (e) {}
    location.reload();
  }

  // Import a recording: the file goes as the raw body (the server has no
  // multipart parser), the rest in the query string.
  var importForm = document.getElementById("import-form");
  if (importForm) {
    importForm.addEventListener("submit", function (e) {
      e.preventDefault();
      var file = importForm.elements.file.files[0];
      var status = document.getElementById("import-status");
      var button = importForm.querySelector("button");
      if (!file) return;
      dirty = true; // an auto-refresh would cancel the upload
      button.disabled = true;
      status.textContent = "Subiendo " + file.name + "…";
      var q = new URLSearchParams({ title: importForm.elements.title.value,
                                    lang: importForm.elements.lang.value, name: file.name });
      fetch("/import?" + q.toString(), { method: "POST", body: file, credentials: "same-origin" })
        .then(function (r) {
          if (!r.ok) return r.text().then(function (t) { throw new Error(t || r.status); });
          return r.json();
        })
        .then(function (d) { location.href = d.url; })
        .catch(function (err) { status.textContent = "Error: " + err.message; button.disabled = false; });
    });
  }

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
        .then(function (d) { if (String(d.version) !== version) reloadKeepingOpen(); })
        .catch(function () {});
    }, 4000);
  }
  // Ask a meeting (session page): the answer takes seconds; say so and block a second submit.
  var askForm = document.getElementById("ask-form");
  if (askForm) {
    askForm.addEventListener("submit", function () {
      var b = askForm.querySelector("button");
      b.disabled = true;
      b.textContent = "Preguntando…";
    });
  }
})();
