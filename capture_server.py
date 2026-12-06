#!/usr/bin/env python3
"""
capture_server.py — Local helper for the Meeting Vault Chrome
extension (option A). Listens on 127.0.0.1:8756. The extension harvests the
tokens the SharePoint player uses and POSTs them here; this server then runs the
exact same download/decrypt/mux pipeline as download.py (imported, not
modified) and names the file after the recording.

Two ways to use it:

  1. Server mode (extension "Download" button):
         python3 capture_server.py
     Leave it running, then click Download in the extension popup.

  2. Manual mode (extension "Save capture file" button):
         python3 capture_server.py <file>.capture.json
     Runs one download from a saved capture and exits — no server, no browser
     needed at run time.

Nothing is sent anywhere except the SharePoint/Microsoft hosts the browser
already talks to. In server mode the listener is bound to localhost only.
"""

import json
import os
import re
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import download as dt   # reuse pipeline; module has no import side effects

HOST, PORT = "127.0.0.1", 8756


# ------------------------------------------------------------------ filename
def safe_name(raw):
    """Turn the recording's on-page file name into a safe output basename.

    The stream.aspx `id` basename already embeds the title + a timestamp, e.g.
    'Project kickoff-20260115_090000UTC-Meeting Recording.mp4'.
    Keep the video name and date, and sanitize the filename.
    """
    name = urllib.parse.unquote(raw or "").strip()
    name = os.path.basename(name)
    if name.lower().endswith(".mp4"):
        name = name[:-4]
    # collapse whitespace, drop characters awkward in filenames
    name = re.sub(r"[\\/:*?\"<>|]+", "_", name)
    name = re.sub(r"\s+", " ", name).strip()
    return (name or "recording") + ".mp4"


# ------------------------------------------------------------------ pipeline
def run_download(payload):
    """Mirror download.main() using harvested values instead of cURLs."""
    manifest_url = payload["manifestUrl"]
    ua = payload.get("userAgent") or "Mozilla/5.0"

    pac_headers = {"User-Agent": ua}
    if payload.get("pacToken"):
        pac_headers["X-SPOPacToken"] = payload["pacToken"]

    seg_headers = {"User-Agent": ua}
    if payload.get("cookie"):
        seg_headers["Cookie"] = payload["cookie"]
    if payload.get("xauth"):
        seg_headers["x-authorization"] = payload["xauth"]
    if payload.get("referer"):
        seg_headers["Referer"] = payload["referer"]

    name = safe_name(payload.get("fileName"))
    os.makedirs(dt.OUTDIR, exist_ok=True)
    out_path = os.path.join(dt.OUTDIR, name)

    print(f"\n=== downloading: {name} ===")
    mpd = dt.http_get(manifest_url, pac_headers)
    tracks = dt.build_tracks(mpd, pac_headers)
    for t in tracks:
        print(f">> {t.kind}: segments={len(t.seg_urls)}")

    cache_dir = os.path.join(dt.OUTDIR, "." + name + ".parts")
    os.makedirs(cache_dir, exist_ok=True)

    part_files = {}
    for t in tracks:
        p = os.path.join(cache_dir, f"{t.kind}.track.mp4")
        dt.download_track(t, pac_headers, seg_headers, p, cache_dir)
        part_files[t.kind] = p

    print(">> muxing…")
    import subprocess
    cmd = [dt.FFMPEG, "-y", "-loglevel", "error"]
    for kind in ("video", "audio"):
        if kind in part_files:
            cmd += ["-i", part_files[kind]]
    cmd += ["-c", "copy", out_path]
    if subprocess.call(cmd) != 0:
        raise RuntimeError("ffmpeg mux failed (segments cached; retry).")

    for f in os.listdir(cache_dir):
        try:
            os.remove(os.path.join(cache_dir, f))
        except OSError:
            pass
    try:
        os.rmdir(cache_dir)
    except OSError:
        pass

    size = os.path.getsize(out_path) / 1e6
    print(f"=== done: {out_path}  ({size:.1f} MB) ===")
    return out_path


# -------------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self):
        # simple health check for the popup
        self.send_response(200)
        self._cors()
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"ok":true}')

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        try:
            payload = json.loads(body)
        except Exception:
            self.send_response(400)
            self._cors()
            self.end_headers()
            self.wfile.write(b'{"error":"bad json"}')
            return

        if not payload.get("manifestUrl") or not payload.get("pacToken"):
            self.send_response(400)
            self._cors()
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error":"missing manifestUrl or pacToken '
                             b'(play the video, then click Download)"}')
            return

        name = safe_name(payload.get("fileName"))
        # run the (long) download off the request thread
        threading.Thread(target=self._safe_run, args=(payload,),
                         daemon=True).start()

        self.send_response(202)
        self._cors()
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(
            {"started": True, "file": name}).encode())

    def _safe_run(self, payload):
        try:
            run_download(payload)
        except Exception as e:
            print(f"!! download failed: {e}")

    def log_message(self, *a):
        pass   # keep console clean; pipeline prints its own progress


def main():
    # Manual mode: a saved capture .json passed on the command line.
    if len(sys.argv) > 1:
        path = sys.argv[1]
        with open(path) as f:
            payload = json.load(f)
        if not payload.get("manifestUrl") or not payload.get("pacToken"):
            print("capture file is missing manifestUrl / pacToken.",
                  file=sys.stderr)
            sys.exit(1)
        run_download(payload)
        return

    # Server mode.
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"capture_server listening on http://{HOST}:{PORT}")
    print("Leave this running, play a recording, click the extension button.")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")


if __name__ == "__main__":
    main()
