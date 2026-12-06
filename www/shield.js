/* Telemetry shield for the UniFi OS GUI on the UniFi Express.
   nginx puts this first in <head>, so it runs before any of UniFi's code and
   stops the GUI's crash reports (Sentry), product analytics (Mixpanel) and
   Google Analytics/Tag Manager from leaving the browser. Nothing else is touched.
   Blocked requests get an empty success so the GUI never retries or complains.
   The panel shows the count via window.__travelBlocked(). */
(function () {
  "use strict";
  var BLOCK = /(^|\.)(sentry\.io|sentry-cdn\.com|mixpanel\.com|mxpnl\.com|google-analytics\.com|googletagmanager\.com|analytics\.google\.com|doubleclick\.net)$/i;
  var SINK = "/travel/blocked";          // nginx answers 204 No Content
  var hits = {};
  // From this (top) window: a detached iframe, as Sentry leaves its own, has no
  // working Response or Promise of its own.
  var Response = window.Response, Promise = window.Promise;

  function host(u) {
    try { return new URL(String(u && u.url ? u.url : u), location.href).hostname; } catch (e) { return ""; }
  }
  function blocked(u) {
    var h = host(u);
    if (h && BLOCK.test(h)) { hits[h] = (hits[h] || 0) + 1; return true; }
    return false;
  }

  function shield(w) {
    try {
      if (!w || w.__travelShield) return;
      w.__travelShield = true;               // throws for cross-origin frames: fine
    } catch (e) { return; }

    try {
      var f = w.fetch;
      if (f) {
        w.fetch = function (input, init) {
          if (blocked(input)) return Promise.resolve(new Response(null, { status: 204 }));
          return f.apply(this, arguments);
        };
      }
    } catch (e) { /* keep going */ }

    try {
      var X = w.XMLHttpRequest && w.XMLHttpRequest.prototype, open = X && X.open;
      if (open) {
        X.open = function (method, url) {
          var a = Array.prototype.slice.call(arguments);
          if (blocked(url)) { a[0] = "GET"; a[1] = SINK; }
          return open.apply(this, a);
        };
      }
    } catch (e) { /* keep going */ }

    try {
      var nav = w.navigator, beacon = nav && nav.sendBeacon;
      if (beacon) {
        nav.sendBeacon = function (url) {
          if (blocked(url)) return true;
          return beacon.apply(nav, arguments);
        };
      }
    } catch (e) { /* keep going */ }

    // <script src> (Tag Manager) and <img src> pixels (Analytics)
    ["HTMLScriptElement", "HTMLImageElement"].forEach(function (cls) {
      try {
        var P = w[cls].prototype, d = Object.getOwnPropertyDescriptor(P, "src");
        if (d && d.set) {
          Object.defineProperty(P, "src", {
            configurable: true, enumerable: d.enumerable, get: d.get,
            set: function (v) { d.set.call(this, blocked(v) ? SINK : v); }
          });
        }
        var sa = P.setAttribute;
        P.setAttribute = function (name, v) {
          if (String(name).toLowerCase() === "src" && blocked(v)) v = SINK;
          return sa.call(this, name, v);
        };
      } catch (e) { /* keep going */ }
    });

    // Sentry takes a fresh fetch from a hidden iframe to dodge patches like the
    // one above: shield every same-origin frame as soon as code reaches into it.
    try {
      var IP = w.HTMLIFrameElement.prototype, cw = Object.getOwnPropertyDescriptor(IP, "contentWindow");
      if (cw && cw.get) {
        Object.defineProperty(IP, "contentWindow", {
          configurable: true, enumerable: cw.enumerable,
          get: function () { var win = cw.get.call(this); shield(win); return win; }
        });
      }
      var cd = Object.getOwnPropertyDescriptor(IP, "contentDocument");
      if (cd && cd.get) {
        Object.defineProperty(IP, "contentDocument", {
          configurable: true, enumerable: cd.enumerable,
          get: function () { var doc = cd.get.call(this); if (doc) shield(doc.defaultView); return doc; }
        });
      }
    } catch (e) { /* keep going */ }
  }

  shield(window);
  window.__travelBlocked = function () {
    var n = 0, k;
    for (k in hits) n += hits[k];
    return { total: n, hosts: Object.assign({}, hits) };
  };
})();
