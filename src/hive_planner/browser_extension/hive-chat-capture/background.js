// Hands a captured chat to the Hive Planner receiver on this computer.
//
// The page script cannot call http://127.0.0.1 itself (page CSP, mixed content), so it asks
// this worker. Port and token come from hive-config.json, which Hive writes into this folder
// when it installs the extension: there is nothing for the user to type.

async function hiveConfig() {
  const res = await fetch(chrome.runtime.getURL("hive-config.json"));
  if (!res.ok) throw new Error("This copy was not installed by Hive Planner (no hive-config.json).");
  const cfg = await res.json();
  if (!cfg.port || !cfg.token) throw new Error("hive-config.json has no port or token.");
  return cfg;
}

const LAST_PROJECT = "lastProject";

async function lastProject() {
  try {
    return (await chrome.storage.local.get(LAST_PROJECT))[LAST_PROJECT] || "";
  } catch (_err) {
    return "";
  }
}

async function rememberProject(id) {
  try {
    await chrome.storage.local.set({ [LAST_PROJECT]: id });
  } catch (_err) {
    /* a convenience only */
  }
}

/** The linked workspaces Hive offers, and which to preselect: the last one used, else the active one. */
async function listProjects() {
  try {
    const cfg = await hiveConfig();
    const res = await fetch(`http://127.0.0.1:${cfg.port}/projects`, {
      headers: { Authorization: `Bearer ${cfg.token}` },
    });
    if (res.status === 404) return { ok: false, old: true };
    const body = await res.json();
    if (!res.ok || !Array.isArray(body.projects)) return { ok: false };
    const last = await lastProject();
    const pick = body.projects.find((p) => p.id === last) || body.projects.find((p) => p.active) || body.projects[0];
    return { ok: true, projects: body.projects, selected: pick ? pick.id : "" };
  } catch (_err) {
    return { ok: false };
  }
}

async function sendToHive(payload) {
  let cfg;
  try {
    cfg = await hiveConfig();
  } catch (err) {
    return { ok: false, reason: String(err.message || err) };
  }
  try {
    const res = await fetch(`http://127.0.0.1:${cfg.port}/capture`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${cfg.token}` },
      body: JSON.stringify(payload),
    });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) return { ok: false, reason: body.error || `Hive answered ${res.status}` };
    if (payload.project) await rememberProject(payload.project);
    return { ok: true, saved: body.saved, project: body.project };
  } catch (_err) {
    return { ok: false, reason: "Hive Planner is not running (open it and try again)" };
  }
}

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message?.type === "HIVE_PROJECTS") {
    listProjects().then(sendResponse);
    return true;
  }
  if (message?.type === "HIVE_SEND") {
    sendToHive(message.payload).then(sendResponse);
    return true;
  }
});
