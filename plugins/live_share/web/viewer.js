/* Termora Live Share viewer: join, then show the host's terminal (and type, when the host allows it).
   The terminal keeps the host's exact columns and rows; "Fit" scales the text so it fills the window. */
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var storeKey = "termora-live-share:" + location.pathname;
  var BASE_FONT = 14, MIN_FONT = 7, MAX_FONT = 22;

  var me = null;             // {id, key, name}
  var events = null;
  var typing = false;
  var pending = "";
  var flushTimer = null;
  var fontSize = BASE_FONT;
  var autoFit = true;
  var fitQueued = false;
  var toastTimer = null;
  var lastHint = 0;
  var touch = window.matchMedia && window.matchMedia("(pointer: coarse)").matches;

  var term = new Terminal({
    cursorBlink: true, convertEol: false, disableStdin: true, scrollback: 3000, fontSize: fontSize,
    lineHeight: 1.12, letterSpacing: 0,
    fontFamily: '"Cascadia Mono", "Cascadia Code", "JetBrains Mono", Menlo, Consolas, "DejaVu Sans Mono", monospace',
    theme: {
      background: "#0d1117", foreground: "#e6edf3", cursor: "#7c9cff", cursorAccent: "#0d1117",
      selectionBackground: "rgba(124, 156, 255, 0.35)",
      black: "#484f58", red: "#ff7b72", green: "#3fb950", yellow: "#d29922", blue: "#58a6ff",
      magenta: "#bc8cff", cyan: "#39c5cf", white: "#b1bac4",
      brightBlack: "#6e7681", brightRed: "#ffa198", brightGreen: "#56d364", brightYellow: "#e3b341",
      brightBlue: "#79c0ff", brightMagenta: "#d2a8ff", brightCyan: "#56d4dd", brightWhite: "#f0f6fc"
    }
  });
  term.open($("term"));

  // ---------------------------------------------------------------- screens and status
  function show(which) {
    ["join", "waiting", "ended", "window"].forEach(function (id) { $(id).hidden = id !== which; });
    document.body.className = "screen-" + (which === "window" ? "term" : which) + (typing ? "" : " watch-only");
    $("tools").hidden = which !== "window";
    $("mode").hidden = which !== "window";
    updateKeys();
    if (which === "window") { queueFit(); }
  }

  function conn(state, text) {
    $("conn").className = "pill conn " + state;
    $("conntext").textContent = text;
    var retry = state === "retry";
    $("reconnect").hidden = !retry;
    document.body.classList.toggle("retrying", retry);
  }

  function setTitle(title) {
    if (!title) { return; }
    $("title").textContent = title;
    $("wintitle").textContent = title;
    document.title = title + " · Termora Live Share";
  }

  function toast(text, ms) {
    var t = $("toast");
    t.textContent = text;
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { t.hidden = true; }, ms || 3200);
  }

  function setTyping(allowed) {
    var was = typing;
    typing = !!allowed;
    term.options.disableStdin = !typing;
    $("mode").className = "pill mode " + (typing ? "type" : "watch");
    $("modetext").textContent = typing ? "You can type" : "Watch only";
    document.body.classList.toggle("watch-only", !typing);
    updateKeys();
    if (typing && !was) {
      toast("The host let you type. Everything you type goes to their terminal.", 4500);
      term.focus();
    } else if (!typing && was) {
      toast("The host turned typing off. You can still watch.");
    }
  }

  function updateKeys() { $("keys").hidden = !(typing && touch && !$("window").hidden); }

  // ---------------------------------------------------------------- sizing
  function px(style, name) { return parseFloat(style.getPropertyValue(name)) || 0; }

  function setFont(size) {
    size = Math.max(MIN_FONT, Math.min(MAX_FONT, Math.round(size * 2) / 2));
    if (size !== fontSize) { fontSize = size; term.options.fontSize = size; }
    var label = $("fit");
    label.textContent = autoFit ? "Fit" : Math.round(fontSize / BASE_FONT * 100) + "%";
    label.classList.toggle("fitted", autoFit);
    label.title = autoFit ? "Text is sized to fit the window" : "Fit the terminal to the window";
  }

  function fitPass(round) {
    fitQueued = false;
    if (!autoFit || $("window").hidden) { return; }
    var screen = term.element && term.element.querySelector(".xterm-screen");
    if (!screen || !screen.offsetWidth) { return; }
    var stage = $("stage"), ss = getComputedStyle(stage), sc = getComputedStyle($("scroller"));
    var keys = $("keys").hidden ? 0 : $("keys").offsetHeight + 12;
    var availW = stage.clientWidth - px(ss, "padding-left") - px(ss, "padding-right")
      - px(sc, "padding-left") - px(sc, "padding-right") - 10 /* scrollbar gutter */ - 2;
    var availH = stage.clientHeight - px(ss, "padding-top") - px(ss, "padding-bottom")
      - $("window").querySelector(".window-bar").offsetHeight - px(sc, "padding-top") - px(sc, "padding-bottom") - 2 - keys;
    var ratio = Math.min(availW / screen.offsetWidth, availH / screen.offsetHeight);
    var before = fontSize;
    setFont(fontSize * ratio * 0.995);
    if (fontSize !== before && round < 4) {           // cell size is not exactly linear in font size: settle it
      requestAnimationFrame(function () { fitPass(round + 1); });
    } else if (screen.offsetWidth > availW && fontSize > MIN_FONT && round < 6) {
      setFont(fontSize - 0.5);
      requestAnimationFrame(function () { fitPass(round + 1); });
    }
  }

  function queueFit() {
    if (fitQueued) { return; }
    fitQueued = true;
    requestAnimationFrame(function () { fitPass(0); });
  }

  function resize(cols, rows) {
    if (cols && rows && (term.cols !== cols || term.rows !== rows)) {
      term.resize(cols, rows);
      queueFit();
    }
    $("winsize").textContent = term.cols + " × " + term.rows;
  }

  // ---------------------------------------------------------------- network
  function post(path, body) {
    // same-origin: behind an ngrok or LocalXpose link the browser keeps the "visit site" cookie, and the
    // skip header stops ngrok's free-plan warning page from answering instead of Termora.
    return fetch(path, {
      method: "POST", body: JSON.stringify(body), cache: "no-store", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "ngrok-skip-browser-warning": "1" }
    });
  }

  function finish(text) {
    if (events) { events.close(); events = null; }
    sessionStorage.removeItem(storeKey);
    me = null;
    setTyping(false);
    conn("ended", "Ended");
    $("endedtext").textContent = text;
    $("toast").hidden = true;
    show("ended");
  }

  function handle(msg) {
    if (msg.type !== "ended" && !(msg.type === "status" && msg.state === "waiting")) { conn("live", "Live"); }
    switch (msg.type) {
      case "status":
        setTitle(msg.title);
        if (msg.state === "waiting") {
          conn("wait", "Waiting");
          show("waiting");
        } else {
          setTyping(msg.typing);
          if ($("window").hidden) { show("window"); }
        }
        break;
      case "snapshot":
        term.reset();
        resize(msg.cols, msg.rows);
        term.write(msg.data);
        break;
      case "output":
        resize(msg.cols, msg.rows);
        term.write(msg.data);
        break;
      case "notice":
        term.write("\r\n\x1b[33m[" + msg.text + "]\x1b[0m\r\n");
        break;
      case "ended":
        finish(msg.reason || "The share has ended.");
        break;
    }
  }

  function connect() {
    conn("wait", "Connecting…");
    $("waitname").textContent = me.name || "Guest";
    var url = "events?id=" + encodeURIComponent(me.id) + "&key=" + encodeURIComponent(me.key);
    events = new EventSource(url);
    events.onmessage = function (e) {
      try { handle(JSON.parse(e.data)); } catch (err) { /* ignore a broken message */ }
    };
    events.onerror = function () {
      if (events && events.readyState === EventSource.CLOSED) {
        finish("The connection to the host was lost, or the host removed you.");
      } else if (me) {
        conn("retry", "Reconnecting…");
      }
    };
  }

  function join() {
    var name = $("name").value.trim() || "Guest";
    $("joinbtn").disabled = true;
    $("joinbtn").textContent = "Asking…";
    $("joinerror").textContent = "";
    post("join", { name: name }).then(function (r) {
      if (!r.ok) { throw new Error(r.status === 429 ? "This share is full or has ended." : "Could not join."); }
      return r.json();
    }).then(function (data) {
      me = { id: data.id, key: data.key, name: name };
      sessionStorage.setItem(storeKey, JSON.stringify(me));
      show("waiting");
      connect();
    }).catch(function (err) {
      $("joinerror").textContent = err.message || "Could not join.";
    }).then(function () {
      $("joinbtn").disabled = false;
      $("joinbtn").textContent = "Ask to join";
    });
  }

  function leave() {
    if (me) { post("leave", { id: me.id, key: me.key }).catch(function () {}); }
    finish("You left the share.");
  }

  // ---------------------------------------------------------------- typing
  function flush() {
    flushTimer = null;
    if (!pending || !me || !typing) { pending = ""; return; }
    var data = pending.slice(0, 4000);
    pending = pending.slice(4000);
    post("input", { id: me.id, key: me.key, data: data }).catch(function () {});
    if (pending) { flushTimer = setTimeout(flush, 20); }
  }

  function send(data) {
    if (!typing) { return; }
    pending += data;
    if (!flushTimer) { flushTimer = setTimeout(flush, 15); }
  }

  term.onData(send);

  var KEYS = { esc: "\x1b", tab: "\t", ctrlc: "\x03", enter: "\r", up: "A", down: "B", right: "C", left: "D" };
  $("keys").addEventListener("click", function (e) {
    var b = e.target.closest("button");
    if (!b) { return; }
    var k = KEYS[b.getAttribute("data-key")];
    if (k && k.length === 1 && /[A-D]/.test(k)) {
      k = (term.modes && term.modes.applicationCursorKeysMode ? "\x1bO" : "\x1b[") + k;
    }
    send(k);
    term.focus();
  });

  $("scroller").addEventListener("mousedown", function () {
    if (!typing && Date.now() - lastHint > 6000) {
      lastHint = Date.now();
      toast("Watch only. The host hasn't let you type.");
    }
  });

  // ---------------------------------------------------------------- controls
  $("joinbtn").addEventListener("click", join);
  $("name").addEventListener("keydown", function (e) { if (e.key === "Enter") { join(); } });
  $("leave").addEventListener("click", leave);
  $("cancel").addEventListener("click", leave);
  $("again").addEventListener("click", function () { conn("idle", "Not joined"); show("join"); $("name").focus(); });
  $("smaller").addEventListener("click", function () { autoFit = false; setFont(fontSize - 1); });
  $("larger").addEventListener("click", function () { autoFit = false; setFont(fontSize + 1); });
  $("fit").addEventListener("click", function () { autoFit = true; setFont(fontSize); queueFit(); });
  $("full").addEventListener("click", function () {
    var d = document;
    if (d.fullscreenElement) { d.exitFullscreen(); } else if (d.documentElement.requestFullscreen) {
      d.documentElement.requestFullscreen().catch(function () {});
    }
  });

  if (window.ResizeObserver) { new ResizeObserver(queueFit).observe($("stage")); }
  window.addEventListener("resize", queueFit);
  if (document.fonts && document.fonts.ready) { document.fonts.ready.then(queueFit); }

  setFont(fontSize);
  var saved = sessionStorage.getItem(storeKey);
  if (saved) {
    try { me = JSON.parse(saved); show("waiting"); connect(); } catch (err) { show("join"); }
  } else {
    show("join");
  }
})();
