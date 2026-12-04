# How to Turn a PDF into an Editable PowerPoint or Google Slides Deck

This guide is for anyone on the team who wants to turn a PDF report into an editable PowerPoint (`.pptx`) or Google Slides presentation.

---

## Option 1: In Your Web Browser (Easiest — 1 Minute Setup)

You do not need to install anything.

1. Open the converter page:  
   **`https://pdf-to-pptx-api-yaid2agbia-ew.a.run.app/ui`**
2. **Team API Token:** Paste the token from **1Password** (ask Ethan if you don't have it). Leave **"Remember on this browser"** checked so you don't have to paste it again.
3. **PDF Link:**
   - Open your PDF in the **Biscotte** Shared Drive.
   - Click **Share** → **Copy link** (you do **not** need to change sharing to "Anyone with the link").
   - Paste the link into the **PDF Link** box.
4. Click **Convert to PowerPoint** and wait about 15–30 seconds.
5. Click **Download PowerPoint (.pptx)** to save the file to your computer.

### Opening the Downloaded File
- **PowerPoint:** Double-click the `.pptx` file. All text is editable and the fonts are built in.
- **Google Slides:** Upload the `.pptx` file to Google Drive, then right-click it → **Open with** → **Google Slides**.

---

## Option 2: Inside Claude Desktop (5-Minute One-Time Setup)

If you prefer to convert files inside a Claude chat:

1. Install **Claude Desktop** on your Mac or Windows computer and sign in.
2. Install **Node.js (LTS)** from [nodejs.org](https://nodejs.org) (click the green **LTS** button and run the installer).
3. Open **Claude Desktop** → **Settings** → **Developer** → **Edit Config**.
4. Paste this into the file (replace `PASTE_TOKEN_HERE` with the token from 1Password):
   ```json
   {
     "mcpServers": {
       "pdf-to-pptx": {
         "command": "npx",
         "args": [
           "-y",
           "mcp-remote",
           "https://pdf-to-pptx-api-yaid2agbia-ew.a.run.app/mcp",
           "--header",
           "Authorization: Bearer PASTE_TOKEN_HERE"
         ]
       }
     }
   }
   ```
5. Save the file, then **quit and reopen Claude Desktop**.
6. In any new Claude chat, say:
   > *"Convert this PDF to PowerPoint: [paste your Google Drive link]"*

---

## What If the PDF Is Outside the Biscotte Shared Drive?

Files in the **Biscotte** Shared Drive work automatically. If your PDF is in a different folder or personal Drive:
- Either **move/copy it into the Biscotte Shared Drive**, **or**
- Click **Share** on that file/folder and add **`pptx-drive-reader@pdf-to-pptx-261103-7ec3.iam.gserviceaccount.com`** as **Viewer** (uncheck **Notify people**).

---

## Quick Troubleshooting

- **"Could not read that Google Drive file":** The file isn't in Biscotte and isn't shared with `pptx-drive-reader@pdf-to-pptx-261103-7ec3.iam.gserviceaccount.com`. Move it into Biscotte or share it as Viewer.
- **"Invalid API token":** Re-copy the token from 1Password and make sure there are no extra spaces.
- **Download link expired:** Download links expire after **15 minutes**, but the converted file stays on the server for **24 hours**. Click **Get fresh link** in the web page (or ask Claude for a fresh link).
- **A slide came out as a picture instead of editable text:** That page was a scan or had rotated/overlapping text, so the converter kept it as an image on purpose to avoid breaking the layout.
- **Always skim the result before sending to a client:** Open the deck in PowerPoint or Google Slides and check spacing, underlines, and colors.
