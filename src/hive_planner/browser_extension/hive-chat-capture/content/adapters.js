(function () {
  /**
   * Per-site adapters plus a generic fallback, so a chat on any site can be captured.
   *
   * An adapter only finds the message elements and says who wrote each one. Turning an
   * element into Markdown and delivering it to Hive is shared (content.js).
   * Selectors for sites other than ChatGPT are best effort and may drift as sites
   * change; when one finds nothing, the generic extractor takes over.
   */

  const USER_WORDS = /\b(user|human|you|query|prompt|question)\b/i;
  const ASSISTANT_WORDS = /\b(assistant|bot|model|ai|claude|gpt|chatgpt|gemini|response|answer|reply|copilot|grok)\b/i;

  const SITES = [
    {
      id: "chatgpt",
      name: "ChatGPT",
      hosts: ["chatgpt.com", "chat.openai.com"],
      turnSelector: '[data-testid^="conversation-turn-"]',
      // ChatGPT also has a backend API that returns the complete conversation.
      fullExport: true,
    },
    {
      id: "claude",
      name: "Claude",
      hosts: ["claude.ai"],
      turnSelector: '[data-testid="user-message"], .font-claude-response, [data-testid="assistant-message"]',
      roleOf: (el) => (el.matches('[data-testid="user-message"]') ? "user" : "assistant"),
    },
    {
      id: "gemini",
      name: "Gemini",
      hosts: ["gemini.google.com"],
      turnSelector: "user-query, model-response",
      roleOf: (el) => (el.tagName.toLowerCase() === "user-query" ? "user" : "assistant"),
    },
  ];

  // Hosts that get the in-page button automatically but use the generic extractor.
  const GENERIC_HOSTS = {
    "perplexity.ai": "Perplexity",
    "copilot.microsoft.com": "Copilot",
    "grok.com": "Grok",
    "chat.mistral.ai": "Le Chat",
    "chat.deepseek.com": "DeepSeek",
    "poe.com": "Poe",
    "huggingface.co": "HuggingChat",
    "chat.qwen.ai": "Qwen",
    "kimi.com": "Kimi",
  };

  function hostMatches(hostname, host) {
    return hostname === host || hostname.endsWith("." + host);
  }

  function detectSite(hostname) {
    const host = String(hostname || "").toLowerCase();
    for (const site of SITES) {
      if (site.hosts.some((h) => hostMatches(host, h))) return site;
    }
    for (const [h, name] of Object.entries(GENERIC_HOSTS)) {
      if (hostMatches(host, h)) {
        return { id: h.replace(/[^a-z0-9]+/g, "-"), name, hosts: [h], generic: true };
      }
    }
    const bare = host.replace(/^www\./, "");
    return { id: bare.replace(/[^a-z0-9]+/g, "-") || "web-chat", name: bare || "Web chat", hosts: [host], generic: true, unknown: true };
  }

  function attrText(el) {
    return [
      // Web-component chat UIs name the role in the tag itself (<user-query>, <model-response>).
      el.tagName.includes("-") ? el.tagName.toLowerCase() : "",
      el.getAttribute("data-message-author-role"),
      el.getAttribute("data-role"),
      el.getAttribute("data-author"),
      el.getAttribute("data-sender"),
      el.getAttribute("data-testid"),
      el.getAttribute("data-message-role"),
      typeof el.className === "string" ? el.className : "",
    ]
      .filter(Boolean)
      .join(" ");
  }

  function guessRole(el) {
    const explicit = (
      el.getAttribute("data-message-author-role") ||
      el.getAttribute("data-role") ||
      el.getAttribute("data-author") ||
      el.getAttribute("data-sender") ||
      ""
    ).toLowerCase();
    if (explicit === "user" || explicit === "human") return "user";
    if (explicit === "assistant" || explicit === "model" || explicit === "bot" || explicit === "ai") return "assistant";
    const text = attrText(el).replace(/[_-]+/g, " ");
    const user = USER_WORDS.test(text);
    const assistant = ASSISTANT_WORDS.test(text);
    if (user && !assistant) return "user";
    if (assistant && !user) return "assistant";
    return "unknown";
  }

  // A custom element counts as a turn only if its tag names a message as well as a role, so
  // <user-query> and <model-response> do and <user-menu> and <model-selector> do not.
  const TURN_TAG_WORDS = /(query|message|msg|response|turn|prompt|answer|reply|bubble)/i;

  function isTurnTag(el) {
    const tag = el.tagName;
    return tag.includes("-") && TURN_TAG_WORDS.test(tag);
  }

  const GENERIC_SELECTOR = [
    "[data-message-author-role]",
    "[data-role]",
    "[data-author]",
    "[data-sender]",
    "[data-message-role]",
    '[data-testid*="message" i]',
    '[data-testid*="user" i]',
    '[data-testid*="assistant" i]',
    '[data-testid*="response" i]',
    '[class*="message" i]',
    '[class*="chat-turn" i]',
    '[class*="conversation-turn" i]',
  ].join(",");

  function outermost(elements) {
    const set = new Set(elements);
    return elements.filter((el) => {
      for (let p = el.parentElement; p; p = p.parentElement) {
        if (set.has(p)) return false;
      }
      return true;
    });
  }

  function hasText(el) {
    return (el.innerText || el.textContent || "").trim().length > 0;
  }

  /** Message elements found by attribute and class hints, in page order. */
  function genericAttributeTurns(root) {
    const hinted = new Set(root.querySelectorAll(GENERIC_SELECTOR));
    for (const el of root.querySelectorAll("*")) {
      if (isTurnTag(el)) hinted.add(el);
    }
    // Cheap test first (does it say who wrote it?), then the costlier one: judge by what is left after
    // controls and hidden labels are removed, so a bar of buttons is not a turn. Cloning every hinted
    // element up front would copy whole page wrappers.
    const withRole = Array.from(hinted)
      .map((el) => ({ role: guessRole(el), el }))
      .filter((t) => t.role !== "unknown")
      .filter((t) => cleanNode(t.el).textContent.trim().length > 0);
    // Only elements that say who wrote them count. That skips list containers such as
    // ".messages" (no role of their own) so their children are found instead.
    const kept = new Set(outermost(withRole.map((t) => t.el)));
    const turns = withRole.filter((t) => kept.has(t.el));
    // Need real signal: at least two role-bearing messages, else the hints matched layout noise.
    return turns.length >= 2 ? turns : [];
  }

  /** Last resort: sibling blocks in the main area, roles unknown. */
  function genericBlockTurns(root) {
    const main = root.querySelector("main") || root.body || root;
    const articles = Array.from(main.querySelectorAll("article, [role='article']")).filter(hasText);
    if (articles.length >= 2) return outermost(articles).map((el) => ({ role: "unknown", el }));
    return [];
  }

  function adapterTurns(site, root) {
    if (!site.turnSelector) return [];
    const nodes = Array.from(root.querySelectorAll(site.turnSelector)).filter(hasText);
    return outermost(nodes).map((el) => ({
      role: site.roleOf ? site.roleOf(el) : guessRole(el.querySelector("[data-message-author-role]") || el),
      el,
    }));
  }

  /**
   * Find the turns on the page. Returns {turns: [{role, el}], strategy}.
   * Order tried: the site's own adapter, attribute hints, article blocks.
   */
  function findTurns(site, root) {
    const doc = root || document;
    const fromAdapter = adapterTurns(site, doc);
    if (fromAdapter.length) return { turns: fromAdapter, strategy: `adapter:${site.id}` };
    const byAttr = genericAttributeTurns(doc);
    if (byAttr.length) return { turns: byAttr, strategy: "generic:attributes" };
    const byBlock = genericBlockTurns(doc);
    if (byBlock.length) return { turns: byBlock, strategy: "generic:articles" };
    return { turns: [], strategy: "none" };
  }

  // Controls, action bars, relative timestamps ("49 minutes ago") and screen-reader-only labels
  // ("You said", "Gemini said") are page chrome, not the message.
  const STRIP =
    "button, svg, script, style, nav, form, textarea, input, [aria-hidden='true'], [data-hive-skip], " +
    ".cdk-visually-hidden, .sr-only, .visually-hidden, [class*='visually-hidden'], " +
    "time, [data-testid*='actions']";

  /** A copy of the turn element with controls removed, so Markdown carries the message and not the chrome. */
  function cleanNode(el) {
    const clone = el.cloneNode(true);
    clone.querySelectorAll(STRIP).forEach((n) => n.remove());
    // Narrow to the message body only when one element holds nearly all of the text. Otherwise keep
    // everything: a code block or a second section must never push out the prose around it.
    const bodies = clone.querySelectorAll(".markdown, [data-message-content], .whitespace-pre-wrap");
    if (bodies.length === 1) {
      const whole = (clone.textContent || "").trim().length;
      const part = (bodies[0].textContent || "").trim().length;
      if (whole > 0 && part >= whole * 0.8) return bodies[0];
    }
    return clone;
  }

  globalThis.HiveAdapters = { SITES, GENERIC_HOSTS, detectSite, findTurns, cleanNode, guessRole };
})();
