// Popup: assemble harvested captures + cookie + filename, POST to local helper.

const HELPER = "http://127.0.0.1:8756";
const $ = (id) => document.getElementById(id);

function setFlag(id, ok, okText, noText) {
  const el = $(id);
  el.textContent = ok ? okText : noText;
  el.className = ok ? "ok" : "no";
}

// Derive the recording's file name from the active stream.aspx tab URL.
function fileNameFromTab(tabUrl) {
  try {
    const u = new URL(tabUrl);
    const id = u.searchParams.get("id");           // full server-relative path
    if (id) return decodeURIComponent(id).split("/").pop();
    if (u.pathname.toLowerCase().endsWith(".mp4"))
      return decodeURIComponent(u.pathname).split("/").pop();
  } catch (e) {}
  return null;
}

async function getCookieString(host) {
  if (!host) return null;
  const cookies = await chrome.cookies.getAll({ url: `https://${host}/` });
  if (!cookies.length) return null;
  return cookies.map((c) => `${c.name}=${c.value}`).join("; ");
}

async function helperOnline() {
  try {
    const r = await fetch(HELPER + "/", { method: "GET" });
    return r.ok;
  } catch (e) {
    return false;
  }
}

let state = null;

async function refresh() {
  const [{ cap = {} }, tabs] = await Promise.all([
    chrome.storage.session.get("cap"),
    chrome.tabs.query({ active: true, currentWindow: true }),
  ]);
  const tab = tabs[0];
  const tabHost = tab ? new URL(tab.url).host : null;
  const host = cap.segHost || tabHost;
  const cookie = await getCookieString(host);
  const online = await helperOnline();
  const fileName = fileNameFromTab(tab && tab.url) || null;

  const haveManifest = !!(cap.manifestUrl && cap.pacToken);
  const haveSeg = !!(cookie || cap.xauth);

  setFlag("s-manifest", haveManifest, "ready", "missing");
  setFlag("s-seg", haveSeg, "ready", "missing");
  setFlag("s-helper", online, "online", "offline");
  $("name").textContent = fileName || "(open the recording's page)";

  state = {
    manifestUrl: cap.manifestUrl,
    pacToken: cap.pacToken,
    userAgent: cap.userAgent,
    referer: cap.referer,
    xauth: cap.xauth,
    cookie,
    fileName,
  };

  $("go").disabled = !(haveManifest && haveSeg && online);
  $("save").disabled = !(haveManifest && haveSeg);   // helper not needed to save
  if (!haveManifest)
    $("status").textContent = "Play the recording so the player loads the "
      + "manifest, then reopen this popup.";
  else if (!online)
    $("status").textContent = "Start the helper:  python3 capture_server.py";
  else
    $("status").textContent = "";
}

$("go").addEventListener("click", async () => {
  $("go").disabled = true;
  $("status").textContent = "Sending to helper…";
  try {
    const r = await fetch(HELPER + "/download", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(state),
    });
    const j = await r.json();
    $("status").textContent = r.ok
      ? `Downloading: ${j.file}\nWatch the helper's terminal for progress.`
      : `Error: ${j.error || r.status}`;
  } catch (e) {
    $("status").textContent = "Failed to reach helper: " + e.message;
  }
});

// Optional manual mode: save the capture as a .json to feed the Python script
// directly (no local helper needed):  python3 capture_server.py capture.json
$("save").addEventListener("click", async () => {
  const base = (state.fileName || "recording").replace(/\.mp4$/i, "");
  const json = JSON.stringify(state, null, 2);
  const dataUrl = "data:application/json;charset=utf-8,"
    + encodeURIComponent(json);
  try {
    await chrome.downloads.download({
      url: dataUrl,
      filename: base + ".capture.json",
      saveAs: false,   // follow Chrome's own download-location setting
    });
    $("status").textContent =
      "Saved capture. Run:\n  python3 capture_server.py <that file>.capture.json";
  } catch (e) {
    $("status").textContent = "Save failed: " + e.message;
  }
});

refresh();
