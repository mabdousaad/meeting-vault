# Meeting Vault

Save meeting recordings hosted on SharePoint as MP4 files using a local Python downloader. The Chrome extension starts a download from the recording page. The Python script can also run on its own using requests copied from Chrome DevTools.

Use this tool only for recordings you have permission to save. This is an independent project and is unaffiliated with Microsoft.

## Setup

Install Python 3, FFmpeg, and desktop Google Chrome. Ensure `ffmpeg -version` works in your terminal. Download or clone this repository and open a terminal in its root.

Create a virtual environment and install the Python dependency.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

On Windows PowerShell, run `py -3 -m venv .venv` and `.\.venv\Scripts\Activate.ps1`, then run the same pip command.

## Install the Chrome extension manually

1. Clone this repository or download its source ZIP and extract it.
2. In desktop Chrome, open `chrome://extensions` and turn on **Developer mode**.
3. Click **Load unpacked** and select the `chrome_extension/` folder inside the repository. The folder you select should contain `manifest.json`.
4. Confirm that **Meeting Vault** appears in the extensions list. To keep it visible in the toolbar, open Chrome’s **Extensions** menu and pin it.

Keep the folder on disk. After updating the source files, return to `chrome://extensions` and click the reload icon on the extension’s card.

## Use the Chrome extension

1. Sign in to SharePoint in Chrome. Open the recording and play it for a few seconds.
2. Click **Meeting Vault** in the Chrome toolbar. Check that **Manifest + PAC token** and **Session auth (segments)** show **ready** and that the displayed filename matches the recording.
3. Choose how to run the downloader.

   - **Save capture file (.json)** saves a capture to Chrome's download location. Run `python capture_server.py "/path/to/recording.capture.json"` in the repository. This mode runs without the local HTTP listener.
   - **Download** uses the local HTTP listener. Run `python capture_server.py`, reopen the extension popup, and click **Download** once **Local helper** shows **online**. Follow progress in the terminal and press **Ctrl+C** after the download finishes.

The helper saves the finished file in `Recordings/`. It uses the recording's filename when available and otherwise writes `recording.mp4`. This development version keeps the most recent capture across tabs. Work with one recording tab at a time.

> Use the saved-capture mode for local evaluation. The current HTTP helper accepts unauthenticated requests from web origins, so the listener needs to be secured before public distribution.

## Command line without the extension

1. Open the SharePoint recording in Chrome. Open DevTools → **Network**, then start playback. Reload the page and play again if the requests are missing.
2. Filter for `videomanifest`. Right-click the manifest request, choose **Copy → Copy as cURL (bash)**, and save the clipboard text to `manifest.curl`.
3. Filter for `oneDrive.transcode`. Copy a media segment request the same way and save it to `segment.curl`. Capture both requests from the same recording and browser session.
4. Run the downloader with the two files and a filename.

   ```sh
   python download.py manifest.curl segment.curl "Meeting recording.mp4"
   ```

The result is `Recordings/Meeting recording.mp4`. If a download is interrupted, repeat it with the same recording and output filename to reuse cached segments. Use a different name for a different recording.

## Troubleshooting

- **Capture missing or authentication errors** — Check that you are signed in and that the recording plays in Chrome. Reload, play again, and capture fresh requests. Captured credentials can expire.
- **FFmpeg missing** — Install FFmpeg, add it to your PATH, and verify it from the same terminal before retrying.
- **Output already exists** — Choose a different filename or move the previous MP4 before retrying. FFmpeg can overwrite a file with the same name.

Capture JSON and copied requests can contain active authentication credentials. Keep those files private and delete them after use. See the [draft privacy disclosure](PRIVACY.md) for details.
