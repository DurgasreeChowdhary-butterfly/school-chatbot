/* School chat window. Add to any web page with one tag:
     <script src="https://YOUR-SERVER/widget/chat.js" defer></script>
   Optional attributes on the tag:
     data-api="https://YOUR-SERVER"  where the chatbot backend runs (default: where this file came from)
     data-campus="pilot-campus"      skip the campus question for a campus-specific page
     data-open="true"                open the chat window straight away
     data-theme="light" | "dark"     force a theme (default: follows the visitor's device) */
(function () {
  "use strict";
  var script = document.currentScript;
  var scriptUrl = new URL(script.src, location.href);
  var API = (script.getAttribute("data-api") || scriptUrl.origin).replace(/\/$/, "");
  var FIXED_CAMPUS = script.getAttribute("data-campus") || "";
  var FALLBACK = "I'm having trouble right now. Please call the front office.";
  var GROUPS = [
    { id: "prospective", label: "I'm exploring admissions" },
    { id: "existing", label: "I'm a current parent or student" },
    { id: "vendor", label: "Business or vendor enquiry" }
  ];

  // ---------- Saved state (sessionStorage: kept while the browser tab is open) ----------
  var KEY = "schoolChat:";
  function load(name, fallback) {
    try { var v = sessionStorage.getItem(KEY + name); return v === null ? fallback : JSON.parse(v); }
    catch (e) { return fallback; }
  }
  function save(name, value) { try { sessionStorage.setItem(KEY + name, JSON.stringify(value)); } catch (e) {} }
  function newId() {
    // The session id is the only key to this chat's history, so it must be unguessable.
    // randomUUID only exists on HTTPS pages; getRandomValues works everywhere (never use Math.random here).
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    var bytes = new Uint8Array(16);
    crypto.getRandomValues(bytes);
    return "s-" + Array.prototype.map.call(bytes, function (b) { return ("0" + b.toString(16)).slice(-2); }).join("");
  }
  var state = {
    sessionId: load("session", null) || newId(),
    campus: load("campus", ""),
    group: load("group", ""),
    log: load("log", []),        // messages shown, so a page reload keeps the conversation
    started: load("started", false)
  };
  save("session", state.sessionId);
  var config = { demo: true, school_name: "School", assistant_name: "School Assistant", campuses: [], menus: {} };
  var busy = false;

  // ---------- Build the window ----------
  var css = document.createElement("link");
  css.rel = "stylesheet";
  css.href = new URL("chat.css", scriptUrl).href;
  document.head.appendChild(css);

  var root = document.createElement("div");
  root.className = "sc-root";
  var theme = script.getAttribute("data-theme");
  if (theme === "light" || theme === "dark") root.setAttribute("data-theme", theme);
  root.innerHTML =
    '<button class="sc-launcher" type="button" aria-label="Open chat with the school assistant">' +
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z"/></svg>' +
    '<span>Ask us</span></button>' +
    '<section class="sc-panel" role="dialog" aria-label="Chat with the school assistant" hidden>' +
    '<div class="sc-head"><div class="sc-avatar" aria-hidden="true"></div>' +
    '<div class="sc-title"><strong></strong><span></span></div>' +
    '<span class="sc-demo" hidden>Demo</span>' +
    '<button class="sc-icon-btn sc-restart" type="button" title="Start a new chat" aria-label="Start a new chat">&#x21bb;</button>' +
    '<button class="sc-icon-btn sc-close" type="button" aria-label="Close chat">&#x2715;</button></div>' +
    '<div class="sc-msgs" aria-live="polite"></div>' +
    '<div class="sc-chips"></div>' +
    '<form class="sc-form" autocomplete="off"><input type="text" maxlength="1000" placeholder="Type your question..." aria-label="Type your message">' +
    '<button type="submit">Send</button></form>' +
    '<div class="sc-foot"></div></section>';
  document.body.appendChild(root);

  var $ = function (sel) { return root.querySelector(sel); };
  var launcher = $(".sc-launcher"), panel = $(".sc-panel"), msgs = $(".sc-msgs"), chips = $(".sc-chips");
  var form = $(".sc-form"), input = $(".sc-form input"), sendBtn = $(".sc-form button");

  // ---------- Showing messages ----------
  // Bot text is built from DOM nodes with createElement and textContent only, never innerHTML, so nothing in a
  // reply can run as code. Only contacts published in kb/ (the "links" list from /config) become links:
  // tel: and mailto: for those phones and emails, and https links on the school's own website.
  // findLinks() and linksIn() follow exactly the same rules as find() and links_in() in backend/app/contacts.py.
  // Both are checked against the same examples in tests/data/link_cases.json; change both files together.
  var WEB = /\bhttps?:\/\/[^ \t\n\r\f\v<>"']+/g;                    // http is found only so it stays plain text
  var EMAIL = /[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+/g;
  var PHONE = /\+?[0-9][0-9 \t()\-]{6,16}[0-9]/g;                  // digits with spaces, dashes or brackets
  var TRAILING = /[.,;:!?)\]}'"]+$/;                                // "...fees." -> "...fees"
  function phoneDigits(s) {
    var d = s.replace(/[^0-9]/g, "");
    if (d.length === 12 && d.indexOf("91") === 0) d = d.slice(2);
    else if (d.length === 11 && d.charAt(0) === "0") d = d.slice(1);
    return d.length === 10 ? d : null;
  }
  // A phone number must stand on its own: not part of a reference like E-1001, a date, a decimal or a longer number.
  function standsAlone(text, start, end) {
    var before = text.charAt(start - 1), after = text.charAt(end), after2 = text.charAt(end + 1);
    if (before && /[A-Za-z0-9_\-\/.]/.test(before)) return false;
    if (after && /[A-Za-z0-9_]/.test(after)) return false;
    return !((after === "." || after === ",") && /[0-9]/.test(after2));
  }
  // Everything that looks like a web address, email or phone number, in order, without overlaps.
  // Web addresses are taken first, so an email or number inside one is not found separately.
  function findLinks(text) {
    var found = [];
    [["web", WEB], ["email", EMAIL], ["phone", PHONE]].forEach(function (pair) {
      var m, re = new RegExp(pair[1].source, "g");
      while ((m = re.exec(text))) {
        var start = m.index, word = pair[0] === "web" ? m[0].replace(TRAILING, "") : m[0], end = start + word.length;
        if (pair[0] === "phone" && !standsAlone(text, start, end)) continue;
        var taken = found.some(function (f) { return start < f.end && end > f.start; });
        if (!taken) found.push({ kind: pair[0], start: start, end: end, text: word });
      }
    });
    return found.sort(function (a, b) { return a.start - b.start; });
  }
  // The link for one found piece of text, or null if it must stay plain text.
  // ok = { phones: [10 digits], emails: [lowercase], website: host }
  function linkFor(kind, text, ok) {
    if (kind === "phone") {
      var d = phoneDigits(text);
      return d && (ok.phones || []).indexOf(d) >= 0 ? { kind: "phone", href: "tel:+91" + d } : null;
    }
    if (kind === "email") {
      var e = text.toLowerCase();
      return (ok.emails || []).indexOf(e) >= 0 ? { kind: "email", href: "mailto:" + e } : null;
    }
    var site = (ok.website || "").toLowerCase().replace(/^www\./, "");
    if (text.slice(0, 8) !== "https://") return null;
    var host = text.slice(8).split(/[\/?#]/)[0].toLowerCase();
    // No user name or port ("@" or ":" in the host part), and only the school's site or its sub-domains.
    var onSite = site && host.indexOf("@") < 0 && host.indexOf(":") < 0 &&
      (host === site || host.slice(-site.length - 1) === "." + site);
    return onSite ? { kind: "web", href: text } : null;   // the text as written: it has passed every check
  }
  // The links shown for `text`: [{kind, href, start, end, text}], in order.
  function linksIn(text, ok) {
    var out = [];
    findLinks(text).forEach(function (f) {
      var link = linkFor(f.kind, f.text, ok);
      if (link) { link.start = f.start; link.end = f.end; link.text = f.text; out.push(link); }
    });
    return out;
  }
  function allowedLinks() {
    var l = config.links || {}, c = (l.campuses || {})[state.campus] || {};
    return { phones: c.phones || [], emails: c.emails || [], website: l.website || "" };
  }
  // Add `text` to `parent`, with allowed contacts as links and everything else as plain text nodes.
  function addLinked(parent, text) {
    var at = 0;
    linksIn(text, allowedLinks()).forEach(function (link) {
      if (link.start > at) parent.appendChild(document.createTextNode(text.slice(at, link.start)));
      var a = document.createElement("a");
      a.href = link.href;
      a.textContent = link.text;
      if (link.kind === "web") { a.target = "_blank"; a.rel = "noopener noreferrer"; }
      parent.appendChild(a);
      at = link.end;
    });
    if (at < text.length) parent.appendChild(document.createTextNode(text.slice(at)));
  }
  // One line of text with **bold** parts.
  function addInline(parent, text) {
    text.split(/\*\*(.+?)\*\*/).forEach(function (part, i) {
      if (!part) return;
      if (i % 2) { var b = document.createElement("b"); addLinked(b, part); parent.appendChild(b); }
      else addLinked(parent, part);
    });
  }
  // The bot's plain text as DOM nodes: paragraphs, bullet/numbered lists, **bold** and allowed links.
  function format(text) {
    var out = document.createDocumentFragment(), list = null;
    String(text).split(/\n/).forEach(function (line) {
      var t = line.trim(), m;
      if ((m = t.match(/^[-*•]\s+(.*)$/)) || (m = t.match(/^\d+[.)]\s+(.*)$/))) {
        var type = /^\d/.test(t) ? "ol" : "ul";
        if (!list || list.tagName.toLowerCase() !== type) { list = document.createElement(type); out.appendChild(list); }
        var li = document.createElement("li");
        addInline(li, m[1]);
        list.appendChild(li);
        return;
      }
      list = null;
      if (t) { var p = document.createElement("p"); addInline(p, t); out.appendChild(p); }
    });
    return out;
  }
  function scrollDown() { msgs.scrollTop = msgs.scrollHeight; }
  function render(entry) {
    var el = document.createElement("div");
    el.className = "sc-msg " + (entry.who === "you" ? "sc-you" : "sc-bot") + (entry.error ? " sc-error" : "");
    if (entry.who === "you") el.textContent = entry.text; else el.appendChild(format(entry.text));
    msgs.appendChild(el);
    scrollDown();
    return el;
  }
  function add(who, text, extra) {
    var entry = { who: who, text: text };
    if (extra && extra.error) entry.error = true;
    state.log.push(entry);
    state.log = state.log.slice(-60);
    save("log", state.log);
    return render(entry);
  }
  function typing(on) {
    var t = msgs.querySelector(".sc-typing");
    if (on && !t) {
      t = document.createElement("div");
      t.className = "sc-msg sc-bot sc-typing";
      t.setAttribute("aria-label", "Assistant is typing");
      t.innerHTML = "<i></i><i></i><i></i>";
      msgs.appendChild(t);
      scrollDown();
    } else if (!on && t) t.remove();
  }
  // Quick-reply buttons. Each item: {label, onClick} or a plain string (sent as a message).
  function setChips(items) {
    chips.innerHTML = "";
    items.forEach(function (item) {
      var b = document.createElement("button");
      b.type = "button";
      b.className = "sc-chip" + (item.alt ? " sc-alt" : "");
      b.textContent = item.label || item;
      b.onclick = function () { if (busy) return; if (item.onClick) item.onClick(); else send(item.label || item); };
      chips.appendChild(b);
    });
  }

  // ---------- Opening flow: greeting -> campus -> group -> menu ----------
  function start() {
    state.started = true; save("started", true);
    add("bot", "Hello! I'm the " + config.assistant_name + " for " + config.school_name +
      ". I answer from the school's approved information and can pass your request to the right person.");
    if (FIXED_CAMPUS || config.campuses.length === 0) { chooseCampus(FIXED_CAMPUS || "pilot-campus", true); return; }
    askCampus();
  }
  function askCampus() {
    add("bot", "Which campus are you asking about?");
    campusChips();
  }
  function campusChips() {
    setChips(config.campuses.map(function (c) {
      return { label: c.name, onClick: function () { add("you", c.name); chooseCampus(c.id); } };
    }));
  }
  function campusName(id) {
    for (var i = 0; i < config.campuses.length; i++) if (config.campuses[i].id === id) return config.campuses[i].name;
    return id;
  }
  function chooseCampus(id, silent) {
    state.campus = id; save("campus", id);
    if (!silent) add("bot", "Thank you. I'll answer for " + campusName(id) + ".");
    askGroup();
  }
  function askGroup() {
    add("bot", "Which of these describes you?");
    groupChips();
  }
  function groupChips() {
    setChips(GROUPS.map(function (g) {
      return { label: g.label, onClick: function () { add("you", g.label); chooseGroup(g.id); } };
    }));
  }
  function chooseGroup(id) {
    state.group = id; save("group", id);
    if (id === "vendor") { send("I have a business or vendor enquiry. Who should I contact?", { silent: true }); return; }
    add("bot", id === "prospective"
      ? "Great. Ask me anything about admissions, or choose a topic below."
      : "Welcome. I can help with the calendar, fees, transport and PTM, or pass a concern to the right person.");
    showMenu();
  }
  function showMenu() {
    var items = (config.menus[state.group] || []).slice();
    setChips(items.concat([{ label: "Talk to a person", alt: true }]));
  }
  function afterReply() {
    setChips([
      { label: "Menu", onClick: showMenu },
      { label: "Talk to a person", alt: true }
    ]);
  }

  // ---------- Talking to the backend ----------
  function send(text, opts) {
    text = String(text || "").trim();
    if (!text || busy) return;
    opts = opts || {};
    if (!state.campus) { state.campus = FIXED_CAMPUS || (config.campuses[0] && config.campuses[0].id) || "pilot-campus"; save("campus", state.campus); }
    if (!opts.silent) add("you", text);
    input.value = "";
    chips.innerHTML = "";
    setBusy(true);
    fetch(API + "/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: state.sessionId, campus: state.campus, message: text, group: state.group || null })
    })
      .then(function (r) { return r.json().then(function (body) { return { ok: r.ok, body: body }; }); })
      .then(function (res) {
        var body = res.body || {};
        setDemo(body.demo);
        add("bot", body.reply || FALLBACK, { error: !res.ok });
        if (body.action && actions[body.action]) actions[body.action](body); else afterReply();
      })
      .catch(function () { add("bot", FALLBACK, { error: true }); afterReply(); })
      .then(function () { setBusy(false); });
  }
  // The callback form shown when the AI cannot answer (fallback mode). It posts to /callback, which never uses the
  // AI. Built with createElement/textContent only, like every bot message.
  function field(card, id, label, attrs) {
    var wrap = document.createElement("label");
    wrap.className = "sc-field";
    wrap.setAttribute("for", id);
    var span = document.createElement("span");
    span.textContent = label;
    var inp = document.createElement("input");
    inp.id = id;
    for (var k in attrs) inp.setAttribute(k, attrs[k]);
    wrap.appendChild(span);
    wrap.appendChild(inp);
    card.appendChild(wrap);
    return inp;
  }
  function callbackForm(body) {
    var card = document.createElement("form");
    card.className = "sc-msg sc-bot sc-card sc-callback";
    card.noValidate = true;
    var title = document.createElement("h4");
    title.textContent = "Request a call back";
    card.appendChild(title);
    var uid = "sc-cb-" + Date.now();
    var name = field(card, uid + "-name", "Your name", { autocomplete: "name", maxlength: "80", required: "" });
    var mobile = field(card, uid + "-mobile", "Mobile number", { type: "tel", inputmode: "tel", autocomplete: "tel", maxlength: "20", required: "" });
    var reason = field(card, uid + "-reason", "What is it about? (optional)", { maxlength: "300" });
    if (body.notice) {
      var more = document.createElement("details");
      var summary = document.createElement("summary");
      summary.textContent = "Privacy notice";
      more.appendChild(summary);
      more.appendChild(format(body.notice));
      card.appendChild(more);
    }
    var agreeWrap = document.createElement("label");
    agreeWrap.className = "sc-agree";
    var agreeBox = document.createElement("input");
    agreeBox.type = "checkbox";
    var agreeText = document.createElement("span");
    agreeText.textContent = "I agree to the privacy notice";
    agreeWrap.appendChild(agreeBox);
    agreeWrap.appendChild(agreeText);
    card.appendChild(agreeWrap);
    var problem = document.createElement("p");
    problem.className = "sc-problem";
    problem.setAttribute("role", "alert");
    card.appendChild(problem);
    var row = document.createElement("div");
    row.className = "sc-card-actions";
    var sendBtn2 = document.createElement("button");
    sendBtn2.type = "submit";
    sendBtn2.className = "sc-chip";
    sendBtn2.textContent = "Request a call back";
    var later = document.createElement("button");
    later.type = "button";
    later.className = "sc-chip sc-alt";
    later.textContent = "Not now";
    later.onclick = function () { card.remove(); afterReply(); };
    row.appendChild(sendBtn2);
    row.appendChild(later);
    card.appendChild(row);
    card.addEventListener("submit", function (e) {
      e.preventDefault();
      if (busy) return;
      problem.textContent = "";
      sendBtn2.disabled = true;
      fetch(API + "/callback", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: state.sessionId, campus: state.campus, name: name.value, mobile: mobile.value,
                               reason: reason.value, agree: agreeBox.checked })
      })
        .then(function (r) { return r.json().then(function (b) { return { ok: r.ok, body: b }; }); })
        .then(function (res) {
          if (res.ok) { card.remove(); add("bot", res.body.reply); afterReply(); }
          else { problem.textContent = res.body.reply || FALLBACK; sendBtn2.disabled = false; }
        })
        .catch(function () { problem.textContent = FALLBACK; sendBtn2.disabled = false; });
    });
    msgs.appendChild(card);
    scrollDown();
    name.focus();
    setChips([{ label: "Menu", onClick: showMenu, alt: true }]);
  }
  // Extra steps the backend can ask for.
  var actions = {
    callback_form: callbackForm,
    // Privacy notice with "I agree" / "No thanks", shown before any personal details are collected.
    consent: function (body) {
      var card = document.createElement("div");
      card.className = "sc-msg sc-bot sc-card sc-consent";
      var title = document.createElement("h4");
      title.textContent = "Privacy notice";
      card.appendChild(title);
      card.appendChild(format(body.notice || "We use your details only to answer your request."));
      var row = document.createElement("div");
      row.className = "sc-card-actions";
      card.appendChild(row);
      [{ label: "I agree", agree: true }, { label: "No thanks", agree: false, alt: true }].forEach(function (choice) {
        var b = document.createElement("button");
        b.type = "button";
        b.className = "sc-chip" + (choice.alt ? " sc-alt" : "");
        b.textContent = choice.label;
        b.onclick = function () { answerConsent(choice.agree, card); };
        row.appendChild(b);
      });
      msgs.appendChild(card);
      scrollDown();
      setChips([{ label: "Menu", onClick: showMenu, alt: true }]);
    }
  };
  function answerConsent(agree, card) {
    if (busy) return;
    card.querySelector(".sc-card-actions").remove();
    fetch(API + "/consent", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: state.sessionId, agree: agree })
    })
      .then(function (r) { if (!r.ok) throw new Error("consent failed"); })
      .then(function () { send(agree ? "I agree to the privacy notice." : "No thanks, I don't want to share my details."); })
      .catch(function () { add("bot", FALLBACK, { error: true }); afterReply(); });
  }

  function setBusy(on) {
    busy = on;
    typing(on);
    sendBtn.disabled = on;
  }
  function setDemo(demo) {
    if (typeof demo !== "boolean") return;
    config.demo = demo;
    $(".sc-demo").hidden = !demo;
    $(".sc-foot").textContent = demo ? "Demo: answers use dummy data for a fictional school." : "Answers come from the school's approved information.";
  }

  form.addEventListener("submit", function (e) { e.preventDefault(); send(input.value); });
  launcher.addEventListener("click", open);
  $(".sc-close").addEventListener("click", function () { panel.hidden = true; launcher.hidden = false; launcher.focus(); });
  $(".sc-restart").addEventListener("click", function () {
    if (busy) return;
    state = { sessionId: newId(), campus: "", group: "", log: [], started: false };
    ["campus", "group", "log", "started"].forEach(function (k) { try { sessionStorage.removeItem(KEY + k); } catch (e) {} });
    save("session", state.sessionId);
    msgs.innerHTML = ""; chips.innerHTML = "";
    start();
  });

  function open() {
    panel.hidden = false;
    launcher.hidden = true;
    if (!state.started) start();
    input.focus();
  }

  // ---------- Start up ----------
  fetch(API + "/config")
    .then(function (r) { return r.json(); })
    .catch(function () { return {}; })
    .then(function (c) {
      for (var k in c) config[k] = c[k];
      $(".sc-avatar").textContent = (config.school_name.match(/\b\w/g) || ["S"]).slice(0, 2).join("").toUpperCase();
      $(".sc-title strong").textContent = config.assistant_name;
      $(".sc-title span").textContent = config.school_name;
      setDemo(config.demo);
      state.log.forEach(render);          // restore the conversation after a page reload
      if (state.started) { if (state.group) afterReply(); else if (state.campus) groupChips(); else campusChips(); }
      if (script.getAttribute("data-open") === "true") open();
    });

  // linksIn is exposed (it only reads its arguments) so tests can check it against tests/data/link_cases.json.
  window.SchoolChat = { open: open, actions: actions, send: send, linksIn: linksIn };
})();
