# Meeting Vault privacy disclosure

This draft describes the data handled by the current development version of the Chrome extension and companion Python downloader.

## Data handled

The extension observes matching Microsoft video manifest and SharePoint media requests. It keeps the captured request information in Chrome session storage. When the popup opens, it reads the active tab URL to find the recording filename and reads available cookies for the relevant SharePoint host. The resulting capture may include the recording URL and filename, a referrer, the browser user agent, Microsoft authentication tokens, and SharePoint session cookies.

## How the data is used

When you select **Download**, the extension sends the capture to the local Python helper over loopback HTTP at `127.0.0.1:8756`. When you select **Save capture file (.json)**, Chrome instead saves the capture to your computer as a readable JSON file.

The Python downloader uses the capture to request the manifest and recording media from Microsoft services. It saves the MP4 and temporary media segments locally under `Recordings/`. The project has no analytics, advertising integrations, or developer-operated server that receives recordings or captures.

## Retention and deletion

Chrome clears the extension's session storage when the browser restarts or the extension is disabled, reloaded, or removed. Saved captures, copied request files, and finished recordings remain on disk until you delete them. The downloader attempts to remove cached segments after a successful download and retains them after an interruption so you can resume.

Treat saved captures and copied request files like credentials. Delete them when finished and keep them out of shared folders, support requests, and source control.
