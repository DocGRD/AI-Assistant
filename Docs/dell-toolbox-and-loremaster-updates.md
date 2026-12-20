# AI-Assistant updates (staging for DocGRD/AI-Assistant, not a new repo)

Files changed on olddellshaggypants or in the Loremaster plugin since GitHub `dev`
(3c28779). Paths mirror the repo layout.

- `assistant_core/server/tools_ocr.py` — new: POST /tools/ocr (deployed on the Dell).
- `assistant_core/server/tools_summarize.py` — new: POST /tools/summarize, Dec 19 Groq version (deployed on the Dell).
- `assistant_core/server/core.py` — registers the two /tools routes (deployed on the Dell).
- `assistant_core/watcher/vault_watcher.py` — adds `watcher_process_requests` setting (default true); the Dell sets it false in its local settings, which are not included.
- `obsidian-plugin/ChatView.ts` — vault-reply wait raised from 5 to 15 minutes (uncommitted local edit; not rebuilt into main.js).
- `obsidian-plugin/patches/loremaster-1.10.73/` — the installed plugin 1.10.73 is a patched BUILT `main.js` (Wake Remy signal + sidebar "## Update" display). The TypeScript source was never changed, so these are kept as patch records:
  - `LOREMASTER-WAKE-PATCH.md`, `wake-helpers.js` — wake patch notes and helpers.
  - `sidebar-update-patch.py`, `sidebar-update-test.js` — sidebar Update patch and test.
  - `main.1.10.72-wake-patched.js` — built 1.10.72 with the wake patch (input to the sidebar patch).
  - `main.1.10.73.js`, `manifest.1.10.73.json` — the installed 1.10.73 build.
- `deploy/dell-ocr/tesseract-wrapper.sh` — user-local Tesseract wrapper used by /tools/ocr on the Dell.
