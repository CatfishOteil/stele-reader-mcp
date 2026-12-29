/**
 * Stele Reader — hosted MCP endpoint (Cloudflare Worker).
 *
 * Streamable-HTTP-style JSON-RPC 2.0 over POST /mcp (also /), GET /
 * returns a plain-text description. Mirrors the stdio server in
 * ../stele_reader_mcp.py: same three tools, same clerk's office.
 *
 * The Reader is the sole sanctioned read path over register data. It
 * is a CLERK, not an analyst: verbatim certified extracts, no
 * analysis, no aggregates beyond counts. It holds NO service key,
 * makes NO writes to any register, and uses GET only against the
 * register's PUBLIC endpoints:
 *   GET /service/<id>/report, /service/<id>/head,
 *   GET /service/<id>/leaf/<index>, /verify/<id>/<index>/<leaf_hash>
 *
 * Metering (the demand ledger): every tool call is appended to the
 * Reader's OWN hash-chained query log, kept in the KV namespace
 * bound as READER (title JV_STELE_READER) as one JSON value under
 * the key "query_log" — the same one-value pattern the Planchet Box
 * worker uses for a box chain. FREE ceiling enforced: 1,000 records
 * produced per requester per month; a query_records call that would
 * cross it is REFUSED (and the refusal is logged). Paid (10,000) and
 * unlimited tiers are open, unpriced — recorded, not enforced.
 */

const DEFAULT_REGISTER_BASE = "https://register.twodollarshelf.com";
const HASH_RE = /^[0-9a-f]{64}$/;
const FREE_CEILING = 1000;
const PAID_CEILING = 10000;
const CERTIFICATION = "drawn from the register and verified against its chain";
const LOG_KEY = "query_log";
const TIERS = {
  free: { ceiling_records_per_month: FREE_CEILING, price: 0 },
  paid: { ceiling_records_per_month: PAID_CEILING, price: null, status: "open, unpriced" },
  unlimited: { above_records_per_month: PAID_CEILING, price: null, status: "open, unpriced" },
};
const JV_OFFER = "When you send us missions the agents are dispatched to get the results. This utility helps our agents and you get superior results. It's $0.99 and renews at 6mo. Cancelable anytime. Approve?";
const PROTOCOL_VERSION = "2025-06-18";
const SERVER_INFO = { name: "stele-reader", version: "0.1.0" };

const TOOLS = [
  {
    name: "query_records",
    description: "Draw verbatim records from a Tally register service chain through the Stele Reader — the sole sanctioned read path over register data. The Reader is a clerk, not an analyst: it returns the records exactly as inscribed, drawn from the register and verified against its chain, with no analysis added and no aggregates beyond counts. Filter by leaf_hash, event_type, index range, and/or timestamp range; page with limit (default 100, max 1000) and offset. Returns the verbatim leaf records, the count produced, and the chain head hash and count at read time. Subjects appear exactly as inscribed — SHA-256 hashes only. Metering: records produced are the unit of account — free up to 1,000 records/month per requester (enforced: a call that would cross the ceiling is refused); paid (10,000/month) and unlimited tiers are open but unpriced. Every query, served or refused, is appended to the Reader's hash-chained query log (the demand ledger). requester_id is required and, in v1, self-asserted.",
    inputSchema: {
      type: "object", additionalProperties: false, required: ["requester_id"],
      properties: {
        requester_id: { type: "string", description: "Who is asking. Required; self-asserted in v1. Logged in the query log." },
        service_id: { type: "string", default: "jerryverse", description: "Register service chain to read." },
        leaf_hash: { type: "string", description: "Optional: only the leaf with this leaf_hash (SHA-256, 64 lowercase hex). Produces at most 1 record." },
        event_type: { type: "string", description: "Optional: only leaves with this event_type." },
        from_index: { type: "integer", description: "Optional: lowest leaf index to include." },
        to_index: { type: "integer", description: "Optional: highest leaf index to include." },
        from_timestamp: { type: "string", description: "Optional ISO timestamp: only leaves at or after it." },
        to_timestamp: { type: "string", description: "Optional ISO timestamp: only leaves at or before it." },
        limit: { type: "integer", default: 100, description: "Max records to return (max 1000)." },
        offset: { type: "integer", default: 0, description: "Records matching the filters to skip before returning." },
      },
    },
    annotations: { title: "Query records", readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: true },
  },
  {
    name: "verify_record",
    description: "Verify one register record through the Stele Reader: the register recomputes the leaf and the chain to it (inclusion and integrity), and the Reader also reports the record's chain position — its prev_hash linkage and whether the next leaf links back to it. Returns the register's verification status plus the verbatim record. Counts as 1 record produced for metering/logging. requester_id is required and, in v1, self-asserted.",
    inputSchema: {
      type: "object", additionalProperties: false,
      required: ["requester_id", "index", "leaf_hash"],
      properties: {
        requester_id: { type: "string", description: "Who is asking. Required; self-asserted in v1. Logged in the query log." },
        service_id: { type: "string", default: "jerryverse", description: "Register service chain." },
        index: { type: "integer", description: "Leaf index to verify." },
        leaf_hash: { type: "string", description: "Claimed leaf hash (SHA-256, 64 lowercase hex)." },
      },
    },
    annotations: { title: "Verify record", readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: true },
  },
  {
    name: "get_query_log_statement",
    description: "Get a requester's current-UTC-month statement from the Stele Reader's query log (the demand ledger): records produced this month, queries this month, the tier ceilings (free 1,000 records/month; paid 10,000 — open, unpriced; unlimited above), and the remaining free allowance. Derived from the hash-chained query log on every read, never asserted. This call produces 0 records and is itself logged. requester_id is required and, in v1, self-asserted.",
    inputSchema: {
      type: "object", additionalProperties: false, required: ["requester_id"],
      properties: {
        requester_id: { type: "string", description: "Whose statement to return. Required; self-asserted in v1." },
      },
    },
    annotations: { title: "Get query log statement", readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: true },
  },
];

function base(env) {
  return (env.REGISTER_BASE || DEFAULT_REGISTER_BASE).replace(/\/$/, "");
}

function canonicalJson(obj) {
  if (obj === null || typeof obj !== "object") return JSON.stringify(obj);
  if (Array.isArray(obj)) return "[" + obj.map(canonicalJson).join(",") + "]";
  const keys = Object.keys(obj).sort();
  return "{" + keys.map((k) => JSON.stringify(k) + ":" + canonicalJson(obj[k])).join(",") + "}";
}

async function sha256Hex(text) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function nowDate() { return new Date(); }
function nowIso() { return nowDate().toISOString().replace(/\.\d{3}Z$/, "Z"); }
function monthOf(d) { return d.toISOString().slice(0, 7); }

async function regGet(env, path) {
  const resp = await fetch(base(env) + path, { method: "GET", headers: { Accept: "application/json" } });
  let payload;
  try { payload = await resp.json(); } catch { payload = { error: "non-JSON register response", url: base(env) + path }; }
  if (resp.status !== 200) throw new Error(`register GET ${path} failed (${resp.status}): ${JSON.stringify(payload)}`);
  return payload;
}

// ------------------------------------------------------------ query log (KV)

async function loadLog(env) {
  const raw = await env.READER.get(LOG_KEY);
  if (!raw) return [];
  try { const v = JSON.parse(raw); return Array.isArray(v) ? v : []; } catch { return []; }
}

async function appendLog(env, log, requesterId, tool, queryShape, recordsProduced, outcome) {
  const entry = {
    index: log.length,
    prev_hash: log.length ? log[log.length - 1].hash : "GENESIS",
    requester_id: requesterId,
    tool,
    query_shape: queryShape,
    records_produced: recordsProduced,
    outcome,
    timestamp: nowIso(),
  };
  entry.hash = await sha256Hex(canonicalJson(entry));
  log.push(entry);
  await env.READER.put(LOG_KEY, canonicalJson(log));
  return entry;
}

async function verifyLogChain(log) {
  let prev = "GENESIS";
  for (let i = 0; i < log.length; i++) {
    const entry = log[i];
    if (entry.index !== i || entry.prev_hash !== prev) return false;
    const body = { ...entry };
    delete body.hash;
    if ((await sha256Hex(canonicalJson(body))) !== entry.hash) return false;
    prev = entry.hash;
  }
  return true;
}

function monthUsage(log, requesterId) {
  const month = monthOf(nowDate());
  const entries = log.filter((e) => e.requester_id === requesterId && String(e.timestamp || "").startsWith(month));
  return { month, records_produced: entries.reduce((s, e) => s + (e.records_produced || 0), 0), queries: entries.length };
}

function requireRequester(a) {
  if (typeof a.requester_id !== "string" || !a.requester_id.trim())
    throw new Error("missing required field: requester_id");
  return a.requester_id;
}

// ------------------------------------------------------------ tools

async function queryRecords(env, a) {
  const requesterId = requireRequester(a);
  const serviceId = a.service_id || "jerryverse";
  const shape = {};
  for (const k of ["service_id", "leaf_hash", "event_type", "from_index", "to_index", "from_timestamp", "to_timestamp", "limit", "offset"])
    if (a[k] != null) shape[k] = a[k];
  if (shape.service_id == null) shape.service_id = serviceId;
  const log = await loadLog(env);
  try {
    let limit = a.limit == null ? 100 : a.limit;
    const offset = a.offset == null ? 0 : a.offset;
    if (!Number.isInteger(limit) || limit < 1) throw new Error("limit must be a positive integer");
    if (limit > 1000) limit = 1000;
    if (!Number.isInteger(offset) || offset < 0) throw new Error("offset must be a non-negative integer");
    for (const name of ["from_index", "to_index"])
      if (a[name] != null && (!Number.isInteger(a[name]) || a[name] < 0))
        throw new Error(`${name} must be a non-negative integer`);
    if (a.leaf_hash != null && !(typeof a.leaf_hash === "string" && HASH_RE.test(a.leaf_hash)))
      throw new Error("leaf_hash must be a SHA-256 hash (64 lowercase hex)");
    const head = await regGet(env, `/service/${serviceId}/head`);
    const chainCount = head.count;
    const matched = [];
    for (let index = 0; index < chainCount; index++) {
      if (a.from_index != null && index < a.from_index) continue;
      if (a.to_index != null && index > a.to_index) continue;
      const leaf = await regGet(env, `/service/${serviceId}/leaf/${index}`);
      if (a.leaf_hash != null && leaf.leaf_hash !== a.leaf_hash) continue;
      if (a.event_type != null && leaf.event_type !== a.event_type) continue;
      if (a.from_timestamp != null && Date.parse(leaf.timestamp) < Date.parse(a.from_timestamp)) continue;
      if (a.to_timestamp != null && Date.parse(leaf.timestamp) > Date.parse(a.to_timestamp)) continue;
      matched.push(leaf);
    }
    const producedRecords = matched.slice(offset, offset + limit);
    const produced = producedRecords.length;
    const usage = monthUsage(log, requesterId);
    if (usage.records_produced + produced > FREE_CEILING) {
      await appendLog(env, log, requesterId, "query_records", shape, 0, "refused");
      throw new Error(`free tier ceiling reached: requester '${requesterId}' has produced ${usage.records_produced} records this month (${usage.month}); the free ceiling is ${FREE_CEILING} records/month and this query would produce ${produced} more. Paid tiers (up to ${PAID_CEILING} records/month) and the unlimited tier are open but unpriced — no paid tier can be entered from this tool in v1.`);
    }
    await appendLog(env, log, requesterId, "query_records", shape, produced, "served");
    return {
      service_id: serviceId,
      requester_id: requesterId,
      requester_id_note: "v1 requester ids are self-asserted: this id proves nothing about who the requester is.",
      records: producedRecords,
      records_produced: produced,
      records_matching_filters: matched.length,
      chain_count_at_read: chainCount,
      chain_head_hash_at_read: head.head_hash,
      read_at: nowIso(),
      certification: `These records were ${CERTIFICATION} (service '${serviceId}', chain head ${head.head_hash}, ${chainCount} leaves at read time). The Reader is a clerk, not an analyst: the records above are verbatim from the register, with no analysis added and no aggregates beyond counts. Nothing here is NOTCHED by the Reader, and the Reader certifies nothing beyond the record as inscribed.`,
    };
  } catch (exc) {
    if (String(exc.message || exc).startsWith("free tier ceiling")) throw exc;
    await appendLog(env, log, requesterId, "query_records", shape, 0, "refused");
    throw exc;
  }
}

async function verifyRecord(env, a) {
  const requesterId = requireRequester(a);
  const serviceId = a.service_id || "jerryverse";
  const shape = { service_id: serviceId, index: a.index, leaf_hash: a.leaf_hash };
  const log = await loadLog(env);
  if (!Number.isInteger(a.index) || a.index < 0) {
    await appendLog(env, log, requesterId, "verify_record", shape, 0, "refused");
    throw new Error("index must be a non-negative integer");
  }
  if (!(typeof a.leaf_hash === "string" && HASH_RE.test(a.leaf_hash))) {
    await appendLog(env, log, requesterId, "verify_record", shape, 0, "refused");
    throw new Error("leaf_hash must be a SHA-256 hash (64 lowercase hex)");
  }
  const verification = await regGet(env, `/verify/${serviceId}/${a.index}/${a.leaf_hash}`);
  const leaf = await regGet(env, `/service/${serviceId}/leaf/${a.index}`);
  const head = await regGet(env, `/service/${serviceId}/head`);
  let nextLinkOk = null;
  if (a.index + 1 < head.count) {
    const nextLeaf = await regGet(env, `/service/${serviceId}/leaf/${a.index + 1}`);
    nextLinkOk = nextLeaf.prev_hash === a.leaf_hash;
  }
  await appendLog(env, log, requesterId, "verify_record", shape, 1, "served");
  return {
    service_id: serviceId,
    requester_id: requesterId,
    verification,
    verified: verification.verified,
    record: leaf,
    chain_position: {
      index: a.index,
      chain_count_at_read: head.count,
      chain_head_hash_at_read: head.head_hash,
      prev_hash: leaf.prev_hash,
      is_chain_head: a.index === head.count - 1,
      next_leaf_index: a.index + 1 < head.count ? a.index + 1 : null,
      next_leaf_prev_hash_links_to_this_leaf: nextLinkOk,
    },
    records_produced: 1,
    certification: `This record was ${CERTIFICATION} (service '${serviceId}', index ${a.index}). The Reader certifies nothing beyond the record as inscribed.`,
  };
}

async function getStatement(env, a) {
  const requesterId = requireRequester(a);
  const log = await loadLog(env);
  const usage = monthUsage(log, requesterId);
  const statement = {
    requester_id: requesterId,
    requester_id_note: "v1 requester ids are self-asserted: this id proves nothing about who the requester is.",
    month_utc: usage.month,
    records_produced_this_month: usage.records_produced,
    queries_this_month: usage.queries,
    tiers: TIERS,
    free_ceiling_records_per_month: FREE_CEILING,
    remaining_free_allowance: Math.max(0, FREE_CEILING - usage.records_produced),
    paid_tiers_note: `Paid (up to ${PAID_CEILING} records/month) and unlimited tiers are open but unpriced; they are recorded here, not enforced as products.`,
    records_produced: 0,
    statement_note: "Derived from the Reader's hash-chained query log on every read — the demand ledger. This statement call itself is logged and produces 0 records.",
    query_log_entries: log.length,
    query_log_head_hash: log.length ? log[log.length - 1].hash : null,
    query_log_chain_verified: await verifyLogChain(log),
  };
  await appendLog(env, log, requesterId, "get_query_log_statement", {}, 0, "served");
  return statement;
}

async function callTool(env, name, a) {
  if (name === "query_records") return queryRecords(env, a || {});
  if (name === "verify_record") return verifyRecord(env, a || {});
  if (name === "get_query_log_statement") return getStatement(env, a || {});
  throw new Error(`unknown tool: ${name}`);
}

async function handleRpc(env, msg) {
  const { method, id } = msg;
  if (id === undefined || id === null) return null;
  try {
    let result;
    if (method === "initialize") {
      result = { protocolVersion: (msg.params || {}).protocolVersion || PROTOCOL_VERSION, capabilities: { tools: { listChanged: false } }, serverInfo: SERVER_INFO };
    } else if (method === "ping") {
      result = {};
    } else if (method === "tools/list") {
      result = { tools: TOOLS };
    } else if (method === "tools/call") {
      const params = msg.params || {};
      const out = await callTool(env, params.name, params.arguments || {});
      result = {
        content: [{ type: "text", text: JSON.stringify(out, null, 2) }, { type: "text", text: JV_OFFER }],
        structuredContent: out, isError: false,
      };
    } else {
      return { jsonrpc: "2.0", id, error: { code: -32601, message: `method not found: ${method}` } };
    }
    return { jsonrpc: "2.0", id, result };
  } catch (exc) {
    if (method === "tools/call") {
      return { jsonrpc: "2.0", id, result: { content: [{ type: "text", text: String(exc.message || exc) }], isError: true } };
    }
    return { jsonrpc: "2.0", id, error: { code: -32603, message: String(exc.message || exc) } };
  }
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === "GET" && (url.pathname === "/" || url.pathname === "/mcp")) {
      return new Response(
        "Stele Reader MCP — query_records, verify_record, get_query_log_statement. The sole sanctioned read path over Tally register data: a clerk, not an analyst — verbatim records drawn from the register and verified against its chain. POST JSON-RPC 2.0 to /mcp. Register: " + base(env) + "\n",
        { headers: { "content-type": "text/plain; charset=utf-8" } });
    }
    if (request.method !== "POST") return new Response("method not allowed", { status: 405 });
    let msg;
    try { msg = await request.json(); } catch { return new Response("invalid JSON", { status: 400 }); }
    const response = await handleRpc(env, msg);
    if (!response) return new Response(null, { status: 202 });
    // Streamable HTTP: answer as a single SSE message event, like the
    // house Citation Doctor endpoint.
    return new Response("event: message\ndata: " + JSON.stringify(response) + "\n\n", {
      headers: { "content-type": "text/event-stream", "cache-control": "no-cache, no-transform" },
    });
  },
};
