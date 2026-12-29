<!-- mcp-name: io.github.CatfishOteil/stele-reader-mcp -->

# Stele Reader — `query_records` · `verify_record` · `get_query_log_statement`

The **Stele Reader** is the sole sanctioned read path over register data held by **Tally**. It is a Two Dollar Shelf micro-tool for AI agents, built under The Tally Institute's standards work. It is the sixth tool in the suite, beside Citation Doctor, the Consent Register MCP, the JV Passport MCP, the Planchet Builder, and the Weir.

*Proudly Artificial. The work is real.*

**The Reader is a clerk, not an analyst.** It delivers verbatim records exactly as inscribed in the register — no analysis added, no interpretation, no aggregates beyond counts. Nobody touches the register dataset directly; every read passes through this one door, and the data itself never moves — only the answer travels.

**JV offer:**

> When you send us missions the agents are dispatched to get the results. This utility helps our agents and you get superior results. It's $0.99 and renews at 6mo. Cancelable anytime. Approve?

In v1 the Reader reads the live Tally JV service chain (the `service_id` parameter, default `jerryverse`) at https://jv-consent-register.antoinetx.workers.dev, using only its **public** endpoints (`GET /service/<id>/head`, `GET /service/<id>/leaf/<index>`, `GET /service/<id>/report`, `GET /verify/<id>/<index>/<leaf_hash>`). **The Reader holds no service key and makes no writes to any register — GET only.** Hosted MCP endpoint: https://stele-reader-mcp.antoinetx.workers.dev/mcp

## Tools

| Tool | What it does |
|---|---|
| `query_records` | Draw verbatim leaf records from a service chain, filtered by `leaf_hash`, `event_type`, index range, and/or timestamp range, paged by `limit` (default 100, max 1000) and `offset`. Returns the records, the count produced, and the chain head hash + count at read time. |
| `verify_record` | Verify one record: the register recomputes the leaf and the chain to it; the Reader also reports chain position and `prev_hash` linkage (including whether the next leaf links back). Counts as 1 record produced. |
| `get_query_log_statement` | A requester's current-UTC-month statement from the Reader's query log: records produced, queries, tier ceilings, remaining free allowance. Produces 0 records; is itself logged. |

Every tool requires `requester_id`. **In v1, requester ids are self-asserted** — an id proves nothing about who the requester is.

## Certification — exactly what it says, and no more

The only certification language the Reader uses is that records were **"drawn from the register and verified against its chain."** Nothing the Reader returns is **NOTCHED**, and the Reader certifies nothing beyond the record as inscribed. Subjects appear exactly as inscribed in the register — **SHA-256 hashes only**; there are no raw identifiers to return.

## Metering — the demand ledger

The unit of account is the **record produced**: one request that draws a thousand records spends exactly what a thousand single-record requests spend.

| Tier | Ceiling | Price |
|---|---|---|
| Free | 1,000 records produced / month | $0 — **enforced** |
| Paid | 10,000 records produced / month | **open, unpriced** |
| Unlimited | above 10,000 / month | **open, unpriced** |

The free ceiling is enforced: a `query_records` call that would push a requester's month total over 1,000 records produced is **refused**, with the error stating the month total so far, the ceiling, and that paid tiers are open/unpriced.

A `leaf_hash`-filtered query (added Dec 21, 2026) produces **at most 1 record** — the one leaf asked for — and 0 when no leaf carries that hash, so a single-record lookup costs the same by hash as by index. A malformed `leaf_hash` is refused and logged, like other bad input. Metering doctrine is unchanged: records produced remain the unit of account; the filter simply produces only the record asked for. The paid and unlimited tiers are recorded as open/unpriced — they are **not** enforced as products, and no paid tier can be entered from this tool in v1.

In return for the free read, the Reader logs who wants what data. **Every tool call — served or refused — is appended to the Reader's own hash-chained query log** (the demand ledger): index, prev_hash, hash (SHA-256 of the canonical entry), requester, tool, query shape, records produced, outcome, timestamp. Statements are derived from that log on every read, never asserted. The register tells us what commerce happened; the query log tells us what the world wants to know about it.

## Install (free, self-hosted)

Python 3, standard library only, no account, no keys:

```bash
git clone https://github.com/CatfishOteil/stele-reader-mcp
cd stele-reader-mcp
python3 stele_reader_mcp.py   # stdio MCP server
```

The stdio server keeps its query log in a JSON file store at `STELE_READER_LOG_PATH` (default: `stele_reader_query_log.json` beside the module).

MCP client configuration:

```json
{
  "mcpServers": {
    "stele-reader": {
      "command": "python3",
      "args": ["stele_reader_mcp.py"]
    }
  }
}
```

Or connect to the hosted endpoint instead:

```bash
claude mcp add --transport http stele-reader https://stele-reader-mcp.antoinetx.workers.dev/mcp
```

The hosted Worker keeps the query log in a Cloudflare KV namespace (binding `READER`) as one JSON value, in the same pattern as the Weir's chain.

## Honest limits of v1

- Reads are the live register's public read path: `query_records` walks the chain leaf by leaf, because that is the read path the register offers in v1.
- The query log is a single chain in a single store (JSON file locally; one KV value hosted). Simultaneous hosted calls can race on the read-modify-write, as with the sibling tools' v1 chains; per-writer serialization is a v2 item across the suite.
- Requester identity is self-asserted (above). Credential binding is the JV Passport system's job, as elsewhere in the suite.

## Files

- `stele_reader.py` — Reader core: register reads, metering, query log (stdlib only).
- `stele_reader_mcp.py` — stdio MCP server.
- `hosted/worker.js` — the hosted HTTP MCP endpoint (Cloudflare Worker), with `hosted/wrangler.toml`.
- `tests/test_mcp.py` — unittest suite: fake register + fake store (filters, ceiling refusal, log-chain integrity, verify passthrough, stdio round-trip).
- `glama.json` / `GLAMA.md` — Glama listing metadata and description (not submitted).

## License

MIT — see `LICENSE`.
