// Meeting Vault — background service worker.
//
// Observes the requests the SharePoint player already makes and stashes the
// pieces the local helper needs:
//   * videomanifest (on *.svc.ms)  -> manifest URL + X-SPOPacToken
//   * oneDrive.transcode (on *.sharepoint.com) -> x-authorization + referer
// The session cookie is read separately (chrome.cookies) in the popup, since it
// is not exposed to page JS. State is kept in chrome.storage.session because a
// MV3 service worker can be torn down between events.

function save(patch) {
  chrome.storage.session.get("cap", (o) => {
    const cap = Object.assign({}, o.cap, patch, { ts: Date.now() });
    chrome.storage.session.set({ cap });
  });
}

function headerVal(headers, name) {
  const h = headers.find((x) => x.name.toLowerCase() === name.toLowerCase());
  return h ? h.value : null;
}

// Manifest request -> PAC token + manifest URL.
chrome.webRequest.onSendHeaders.addListener(
  (d) => {
    const pac = headerVal(d.requestHeaders, "X-SPOPacToken");
    const ua = headerVal(d.requestHeaders, "User-Agent");
    if (pac) save({ manifestUrl: d.url, pacToken: pac, userAgent: ua });
  },
  { urls: ["*://*.svc.ms/*videomanifest*"] },
  ["requestHeaders", "extraHeaders"]
);

// Segment request -> session bearer + referer (cookie fetched later).
chrome.webRequest.onSendHeaders.addListener(
  (d) => {
    const xauth = headerVal(d.requestHeaders, "x-authorization");
    const ua = headerVal(d.requestHeaders, "User-Agent");
    const ref = headerVal(d.requestHeaders, "Referer");
    save({ segHost: new URL(d.url).host, xauth: xauth, userAgent: ua,
           referer: ref });
  },
  { urls: ["*://*.sharepoint.com/*oneDrive.transcode*"] },
  ["requestHeaders", "extraHeaders"]
);
