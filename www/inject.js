/* Travel Router settings, injected into the UniFi OS GUI on the UniFi Express.
   Adds "Travel Router" to the Network app's Settings menu (cloned from an
   existing entry so it inherits UniFi's styling) and renders the page in the
   content area. Falls back to a floating button where that menu isn't present.
   Talks to /travel/api/ (travel-agent, behind the UniFi OS login). */
(function () {
  "use strict";
  if (window.__travelInjected) return;
  window.__travelInjected = true;
  try {

  /* ---------- error safety ----------
     UniFi's GUI ships Sentry, which hooks window.onerror, unhandled promise
     rejections and every listener/timer callback. Nothing thrown here may
     escape, or our panel's state and API paths could end up in a crash report.
     Errors are shown in the panel instead (no console: that is hooked too). */
  function note(e) { try { err = "Panel error: " + ((e && e.message) || e); if (panel) render(); } catch (_) { /* give up quietly */ } }
  function safe(fn) { return function () { try { return fn.apply(this, arguments); } catch (e) { note(e); } }; }
  function later(fn, ms) { return setTimeout(safe(fn), ms); }
  function every(fn, ms) { return setInterval(safe(fn), ms); }
  function on(target, ev, fn, opt) { target.addEventListener(ev, safe(fn), opt); }

  var API = "/travel/api/";
  var LABEL = "Travel Router";
  var MENU_ENTRY = false;
  var MAC_CLONE = false;   // wlanaddr works, but the QCA radio then hears no probe responses
  var SETTINGS_RE = /^\/network\/([^/]+)\/settings\/([a-z0-9-]+)/;
  var csrf = "";
  var state = null, scanResults = null, pick = null, busy = "", err = "";
  var panel = null, mode = "", pollTimer = null, fab = null, nav = null, lastPath = "", diagSent = {};
  var agentDown = false;   // logged in, but nginx can't reach the agent (502–504)

  function req(method, path, body) {
    var h = { "Accept": "application/json" };
    if (method !== "GET") { h["Content-Type"] = "application/json"; h["X-Travel"] = "1"; }
    if (csrf) h["X-Csrf-Token"] = csrf;
    return fetch(API + path, {
      method: method, credentials: "same-origin", headers: h,
      body: body ? JSON.stringify(body) : undefined
    }).then(function (r) {
      var t = r.headers.get("x-csrf-token"); if (t) csrf = t;
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) { var e = new Error(j.error || ("HTTP " + r.status)); e.status = r.status; throw e; }
        return j;
      });
    });
  }

  /* ---------- theme: borrow UniFi's colours from the page ---------- */
  function rgb(str) { var m = /rgba?\(([\d.]+),\s*([\d.]+),\s*([\d.]+)(?:,\s*([\d.]+))?/.exec(str || ""); return m && (m[4] === undefined || +m[4] > 0.5) ? [+m[1], +m[2], +m[3]] : null; }
  function bgAt(elem) { for (var e = elem; e && e !== document.documentElement; e = e.parentElement) { var c = rgb(getComputedStyle(e).backgroundColor); if (c) return c; } return rgb(getComputedStyle(document.body).backgroundColor) || [255, 255, 255]; }
  function theme(x, y) {
    var e = document.elementFromPoint(x, y) || document.body;
    var bg = bgAt(e), fg = rgb(getComputedStyle(e).color) || (bg[0] + bg[1] + bg[2] < 380 ? [229, 231, 235] : [31, 41, 55]);
    var dark = bg[0] + bg[1] + bg[2] < 380;
    function a(c, o) { return "rgba(" + c.join(",") + "," + o + ")"; }
    return { "--tr-bg": a(bg, 1), "--tr-fg": a(fg, 1), "--tr-muted": a(fg, 0.62), "--tr-line": a(fg, dark ? 0.16 : 0.12), "--tr-hover": a(fg, 0.06), dark: dark };
  }

  /* ---------- styles ---------- */
  var css = [
    "#tr-fab{position:fixed;right:18px;bottom:18px;z-index:2147483000;display:flex;align-items:center;gap:6px;padding:8px 14px;border-radius:20px;border:0;background:#006fff;color:#fff;font:600 13px/1 system-ui,-apple-system,sans-serif;box-shadow:0 2px 10px rgba(0,0,0,.25);cursor:pointer}",
    ".tr-dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:#9ca3af;flex:none}",
    ".tr-dot.wifi{background:#22c55e}.tr-dot.ethernet{background:#3b82f6}.tr-dot.captive{background:#f59e0b}.tr-dot.none{background:#ef4444}",
    "#tr-panel{position:fixed;z-index:1000;background:var(--tr-bg,#fff);color:var(--tr-fg,#1f2937);font:14px/1.45 inherit;font-family:inherit;display:flex;flex-direction:column}",
    "#tr-panel.drawer{top:0;right:0;bottom:0;width:400px;max-width:100vw;z-index:2147483001;box-shadow:-4px 0 24px rgba(0,0,0,.18)}",
    "#tr-panel header{display:flex;align-items:center;justify-content:space-between;padding:16px 20px;border-bottom:1px solid var(--tr-line,#e5e7eb)}",
    "#tr-panel.page header{border-bottom:0;padding:24px 32px 8px}",
    "#tr-panel header b{font-size:16px;font-weight:600}#tr-panel.page header b{font-size:20px}",
    "#tr-panel .body{flex:1;overflow:auto;padding:14px 20px 24px}",
    "#tr-panel.page .body{padding:8px 32px 40px}#tr-panel.page .cols{max-width:760px}",
    "#tr-panel .card{border:1px solid var(--tr-line,#e5e7eb);border-radius:8px;padding:14px 16px;margin-bottom:14px}",
    "#tr-panel .card h4{margin:0 0 8px;font-size:12px;font-weight:600;letter-spacing:.03em;text-transform:uppercase;color:var(--tr-muted,#6b7280)}",
    "#tr-panel .row{display:flex;justify-content:space-between;align-items:center;gap:12px;padding:4px 0}",
    "#tr-panel .row>span:first-child{color:var(--tr-muted,#6b7280)}",
    "#tr-panel .badge{display:inline-flex;align-items:center;gap:6px;padding:2px 9px;border-radius:10px;font-size:12px;font-weight:600;background:var(--tr-hover,#f3f4f6)}",
    "#tr-panel .ok{background:rgba(34,197,94,.15);color:#16a34a}#tr-panel .warn{background:rgba(245,158,11,.16);color:#b45309}#tr-panel .bad{background:rgba(239,68,68,.15);color:#dc2626}#tr-panel .info{background:rgba(0,111,255,.13);color:#2b7bff}",
    "#tr-panel button.b{border:1px solid var(--tr-line,#d1d5db);background:transparent;color:inherit;border-radius:6px;padding:6px 12px;font:inherit;font-size:13px;cursor:pointer}",
    "#tr-panel button.b:hover{background:var(--tr-hover)}",
    "#tr-panel button.p{background:#006fff;border-color:#006fff;color:#fff}#tr-panel button.p:hover{background:#0a63e6}",
    "#tr-panel button.x{border:0;background:none;font-size:22px;line-height:1;cursor:pointer;color:var(--tr-muted)}",
    "#tr-panel button:disabled{opacity:.45;cursor:default}",
    "#tr-panel .net{display:flex;align-items:center;gap:10px;padding:8px;border-radius:6px;cursor:pointer}",
    "#tr-panel .net:hover{background:var(--tr-hover,#f3f4f6)}#tr-panel .net .n{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}",
    "#tr-panel .net small,#tr-panel .muted{color:var(--tr-muted,#6b7280);font-size:12px}",
    "#tr-panel input[type=text],#tr-panel input[type=password]{width:100%;box-sizing:border-box;border:1px solid var(--tr-line,#d1d5db);background:transparent;color:inherit;border-radius:6px;padding:7px 10px;font:inherit;margin:6px 0}",
    "#tr-panel .seg{display:inline-flex;border:1px solid var(--tr-line,#d1d5db);border-radius:6px;overflow:hidden}",
    "#tr-panel .seg button{border:0;background:transparent;color:inherit;padding:5px 12px;font:inherit;font-size:13px;cursor:pointer}#tr-panel .seg button.on{background:#006fff;color:#fff}",
    "#tr-panel .err{background:rgba(239,68,68,.13);color:#dc2626;border-radius:6px;padding:8px 10px;margin-bottom:12px}",
    "#tr-panel pre{font:11px/1.35 ui-monospace,monospace;background:var(--tr-hover);border-radius:6px;padding:8px;white-space:pre-wrap;margin:6px 0 0}",
    "#tr-panel a{color:#2b7bff}",
    "#tr-panel .tr-stats{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin:10px 0 6px}",
    "#tr-panel .tr-stat{border:1px solid var(--tr-line,#e5e7eb);border-radius:8px;padding:8px 10px}",
    "#tr-panel .tr-big{font-size:22px;font-weight:600;line-height:1.2;font-variant-numeric:tabular-nums}",
    "#tr-panel .tr-big small{font-size:12px;font-weight:500;color:var(--tr-muted)}",
    "#tr-panel .tr-big.live{color:#2b7bff}",
    "#tr-panel .spark{width:100%;height:44px;display:block;margin:4px 0 2px}",
    "#tr-panel .spark polyline{fill:none;stroke-width:1.6;vector-effect:non-scaling-stroke}",
    "#tr-panel .meter{height:6px;border-radius:3px;background:var(--tr-hover);overflow:hidden;margin:4px 0}",
    "#tr-panel .meter i{display:block;height:100%;background:#006fff}#tr-panel .meter i.warn{background:#f59e0b}#tr-panel .meter i.bad{background:#ef4444}",
    "#tr-panel select{border:1px solid var(--tr-line,#d1d5db);background:var(--tr-bg);color:inherit;border-radius:6px;padding:6px 8px;font:inherit;font-size:13px;width:100%;margin:6px 0}",
    "#tr-panel .opt{padding:6px 0;border-top:1px solid var(--tr-line)}#tr-panel .opt:first-of-type{border-top:0}",
    "#tr-toast{position:fixed;top:14px;left:50%;transform:translateX(-50%);z-index:2147483002;display:flex;align-items:center;gap:12px;max-width:92vw;padding:10px 12px 10px 16px;border-radius:10px;background:#1f2937;color:#fff;font:500 13px/1.35 system-ui,-apple-system,sans-serif;box-shadow:0 6px 24px rgba(0,0,0,.3)}",
    "#tr-toast.warn{background:#92400e}#tr-toast.bad{background:#991b1b}",
    "#tr-toast button{border:0;border-radius:6px;padding:6px 10px;font:600 12px system-ui,sans-serif;cursor:pointer;background:rgba(255,255,255,.18);color:#fff}",
    "#tr-toast button.x{background:none;font-size:18px;padding:0 4px;line-height:1}"
  ].join("\n");

  function el(tag, attrs, kids) {
    var e = document.createElement(tag);
    for (var k in attrs || {}) {
      if (attrs[k] == null) continue;
      if (k === "on") for (var ev in attrs.on) on(e, ev, attrs.on[ev]);
      else if (k === "text") e.textContent = attrs.text;
      else e.setAttribute(k, attrs[k]);
    }
    (kids || []).forEach(function (c) { if (c != null) e.appendChild(typeof c === "string" ? document.createTextNode(c) : c); });
    return e;
  }
  function row(label, value) { return el("div", { class: "row" }, [el("span", { text: label }), typeof value === "string" ? el("span", { text: value }) : value]); }
  function badge(text, cls) { return el("span", { class: "badge " + (cls || ""), text: text }); }
  function bars(dbm) { var n = dbm >= -55 ? 4 : dbm >= -65 ? 3 : dbm >= -75 ? 2 : 1; return "▂▄▆█".slice(0, n) + "▁▁▁▁".slice(n); }
  function band(freq) { freq = +freq; if (!freq) return ""; var ch = freq < 3000 ? (freq - 2407) / 5 : (freq - 5000) / 5; return (freq < 3000 ? "2.4 GHz" : "5 GHz") + " · ch " + ch; }
  function isDown(e) { return e && e.status >= 502 && e.status <= 504; }
  function dotClass() { return agentDown ? "none" : !state ? "" : state.uplink.internet === "captive" && state.active_wan === "wifi" ? "captive" : state.active_wan; }

  /* ---------- actions ---------- */
  function act(label, method, path, body) {
    busy = label; err = ""; render();
    return req(method, path, body).then(function (j) {
      if (path === "scan") scanResults = j; else if (j && j.uplink) state = j;
      busy = ""; render(); return j;
    }).catch(safe(function (e) { busy = ""; err = e.message; render(); }));
  }
  function switchRadio(r) {
    if (!state || busy || state.radio_trial || state.radio === r) return;
    var to = r === "5g" ? "5 GHz" : "2.4 GHz", from = r === "5g" ? "2.4 GHz" : "5 GHz";
    var msg = "Switch the Wi-Fi uplink to " + to + "?\n\n" +
      "• Devices on this router’s " + to + " Wi-Fi drop for a few seconds while it moves to the upstream network’s channel.\n" +
      "• A saved network has to be broadcast on " + to + ". Dual-band networks often use a different name per band (for example “Hotel” and “Hotel-5G”).\n" +
      "• If nothing connects within 60 seconds, the uplink switches back to " + from + ".";
    if (!confirm(msg)) return;
    scanResults = null;
    act("radio", "POST", "radio", { radio: r }).then(function () { return refresh(); }).catch(note);
  }
  function editing() {
    var a = document.activeElement;
    return !!(panel && a && panel.contains(a) && /^(INPUT|SELECT|TEXTAREA)$/.test(a.tagName));
  }
  var fastTimer = null;
  function refresh() {
    return req("GET", "status").then(function (j) {
      var was = agentDown; agentDown = false; if (was && panel) render();
      state = j; updateIndicators(); if (panel && !editing()) render();
      // poll every second while a speed test is running so the numbers move
      if (panel && ((j.speed && j.speed.running) || j.radio_trial) && !fastTimer) fastTimer = later(function () { fastTimer = null; refresh(); }, 1000);
    }).catch(safe(function (e) {
      agentDown = isDown(e); updateIndicators();
      if (panel) { err = agentDown ? "" : e.message; render(); }
    }));
  }

  /* ---------- the page / drawer ---------- */
  function openPanel(how, rect) {
    if (panel) closePanel();
    mode = how;
    panel = el("div", { id: "tr-panel", class: how });
    var t = how === "page" ? theme(rect.left + 40, rect.top + 60) : theme(innerWidth / 2, innerHeight / 2);
    for (var k in t) if (k.indexOf("--") === 0) panel.style.setProperty(k, t[k]);
    if (how === "page") placePage(rect);
    document.body.appendChild(panel);
    render(); refresh();
    pollTimer = every(refresh, 3000);
  }
  function placePage(rect) {
    panel.style.left = rect.left + "px"; panel.style.top = rect.top + "px";
    panel.style.right = "0px"; panel.style.bottom = "0px";
  }
  function closePanel() {
    if (panel) panel.remove();
    panel = null; pick = null; mode = ""; clearInterval(pollTimer);
    setNavActive(false);
  }

  function render() {
    if (!panel) return;
    var keep = panel.querySelector(".body"); var scroll = keep ? keep.scrollTop : 0;
    panel.innerHTML = "";
    var body = el("div", { class: "body" }), cols = el("div", { class: "cols" });
    body.appendChild(cols);
    panel.appendChild(el("header", {}, [el("b", { text: LABEL }),
      mode === "drawer" ? el("button", { class: "x", title: "Close", on: { click: closePanel } }, ["×"]) : null]));
    panel.appendChild(body);
    if (err) cols.appendChild(el("div", { class: "err", text: err }));
    if (agentDown) {
      cols.appendChild(el("div", { class: "card" }, [
        el("h4", { text: "Travel agent isn’t running" }),
        el("p", { text: "The Wi-Fi uplink, encrypted DNS and this panel need it. A firmware update or a reset may have removed its service. Your settings are kept in /data/travel." }),
        el("p", { text: "To restore it, run this from a computer on this network (it doesn’t need the internet):" }),
        el("pre", { text: "ssh root@" + location.hostname + " sh /data/travel/install.sh" })
      ]));
      return;
    }
    if (!state) { cols.appendChild(el("div", { class: "muted", text: "Loading…" })); return; }

    var u = state.uplink, eth = state.ethernet;
    /* Internet */
    var active = state.active_wan === "wifi" ? badge("Wi-Fi uplink", "ok") : state.active_wan === "ethernet" ? badge("Ethernet", "info") : badge("No internet", "bad");
    var prefSeg = el("div", { class: "seg" }, [["ethernet", "Ethernet"], ["wifi", "Wi-Fi"]].map(function (p) {
      var b = el("button", { class: (state.prefer || "ethernet") === p[0] ? "on" : "", on: { click: function () {
        if (state.prefer !== p[0]) act("prefer", "POST", "prefer", { prefer: p[0] });
      } } }, [p[1]]);
      b.disabled = !!busy;
      return b;
    }));
    var both = eth.gateway && u.ip;
    cols.appendChild(el("div", { class: "card" }, [
      el("h4", { text: "Internet" }),
      row("Using", active),
      row("Ethernet WAN", eth.gateway ? eth.ip + " via " + eth.gateway : (eth.carrier ? "cable in, no address" : "unplugged")),
      el("div", { class: "row", style: "margin-top:8px" }, [el("span", { text: "When both are up, use" }), prefSeg]),
      both ? el("div", { class: "muted", text: (state.active_wan === "wifi" ? "Ethernet" : "Wi-Fi") + " stays connected as a standby and takes over if the other drops." }) : null
    ]));

    /* Wi-Fi uplink */
    var connected = u.state === "COMPLETED";
    var stateTxt = !state.enabled ? badge("Off") : connected ? badge("Connected", "ok") :
      /SCANNING|ASSOCIAT|AUTHENTICAT|HANDSHAKE/.test(u.state) ? badge("Connecting…", "warn") : badge(u.state ? u.state.toLowerCase() : "starting", "warn");
    var toggle = el("button", { class: "b", on: { click: function () { act("toggle", "POST", "enable", { enabled: !state.enabled }); } } }, [state.enabled ? "Turn off" : "Turn on"]);
    toggle.disabled = !!busy || !state.saved.length;
    var net = el("div", { class: "card" }, [
      el("div", { class: "row" }, [el("h4", { text: "Wi-Fi uplink", style: "margin:0" }), toggle]),
      row("Status", stateTxt)
    ]);
    if (connected) {
      net.appendChild(row("Network", u.ssid));
      var rssi = +u.rssi, noise = +u.noise, okSig = u.rssi !== "" && rssi > -120 && rssi < 0;
      net.appendChild(row("Signal", okSig ? bars(rssi) + " " + rssi + " dBm" + (noise > -120 && noise < 0 ? " (SNR " + (rssi - noise) + " dB)" : "") : "—"));
      if (+u.linkspeed > 0) net.appendChild(row("Link rate", u.linkspeed + " Mb/s"));
      net.appendChild(row("Band", band(u.freq)));
      net.appendChild(row("Address", u.ip ? u.ip + " via " + u.gateway : "waiting for DHCP…"));
      if (u.ip) {
        var inet = u.internet === "online" ? badge("Online", "ok") : u.internet === "captive" ? badge("Login page required", "warn") :
          u.internet === "offline" ? badge("No internet", "bad") : badge("Checking…");
        net.appendChild(row("Internet", inet));
        if (u.internet === "captive") {
          net.appendChild(el("div", { style: "margin-top:8px;display:flex;gap:8px" }, [
            el("button", { class: "b p", on: { click: function () { window.open(u.portal_url || "http://neverssl.com/", "_blank"); } } }, ["Open login page"]),
            el("button", { class: "b", on: { click: function () { act("recheck", "POST", "recheck"); } } }, ["Check again"])]));
        }
      }
    }
    var BAND = { "2g": "2.4 GHz", "5g": "5 GHz" }, trial = state.radio_trial;
    var seg = el("div", { class: "seg" }, ["2g", "5g"].map(function (r) {
      var b = el("button", { class: state.radio === r ? "on" : "", on: { click: function () { switchRadio(r); } } }, [BAND[r]]);
      b.disabled = !!busy || !!trial;
      return b;
    }));
    net.appendChild(el("div", { class: "row", style: "margin-top:8px" }, [el("span", { text: "Uplink radio" }), seg]));
    if (trial) net.appendChild(el("div", { class: "muted", text: "Looking for a saved network on " + BAND[trial.to] +
      "… switching back to " + BAND[trial.from] + " in " + trial.left + " s if none connects." }));
    else net.appendChild(el("div", { class: "muted", text: "Your Wi-Fi on this band moves to the upstream network’s channel." }));
    cols.appendChild(net);

    cols.appendChild(speedCard());
    var qc = qualityCard(); if (qc) cols.appendChild(qc);
    var uc = usageCard(); if (uc) cols.appendChild(uc);
    cols.appendChild(optionsCard());

    /* Join */
    var scanBtn = el("button", { class: "b", on: { click: function () { pick = null; act("scan", "POST", "scan"); } } }, [busy === "scan" ? "Scanning…" : "Scan"]);
    scanBtn.disabled = !!busy;
    var join = el("div", { class: "card" }, [el("div", { class: "row" }, [el("h4", { text: "Join a network", style: "margin:0" }), scanBtn])]);
    if (scanResults && scanResults.networks) {
      if (!scanResults.networks.length) join.appendChild(el("div", { class: "muted", text: "No networks found on this band." }));
      scanResults.networks.forEach(function (n) {
        if (n.wpa3_only) {                 // the UX's driver can't join WPA3-only networks as a client
          join.appendChild(el("div", { class: "net", style: "opacity:.5;cursor:default", title: "This router’s Wi-Fi driver can only join WPA2 networks. Networks that offer both WPA2 and WPA3 work." }, [
            el("span", { text: bars(n.signal) }), el("span", { class: "n", text: n.ssid }),
            el("small", { text: "WPA3 only · not supported" })]));
          return;
        }
        join.appendChild(el("div", { class: "net", on: { click: function () { pick = { ssid: n.ssid, secured: n.secured, enterprise: n.enterprise }; render(); } } }, [
          el("span", { text: bars(n.signal) }), el("span", { class: "n", text: n.ssid }),
          el("small", { text: (n.enterprise ? "802.1X " : n.secured ? "🔒 " : "open ") + band(n.freq).split(" · ")[1] })]));
        if (pick && pick.ssid === n.ssid && !pick.hidden) join.appendChild(joinForm());
      });
    }
    join.appendChild(el("div", { style: "margin-top:6px" }, [el("a", { href: "#", class: "muted", on: { click: function (e) { e.preventDefault(); pick = { ssid: "", secured: true, hidden: true }; render(); } } }, ["Join a hidden network…"])]));
    if (pick && pick.hidden) join.appendChild(joinForm());
    cols.appendChild(join);

    /* Saved */
    if (state.saved.length) {
      var saved = el("div", { class: "card" }, [el("h4", { text: "Saved networks (newest preferred)" })]);
      state.saved.forEach(function (s) {
        var f = el("button", { class: "b", on: { click: function () { if (confirm("Forget " + s.ssid + "?")) act("forget", "POST", "forget", { ssid: s.ssid }); } } }, ["Forget"]);
        f.disabled = !!busy;
        var bandTag = s.band === "5g" ? " · 5 GHz" : s.band === "2g" ? " · 2.4 GHz" : "";
        saved.appendChild(el("div", { class: "row" }, [el("span", { style: "color:inherit" }, [
          s.ssid + (s.secured ? "" : " (open)") + (s.hidden ? " (hidden)" : ""),
          el("small", { class: "muted", text: bandTag })]), f]));
      });
      cols.appendChild(saved);
    }

    /* Device */
    var foot = el("div", { class: "card" }, [el("h4", { text: "Device" })]);
    if (state.zram) foot.appendChild(row("Compressed swap", state.zram.stored_mb + " MB in " + state.zram.ram_mb + " MB RAM"));
    var shieldOn = typeof window.__travelBlocked === "function", blk = shieldOn ? window.__travelBlocked() : null;
    foot.appendChild(row("GUI telemetry", shieldOn ? badge("Blocked" + (blk.total ? " · " + blk.total + " request" + (blk.total === 1 ? "" : "s") : ""), "ok") : badge("Not blocked", "warn")));
    if (blk && blk.total) foot.lastChild.title = Object.keys(blk.hosts).map(function (h) { return h + ": " + blk.hosts[h]; }).join("\n");
    if (state.events && state.events.length)
      foot.appendChild(el("details", {}, [el("summary", { class: "muted", text: "Recent events" }), el("pre", { text: state.events.join("\n") })]));
    cols.appendChild(foot);
    body.scrollTop = scroll;
  }

  /* ---------- speed test ---------- */
  var PHASE_TXT = { starting: "Starting…", latency: "Measuring latency…", download: "Testing download…", upload: "Testing upload…", finishing: "Finishing…" };
  function mbps(v) { return v == null ? "—" : (v >= 100 ? Math.round(v) : v.toFixed(1)); }
  function ago(ts) {
    var s = Math.max(0, Math.round(Date.now() / 1000 - ts));
    return s < 60 ? "just now" : s < 3600 ? Math.round(s / 60) + " min ago" : s < 86400 ? Math.round(s / 3600) + " h ago" : new Date(ts * 1000).toLocaleDateString();
  }
  function bigStat(label, value, unit, live) {
    return el("div", { class: "tr-stat" }, [el("div", { class: "muted", text: label }),
      el("div", { class: "tr-big" + (live ? " live" : "") }, [String(value), unit ? el("small", { text: " " + unit }) : null])]);
  }
  function speedCard() {
    var sp = state.speed || {}, hist = state.speed_history || [];
    var running = !!sp.running;
    var btn = running
      ? el("button", { class: "b", on: { click: function () { act("speedstop", "POST", "speedtest/stop"); } } }, ["Stop"])
      : el("button", { class: "b p", on: { click: function () { act("speed", "POST", "speedtest/start", { direction: "both" }).then(function () { return refresh(); }).catch(note); } } }, [busy === "speed" ? "Starting…" : "Run speed test"]);
    btn.disabled = !running && (!!busy || state.active_wan === "none");
    var card = el("div", { class: "card" }, [el("div", { class: "row" }, [el("h4", { text: "Speed test", style: "margin:0" }), btn])]);

    // live test, or the most recent result
    var show = running || sp.phase === "done" ? sp : (sp.phase === "error" || sp.phase === "stopped") ? null : (hist[0] || null);
    if (running) card.appendChild(row("Status", badge(PHASE_TXT[sp.phase] || "Running…", "warn")));
    if (sp.phase === "error" && !running) card.appendChild(el("div", { class: "err", style: "margin-top:8px", text: sp.error || "Speed test failed" }));
    if (sp.phase === "stopped" && !running) card.appendChild(el("div", { class: "muted", style: "margin-top:6px", text: "Speed test stopped." }));
    if (show) {
      card.appendChild(el("div", { class: "tr-stats" }, [
        bigStat("Download", mbps(show.down), "Mbps", running && sp.phase === "download"),
        bigStat("Upload", mbps(show.up), "Mbps", running && sp.phase === "upload"),
        bigStat("Latency", show.latency == null ? "—" : show.latency, "ms", running && sp.phase === "latency")]));
      card.appendChild(row("Tested over", show.via || "—"));
      if (show.isp) card.appendChild(row("Provider", show.isp + (show.public_ip ? " · " + show.public_ip : "")));
      if (running && sp.server) card.appendChild(row("Servers", sp.server));
      if (!running && show.started) card.appendChild(row("When", ago(show.finished || show.started)));
    } else if (!running && sp.phase !== "error") {
      card.appendChild(el("div", { class: "muted", style: "margin-top:6px", text: "Measures the router’s own internet connection, not your device’s Wi-Fi. Latency and download use Ubiquiti’s speed test servers, upload uses Cloudflare. Takes about 20 seconds and uses some data." }));
    }
    // earlier runs
    // the big numbers show the live run or hist[0]; list the ones before it
    var older = (running || !show) ? hist.slice(0, 4) : hist.slice(1, 5);
    if (older.length) {
      var t = el("details", { style: "margin-top:6px" }, [el("summary", { class: "muted", text: "Earlier results" })]);
      older.forEach(function (h) {
        t.appendChild(el("div", { class: "row", style: "font-size:12px" }, [
          el("span", { text: ago(h.started) + " · " + (h.via || "").replace("Wi-Fi uplink · ", "") }),
          el("span", { text: "↓ " + mbps(h.down) + "  ↑ " + mbps(h.up) + " Mbps  " + (h.latency == null ? "" : h.latency + " ms") })]));
      });
      card.appendChild(t);
    }
    return card;
  }


  /* ---------- connection quality ---------- */
  function spark(vals, lo, hi, color, more) {   // more: further [vals, color] lines on the same scale
    var W = 360, H = 40, lines = "";
    [[vals, color]].concat(more || []).forEach(function (s) {
      var n = s[0].length, segs = [], cur = [];
      s[0].forEach(function (v, i) {
        if (v == null) { if (cur.length) segs.push(cur); cur = []; return; }
        var x = n > 1 ? (i / (n - 1)) * W : W, y = H - (Math.max(lo, Math.min(hi, v)) - lo) / (hi - lo) * H;
        cur.push(x.toFixed(1) + "," + y.toFixed(1));
      });
      if (cur.length) segs.push(cur);
      lines += segs.map(function (p) { return '<polyline stroke="' + s[1] + '" points="' + (p.length === 1 ? p[0] + " " + p[0] : p.join(" ")) + '"/>'; }).join("");
    });
    var d = el("div"); d.innerHTML = '<svg class="spark" viewBox="0 0 360 40" preserveAspectRatio="none">' + lines + "</svg>"; return d.firstChild;
  }
  var DOWN_C = "#a855f7", UP_C = "#f59e0b";
  function trafficRows(q) {
    if (!q.down) return [];                      // an agent from before traffic was recorded
    var lastD = null, lastU = null, i, peak = 0;
    for (i = q.down.length - 1; i >= 0 && lastD == null; i--) { lastD = q.down[i]; lastU = q.up[i]; }
    q.down.concat(q.up).forEach(function (v) { if (v != null && v > peak) peak = v; });
    var hi = peak <= 1 ? 1 : peak <= 5 ? 5 : Math.ceil(peak / 10) * 10;
    var val = lastD == null ? el("span", { text: "—" }) : el("span", {}, [
      el("span", { text: "↓ ", style: "color:" + DOWN_C }), mbps(lastD) + "  ",
      el("span", { text: "↑ ", style: "color:" + UP_C }), mbps(lastU) + " Mbps"]);
    return [row("Traffic", val), spark(q.down, 0, hi, DOWN_C, [[q.up, UP_C]]),
      el("div", { class: "muted", text: "↓ download and ↑ upload through the Wi-Fi uplink, 10-second averages. Scale: 0–" + hi + " Mbps." })];
  }
  function qualityCard() {
    var q = state.quality;
    if (!q || !q.t) return null;
    if (q.t.filter(function (t, i) { return q.rssi[i] != null; }).length < 2) {
      return state.uplink.state === "COMPLETED" ? el("div", { class: "card" }, [el("h4", { text: "Connection quality" }),
        el("div", { class: "muted", text: "Measuring… the first points appear within 20 seconds." })]) : null;
    }
    var lastR = null, lastP = null, i;
    for (i = q.rssi.length - 1; i >= 0 && lastR == null; i--) lastR = q.rssi[i];
    var rtts = q.rtt.filter(function (v) { return v != null; });
    for (i = q.rtt.length - 1; i >= 0 && lastP == null; i--) lastP = q.rtt[i];
    var avg = rtts.length ? rtts.reduce(function (a, b) { return a + b; }, 0) / rtts.length : null;
    var hi = Math.max(50, Math.ceil(Math.max.apply(null, rtts.concat([0])) / 25) * 25);
    var mins = Math.round((q.t[q.t.length - 1] - q.t[0]) / 60);
    var loss = q.loss_pct == null ? "—" : q.loss_pct + "%";
    return el("div", { class: "card" }, [
      el("div", { class: "row" }, [
        el("h4", { text: "Connection quality · last " + (mins < 1 ? "minute" : mins + " min"), style: "margin:0" }),
        el("button", { class: "b", title: "Clear the history and start measuring again", on: { click: function () {
          if (confirm("Clear the connection quality history?")) act("qreset", "POST", "quality/reset");
        } } }, ["Reset"])]),
      row("Signal", lastR != null ? lastR + " dBm" : "—"),
      spark(q.rssi, -90, -30, "#22c55e"),
      row("Gateway latency", (lastP != null ? lastP + " ms" : "no reply") + (avg != null ? " (avg " + avg.toFixed(1) + ")" : "")),
      spark(q.rtt, 0, hi, "#2b7bff"),
      row("Packet loss", loss)
    ].concat(trafficRows(q)));
  }

  /* ---------- data usage ---------- */
  function fmtBytes(b) {
    return b >= 1e9 ? (b / 1e9).toFixed(2) + " GB" : b >= 1e6 ? (b / 1e6).toFixed(1) + " MB" : Math.round(b / 1e3) + " KB";
  }
  function usageCard() {
    if (!state.usage || !state.usage.length) return null;
    var card = el("div", { class: "card" }, [el("h4", { text: "Data usage (Wi-Fi uplink)" })]);
    state.usage.slice(0, 6).forEach(function (u, i) {
      var since = new Date(u.since * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric" });
      var cur = u.ssid === state.uplink.ssid && state.uplink.state === "COMPLETED";
      var head = el("div", { class: "row" }, [
        el("span", { text: u.ssid + (cur ? " · connected" : "") }),
        u.over ? badge(fmtBytes(u.total) + " · over limit", "bad") : u.near ? badge(fmtBytes(u.total), "warn") : el("span", { text: fmtBytes(u.total) })]);
      var box = el("div", { class: i ? "opt" : "" }, [head]);
      if (u.limit_mb) {
        var pct = Math.min(100, u.total / (u.limit_mb * 1e6) * 100);
        box.appendChild(el("div", { class: "meter" }, [el("i", { class: u.over ? "bad" : u.near ? "warn" : "", style: "width:" + pct.toFixed(1) + "%" })]));
      }
      box.appendChild(el("div", { class: "row" }, [
        el("span", { class: "muted", text: "↓ " + fmtBytes(u.rx) + "  ↑ " + fmtBytes(u.tx) + " since " + since + (u.limit_mb ? " · limit " + (u.limit_mb >= 1000 ? (u.limit_mb / 1000) + " GB" : u.limit_mb + " MB") : "") }),
        el("span", { style: "display:flex;gap:6px" }, [
          el("button", { class: "b", on: { click: function () {
            var v = prompt("Data limit for " + u.ssid + " in MB (e.g. 500, or 2000 for 2 GB). 0 = no limit.", u.limit_mb || "");
            if (v === null) return;
            var n = parseInt(v, 10);
            if (isNaN(n) || n < 0) { err = "Enter a number of MB"; render(); return; }
            act("limit", "POST", "usage/limit", { ssid: u.ssid, limit_mb: n });
          } } }, ["Limit"]),
          el("button", { class: "b", on: { click: function () { if (confirm("Reset the data count for " + u.ssid + "?")) act("reset", "POST", "usage/reset", { ssid: u.ssid }); } } }, ["Reset"])])]));
      card.appendChild(box);
    });
    return card;
  }

  /* ---------- options ---------- */
  var macEdit = null;   // {value, clients} while the custom-MAC editor is open
  function seg(opts, current, onPick) {
    return el("div", { class: "seg" }, opts.map(function (o) {
      var b = el("button", { class: current === o[0] ? "on" : "", on: { click: function () { if (current !== o[0]) onPick(o[0]); } } }, [o[1]]);
      b.disabled = !!busy; return b;
    }));
  }
  function optionsCard() {
    var d = state.doh || { provider: "off", state: "off" };
    var dohBadge = d.provider === "off" ? null :
      d.state === "ok" ? badge("Active", "ok") : d.state === "paused" ? badge("Paused for login page", "warn") :
      d.state === "failing" ? badge("Not answering · using regular DNS", "bad") : badge("Starting…");
    var card = el("div", { class: "card" }, [el("h4", { text: "Options" })]);

    card.appendChild(el("div", { class: "opt" }, [
      el("div", { class: "row" }, [el("span", { text: "Encrypted DNS" }),
        seg([["off", "Off"], ["cloudflare", "Cloudflare"], ["quad9", "Quad9"]], d.provider, function (v) { act("doh", "POST", "settings", { doh: v }); })]),
      dohBadge ? row("Status", dohBadge) : null,
      el("div", { class: "muted", text: "Lookups from every device go over HTTPS, so the hotel network can’t read or redirect them. Turns itself off while a login page is up." })]));

    card.appendChild(el("div", { class: "opt" }, [
      el("div", { class: "row" }, [el("span", { text: "Keep-alive" }),
        seg([[false, "Off"], [true, "On"]], !!state.keepalive, function (v) { act("ka", "POST", "settings", { keepalive: v }); })]),
      el("div", { class: "muted", text: "Checks the connection every 2 minutes so login portals don’t sign the router out when it’s idle." })]));

    card.appendChild(el("div", { class: "opt" }, [
      el("div", { class: "row" }, [el("span", { text: "Auto-switch" }),
        seg([[false, "Off"], [true, "On"]], !!state.autoswitch, function (v) { act("as", "POST", "settings", { autoswitch: v }); })]),
      el("div", { class: "muted", text: "If the signal stays below −72 dBm, move to a saved network on this band that is at least 10 dB stronger." })]));

    card.appendChild(el("div", { class: "opt" }, [
      el("div", { class: "row" }, [el("span", { text: "Band auto-switch" }),
        seg([[false, "Off"], [true, "On"]], state.autoband !== false, function (v) { act("ab", "POST", "settings", { autoband: v }); })]),
      el("div", { class: "muted", text: "With no internet at all, look for your saved networks on the other band (2.4 or 5 GHz) and switch to it if one is there. Saved networks remember the band they were set up on." })]));

    card.appendChild(el("div", { class: "opt" }, [
      el("div", { class: "row" }, [el("span", { text: "Front screen" }),
        seg([["status", "Network names"], ["off", "UniFi default"]], state.lcd || "status", function (v) { act("lcd", "POST", "settings", { lcd: v }); })]),
      el("div", { class: "muted", text: "Shows the uplink in use (the Wi-Fi network’s name, or Ethernet) with its live speed, download and upload together, and the router’s own Wi-Fi with its number of connected devices on its little screen. UniFi’s own messages still take over, and the screen goes dark at night." })]));

    var m = state.mac || { mode: "default", current: "" };
    if (!MAC_CLONE) {
      card.appendChild(el("div", { class: "opt" }, [row("Uplink MAC", m.current || "—"),
        el("div", { class: "muted", text: "Changing it isn’t possible yet: with any other MAC this radio’s driver stops receiving scan replies." })]));
      return card;
    }
    var macBox = el("div", { class: "opt" }, [
      el("div", { class: "row" }, [el("span", { text: "Uplink MAC" }),
        seg([["default", "Default"], ["random", "Random"], ["custom", "Custom"]], macEdit ? "custom" : m.mode, function (v) {
          if (v === "custom") { macEdit = { value: m.mode === "custom" ? m.addr : "", clients: null }; loadClients(); render(); return; }
          macEdit = null;
          if (confirm("Change the uplink’s MAC address? The Wi-Fi uplink reconnects, and a hotel login may be needed again.")) act("mac", "POST", "mac", { mode: v });
          else render();
        })]),
      row("In use", m.current || "—")]);
    if (m.mode === "random" && !macEdit) macBox.appendChild(el("div", { style: "margin-top:4px" }, [
      el("button", { class: "b", on: { click: function () { if (confirm("Pick a new random MAC? The uplink reconnects.")) act("mac", "POST", "mac", { mode: "random" }); } } }, ["New random MAC"])]));
    if (macEdit) {
      var inp = el("input", { type: "text", placeholder: "aa:bb:cc:dd:ee:ff", value: macEdit.value, spellcheck: "false", autocomplete: "off",
        on: { input: function (e) { macEdit.value = e.target.value; } } });
      var sel = el("select", { on: { change: function (e) { if (e.target.value) { macEdit.value = e.target.value; inp.value = e.target.value; } } } },
        [el("option", { value: "", text: macEdit.clients === null ? "Loading devices…" : "Copy a device’s MAC…" })].concat((macEdit.clients || []).map(function (c) {
          return el("option", { value: c.mac, text: (c.name || "unnamed") + " · " + c.ip + " · " + c.mac });
        })));
      macBox.appendChild(sel);
      macBox.appendChild(inp);
      macBox.appendChild(el("div", { style: "display:flex;gap:8px;margin-top:4px" }, [
        el("button", { class: "b p", on: { click: function () {
          if (!confirm("Use " + macEdit.value + " for the uplink? It reconnects, and the device you copied should stay off the hotel Wi-Fi itself.")) return;
          act("mac", "POST", "mac", { mode: "custom", addr: macEdit.value }).then(function (j) { if (j) { macEdit = null; render(); } }).catch(note);
        } } }, ["Apply"]),
        el("button", { class: "b", on: { click: function () { macEdit = null; render(); } } }, ["Cancel"])]));
      macBox.appendChild(el("div", { class: "muted", text: "Copy a laptop or phone that already passed the hotel login, so the router is let in as that device." }));
    }
    card.appendChild(macBox);
    return card;
  }
  function loadClients() {
    req("GET", "clients").then(function (j) { if (macEdit) { macEdit.clients = j.clients || []; if (!editing()) render(); } })
      .catch(safe(function () { if (macEdit) { macEdit.clients = []; render(); } }));
  }

  /* ---------- toast on any GUI page: hotel login needed, data limit ---------- */
  var toast = null, toastKey = "", dismissed = {};
  function toastFor() {
    if (!state) return null;
    var u = state.uplink;
    if (state.active_wan === "wifi" && u.internet === "captive")
      return { key: "captive:" + u.ssid, cls: "warn", text: "“" + u.ssid + "” needs you to sign in before the internet works.",
        btn: ["Open login page", function () { window.open(u.portal_url || "http://neverssl.com/", "_blank"); }] };
    var over = (state.usage || []).filter(function (x) { return x.over && x.ssid === u.ssid && u.state === "COMPLETED"; })[0];
    if (over) return { key: "over:" + over.ssid + ":" + over.limit_mb, cls: "bad", text: "Data limit reached on “" + over.ssid + "”: " + fmtBytes(over.total) + " of " + over.limit_mb + " MB." };
    return null;
  }
  function updateToast() {
    var t = toastFor();
    if (t && dismissed[t.key]) t = null;
    if (!t) { if (toast) { toast.remove(); toast = null; toastKey = ""; } return; }
    if (toast && toastKey === t.key && document.contains(toast)) return;
    if (toast) toast.remove();
    toastKey = t.key;
    toast = el("div", { id: "tr-toast", class: t.cls }, [el("span", { text: t.text }),
      t.btn ? el("button", { on: { click: t.btn[1] } }, [t.btn[0]]) : null,
      el("button", { class: "x", title: "Dismiss", on: { click: function () { dismissed[t.key] = 1; updateToast(); } } }, ["×"])]);
    document.body.appendChild(toast);
  }

  function joinForm() {
    var ssidIn = pick.hidden ? el("input", { type: "text", placeholder: "Network name (SSID)", autocomplete: "off" }) : null;
    var pskIn = el("input", { type: "password", placeholder: pick.secured ? "Password" : "Open network: no password", autocomplete: "new-password" });
    if (!pick.secured) pskIn.disabled = true;
    var go = el("button", { class: "b p", on: { click: function () {
      var ssid = ssidIn ? ssidIn.value : pick.ssid;
      act("connect", "POST", "connect", { ssid: ssid, psk: pskIn.value, hidden: !!pick.hidden }).then(function (j) { if (j) { pick = null; render(); } }).catch(note);
    } } }, [busy === "connect" ? "Connecting…" : "Connect"]);
    go.disabled = !!busy || !!pick.enterprise;
    var f = el("div", { style: "padding:4px 8px 8px" }, [ssidIn, pskIn,
      pick.enterprise ? el("div", { class: "muted", text: "802.1X (enterprise) networks aren’t supported yet." }) : null,
      el("div", { style: "display:flex;gap:8px" }, [go, el("button", { class: "b", on: { click: function () { pick = null; render(); } } }, ["Cancel"])])]);
    later(function () { (ssidIn || pskIn).focus(); }, 0);
    return f;
  }

  /* ---------- Settings menu entry ---------- */
  function settingsLinks() {
    return [].filter.call(document.querySelectorAll("a[href]"), function (a) {
      if (a.closest("#tr-nav-item")) return false;
      try { return SETTINGS_RE.test(new URL(a.getAttribute("href"), location.href).pathname); } catch (e) { return false; }
    });
  }
  function isActive(a) {
    return a.getAttribute("aria-current") === "page" || /(^|[\s_-])(active|selected)/i.test(a.className + " " + (a.parentElement ? a.parentElement.className : ""));
  }
  // Walk up from the links until they are siblings under one parent: that parent is the menu.
  function findMenu(links) {
    for (var k = 0; k < 5; k++) {
      var groups = new Map();
      links.forEach(function (a) {
        var it = a; for (var i = 0; i < k && it; i++) it = it.parentElement;
        if (!it || !it.parentElement) return;
        var g = groups.get(it.parentElement) || new Set(); g.add(it); groups.set(it.parentElement, g);
      });
      var best = null;
      groups.forEach(function (items, parent) { if (items.size >= 3 && (!best || items.size > best.items.size)) best = { parent: parent, items: items, k: k }; });
      if (best) return best;
    }
    return null;
  }
  function itemOf(a, k) { var it = a; for (var i = 0; i < k; i++) it = it.parentElement; return it; }
  function replaceLabel(root, from) {
    var w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT), n, done = false;
    while ((n = w.nextNode())) {
      if (!done && n.nodeValue.trim() && (n.nodeValue.trim() === from || !from)) { n.nodeValue = LABEL; done = true; }
      else if (done && n.nodeValue.trim()) n.nodeValue = "";   // drop counters/badges copied from the template
    }
    return done;
  }
  var SUITCASE = '<rect x="3" y="7" width="18" height="13" rx="2" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="M8 7V5.5A1.5 1.5 0 0 1 9.5 4h5A1.5 1.5 0 0 1 16 5.5V7M3 12h18" fill="none" stroke="currentColor" stroke-width="1.6"/>';

  function mountNav() {
    var m = SETTINGS_RE.exec(location.pathname);
    if (!m) { nav = null; return false; }
    if (nav && document.contains(nav.item)) return true;
    var links = settingsLinks();
    var menu = links.length >= 3 ? findMenu(links) : null;
    var diag = { path: location.pathname, links: links.length, iframes: document.querySelectorAll("iframe").length };
    if (!menu) { sendDiag(diag); return false; }
    var anchors = [].filter.call(links, function (a) { return menu.items.has(itemOf(a, menu.k)); });
    var inactive = anchors.filter(function (a) { return !isActive(a); });
    var tpl = inactive.filter(function (a) { return /\/settings\/(internet|wan)\b/.test(a.getAttribute("href")); })[0] || inactive[0] || anchors[0];
    var tplItem = itemOf(tpl, menu.k), activeA = anchors.filter(isActive)[0] || null;
    var item = tplItem.cloneNode(true);
    item.id = "tr-nav-item";
    var link = item.tagName === "A" ? item : item.querySelector("a");
    link.setAttribute("href", "/network/" + m[1] + "/settings/travel");
    link.removeAttribute("aria-current");
    var labelOk = replaceLabel(item, (tpl.textContent || "").trim());
    var svg = item.querySelector("svg");
    if (svg) { svg.setAttribute("viewBox", "0 0 24 24"); svg.innerHTML = SUITCASE; }
    on(item, "click", function (e) {
      e.preventDefault(); e.stopPropagation();
      if (mode === "page") return;
      openPanel("page", contentRect(menu.parent));
      setNavActive(true);
    }, true);
    tplItem.parentNode.insertBefore(item, tplItem.nextSibling);
    nav = { item: item, link: link, menu: menu.parent, tplItem: tplItem, tpl: tpl, activeA: activeA, k: menu.k, saved: null };
    // Any other menu click closes our page and lets UniFi navigate normally.
    on(menu.parent, "click", function (e) { if (!e.target.closest("#tr-nav-item") && mode === "page") closePanel(); }, true);
    diag.k = menu.k; diag.items = menu.items.size; diag.menuTag = menu.parent.tagName; diag.itemTag = tplItem.tagName;
    diag.template = (tpl.textContent || "").trim().slice(0, 30); diag.labelReplaced = labelOk; diag.icon = !!svg;
    diag.activeFound = !!activeA; diag.inserted = document.contains(item);
    sendDiag(diag);
    return true;
  }
  // The content area: to the right of the settings menu column, below the header.
  function contentRect(menuEl) {
    var col = menuEl;
    while (col.parentElement && col.getBoundingClientRect().height < innerHeight * 0.6) col = col.parentElement;
    var r = col.getBoundingClientRect(), m = menuEl.getBoundingClientRect();
    return { left: Math.round(Math.max(r.right, m.right)), top: Math.round(Math.max(0, r.top)) };
  }
  function setNavActive(on) {
    if (!nav) return;
    var items = [nav.item, nav.activeA && itemOf(nav.activeA, nav.k)];
    if (on && !nav.saved && nav.activeA) {
      var actItem = itemOf(nav.activeA, nav.k);
      nav.saved = { aCls: nav.activeA.className, iCls: actItem.className, aCur: nav.activeA.getAttribute("aria-current") };
      nav.link.className = nav.activeA.className; if (nav.item !== nav.link) nav.item.className = actItem.className;
      nav.activeA.className = nav.tpl.className; if (actItem !== nav.activeA) actItem.className = nav.tplItem.className;
      nav.activeA.removeAttribute("aria-current"); nav.link.setAttribute("aria-current", "page");
    } else if (!on && nav.saved) {
      var ai = itemOf(nav.activeA, nav.k);
      nav.activeA.className = nav.saved.aCls; if (ai !== nav.activeA) ai.className = nav.saved.iCls;
      if (nav.saved.aCur) nav.activeA.setAttribute("aria-current", nav.saved.aCur);
      nav.link.className = nav.tpl.className; if (nav.item !== nav.link) nav.item.className = nav.tplItem.className;
      nav.link.removeAttribute("aria-current");
      nav.saved = null;
    }
    return items;
  }
  function sendDiag(d) {
    var key = d.path + "|" + (d.inserted ? 1 : 0);
    if (diagSent[key]) return; diagSent[key] = 1;
    d.ua = navigator.userAgent.slice(0, 80); d.vw = innerWidth;
    req("POST", "diag", d).catch(function () {});
  }

  /* ---------- floating fallback + status dots ---------- */
  function updateIndicators() {
    var c = "tr-dot " + dotClass();
    if (fab) fab.querySelector(".tr-dot").className = c;
    updateToast();
  }
  function ensureFab(show) {
    if (show && !(fab && document.contains(fab))) {
      fab = el("button", { id: "tr-fab", on: { click: function () { panel ? closePanel() : openPanel("drawer"); } } }, [el("span", { class: "tr-dot" }), "Travel"]);
      document.body.appendChild(fab); updateIndicators();
    } else if (!show && fab) { fab.remove(); fab = null; if (mode === "drawer") closePanel(); }
  }

  /* ---------- keep everything in place as the SPA re-renders ---------- */
  var queued = false;
  function check() {
    queued = false;
    if (location.pathname !== lastPath) {           // UniFi navigated: our page is no longer what's shown
      lastPath = location.pathname;
      if (mode === "page") closePanel();
      nav = null;
    }
    // The floating button is the way in on every page. (Adding an entry to the
    // Network app's Settings menu didn't work on Network 9.0; mountNav() is
    // kept but switched off.)
    if (MENU_ENTRY) mountNav();
    ensureFab(true);
    if (mode === "page" && nav) placePage(contentRect(nav.menu));
  }
  function schedule() { if (!queued) { queued = true; later(check, 250); } }

  function boot() {
    if (!document.getElementById("tr-style")) document.head.appendChild(el("style", { id: "tr-style", text: css }));
    // Only show anything once the API answers, i.e. after login.
    req("GET", "status").then(function (j) { state = j; start(); }).catch(function (e) {
      // Logged in but the agent isn't answering: still show the button (red),
      // so the panel can say how to bring it back.
      if (isDown(e)) { agentDown = true; start(); } else later(boot, 5000);
    });
  }
  var started = false;
  function start() {
    if (started) return; started = true;
    new MutationObserver(safe(schedule)).observe(document.body, { childList: true, subtree: true });
    on(window, "resize", schedule);
    every(schedule, 1000);
    every(function () { if (!panel) refresh(); }, 15000);
    check();
  }
  if (document.body) boot(); else on(document, "DOMContentLoaded", boot);

  } catch (e) { /* never let the GUI's error reporter see us */ }
})();
