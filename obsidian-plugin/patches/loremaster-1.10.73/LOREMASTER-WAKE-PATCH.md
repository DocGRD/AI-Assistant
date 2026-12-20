# Loremaster wake + sidebar-ack patch (applied Dec 5, 2026)

Patched the BUILT file `.obsidian/plugins/loremaster/main.js` (v1.10.72). The TypeScript
source (`/workspace/loremaster-investigation/AI-Assistant/obsidian-plugin/`) was NOT changed,
so a rebuild from source drops this patch. Re-apply this file and `patches/wake-helpers.js`.

Backups before the wake patch: `backups/loremaster-*.pre-wake-*`.
Backups before the sidebar-ack patch: `backups/loremaster-main.js.pre-ack-20261205-160701`
and `backups/watcher.py.pre-ack-20261205-160701`.

Helpers: `patches/wake-helpers.js` (pure-JS HMAC-SHA256, tested against Python hmac;
lmPokeRemy returns true on HTTP 2xx; lmSetWaitingStatus updates the waiting bubble).

## Plugin (main.js)

- Defaults `wakeRemy:true`, `wakeUrl:""`, `wakeKey:""` (real values live in data.json only).
- `sendViaVault`: if `wakeRemy && wakeUrl` and heartbeat (`AI/System/remy-heartbeat.md`) is
  not <2 min old, adds frontmatter `wake-poked: <epoch>` and, after creating the note, awaits
  `lmPokeRemy` (requestUrl POST, signed like watcher.py). Errors only show a Notice.
- Settings toggle "Wake Remy when I send a request".
- Sidebar waiting bubble (does **not** write `## Assistant Response` or `assistant-status: done`):
  - If the heartbeat is already fresh at send time: "Remy is awake and will pick this up".
  - Right after a wake POST returns 2xx: "Wake sent to Remy".
  - Once the poll sees frontmatter `assistant-ack:`: "Remy got it, working on it".
  - When the real answer lands (status done / `## Assistant Response` / error / handoff-pending),
    the waiting bubble is removed and the answer is rendered as before.
- Poll timeout: still 15 minutes if the note is never acked. Once `assistant-ack` is present,
  keep polling up to 2 hours (`72e5` ms) so long jobs are not cut off.

### Re-apply after a rebuild

1. Insert the helpers from `wake-helpers.js` (search for the `REMY-WAKE PATCH` banner).
2. In `sendViaVault`, record `aw = await lmRemyAwake(...)`, set `wk` only when not awake,
   `await t.create(...)`, `appendWaitingMessage()`, then:
   - `aw && lmSetWaitingStatus(h, "Remy is awake and will pick this up")`
   - `wk && await lmPokeRemy(...) && lmSetWaitingStatus(h, "Wake sent to Remy")`
   - `this.pollVaultResponse(a, h)`
3. In `pollVaultResponse`, add `acked = false`; timeout is `acked ? 72e5 : 9e5` with the
   matching error text; after the done/error/handoff checks (unchanged, and still **before**
   any ack handling), if `assistant-ack:` is in the note, set `acked` and
   `lmSetWaitingStatus(t, "Remy got it, working on it")`. Do not treat ack as completion.

## Watcher (watcher.py)

- Writes the heartbeat every 30s; defers its own first post for a note with a fresh
  `wake-poked` (4 min grace) so the poke's run answers it.
- When it first sees a still-pending note (including ones whose post is deferred), it inserts
  `assistant-ack: "<local Eastern time>"` into frontmatter only (body untouched). If the
  note is no longer pending or already has the key, it does nothing. A mid-write change
  aborts so a responder reply is not overwritten.

Rollback: restore the pre-ack (or pre-wake) backups, or set `wakeRemy` false to disable only
the wake POST. The sidebar ack also needs the patched `main.js` and watcher.

---
# Sidebar "## Update" watcher (v1.10.73, applied Dec 7, 2026)

NOTE: the Dec 5 sidebar-ack part above was reverted; installed 1.10.72 = wake patch only.
Patched the BUILT `main.js` again (TS source still unpatched; rebuild drops it).
Re-apply: `patches/sidebar-update-1.10.73/patch.py` (reads main.orig.js = the 1.10.72 file); test: `test.js`.
Backups: `backups/loremaster-main.js.pre-sidebar-update-*`, `backups/loremaster-manifest.json.pre-sidebar-update-*`.
- Each vault-mode request note is watched (vault `modify` event, 1.5 s debounce, last 10 notes per sidebar session).
- After the first reply (or error/handoff) is shown, any `## Update` section is added as an "Assistant · Update" message
  (heading line dropped); edited sections re-render in place; a Notice "Remy added an update to your chat" shows for later ones.
- First reply extraction now also stops at `\n## Update`. No plugin-side acknowledgement; note format untouched.
Rollback: restore the two backups.
