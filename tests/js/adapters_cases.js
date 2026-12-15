// Runs the real extension scripts (markdown.js, adapters.js, scroll.js) in jsdom on small pages
// and prints the result as JSON. Driven by tests/test_chat_capture_js.py.
const fs = require("fs");
const path = require("path");
const { JSDOM } = require("jsdom");

const BASE = path.join(__dirname, "..", "..", "src", "hive_planner", "browser_extension", "hive-chat-capture", "content");

function page(html, url = "https://x.example/c/1") {
  const w = new JSDOM("<main>" + html + "</main>", { url, runScripts: "outside-only" }).window;
  Object.defineProperty(w.HTMLElement.prototype, "innerText", { get() { return this.textContent; } });
  for (const f of ["markdown.js", "adapters.js"]) w.eval(fs.readFileSync(path.join(BASE, f), "utf8"));
  return w;
}

function turns(html, host) {
  const w = page(html);
  const A = w.HiveAdapters, M = w.HiveMarkdown;
  const r = A.findTurns(A.detectSite(host || "z.example"), w.document);
  return { strategy: r.strategy, turns: r.turns.map((t) => [t.role, M.nodeToMarkdownText(A.cleanNode(t.el))]) };
}

async function scroll(startTop) {
  const w = new JSDOM("<main id=c><div data-hive-turn>a</div></main>", { url: "https://x.example/c/1", runScripts: "outside-only" }).window;
  const c = w.document.getElementById("c");
  let top = startTop;
  Object.defineProperty(c, "scrollTop", { get: () => top, set: (v) => { top = Math.max(0, Math.min(v, 800)); } });
  Object.defineProperty(c, "scrollHeight", { get: () => 1000 });
  Object.defineProperty(c, "clientHeight", { get: () => 200 });
  w.getComputedStyle = () => ({ overflowY: "auto" });
  w.scrollTo = () => {};
  w.eval(fs.readFileSync(path.join(BASE, "scroll.js"), "utf8"));
  await w.HiveScroll.scrollConversationToTop({ turnSelector: "[data-hive-turn]", delayMs: 1 });
  return top;
}

const EXT = path.join(BASE, "..");

/** Run the real background.js. `cfg` is hive-config.json (null = missing); `hive` answers the POST. */
async function background({ cfg, hive }) {
  const calls = [];
  let handler;
  const ctx = {
    chrome: { runtime: { getURL: (p) => "chrome-extension://x/" + p, onMessage: { addListener: (f) => { handler = f; } } } },
    fetch: async (url, opts) => {
      if (url.endsWith("hive-config.json")) {
        return cfg === null ? { ok: false } : { ok: true, json: async () => cfg };
      }
      calls.push({ url, auth: opts.headers.Authorization, method: opts.method, body: JSON.parse(opts.body) });
      if (hive === "down") throw new TypeError("Failed to fetch");
      return { ok: hive.status === 200, status: hive.status, json: async () => hive.body };
    },
    JSON, Error, TypeError, Promise,
  };
  require("vm").runInNewContext(fs.readFileSync(path.join(EXT, "background.js"), "utf8"), ctx);
  const reply = await new Promise((res) => handler({ type: "HIVE_SEND", payload: { markdown: "# t" } }, {}, res));
  return { reply, calls };
}

/** Click the real popup with a stubbed chrome API; `tab` and `exportReply` set the scenario. */
async function popup({ tab, exportReply, pingFails = 0, injectFails = false, button = "export", projects, choose, slowList = false }) {
  const html = fs.readFileSync(path.join(EXT, "popup", "popup.html"), "utf8").replace(/<script[^>]*><\/script>/, "");
  const w = new JSDOM(html, { runScripts: "outside-only" }).window;
  let pings = 0;
  const injected = [], asked = [], chosen = [];
  w.chrome = {
    runtime: { getManifest: () => ({ version: "9.9.9" }), sendMessage: () => new Promise((r) => setTimeout(() => r(projects), slowList ? 200 : 0)) },
    tabs: {
      query: async () => [tab],
      sendMessage: async (_id, msg) => {
        if (msg.type === "PING") {
          pings += 1;
          if (pings <= pingFails) throw new Error("Could not establish connection. Receiving end does not exist.");
          return { ok: true };
        }
        asked.push(msg.to);
        chosen.push(msg.project);
        return exportReply;
      },
    },
    scripting: {
      executeScript: async (o) => { if (injectFails) throw new Error("Cannot access contents of the page"); injected.push(...o.files); },
      insertCSS: async () => {},
    },
  };
  w.eval(fs.readFileSync(path.join(EXT, "popup", "popup.js"), "utf8"));
  if (!slowList) await new Promise((r) => setTimeout(r, 30)); // let the project list arrive
  if (choose) w.document.getElementById("project").value = choose;
  const row = w.document.getElementById("project-row"), note = w.document.getElementById("project-note");
  w.document.getElementById(button).click();
  for (let i = 0; i < 60 && w.document.getElementById("export").disabled; i++) await new Promise((r) => setTimeout(r, 25));
  const status = w.document.getElementById("status");
  return { chosen, rowShown: !row.hidden, noteShown: !note.hidden, asked, downloadDisabledAfter: w.document.getElementById("download").disabled, version: w.document.getElementById("version").textContent, text: status.textContent, kind: status.className, injected: injected.length, pings, disabledAfter: w.document.getElementById("export").disabled };
}

/** The title the real content.js gives a capture, for a tab with this URL, document title and chat markup. */
async function titleOf(url, docTitle, body) {
  const w = new JSDOM("<head><title>" + docTitle + "</title></head><body><main>" + body + "</main></body>", { url, runScripts: "outside-only", pretendToBeVisual: true }).window;
  Object.defineProperty(w.HTMLElement.prototype, "innerText", { get() { return this.textContent; } });
  let listener;
  const sent = [];
  w.chrome = { runtime: { sendMessage: (m, cb) => { sent.push(m); cb({ ok: true }); }, lastError: null, onMessage: { addListener: (f) => { listener = f; } } } };
  w.alert = () => {}; w.confirm = () => true; w.scrollTo = () => {};
  for (const f of ["markdown.js", "scroll.js", "api.js", "adapters.js", "content.js"]) w.eval(fs.readFileSync(path.join(BASE, f), "utf8"));
  await new Promise((r) => listener({ type: "EXPORT_MARKDOWN" }, {}, r));
  return sent[0].payload.title;
}

/** The real background.js listing projects. `answer` is Hive's reply; `last` the remembered choice. */
async function listing(answer, last) {
  let handler;
  const store = last ? { lastProject: last } : {};
  const ctx = {
    chrome: {
      runtime: { getURL: (p) => p, onMessage: { addListener: (f) => { handler = f; } } },
      storage: { local: { get: async (k) => ({ [k]: store[k] }), set: async (o) => Object.assign(store, o) } },
    },
    fetch: async (url) => {
      if (url.endsWith("hive-config.json")) return { ok: true, json: async () => ({ port: 1, token: "t" }) };
      return { ok: answer.status === 200, status: answer.status, json: async () => answer.body };
    },
    JSON, Error, TypeError, Promise, Array, Object,
  };
  require("vm").runInNewContext(fs.readFileSync(path.join(EXT, "background.js"), "utf8"), ctx);
  const ask = (message) => new Promise((res) => handler(message, {}, res));
  const reply = await ask({ type: "HIVE_PROJECTS" });
  return { reply, store };
}

/** Click the page's Send tab with these projects, then press `press` ("Save", "Cancel") in the prompt. */
async function prompted(projects, press, choose) {
  const w = new JSDOM('<body><main><div data-testid="user-message">q</div><div class="font-claude-response"><p>a</p></div></main></body>',
    { url: "https://claude.ai/chat/x", runScripts: "outside-only", pretendToBeVisual: true }).window;
  Object.defineProperty(w.HTMLElement.prototype, "innerText", { get() { return this.textContent; } });
  let shadow = null;
  const attach = w.Element.prototype.attachShadow;
  w.Element.prototype.attachShadow = function (o) { shadow = attach.call(this, o); shadow.mode_asked = o.mode; return shadow; };
  const sent = [];
  let click;
  const add = w.HTMLButtonElement.prototype.addEventListener;
  w.HTMLButtonElement.prototype.addEventListener = function (type, fn, o) {
    if (this.id === "hive-chat-capture-fab" && type === "click") click = fn; // the page tab refuses untrusted clicks
    return add.call(this, type, fn, o);
  };
  w.chrome = { runtime: { lastError: null, onMessage: { addListener: () => {} }, sendMessage: (m, cb) => {
    if (m.type === "HIVE_PROJECTS") return cb({ ok: true, projects, selected: projects[0].id });
    sent.push(m); cb({ ok: true, project: "P", saved: "a/b.md" });
  } } };
  w.alert = () => {}; w.confirm = () => true; w.scrollTo = () => {};
  for (const f of ["markdown.js", "scroll.js", "api.js", "adapters.js", "content.js"]) w.eval(fs.readFileSync(path.join(BASE, f), "utf8"));
  click({ isTrusted: true });
  const wait = () => new Promise((r) => setTimeout(r, 150));
  await wait();
  const out = { asked: !!shadow, options: [], mode: shadow && shadow.mode_asked };
  if (shadow && press === "redraw") {
    const body = w.document.createElement("body");
    body.innerHTML = '<main><div data-testid="user-message">q2</div></main>';
    w.document.documentElement.replaceChild(body, w.document.body);
    await wait();
    out.survived = shadow.host.isConnected;
    shadow.host.remove(); // and if the site does take it, the next capture must still work
    await wait();
  } else if (shadow) {
    const select = shadow.querySelector("select");
    out.options = [...select.options].map((o) => o.textContent);
    if (choose) select.value = choose;
    [...shadow.querySelectorAll("button")].find((b) => b.textContent === press).click();
    await wait();
  }
  for (let i = 0; i < 40 && press === "Save" && !sent.length; i++) await wait();
  out.sends = sent.length;
  out.project = sent[0] ? sent[0].payload.project || null : null;
  out.label = w.document.getElementById("hive-chat-capture-fab").textContent;
  out.gone = !shadow || !shadow.host.isConnected;
  w.close();
  return out;
}

const TWO = [{ id: "A", name: "alpha", active: true }, { id: "B", name: "beta", active: false }];

/** Does the in-page button come back after the page removes it, or swaps its whole <body>? */
async function buttonSurvival() {
  const w = new JSDOM('<body><main><div data-testid="user-message">q</div></main></body>', { url: "https://claude.ai/chat/x", runScripts: "outside-only", pretendToBeVisual: true }).window;
  w.chrome = { runtime: { sendMessage: () => {}, lastError: null, onMessage: { addListener: () => {} } } };
  for (const f of ["markdown.js", "scroll.js", "api.js", "adapters.js", "content.js"]) w.eval(fs.readFileSync(path.join(BASE, f), "utf8"));
  const count = () => w.document.querySelectorAll("#hive-chat-capture-fab").length;
  const wait = () => new Promise((r) => setTimeout(r, 120));
  const out = { start: count() };
  w.document.getElementById("hive-chat-capture-fab").remove();
  await wait();
  out.after_removal = count();
  const nb = w.document.createElement("body");
  nb.innerHTML = "<main>new page</main>";
  w.document.documentElement.replaceChild(nb, w.document.body);
  await wait();
  out.after_body_swap = count();
  w.document.getElementById("hive-chat-capture-fab").remove();
  await wait();
  out.after_second_removal = count();  // the new body is watched too
  return out;
}

/** Run the real content.js on a Claude-shaped page; `reply` is what the background worker answers. */
async function flow(reply, message = { type: "EXPORT_MARKDOWN" }) {
  const w = new JSDOM('<body><main><div data-testid="user-message"><p>Hi there</p></div><div class="font-claude-response"><p>Hello</p><button>Copy</button></div></main></body>',
    { url: "https://claude.ai/chat/abc-123", runScripts: "outside-only", pretendToBeVisual: true }).window;
  Object.defineProperty(w.HTMLElement.prototype, "innerText", { get() { return this.textContent; } });
  const sent = [], downloads = [], alerts = [];
  let listener;
  const rt = { lastError: null, onMessage: { addListener: (f) => { listener = f; } } };
  rt.sendMessage = (m, cb) => {
    sent.push(m);
    // a reloaded extension: the old page script either throws or reports lastError
    if (reply === "stale-throw") throw new Error("Extension context invalidated.");
    if (reply === "stale-lasterror") { rt.lastError = { message: "Extension context invalidated." }; cb(undefined); rt.lastError = null; return; }
    cb(reply);
  };
  w.chrome = { runtime: rt };
  w.alert = (m) => alerts.push(m);
  w.confirm = () => true;
  w.scrollTo = () => {};
  w.URL.createObjectURL = () => "blob:x";
  w.URL.revokeObjectURL = () => {};
  w.HTMLAnchorElement.prototype.click = function () { downloads.push(this.download); };
  for (const f of ["markdown.js", "scroll.js", "api.js", "adapters.js", "content.js"]) w.eval(fs.readFileSync(path.join(BASE, f), "utf8"));
  const result = await new Promise((res) => listener(message, {}, res));
  const payload = (sent[0] || {}).payload || {};
  return { result, sends: sent.length, site: payload.site, turnCount: payload.turnCount, markdown: payload.markdown || "", downloads, alerts };
}

/** A ChatGPT message node, shaped like the backend API's. */
function node(id, parent, role, parts, extra = {}) {
  return { id, parent, children: [], message: { id, author: { role }, create_time: extra.t || 1, content: { content_type: "text", parts }, metadata: extra.metadata || {}, status: "finished_successfully", channel: extra.channel, recipient: extra.recipient || "all" } };
}

/** The real content.js on a ChatGPT page with a stubbed fetch. `answer(url)` returns {status, body} per URL. */
async function chatgpt(urlPath, answer, { token = "tok-123", fallbackDom = "" } = {}) {
  const boot = token ? '<script id="client-bootstrap">' + JSON.stringify({ session: { accessToken: token } }) + "</script>" : "";
  const w = new JSDOM("<head><title>ChatGPT</title></head><body>" + boot + "<main>" + fallbackDom + "</main></body>", { url: "https://chatgpt.com" + urlPath, runScripts: "outside-only", pretendToBeVisual: true }).window;
  Object.defineProperty(w.HTMLElement.prototype, "innerText", { get() { return this.textContent; } });
  const calls = [], sent = [], confirms = [];
  w.fetch = async (url, opts) => {
    calls.push({ url: url.replace("https://chatgpt.com", ""), auth: (opts.headers || {}).Authorization || null });
    const r = answer(url);
    return { ok: r.status === 200, status: r.status, statusText: r.status === 200 ? "OK" : "ERR", json: async () => r.body };
  };
  let listener;
  w.chrome = { runtime: { sendMessage: (m, cb) => { sent.push(m); cb({ ok: true }); }, lastError: null, onMessage: { addListener: (f) => { listener = f; } } } };
  w.alert = () => {};
  w.confirm = (m) => { confirms.push(m); return true; };
  w.scrollTo = () => {};
  for (const f of ["markdown.js", "scroll.js", "api.js", "adapters.js", "content.js"]) w.eval(fs.readFileSync(path.join(BASE, f), "utf8"));
  const result = await new Promise((res) => listener({ type: "EXPORT_MARKDOWN" }, {}, res));
  const p = (sent[0] || {}).payload || {};
  return { result, title: p.title, source: p.source, partial: p.partial, markdown: p.markdown || "", calls, confirms };
}

const GPT_TREE = {
  title: "Trip plan",
  current_node: "a2",
  mapping: {
    root: node("root", null, "system", [""], { metadata: { is_visually_hidden_from_conversation: true } }),
    u1: node("u1", "root", "user", ["Plan a trip to Lisbon"], { t: 10 }),
    th: node("th", "u1", "assistant", ["(private reasoning)"], { t: 11, channel: "analysis" }),
    tool: node("tool", "th", "tool", ["{\"search\": 1}"], { t: 12 }),
    a1: node("a1", "tool", "assistant", ["Three days works. citeturn0search1 Book early."], { t: 13, channel: "final" }),
    u2: node("u2", "a1", "user", ["Add food", { content_type: "image_asset_pointer", asset_pointer: "file-service://img1" }], { t: 20 }),
    a2: node("a2", "u2", "assistant", ["Try pastel de nata.\n\n```py\nprint(1)\n```"], { t: 21 }),
    other: node("other", "u1", "assistant", ["An abandoned branch"], { t: 15 }),
  },
};

/** A turn nested 6000 levels deep (built by script: a parser stops at 512) must still be captured. */
async function deepFlow() {
  const w = new JSDOM('<body><main><div data-testid="user-message">Q</div><div class="font-claude-response" id="a"></div></main></body>', { url: "https://claude.ai/chat/deep", runScripts: "outside-only", pretendToBeVisual: true }).window;
  let cur = w.document.getElementById("a");
  for (let i = 0; i < 6000; i++) { const n = w.document.createElement(i % 2 ? "span" : "div"); cur.appendChild(n); cur = n; }
  cur.textContent = "bottom of the pile";
  Object.defineProperty(w.HTMLElement.prototype, "innerText", { get() { return this.textContent; } });
  const sent = [];
  let listener;
  w.chrome = { runtime: { sendMessage: (m, cb) => { sent.push(m); cb({ ok: true }); }, lastError: null, onMessage: { addListener: (f) => { listener = f; } } } };
  w.alert = () => {}; w.confirm = () => true; w.scrollTo = () => {};
  for (const f of ["markdown.js", "scroll.js", "api.js", "adapters.js", "content.js"]) w.eval(fs.readFileSync(path.join(BASE, f), "utf8"));
  const result = await new Promise((res) => listener({ type: "EXPORT_MARKDOWN" }, {}, res));
  return { result, markdown: (sent[0] || { payload: {} }).payload.markdown || "" };
}

/** The converter on small bits of HTML. */
function markdownOf(cases) {
  const w = new JSDOM("<body></body>", { runScripts: "outside-only" }).window;
  w.eval(fs.readFileSync(path.join(BASE, "markdown.js"), "utf8"));
  const res = {};
  for (const [name, html] of Object.entries(cases)) {
    const box = w.document.createElement("div");
    box.innerHTML = html;
    res[name] = w.HiveMarkdown.nodeToMarkdownText(box);
  }
  return res;
}

function detect(hosts) {
  const w = new JSDOM("<p></p>", { runScripts: "outside-only" }).window;
  w.eval(fs.readFileSync(path.join(BASE, "adapters.js"), "utf8"));
  const res = {};
  for (const h of hosts) {
    const s = w.HiveAdapters.detectSite(h);
    res[h] = [s.id, s.unknown ? "unknown" : s.generic ? "generic" : "adapter"];
  }
  return res;
}

(async () => {
  const out = {
    gpt_share: await chatgpt("/share/abc-123", () => ({ status: 200, body: GPT_TREE })),
    gpt_conversation: await chatgpt("/c/abc-123", (url) => (url.endsWith("abc-123") ? { status: 404, body: {} } : { status: 200, body: GPT_TREE })),
    gpt_all_fail_dom_fallback: await chatgpt("/c/abc-123", () => ({ status: 500, body: {} }), { token: "", fallbackDom: '<div data-testid="conversation-turn-1"><div data-message-author-role="user"><div class="whitespace-pre-wrap">from the page</div></div></div><div data-testid="conversation-turn-2"><div data-message-author-role="assistant"><div class="markdown"><p>visible reply</p></div></div></div>' }),
    gpt_home_page: await chatgpt("/", () => ({ status: 200, body: GPT_TREE })),
    gpt_no_current_node: await chatgpt("/share/x", () => ({ status: 200, body: { title: "Old", mapping: { b: node("b", "a", "assistant", ["second"], { t: 5 }), a: node("a", null, "user", ["first"], { t: 4 }) } } })),
    deep: await deepFlow(),
    md: markdownOf({
      inline_code_backslash: "<p>Use <code>\\d+</code> on <code>C:\\Users</code></p>",
      inline_code_backtick: "<p>Type <code>a`b</code> now</p>",
      emphasis_space: "<p>a <b>bold </b>b</p>",
      empty_bold: "<p>x<strong></strong>y</p>",
      div_lines: "<div>Line one</div><div>Line two</div>",
      div_spans: "<div><span>a</span><span>b</span></div>",
      fence_in_code: "<pre><code>```py\nprint(1)\n```</code></pre>",
      lang_cpp: '<pre><code class="language-c++">int x;</code></pre>',
      ol_start: '<ol start="3"><li>three</li><li>four</li></ol>',
      nested_ol: "<ol><li>one<ul><li>sub</li></ul></li><li>two</li></ol>",
      data_image: '<p><img alt="pic" src="data:image/png;base64,AAAA"></p>',
      web_image: '<p><img alt="pic" src="https://x.example/a.png"></p>',
      table_br: "<table><tr><th>A</th><th>B</th></tr><tr><td>x<br>y</td><td>p|q</td></tr><tr><td>short</td></tr></table>",
      link_no_href: "<p><a>just text</a></p>",
      link: '<p><a href="https://x.example/p?a=1">site</a></p>',
      strike: "<p>old <del>gone</del></p>",
      structure: "<h2>Title</h2><blockquote><p>quoted</p></blockquote><ul><li>a</li><li>b</li></ul><hr>",
    }),
    detect: detect(["claude.ai", "CLAUDE.AI", "chat.claude.ai", "claude.ai.evil.com", "evilclaude.ai", "chat.openai.com.evil.io", "www.perplexity.ai", "localhost", ""]),
    bg_unpaired: await background({ cfg: null, hive: "down" }),
    bg_no_token: await background({ cfg: { port: 1 }, hive: "down" }),
    bg_down: await background({ cfg: { port: 47615, token: "t" }, hive: "down" }),
    bg_bad_token: await background({ cfg: { port: 47615, token: "t" }, hive: { status: 401, body: { error: "Bad token. Reinstall the extension from Hive Planner." } } }),
    bg_ok: await background({ cfg: { port: 47615, token: "t" }, hive: { status: 200, body: { saved: "a/b.md", project: "p" } } }),
    popup_delivered: await popup({ tab: { id: 1, url: "https://claude.ai/chat/x" }, exportReply: { ok: true, delivered: "hive", turns: 4 } }),
    popup_fallback_partial: await popup({ tab: { id: 1, url: "https://a.example/c" }, exportReply: { ok: true, delivered: "file", filename: "t.md", why: "Hive Planner is not running", turns: 2, partial: true } }),
    popup_internal_page: await popup({ tab: { id: 1, url: "chrome://extensions" } }),
    popup_empty: await popup({ tab: { id: 1, url: "https://a.example/c" }, exportReply: { ok: false, reason: "empty" } }),
    popup_failure: await popup({ tab: { id: 1, url: "https://a.example/c" }, exportReply: { ok: false, reason: "TypeError: boom" } }),
    popup_injects_then_works: await popup({ tab: { id: 1, url: "https://a.example/c" }, pingFails: 1, exportReply: { ok: true, delivered: "hive", turns: 1 } }),
    popup_never_starts: await popup({ tab: { id: 1, url: "https://a.example/c" }, pingFails: 99, exportReply: {} }),
    popup_cannot_inject: await popup({ tab: { id: 1, url: "https://a.example/c" }, pingFails: 99, injectFails: true, exportReply: {} }),
    button_survival: await buttonSurvival(),
    titles: {
      gemini: await titleOf("https://gemini.google.com/app/x", "Capture Test Acknowledgment - Google Gemini", "<user-query>q</user-query><model-response>a</model-response>"),
      claude: await titleOf("https://claude.ai/chat/x", "Lorem ipsum test message - Claude", '<div data-testid="user-message">q</div><div class="font-claude-response">a</div>'),
      bare_name: await titleOf("https://claude.ai/chat/x", "Claude", '<div data-testid="user-message">q</div><div class="font-claude-response">a</div>'),
      site_word_in_title: await titleOf("https://claude.ai/chat/x", "Why use Claude? - My notes", '<div data-testid="user-message">q</div><div class="font-claude-response">a</div>'),
      prefix: await titleOf("https://chatgpt.com/c/1", "ChatGPT - Budget plan", '<div data-testid="conversation-turn-1"><div data-message-author-role="user">q</div></div>'),
      dashes: await titleOf("https://claude.ai/chat/x", "Python - a primer - Claude", '<div data-testid="user-message">q</div><div class="font-claude-response">a</div>'),
      unknown_site: await titleOf("https://chat.foo.example/c/1", "My plan | Foo Chat", '<div data-role="user">q</div><div data-role="assistant">a</div>'),
    },
    flow_delivered: await flow({ ok: true, saved: "context-library/sources/chats/claude/x.md", project: "p" }),
    flow_stale_throw: await flow("stale-throw"),
    flow_stale_lasterror: await flow("stale-lasterror"),
    list_last: await listing({ status: 200, body: { projects: TWO } }, "B"),
    list_stale_last: await listing({ status: 200, body: { projects: TWO } }, "gone"),
    list_old_hive: await listing({ status: 404, body: {} }),
    prompt_save: await prompted(TWO, "Save", "B"),
    prompt_cancel: await prompted(TWO, "Cancel"),
    prompt_redraw: await prompted(TWO, "redraw"),
    prompt_one: await prompted([TWO[0]], "Save"),
    popup_projects: await popup({ tab: { id: 1, url: "https://claude.ai/chat/x" }, projects: { ok: true, projects: TWO, selected: "A" }, choose: "B", exportReply: { ok: true, delivered: "hive", turns: 1 } }),
    popup_early_click: await popup({ tab: { id: 1, url: "https://claude.ai/chat/x" }, slowList: true, projects: { ok: true, projects: TWO, selected: "B" }, exportReply: { ok: true, delivered: "hive", turns: 1 } }),
    popup_old_hive: await popup({ tab: { id: 1, url: "https://claude.ai/chat/x" }, projects: { ok: false, old: true }, exportReply: { ok: true, delivered: "hive", turns: 1 } }),
    flow_download: await flow({ ok: true }, { type: "EXPORT_MARKDOWN", to: "file" }),
    popup_download: await popup({ tab: { id: 1, url: "https://claude.ai/chat/x" }, button: "download", exportReply: { ok: true, delivered: "file", turns: 2, filename: "t.md" } }),
    popup_saved: await popup({ tab: { id: 1, url: "https://claude.ai/chat/x" }, exportReply: { ok: true, delivered: "hive", turns: 4, project: "My Game", saved: "context-library/sources/chats/chatgpt/a.md" } }),
    flow_fallback: await flow({ ok: false, reason: "Hive Planner is not running" }),
    claude: turns('<div data-testid="user-message"><p>Hi</p></div><div class="font-claude-response"><p>Hello <b>you</b></p><button>Copy</button></div>', "claude.ai"),
    gemini: turns('<user-query><span class="cdk-visually-hidden">You said</span><p>q1</p><button>Edit</button></user-query><model-response><span class="cdk-visually-hidden">Gemini said</span><div class="markdown"><p>a1</p></div></model-response>', "gemini.google.com"),
    claude_actions_bar: turns('<div data-testid="user-message"><p>Q</p></div><div data-testid="assistant-message"><div class="font-claude-response"><p>Answer</p></div><div data-testid="message-actions"><button>Copy</button><time>49 minutes ago</time></div></div>', "claude.ai"),
    chatgpt: turns('<div data-testid="conversation-turn-1"><div data-message-author-role="user"><div class="whitespace-pre-wrap">hey</div></div></div><div data-testid="conversation-turn-2"><div data-message-author-role="assistant"><div class="markdown"><p>yo</p></div></div></div>', "chatgpt.com"),
    container: turns('<div class="messages"><div class="message user">ask</div><div class="message bot">ans</div></div>'),
    wrappers: turns('<div class="chat-messages"><div class="user-message-wrapper"><div class="user-message-content">q</div></div><div class="assistant-message-wrapper"><div class="assistant-message-content">a</div></div></div>'),
    tailwind_me: turns('<div class="me-4 message">x</div><div class="message">y</div>'),
    custom_tags: turns('<user-query>q</user-query><model-response>a</model-response>'),
    widgets_only: turns('<user-menu>Account</user-menu><model-selector>Pro</model-selector>'),
    widgets_ignored: turns('<user-menu>Account</user-menu><user-query>q</user-query><model-response>a</model-response>'),
    articles: turns('<article>one</article><article>two</article>'),
    nothing: turns("<p>just text</p>"),
    prose_around_code: turns('<div data-role="user">q</div><div data-role="assistant"><p>Intro.</p><pre class="whitespace-pre-wrap">code()</pre><p>Outro.</p></div>'),
    two_markdown_blocks: turns('<div data-role="user">q</div><div data-role="assistant"><div class="markdown"><p>One</p></div><div class="markdown"><p>Two</p></div></div>'),
    scroll_at_bottom: await scroll(800),
    scroll_mid_page: await scroll(300),
  };
  process.stdout.write(JSON.stringify(out));
})();
