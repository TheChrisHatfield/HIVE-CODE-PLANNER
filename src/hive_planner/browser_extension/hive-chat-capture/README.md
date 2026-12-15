# Hive Chat Capture

Part of Hive Planner. Sends the chat you have open in your browser (ChatGPT, Claude, Gemini, or any other web chat) into the active Hive project's context library.

## Install

Use Hive Planner: Home → Project → **Install browser extension…**, then:

1. Choose your browser and click **Install**. Hive copies this folder, pairs it with your Hive (port and token go into `hive-config.json`), and starts the browser.
2. In the browser's address bar, paste the extensions address (`chrome://extensions`, `edge://extensions` …) and press Enter. Hive puts the address on your clipboard; browsers do not let other programs open that page.
3. Turn on **Developer mode**.
4. In Hive, click **Copy folder path**.
5. In the browser, click **Load unpacked**, paste the path into the folder window, and click **Select Folder**.

Keep Hive open while you capture.

**Download as a file** saves one `.crx` file to drag onto the extensions page instead. Chrome marks an extension installed that way as not listed in the Chrome Web Store and may turn it off, so use **Install** for Chrome.

## Use

- On a known chat site, two tabs sit on the right edge of the page: **Send to Hive** and **Download .md**.
- On any other site, click the toolbar icon → **Download Markdown** or **Send conversation to Hive**.

**Send to Hive** asks which linked workspace to save into when you have more than one; the popup has the same drop-down. Your last choice is preselected, else the active project.

**Download .md** only saves the file to your browser's Downloads folder. Hive is not contacted.

**Send to Hive** saves the chat to `context-library/sources/chats/<site>/` in the project you chose and ingests it; a notice names the project and file. If Hive is not running, the Markdown is downloaded instead.

## How it reads a chat

1. ChatGPT: the backend API, which returns the complete conversation (falls back to the page).
2. Known sites: a per-site adapter finds the messages.
3. Any other site: a generic extractor using role hints in the page; it scrolls up first to load older messages. Roles it cannot tell apart are labeled `Message`.

## Known limits

- Selectors for Claude and Gemini, and the generic reader, are tuned to how those pages look today. Sites change; when a reader finds nothing, the generic one tries, and failing that you get "No conversation messages found".
- Buttons, hidden labels and icons are dropped from each message. A site that puts real text inside a button loses that text.
- A site that unloads off-screen messages is captured as the visible ones only, and the file says so.
- If you were reading at the bottom, the page is scrolled back there after a capture; from mid-page it stays at the top.
- Captured text is saved as-is from a web page. Treat it as data, not instructions.

## Privacy

Captures go only to `127.0.0.1` on this computer. The extension asks for no all-sites permission: other sites work through the toolbar button (`activeTab`).
