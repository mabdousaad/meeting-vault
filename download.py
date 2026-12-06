#!/usr/bin/env python3
"""
download.py — Download a meeting recording hosted on SharePoint end-to-end,
including the AES-128-CBC (DASH-SEA) layer that makes yt-dlp bail with
"This video is DRM protected".

These recordings are NOT real DRM. The DASH manifest encrypts each fMP4 segment
with AES-128-CBC (scheme urn:mpeg:dash:sea:aes128-cbc); the key is fetchable from
a VideoProtectionKey URL and the IV sits in the manifest. This script:

  1. Reads a DevTools "Copy as cURL (bash)" paste to get the videomanifest URL
     and the auth headers (X-SPOPacToken and/or Cookie) that authorize it.
  2. Downloads + parses the DASH manifest.
  3. Fetches the 16-byte AES key.
  4. Downloads every audio + video segment (threaded), AES-128-CBC decrypts each,
     concatenates init + segments per track.
  5. Muxes audio+video into a single mp4 with ffmpeg (-c copy, no re-encode).

Requirements: python `cryptography`, `ffmpeg` on PATH.

Two captures are needed, because SharePoint splits the auth:
  * the DASH manifest + AES key live on *.svc.ms and are authorized by the
    short-lived X-SPOPacToken header — and that token only covers ~13 min of
    content;
  * the media segments live on *.sharepoint.com and are authorized by your
    SharePoint session (FedAuth cookie / x-authorization Bearer), which covers
    the WHOLE recording. This is the piece that lifts the 13-min limit.

How to capture (Chrome -> F12 -> Network, while playing the recording):
  1. manifest cURL: filter `videomanifest` -> right-click the request ->
     Copy -> "Copy as cURL (bash)" -> save as e.g. manifest.txt
  2. segment cURL: filter `transcode` -> right-click any `oneDrive.transcode`
     request -> Copy -> "Copy as cURL (bash)" -> save as e.g. seg.txt

Usage:
  ./download.py <manifest_curl> <segment_curl> <output_name>
  ./download.py <manifest_curl> <output_name>          # PAC only, ~13 min

Capture both in the same session; tokens are short-lived (cookie lasts longest).
"""

import html
import os
import shlex
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.error
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives import padding as sym_padding

MPD_NS = "urn:mpeg:DASH:schema:MPD:2011"
SEA_NS = "urn:mpeg:dash:schema:sea:2012"
NS = {"m": MPD_NS, "sea": SEA_NS}
FFMPEG = "ffmpeg"
OUTDIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "Recordings")

SKIP_HDR = {"host", "content-length", "connection", "accept-encoding",
            "if-none-match", "if-modified-since"}
# svc.ms throttles hard: too much concurrency trips a per-token 401 cooldown.
# Keep it gentle. Override with env vars if needed.
WORKERS = int(os.environ.get("MEETING_VAULT_WORKERS", "4"))
RETRIES = int(os.environ.get("MEETING_VAULT_RETRIES", "10"))


def die(msg):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


# ---------------------------------------------------------------- cURL parsing
def parse_curl(text):
    """Return (url, headers_dict) from a copied cURL command."""
    text = text.replace("\\\n", " ").strip()
    try:
        tokens = shlex.split(text)
    except ValueError:
        tokens = shlex.split(text.replace("$'", "'"))
    if tokens and tokens[0] != "curl":
        if tokens[0].startswith("http"):
            tokens = ["curl"] + tokens
        else:
            die("input does not look like a 'curl' command.")

    url, headers = None, {}
    i = 1
    while i < len(tokens):
        t = tokens[i]
        if t in ("-H", "--header") and i + 1 < len(tokens):
            i += 1
            name, sep, val = tokens[i].partition(":")
            if sep and name.strip().lower() not in SKIP_HDR:
                headers[name.strip()] = val.strip()
        elif t in ("-b", "--cookie") and i + 1 < len(tokens):
            i += 1
            headers["Cookie"] = tokens[i]
        elif t.startswith("http") and url is None:
            url = t
        i += 1
    if not url:
        die("no URL found in the cURL command.")
    if not any(k.lower() in ("x-spopactoken", "cookie", "authorization")
               for k in headers):
        die("no auth header (X-SPOPacToken / Cookie / Authorization) in cURL.")
    return url, headers


# ------------------------------------------------------------------- HTTP get
def http_get(url, headers, retries=RETRIES):
    """GET with exponential backoff. svc.ms returns sporadic 401/429/503 under
    sustained concurrency; those are transient here, so back off and retry
    rather than treating the first 401 as fatal."""
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            last = e
            if e.code not in (401, 403, 408, 429, 500, 502, 503, 504):
                raise
        except (urllib.error.URLError, OSError) as e:
            last = e
        time.sleep(min(0.5 * (2 ** attempt), 15))  # 0.5,1,2,4,8,15,15,15
    raise last


# ---------------------------------------------------------------- MPD parsing
class Track:
    __slots__ = ("kind", "rep_id", "base", "init_url", "seg_urls",
                 "key_uri", "iv")


def build_tracks(mpd_bytes, headers):
    root = ET.fromstring(mpd_bytes)
    base = root.find("m:BaseURL", NS)
    base = base.text.strip() if base is not None else ""

    tracks = []
    for aset in root.iter(f"{{{MPD_NS}}}AdaptationSet"):
        kind = aset.get("contentType") or aset.get("mimeType", "").split("/")[0]
        if kind not in ("audio", "video"):
            continue

        # pick highest-bandwidth representation
        reps = aset.findall("m:Representation", NS)
        if not reps:
            continue
        rep = max(reps, key=lambda r: int(r.get("bandwidth", "0")))
        rep_id = rep.get("id")

        st = aset.find("m:SegmentTemplate", NS)
        if st is None:
            die(f"{kind}: no SegmentTemplate (unexpected manifest shape).")
        init_t = html.unescape(st.get("initialization")).replace(
            "$RepresentationID$", rep_id)
        media_t = html.unescape(st.get("media")).replace(
            "$RepresentationID$", rep_id)

        # SegmentTimeline -> cumulative $Time$ values
        tl = st.find("m:SegmentTimeline", NS)
        times, cur = [], 0
        for s in tl.findall("m:S", NS):
            if s.get("t") is not None:
                cur = int(s.get("t"))
            d = int(s.get("d"))
            for _ in range(int(s.get("r", "0")) + 1):
                times.append(cur)
                cur += d

        t = Track()
        t.kind, t.rep_id, t.base = kind, rep_id, base
        t.init_url = base + init_t
        t.seg_urls = [base + media_t.replace("$Time$", str(tm)) for tm in times]

        cp = aset.find("m:ContentProtection", NS)
        if cp is not None:
            cperiod = cp.find("sea:CryptoPeriod", NS)
            if cperiod is not None:
                t.key_uri = html.unescape(cperiod.get("keyUriTemplate"))
                iv = cperiod.get("IV", "")
                t.iv = bytes.fromhex(iv[2:] if iv.lower().startswith("0x") else iv)
            else:
                t.key_uri, t.iv = None, None
        else:
            t.key_uri, t.iv = None, None

        if t.key_uri and any(v in t.key_uri for v in ("$Number$", "$Time$")):
            die("per-segment key rotation not supported (keyUriTemplate has "
                "$Number$/$Time$). Report this manifest.")
        tracks.append(t)

    if not tracks:
        die("no audio/video tracks found in manifest.")
    return tracks


# ------------------------------------------------------------- download track
def decrypt(data, key, iv):
    """AES-128-CBC decrypt one DASH-SEA segment and strip PKCS7 padding.

    Each segment (init included) is CBC-encrypted with the same key+IV and
    PKCS7-padded to a 16-byte boundary. The pad MUST be removed, otherwise the
    stray bytes wedge between concatenated fragments and break mp4 parsing.
    """
    if key is None:
        return data
    dec = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    plain = dec.update(data) + dec.finalize()
    unpadder = sym_padding.PKCS7(128).unpadder()
    try:
        return unpadder.update(plain) + unpadder.finalize()
    except ValueError:
        # Not padded (shouldn't happen for SEA aes128-cbc) — return as-is.
        return plain


def download_track(t, pac_headers, seg_headers, out_path, cache_dir):
    """Download+decrypt every segment into cache_dir/<kind>_<idx>.seg, skipping
    files already present (resume), then concatenate them into out_path.

    key is fetched with pac_headers (svc.ms); segments with seg_headers
    (sharepoint.com session auth, which covers the whole recording).

    Resumable: if the run dies, rerun the SAME command and it continues from
    where it stopped (segments already cached are not re-fetched).
    """
    key = http_get(t.key_uri, pac_headers) if t.key_uri else None
    if key is not None and len(key) != 16:
        die(f"{t.kind}: key length {len(key)} != 16.")

    urls = [t.init_url] + t.seg_urls
    total = len(urls)
    os.makedirs(cache_dir, exist_ok=True)

    def part_path(idx):
        return os.path.join(cache_dir, f"{t.kind}_{idx:05d}.seg")

    todo = [i for i in range(total)
            if not (os.path.exists(part_path(i)) and os.path.getsize(part_path(i)) > 0)]
    have = total - len(todo)
    print(f"  {t.kind}: {have}/{total} already cached, "
          f"fetching {len(todo)}…")

    done = [have]

    def fetch(idx):
        raw = http_get(urls[idx], seg_headers)
        # init (idx 0) and all media segments are AES-128-CBC + PKCS7 encrypted.
        data = decrypt(raw, key, t.iv)
        tmp = part_path(idx) + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.replace(tmp, part_path(idx))   # atomic — partial writes never cached
        return idx

    if todo:
        with ThreadPoolExecutor(max_workers=WORKERS) as ex:
            futs = [ex.submit(fetch, i) for i in todo]
            for f in as_completed(futs):
                f.result()          # propagate exceptions (after retries exhaust)
                done[0] += 1
                if done[0] % 25 == 0 or done[0] == total:
                    print(f"\r  {t.kind}: {done[0]}/{total} segments",
                          end="", flush=True)
        print()

    with open(out_path, "wb") as fh:
        for i in range(total):
            with open(part_path(i), "rb") as seg:
                fh.write(seg.read())


def seg_auth_headers(text):
    """From a segment cURL, keep only the session-auth headers that authorize
    sharepoint.com media requests: Cookie, x-authorization/Authorization, UA,
    Referer. The request URL is irrelevant here, so this tolerates the ANSI-C
    ($'...') quoting Chrome uses for URLs containing \\u escapes."""
    text = text.replace("\\\n", " ")
    try:
        tokens = shlex.split(text.replace("$'", "'"))
    except ValueError:
        tokens = shlex.split(text.replace("$'", "'").replace("\\", ""))

    keep = {}
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if t in ("-H", "--header") and i + 1 < len(tokens):
            i += 1
            name, sep, val = tokens[i].partition(":")
            if sep and name.strip().lower() in (
                    "x-authorization", "authorization", "user-agent", "referer"):
                keep[name.strip()] = val.strip()
        elif t in ("-b", "--cookie") and i + 1 < len(tokens):
            i += 1
            keep["Cookie"] = tokens[i]
        i += 1

    if not any(k.lower() in ("cookie", "x-authorization", "authorization")
               for k in keep):
        die("segment cURL has no Cookie / x-authorization — recapture a "
            "oneDrive.transcode request.")
    return keep


# -------------------------------------------------------------------- main
def main():
    args = sys.argv[1:]
    if len(args) < 2:
        print(f"Usage: {sys.argv[0]} <manifest_curl> [segment_curl] "
              f"<output_name>")
        print("  1 curl  = PAC token only (~first 13 min).")
        print("  2 curls = full recording (segment cURL supplies session auth).")
        sys.exit(1)

    if len(args) >= 3:
        manifest_src, seg_src, name = args[0], args[1], args[2]
    else:
        manifest_src, seg_src, name = args[0], None, args[1]

    manifest_text = (sys.stdin.read() if manifest_src == "-"
                     else open(manifest_src).read())
    if not name.endswith(".mp4"):
        name += ".mp4"
    os.makedirs(OUTDIR, exist_ok=True)
    out_path = os.path.join(OUTDIR, name)

    url, pac_headers = parse_curl(manifest_text)

    if seg_src:
        seg_headers = seg_auth_headers(open(seg_src).read())
        print(">> segment auth: session (cookie/bearer) — full recording")
    else:
        seg_headers = pac_headers
        print(">> segment auth: PAC token only — expect ~first 13 min")

    print(">> fetching manifest…")
    mpd = http_get(url, pac_headers)
    tracks = build_tracks(mpd, pac_headers)
    for t in tracks:
        enc = "AES-128-CBC" if t.key_uri else "plain"
        print(f">> {t.kind}: rep={t.rep_id} segments={len(t.seg_urls)} ({enc})")

    # Persistent cache dir (next to output) so an interrupted run can resume.
    cache_dir = os.path.join(OUTDIR, "." + name + ".parts")
    os.makedirs(cache_dir, exist_ok=True)

    part_files = {}
    for t in tracks:
        p = os.path.join(cache_dir, f"{t.kind}.track.mp4")
        download_track(t, pac_headers, seg_headers, p, cache_dir)
        part_files[t.kind] = p

    print(">> muxing with ffmpeg…")
    cmd = [FFMPEG, "-y", "-loglevel", "error"]
    for kind in ("video", "audio"):
        if kind in part_files:
            cmd += ["-i", part_files[kind]]
    cmd += ["-c", "copy", out_path]
    if subprocess.call(cmd) != 0:
        die("ffmpeg mux failed (segments are cached; rerun to retry).")

    # Success — drop the cache.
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
    print(f"\nDone: {out_path}  ({size:.1f} MB)")


if __name__ == "__main__":
    main()
