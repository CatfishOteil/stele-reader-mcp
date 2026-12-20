# Glama listing — Stele Reader MCP

**Status: NOT submitted.** This file holds the listing text and the UI
submission steps for a future submission. No submission has been made.

## Listing description (exact text, 318 characters)

```
The Stele Reader is the sole sanctioned read path over Tally register data — a clerk, not an analyst. It returns verbatim records drawn from the register and verified against its chain, verifies single records, and meters reads by records produced against its own hash-chained query log. Free to 1,000 records a month.
```

Character count: **318** (limit 400). Server 0.1.0.

## Remaining UI steps to list on Glama (requires the Glama web UI — not done)

1. Sign in to https://glama.ai as CatfishOteil.
2. Go to https://glama.ai/mcp/servers/new (Add Server) and submit the public
   repository URL: https://github.com/CatfishOteil/stele-reader-mcp
   Glama reads `glama.json` (maintainers: CatfishOteil) and the README from
   the repo.
3. When prompted for the server description, paste the exact 318-character
   text above.
4. Claim/verify maintainer ownership if Glama asks (it keys off the
   `glama.json` maintainers entry and the GitHub account).
5. After Glama ingests the repo, open the new server page and start a
   release build: Servers → stele-reader-mcp → Releases → Build
   release (Glama builds the server from the repo so its Inspector can
   run it). Use the stdio command from the README
   (`python3 stele_reader_mcp.py`).
6. Wait for Glama's inspection to finish, then check the listing page
   shows all three tools (query_records, verify_record,
   get_query_log_statement) and note the Discovery / TDQS scores on the
   page — scores are assigned by Glama, never by us.

## Hosted endpoint to enter if Glama asks for a remote URL

`https://stele-reader-mcp.antoinetx.workers.dev/mcp`
