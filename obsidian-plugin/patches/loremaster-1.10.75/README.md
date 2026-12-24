# Loremaster 1.10.75 mobile sidebar simplifications (Dec 24, 2026)

The built main.js carries older built-file patches (Dec 5 wake, Dec 7 sidebar ## Update, Dec 24 free-triage) that a rebuild from TypeScript drops.
So 1.10.75 main.js = main.1.10.74.js + mobile-patch.py (same changes as written into ChatView.ts).

Mobile-only (body.is-mobile) changes: Send + one ... menu on the composer row; connected status line hidden with a small header status dot;
Approvals/Goals/Briefing bar only when approvals or goals are pending; provider dropdown + Private moved into the ... menu;
Related notes shown as a small chip. All moved controls are reachable from the ... menu. Desktop layout unchanged.

Re-apply: python3 mobile-patch.py main.1.10.74.js main.js
Backup of 1.10.74: ~/loremaster-backup-1.10.74/
