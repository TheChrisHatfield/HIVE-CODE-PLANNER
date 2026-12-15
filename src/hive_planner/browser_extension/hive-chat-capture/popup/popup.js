const exportBtn = document.getElementById("export");
const downloadBtn = document.getElementById("download");
const statusEl = document.getElementById("status");

// Which copy is loaded? A stale unpacked copy is the usual cause of "it doesn't do what Hive says".
try {
  document.getElementById("version").textContent = `Hive Chat Capture v${chrome.runtime.getManifest().version}`;
} catch (_err) {
  /* the version line is a convenience; the popup works without it */
}

function setStatus(text, kind) {
  statusEl.textContent = text;
  statusEl.className = "status" + (kind ? ` ${kind}` : "");
}

async function activeChatTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab?.id) throw new Error("No active tab.");
  if (!/^https?:\/\//.test(tab.url || "")) {
    throw new Error("Open a chat in a normal web page first.");
  }
  return tab;
}

async function pingContentScript(tabId) {
  return chrome.tabs.sendMessage(tabId, { type: "PING" });
}

async function ensureContentScripts(tabId) {
  try {
    await pingContentScript(tabId);
    return;
  } catch (_err) {
    if (!chrome.scripting?.executeScript) {
      throw new Error(
        "Content script is not loaded. Refresh the chat tab and try again."
      );
    }
    await chrome.scripting.executeScript({
      target: { tabId },
      files: [
        "content/markdown.js",
        "content/scroll.js",
        "content/api.js",
        "content/adapters.js",
        "content/content.js",
      ],
    });
    await chrome.scripting.insertCSS({
      target: { tabId },
      files: ["content/styles.css"],
    });

    let lastError;
    for (let attempt = 0; attempt < 8; attempt++) {
      try {
        await pingContentScript(tabId);
        return;
      } catch (err) {
        lastError = err;
        await new Promise((resolve) => setTimeout(resolve, 75));
      }
    }
    throw lastError || new Error("Content script did not start.");
  }
}

const projectSelect = document.getElementById("project");

/** Fill the drop-down from Hive's linked workspaces. Without Hive the popup still downloads. */
async function loadProjects() {
  let list;
  try {
    list = await chrome.runtime.sendMessage({ type: "HIVE_PROJECTS" });
  } catch (_err) {
    return;
  }
  if (list?.old) {
    const note = document.getElementById("project-note");
    note.textContent = "Update and restart Hive Planner to choose a project. Until then chats go to the active one.";
    note.hidden = false;
  }
  if (!list?.ok || !list.projects.length) return;
  for (const p of list.projects) {
    const option = document.createElement("option");
    option.value = p.id;
    option.textContent = p.active ? `${p.name}  (active)` : p.name;
    projectSelect.appendChild(option);
  }
  projectSelect.value = list.selected;
  document.getElementById("project-row").hidden = false;
}

const projectsLoaded = loadProjects();

/** `to` is "hive" or "file"; the page script does the work either way. */
async function capture(to) {
  exportBtn.disabled = true;
  downloadBtn.disabled = true;
  setStatus("Reading the chat…");

  try {
    // An early click must not send to the active project while the drop-down is about to show another.
    if (to === "hive") await projectsLoaded;
    const tab = await activeChatTab();
    await ensureContentScripts(tab.id);
    const result = await chrome.tabs.sendMessage(tab.id, {
      type: "EXPORT_MARKDOWN",
      to,
      project: projectSelect.value,
    });

    if (!result?.ok) {
      if (result?.reason === "cancelled") {
        setStatus("Cancelled.", "error");
        return;
      }
      if (result?.reason === "busy") {
        setStatus("Export already in progress…", "error");
        return;
      }
      if (result?.reason && result.reason !== "empty") {
        setStatus(`Export failed: ${result.reason}`, "error");
        return;
      }
      setStatus("Nothing exported.", "error");
      return;
    }

    const partial = result.partial ? " Older messages may be missing." : "";
    if (result.delivered === "hive") {
      const where = result.saved
        ? ` Saved in ${result.project ? `project "${result.project}"` : "your project"}: ${result.saved}`
        : "";
      setStatus(`Sent to Hive Planner (${result.turns} messages).${partial}${where}`, "ok");
    } else if (!result.why) {
      setStatus(`Downloaded ${result.filename} (${result.turns} messages) to your downloads.${partial}`, "ok");
    } else {
      setStatus(
        `Could not send to Hive Planner: ${result.why}. Saved ${result.filename} instead.${partial}`,
        "ok"
      );
    }
  } catch (err) {
    const msg = err?.message || String(err);
    if (/Receiving end does not exist|Could not establish connection/i.test(msg)) {
      setStatus("Refresh the chat tab, then try again.", "error");
      return;
    }
    setStatus(msg, "error");
  } finally {
    exportBtn.disabled = false;
    downloadBtn.disabled = false;
  }
}

exportBtn.addEventListener("click", () => capture("hive"));
downloadBtn.addEventListener("click", () => capture("file"));
