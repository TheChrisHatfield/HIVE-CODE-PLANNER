/**
 * Lightweight HTML → Markdown for chat message bodies (any site).
 */
(function () {
  function escapeText(text) {
    return text.replace(/\\/g, "\\\\");
  }

  /** Wrap inline content in a mark, keeping the spaces just outside it ("a <b>x </b>b" -> "a **x** b"). */
  function mark(inner, token) {
    if (!inner.trim()) return inner;
    const lead = inner.match(/^\s*/)[0];
    const trail = inner.match(/\s*$/)[0];
    return `${lead}${token}${inner.trim()}${token}${trail}`;
  }

  /** The longest run of backticks in text, so a fence can be made longer than anything inside it. */
  function longestTicks(text) {
    return (String(text).match(/`+/g) || []).reduce((max, run) => Math.max(max, run.length), 0);
  }

  function nodeToMarkdown(node, context) {
    if (node.nodeType === Node.TEXT_NODE) {
      return escapeText(node.textContent);
    }
    if (node.nodeType !== Node.ELEMENT_NODE) {
      return "";
    }

    const el = /** @type {HTMLElement} */ (node);
    const tag = el.tagName.toLowerCase();

    if (tag === "br") {
      return "\n";
    }

    const children = () =>
      Array.from(el.childNodes)
        .map((child) => nodeToMarkdown(child, context))
        .join("");

    switch (tag) {
      case "p":
        return `${children().trim()}\n\n`;
      case "h1":
        return `# ${children().trim()}\n\n`;
      case "h2":
        return `## ${children().trim()}\n\n`;
      case "h3":
        return `### ${children().trim()}\n\n`;
      case "h4":
        return `#### ${children().trim()}\n\n`;
      case "h5":
        return `##### ${children().trim()}\n\n`;
      case "h6":
        return `###### ${children().trim()}\n\n`;
      case "strong":
      case "b":
        return mark(children(), "**");
      case "em":
      case "i":
        return mark(children(), "*");
      case "del":
      case "s":
      case "strike":
        return mark(children(), "~~");
      case "code": {
        const parent = el.parentElement;
        if (parent && parent.tagName.toLowerCase() === "pre") {
          return children();
        }
        // Code is literal: no escaping, and a fence longer than any backtick run inside it.
        const text = el.textContent;
        if (!text) return "";
        const ticks = longestTicks(text);
        const fence = "`".repeat(ticks + 1);
        return ticks ? `${fence} ${text} ${fence}` : `${fence}${text}${fence}`;
      }
      case "pre": {
        const code = el.querySelector("code");
        let lang = "";
        if (code) {
          const m = (code.className || "").match(/language-([\w+#.-]+)/);
          if (m) lang = m[1];
        }
        const raw = (code ? code.textContent : el.textContent) || "";
        // A block that itself contains ``` needs a longer fence, or it would end the block early.
        const fence = "`".repeat(Math.max(3, longestTicks(raw) + 1));
        return fence + lang + "\n" + raw.replace(/\n$/, "") + "\n" + fence + "\n\n";
      }
      case "a": {
        const href = el.getAttribute("href") || "";
        const label = children().trim() || href;
        return href ? `[${label}](${href})` : label;
      }
      case "ul":
        return (
          Array.from(el.children)
            .map((li) => listItem(li, "- "))
            .join("") + "\n"
        );
      case "ol": {
        const start = parseInt(el.getAttribute("start") || "1", 10);
        let n = Number.isFinite(start) ? start : 1;
        return (
          Array.from(el.children)
            .map((li) => listItem(li, `${n++}. `))
            .join("") + "\n"
        );
      }
      case "li":
        return listItem(el, "- ");
      case "blockquote":
        return (
          children()
            .trim()
            .split("\n")
            .map((line) => `> ${line}`)
            .join("\n") + "\n\n"
        );
      case "hr":
        return "---\n\n";
      case "table":
        return tableToMarkdown(el);
      case "thead":
      case "tbody":
      case "tr":
      case "th":
      case "td":
        return children();
      case "img": {
        const alt = el.getAttribute("alt") || "";
        const src = el.getAttribute("src") || "";
        // An embedded or temporary image cannot be opened later and can be megabytes of text.
        if (/^(data|blob):/i.test(src)) return `[Image${alt ? `: ${alt}` : ""}]\n\n`;
        return `![${alt}](${src})\n\n`;
      }
      case "div":
      case "article":
      case "section":
        // Block containers start and end a line, or sibling lines run together ("Line oneLine two").
        return `\n${children()}\n`;
      case "span":
        return children();
      default:
        return children();
    }
  }

  function listItem(li, bullet) {
    const indent = " ".repeat(bullet.length);
    const inner = Array.from(li.childNodes)
      .map((c) => {
        const text = nodeToMarkdown(c, {});
        // A list nested in an item starts on its own line.
        return c.nodeType === Node.ELEMENT_NODE && /^(ul|ol)$/i.test(c.tagName) ? `\n${text}` : text;
      })
      .join("")
      .trim()
      .replace(/\n{2,}/g, "\n")
      .replace(/\n/g, `\n${indent}`);
    return `${bullet}${inner}\n`;
  }

  function tableToMarkdown(table) {
    const rows = Array.from(table.querySelectorAll("tr"));
    if (rows.length === 0) return "";

    // A cell is one line: a line break inside it would end the row.
    const cellText = (cell) => {
      const copy = cell.cloneNode(true);
      copy.querySelectorAll("br").forEach((br) => br.replaceWith(" "));
      return copy.textContent.replace(/\s+/g, " ").trim().replace(/\|/g, "\\|");
    };
    const mdRows = rows.map((row) => Array.from(row.querySelectorAll("th, td")).map(cellText));

    const header = mdRows[0];
    // Short rows are padded to the header's width, or the table would not render.
    const body = mdRows.slice(1).map((r) => r.concat(Array(Math.max(0, header.length - r.length)).fill("")));
    const sep = header.map(() => "---");
    const lines = [
      `| ${header.join(" | ")} |`,
      `| ${sep.join(" | ")} |`,
      ...body.map((r) => `| ${r.join(" | ")} |`),
    ];
    return lines.join("\n") + "\n\n";
  }

  function htmlToMarkdown(html) {
    const doc = new DOMParser().parseFromString(html, "text/html");
    const body = doc.body;
    let md = nodeToMarkdown(body, {});
    md = md.replace(/\n{3,}/g, "\n\n").trim();
    return md;
  }

  /** Same as htmlToMarkdown, but for a DOM node: no HTML string is parsed, so a page that
   *  enforces Trusted Types (Gemini does) cannot block it. */
  function nodeToMarkdownText(node) {
    return nodeToMarkdown(node, {}).replace(/\n{3,}/g, "\n\n").trim();
  }

  function plainToMarkdown(text) {
    const trimmed = (text || "").trim();
    if (!trimmed) return "";
    if (!trimmed.includes("\n")) return trimmed;
    return "```\n" + trimmed + "\n```";
  }

  function buildConversationMarkdown(title, turns, meta) {
    const lines = [];
    const safeTitle = String(title ?? "")
      .replace(/\r?\n+/g, " ")
      .trim();
    lines.push(`# ${safeTitle || "Chat conversation"}`);
    lines.push("");
    if (meta?.url) {
      lines.push(`> Source: ${meta.url}`);
    }
    if (meta?.exportedAt) {
      lines.push(`> Exported: ${meta.exportedAt}`);
    }
    if (meta?.source) {
      lines.push(`> Data source: ${meta.source}`);
    }
    if (meta?.note) {
      lines.push(`> Note: ${meta.note}`);
    }
    lines.push("");

    for (const turn of turns) {
      const heading =
        turn.role === "user"
          ? "**You:**"
          : turn.role === "assistant"
            ? `**${meta?.assistantLabel || "Assistant"}:**`
            : "**Message:**";
      lines.push(heading);
      lines.push("");
      if (turn.content) {
        lines.push(turn.content);
        lines.push("");
      }
    }

    return lines.join("\n").trim() + "\n";
  }

  function sanitizeFilename(name) {
    return (name || "chat-conversation")
      .replace(/[<>:"/\\|?*\x00-\x1f]/g, "")
      .replace(/\s+/g, " ")
      .trim()
      .slice(0, 120) || "chat-conversation";
  }

  globalThis.HiveMarkdown = {
    htmlToMarkdown,
    nodeToMarkdownText,
    plainToMarkdown,
    buildConversationMarkdown,
    sanitizeFilename,
  };
})();
