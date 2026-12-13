// Background service worker: cookie export (chrome.cookies API returns
// the full jar incl. HttpOnly, decrypted by the browser) and file
// downloads. No session values are stored by the extension; values
// flow browser -> downloaded files only.

async function downloadText(filename, text, mime) {
  const b64 = btoa(unescape(encodeURIComponent(text)));
  const url = "data:" + mime + ";charset=utf-8;base64," + b64;
  await chrome.downloads.download({ url: url, filename: filename, saveAs: false });
}

chrome.runtime.onMessage.addListener(function (msg, sender, sendResponse) {
  if (msg.type === "exportCapture") {
    (async function () {
      await downloadText(
        "gemini-piggyback-capture.json",
        JSON.stringify(msg.capture, null, 2),
        "application/json"
      );
      sendResponse({ ok: true });
    })();
    return true;
  }
  if (msg.type === "exportCookies") {
    (async function () {
      const cookies = await chrome.cookies.getAll({ domain: "google.com" });
      const header = cookies.map(function (c) { return c.name + "=" + c.value; }).join("; ");
      const netscape = [
        "# Netscape HTTP Cookie File",
      ]
        .concat(
          cookies.map(function (c) {
            return [
              (c.httpOnly ? "#HttpOnly_" : "") + c.domain,
              c.hostOnly ? "FALSE" : "TRUE",
              c.path || "/",
              c.secure ? "TRUE" : "FALSE",
              c.expirationDate ? String(Math.floor(c.expirationDate)) : "0",
              c.name,
              c.value,
            ].join("\t");
          })
        )
        .join("\n") + "\n";
      await downloadText("gemini-piggyback-cookies.txt", header, "text/plain");
      await downloadText("gemini-piggyback-cookies-netscape.txt", netscape, "text/plain");
      sendResponse({ ok: true, count: cookies.length });
    })();
    return true;
  }
  return false;
});
