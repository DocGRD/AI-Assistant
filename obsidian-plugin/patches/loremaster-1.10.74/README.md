# Loremaster 1.10.74 free-triage patch (Dec 24, 2026)

Applied to the BUILT main.js 1.10.73 (which carries the Dec 5 wake patch and Dec 7 sidebar-update patch). The same change was also written into ChatView.ts, but a rebuild from TS still drops the older built-file patches, so re-apply free-triage-patch.py to a 1.10.73 main.js if needed.

- POST /chat reply status "remy_escalated": status line "Sent to Remy…", then sendViaVault (AI/Chat note + wake webhook).
- Reply with free_triage true: compact "Answered by Groq · Ask Remy" line under the reply; Ask Remy re-sends that message through sendViaVault.
- styles.css: small .ai-assistant-free-footer rules appended.
