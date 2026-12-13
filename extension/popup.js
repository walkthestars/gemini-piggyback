// Popup orchestration: Arm installs the tap in the active Gemini tab
// (MAIN world); Export reads tap state, then asks the background
// worker to download the capture JSON and cookie files.

function setStatus(text) {
  document.getElementById("status").textContent = text;
}

async function activeGeminiTab() {
  const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
  const tab = tabs && tabs[0];
  if (!tab || !tab.url || tab.url.indexOf("https://gemini.google.com") !== 0) {
    return null;
  }
  return tab;
}

document.getElementById("arm").addEventListener("click", async function () {
  const tab = await activeGeminiTab();
  if (!tab) {
    setStatus("Open https://gemini.google.com/app in this tab first.");
    return;
  }
  const results = await chrome.scripting.executeScript({
    target: { tabId: tab.id },
    world: "MAIN",
    func: installTap,
  });
  const r = results && results[0] && results[0].result;
  setStatus(
    r === "installed" || r === "already"
      ? "Tap armed. Now send any prompt in the Gemini tab, then click Export."
      : "Unexpected arm result: " + String(r)
  );
});

document.getElementById("export").addEventListener("click", async function () {
  const tab = await activeGeminiTab();
  if (!tab) {
    setStatus("Open https://gemini.google.com/app in this tab first.");
    return;
  }
  const results = await chrome.scripting.executeScript({
    target: { tabId: tab.id },
    world: "MAIN",
    func: extractCapture,
  });
  const capture = results && results[0] && results[0].result;
  if (!capture || capture.error) {
    setStatus("Capture failed: " + (capture ? capture.error : "no result"));
    return;
  }
  if (!capture.bind_url || !capture.preamble_b64) {
    setStatus(
      "No bind/preamble captured yet (binds=" +
        capture.counts.binds +
        ", posts=" +
        capture.counts.posts +
        "). Send a prompt in the tab first, then Export again."
    );
    return;
  }
  await chrome.runtime.sendMessage({ type: "exportCapture", capture: capture });
  const cookiesRes = await chrome.runtime.sendMessage({ type: "exportCookies" });
  await chrome.storage.local.set({
    lastExportAt: new Date().toISOString(),
    lastCounts: capture.counts,
    lastSignedIn: !!capture.signed_in,
  });
  setStatus(
    "Exported to Downloads:\n" +
      "- gemini-piggyback-capture.json (signed_in=" + String(!!capture.signed_in) + ")\n" +
      "- gemini-piggyback-cookies.txt (" + (cookiesRes && cookiesRes.count) + " cookies)\n" +
      "- gemini-piggyback-cookies-netscape.txt\n" +
      "Move them into your repo captures/ folder."
  );
});

// Show last export info (counts/timestamps only, never values).
chrome.storage.local.get(["lastExportAt", "lastCounts"]).then(function (stored) {
  if (stored && stored.lastExportAt) {
    setStatus(
      "Last export: " + stored.lastExportAt +
        " (binds=" + (stored.lastCounts && stored.lastCounts.binds) + ")"
    );
  }
});
