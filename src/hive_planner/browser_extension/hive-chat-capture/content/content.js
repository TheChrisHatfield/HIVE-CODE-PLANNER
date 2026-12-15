(function () {
  if (globalThis.__hiveChatCaptureBootstrapped) {
    return;
  }

  if (
    !globalThis.HiveMarkdown ||
    !globalThis.HiveScroll ||
    !globalThis.HiveSiteApi ||
    !globalThis.HiveAdapters
  ) {
    console.error("[Hive Chat Capture] Dependencies failed to load. Refresh the page.");
    return;
  }

  const { nodeToMarkdownText, plainToMarkdown, buildConversationMarkdown, sanitizeFilename } =
    globalThis.HiveMarkdown;
  const { scrollConversationToTop } = globalThis.HiveScroll;
  const { extractConversationFromApi } = globalThis.HiveSiteApi;
  const { detectSite, findTurns, cleanNode } = globalThis.HiveAdapters;

  const BUTTON_ID = "hive-chat-capture-fab";
  const DOWNLOAD_ID = "hive-chat-capture-download";
  const TOAST_ID = "hive-chat-capture-toast";
  const LABELS = { [BUTTON_ID]: "Send to Hive", [DOWNLOAD_ID]: "Download .md" };
  const TAG = "data-hive-turn";
  let exportInFlight = false;

  const site = detectSite(location.hostname);

  function turnContent(el) {
    let md = "";
    let clean = el;
    try {
      clean = cleanNode(el);
      md = nodeToMarkdownText(clean);
    } catch (_err) {
      // A page nested too deeply for cloning or the converter (a stack overflow) must still be captured, as plain text.
      md = "";
    }
    if (md) return md;
    return plainToMarkdown(clean.textContent || el.innerText || "");
  }

  function extractFromDom() {
    const { turns, strategy } = findTurns(site, document);
    const messages = turns
      .map(({ role, el }) => ({ role, content: turnContent(el) }))
      .filter((m) => m.content);
    return { messages, strategy, elements: turns.map((t) => t.el) };
  }

  /** Scroll up so lazily loaded turns exist, then read the page. Works on any site. */
  async function extractFromDomFullHistory() {
    const first = extractFromDom();
    if (!first.elements.length) return { ...first, scroll: { ok: false, message: "No messages found." } };
    first.elements.forEach((el) => el.setAttribute(TAG, ""));
    let scroll;
    try {
      scroll = await scrollConversationToTop({ turnSelector: `[${TAG}]` });
    } finally {
      document.querySelectorAll(`[${TAG}]`).forEach((el) => el.removeAttribute(TAG));
    }
    // Reading again is what picks up turns that scrolling loaded.
    const after = extractFromDom();
    // A list that drops off-screen turns (virtualized) can show fewer turns at the top than the
    // reader started with. Never trade the newest turns for the oldest: keep the longer read and
    // say the history is incomplete.
    if (after.messages.length < first.messages.length) {
      return {
        ...first,
        scroll: { ok: false, message: "This page unloads off-screen messages, so only the visible ones were captured." },
      };
    }
    return { ...after, scroll };
  }

  // Words that identify the site inside a tab title: its name, plus the host's own labels
  // ("chat.foo.example" -> "foo"), so an unknown site's " | Foo Chat" suffix is recognised too.
  function siteWords() {
    const generic = new Set(["www", "com", "org", "net", "app", "ai", "io", "co", "chat", "web"]);
    const labels = location.hostname.toLowerCase().split(".").filter((l) => l.length >= 3 && !generic.has(l));
    return [site.name.toLowerCase(), ...labels].filter(Boolean);
  }

  /** Tab title without the site's name: "Plan - Google Gemini" -> "Plan", "Claude - Plan" -> "Plan". */
  function stripSiteName(raw) {
    const words = siteWords();
    // Only a short segment can be a site name, so "Why use Claude? - My notes" keeps its first part.
    const isSite = (seg) => seg.length <= 30 && words.some((w) => seg.toLowerCase().includes(w));
    let t = (raw || "").trim();
    const tail = t.match(/^(.*\S)\s+[-|\u2013\u2014\u00b7]\s+([^-|\u2013\u2014\u00b7]*)$/);
    const head = t.match(/^([^-|\u2013\u2014\u00b7]*)\s+[-|\u2013\u2014\u00b7]\s+(\S.*)$/);
    if (tail && isSite(tail[2])) t = tail[1].trim();
    else if (head && isSite(head[1])) t = head[2].trim();
    return words.includes(t.toLowerCase()) ? "" : t;
  }

  function conversationTitle() {
    return stripSiteName(document.title) || `${site.name} conversation`;
  }

  function conversationId() {
    const parts = window.location.pathname.split("/").filter(Boolean);
    return parts[parts.length - 1] || "conversation";
  }

  function downloadMarkdown(filename, markdown) {
    const blob = new Blob([markdown], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    a.style.display = "none";
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  }

  /** Plain words for a failed hand-off. A reloaded extension is the common one: the old page script
   *  outlives it and every call to the extension throws "Extension context invalidated". */
  function explainSendFailure(raw) {
    const text = String(raw || "").replace(/^Error:\s*/, "");
    if (/context invalidated|receiving end does not exist/i.test(text)) {
      return "the extension was reloaded; refresh this tab to reconnect it";
    }
    return text || "Hive did not answer";
  }

  function listProjects() {
    return new Promise((resolve) => {
      try {
        chrome.runtime.sendMessage({ type: "HIVE_PROJECTS" }, (reply) => {
          resolve(chrome.runtime.lastError ? { ok: false } : reply || { ok: false });
        });
      } catch (_err) {
        resolve({ ok: false });
      }
    });
  }

  /**
   * Ask which linked workspace to save into. Resolves the id, or null when cancelled.
   * It lives in a closed shadow root, so the website cannot read the project names.
   */
  function chooseProject(projects, selected) {
    return new Promise((resolve) => {
      const host = document.createElement("div");
      host.setAttribute("data-hive-skip", "");
      const root = host.attachShadow({ mode: "closed" });
      const style = document.createElement("style");
      style.textContent = `
        .back { position: fixed; inset: 0; z-index: 2147483647; display: grid; place-items: center;
                background: rgba(0,0,0,.35); font: 14px/1.6 system-ui, -apple-system, Segoe UI, sans-serif; }
        .box { width: min(360px, 90vw); padding: 20px; border-radius: 12px; background: #fff; color: #0d0d0d;
               box-shadow: 0 10px 40px rgba(0,0,0,.35); }
        h2 { margin: 0 0 10px; font-size: 16px; }
        select { width: 100%; padding: 8px; font: inherit; border: 1px solid #c9c4bd; border-radius: 8px; }
        .row { display: flex; justify-content: flex-end; gap: 8px; margin-top: 16px; }
        button { padding: 8px 16px; font: inherit; border: 0; border-radius: 8px; cursor: pointer; background: #f0ebe5; color: #0d0d0d; }
        button.go { background: #10a37f; color: #fff; font-weight: 600; }`;
      const back = document.createElement("div");
      back.className = "back";
      const box = document.createElement("div");
      box.className = "box";
      box.setAttribute("role", "dialog");
      box.setAttribute("aria-modal", "true");
      const heading = document.createElement("h2");
      heading.textContent = "Save this chat to which project?";
      const select = document.createElement("select");
      select.setAttribute("aria-label", "Project");
      for (const p of projects) {
        const option = document.createElement("option");
        option.value = p.id;
        option.textContent = p.active ? `${p.name}  (active)` : p.name;
        select.appendChild(option);
      }
      select.value = selected;
      let gone = null;
      const done = (value) => {
        gone.disconnect();
        host.remove();
        resolve(value);
      };
      const row = document.createElement("div");
      row.className = "row";
      for (const [label, cls, value] of [["Cancel", "", () => null], ["Save", "go", () => select.value]]) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = cls;
        button.textContent = label;
        button.addEventListener("click", () => done(value()));
        row.appendChild(button);
      }
      box.addEventListener("keydown", (event) => {
        event.stopPropagation(); // keep the site's own shortcuts quiet while the prompt is open
        if (event.key === "Escape") done(null);
      });
      box.append(heading, select, row);
      back.appendChild(box);
      root.append(style, back);
      // Beside <body>, so a site that redraws its page does not take the prompt with it. If it is
      // removed anyway, that is a Cancel: an unanswered prompt would block every later capture.
      document.documentElement.appendChild(host);
      gone = new MutationObserver(() => {
        if (!host.isConnected) done(null);
      });
      gone.observe(document.documentElement, { childList: true });
      select.focus();
    });
  }

  /** Ask the background worker to hand the chat to Hive. Resolves {ok, ...} and never throws. */
  function sendToHive(payload) {
    return new Promise((resolve) => {
      try {
        chrome.runtime.sendMessage({ type: "HIVE_SEND", payload }, (reply) => {
          if (chrome.runtime.lastError) {
            resolve({ ok: false, reason: explainSendFailure(chrome.runtime.lastError.message) });
          } else {
            resolve(reply || { ok: false, reason: "No reply from the extension." });
          }
        });
      } catch (err) {
        resolve({ ok: false, reason: explainSendFailure(err) });
      }
    });
  }

  function setFabBusy(busy, label, id = BUTTON_ID) {
    const fab = document.getElementById(id);
    if (!fab) return;
    fab.classList.toggle("hive-chat-capture-fab--busy", busy);
    if (label) fab.textContent = label;
  }

  async function collectConversation() {
    let turns = [];
    let title = conversationTitle();
    let source = "";
    let note = "";

    if (site.fullExport && !globalThis.HiveSiteApi.getConversationTargetFromLocation()) {
      return { empty: true, why: "Open a conversation first." };
    }

    if (site.fullExport) {
      try {
        const apiResult = await extractConversationFromApi();
        turns = apiResult.turns;
        title = apiResult.title || title;
        source = `${site.name} backend API (full conversation)`;
        if (apiResult.skippedRedundantVoice > 0) {
          note = `Omitted ${apiResult.skippedRedundantVoice} assistant voice transcript(s) that repeat nearby text responses (substring/filler match).`;
        }
        return { turns, title, source, note, partial: false };
      } catch (apiError) {
        console.warn("[Hive Chat Capture] Backend API failed:", apiError);
        const dom = await extractFromDomFullHistory();
        const proceed = window.confirm(
          `Full backend export failed:\n${apiError?.message || apiError}\n\n` +
            (dom.scroll?.ok ? "" : `${dom.scroll?.message || ""}\n\n`) +
            (dom.messages.length > 0
              ? `Only ${dom.messages.length} visible turn(s) are in the page.\n\n`
              : "No visible turns were found in the page.\n\n") +
            "Continue with this partial DOM export?"
        );
        if (!proceed) return { cancelled: true };
        return {
          turns: dom.messages,
          title,
          source: "Visible page DOM (partial)",
          note: "",
          partial: true,
        };
      }
    }

    const dom = await extractFromDomFullHistory();
    const partial = !dom.scroll?.ok;
    return {
      turns: dom.messages,
      title,
      source: `Page DOM (${dom.strategy})`,
      note: partial
        ? dom.scroll?.message || "Could not confirm that the full history was loaded; older messages may be missing."
        : "",
      partial,
    };
  }

  /** `to` is "hive" (hand the chat to Hive Planner) or "file" (only download the Markdown). */
  async function exportConversation(to = "hive", { ask = false, project = "" } = {}) {
    const id = to === "file" ? DOWNLOAD_ID : BUTTON_ID;
    if (exportInFlight) {
      return { ok: false, reason: "busy" };
    }
    exportInFlight = true;
    setFabBusy(true, "Reading…", id);

    try {
      // Asked before reading, so Cancel costs nothing. One project (or an older Hive) needs no question.
      if (to === "hive" && ask) {
        const list = await listProjects();
        if (list.ok && list.projects.length > 1) {
          const picked = await chooseProject(list.projects, list.selected);
          if (picked === null) return { ok: false, reason: "cancelled" };
          project = picked;
        }
      }

      const got = await collectConversation();
      if (got.cancelled) return { ok: false, reason: "cancelled" };
      if (got.empty) {
        alert(got.why);
        return { ok: false, reason: "empty" };
      }
      if (got.turns.length === 0) {
        alert("No conversation messages found on this page.");
        return { ok: false, reason: "empty" };
      }

      const exportedAt = new Date().toISOString();
      const markdown = buildConversationMarkdown(got.title, got.turns, {
        url: window.location.href,
        exportedAt,
        source: got.source,
        note: got.note,
        assistantLabel: site.name,
      });
      const filename = `${sanitizeFilename(got.title)}_${conversationId()}.md`;

      if (to === "file") {
        downloadMarkdown(filename, markdown);
        return { ok: true, turns: got.turns.length, delivered: "file", filename, partial: got.partial };
      }

      setFabBusy(true, "Sending…", id);
      const sent = await sendToHive({
        site: site.id,
        siteName: site.name,
        title: got.title,
        url: window.location.href,
        exportedAt,
        source: got.source,
        partial: got.partial,
        turnCount: got.turns.length,
        markdown,
        ...(project ? { project } : {}),
      });

      if (sent.ok) {
        return {
          ok: true,
          turns: got.turns.length,
          delivered: "hive",
          saved: sent.saved,
          project: sent.project,
          partial: got.partial,
        };
      }
      // Hive is not running or not paired: never lose the capture, save it as a file instead.
      downloadMarkdown(filename, markdown);
      return {
        ok: true,
        turns: got.turns.length,
        delivered: "file",
        filename,
        why: sent.reason || "Hive did not answer",
        partial: got.partial,
      };
    } finally {
      exportInFlight = false;
      setFabBusy(false, LABELS[id], id);
    }
  }

  function flash(id, label) {
    setFabBusy(false, label, id);
    setTimeout(() => setFabBusy(false, LABELS[id], id), 2500);
  }

  /** A short notice on the page, so "sent" also says where the file went. Click to close. */
  function showToast(text) {
    document.getElementById(TOAST_ID)?.remove();
    const toast = document.createElement("div");
    toast.id = TOAST_ID;
    toast.className = "hive-chat-capture-toast";
    toast.setAttribute("role", "status");
    toast.setAttribute("data-hive-skip", "");
    toast.textContent = text;
    toast.addEventListener("click", () => toast.remove());
    document.body.appendChild(toast);
    setTimeout(() => toast.remove(), 12000);
  }

  function reportToUser(result) {
    if (result?.reason === "busy") {
      alert("A capture is already in progress. Please wait.");
    } else if (result?.ok && result.delivered === "file" && !result.why) {
      flash(DOWNLOAD_ID, "Downloaded ✓");
    } else if (result?.ok && result.delivered === "file") {
      alert(
        `Could not send to Hive Planner: ${result.why}.\nSaved ${result.filename} to your downloads instead.`
      );
    } else if (result?.ok && result.delivered === "hive") {
      flash(BUTTON_ID, "Sent ✓");
      if (result.saved) {
        const where = result.project ? `project "${result.project}"` : "your project";
        const partial = result.partial ? "\nOlder messages may be missing." : "";
        showToast(`Saved in ${where}:\n${result.saved}${partial}`);
      }
    }
  }

  function addButton(id, modifier, title, to) {
    if (document.getElementById(id)) return;

    const btn = document.createElement("button");
    btn.id = id;
    btn.type = "button";
    btn.className = `hive-chat-capture-fab hive-chat-capture-fab--${modifier}`;
    btn.textContent = LABELS[id];
    btn.title = title;
    btn.setAttribute("data-hive-skip", "");
    btn.addEventListener("click", (event) => {
      if (!event.isTrusted) return; // a page script cannot trigger a capture
      exportConversation(to, { ask: true })
        .then(reportToUser)
        .catch((err) => {
          console.error("[Hive Chat Capture]", err);
          alert("Capture failed. See the browser console for details.");
        });
    });

    document.body.appendChild(btn);
  }

  function injectFab() {
    if (!document.body) return;
    addButton(BUTTON_ID, "send", "Send this conversation to Hive Planner", "hive");
    addButton(DOWNLOAD_ID, "download", "Download this conversation as a Markdown file", "file");
  }

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (message?.type === "PING") {
      sendResponse({ ok: true, site: site.id, siteName: site.name });
      return;
    }
    if (message?.type === "EXPORT_MARKDOWN") {
      // The popup has its own drop-down, so it is never asked again here.
      exportConversation(message.to === "file" ? "file" : "hive", { project: message.project || "" })
        .then(sendResponse)
        .catch((err) => {
          console.error("[Hive Chat Capture]", err);
          sendResponse({ ok: false, reason: String(err) });
        });
      return true;
    }
  });

  // The button is added only where the manifest injects this script on its own (known chat
  // sites). On any other site the popup injects it on demand and no button is added.
  if (!site.unknown) {
    injectFab();
    if (!document.getElementById(BUTTON_ID)) {
      document.addEventListener("DOMContentLoaded", injectFab, { once: true });
    }

    // Keep the button alive on single-page apps. Watch the page root for a replaced <body>, and the
    // body itself for the button being removed. Direct children only: a subtree watch on a chat page
    // would fire on every streamed token.
    let fabScheduled = false;
    let watchedBody = null;
    let bodyObserver = null;
    const watchBody = () => {
      if (!document.body || document.body === watchedBody) return;
      watchedBody = document.body;
      bodyObserver.observe(document.body, { childList: true });
    };
    const restore = () => {
      if (fabScheduled) return;
      fabScheduled = true;
      requestAnimationFrame(() => {
        fabScheduled = false;
        watchBody();
        injectFab(); // adds only what is missing
      });
    };
    bodyObserver = new MutationObserver(restore);
    new MutationObserver(restore).observe(document.documentElement, { childList: true });
    watchBody();
  }

  globalThis.__hiveChatCaptureBootstrapped = true;
})();
