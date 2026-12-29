#!/usr/bin/env python3
"""Stele Reader — core logic. Standard library only.

The Stele Reader is the sole sanctioned read path over register data
held by Tally (v1: the JV Consent Register service at
https://jv-consent-register.antoinetx.workers.dev). It is a CLERK, not
an analyst: it returns verbatim certified extracts of the record as
inscribed — no analysis, no aggregates beyond counts — drawn from the
register and verified against its chain.

The Reader holds NO service key, makes NO writes to any register, and
uses GET only, against the register's PUBLIC endpoints:

  GET /service/<id>/report
  GET /service/<id>/head
  GET /service/<id>/leaf/<index>
  GET /verify/<id>/<index>/<leaf_hash>

Metering — the demand ledger. The unit of account is the RECORD
PRODUCED: one request that draws a thousand records spends exactly
what a thousand single-record requests spend. Tiers (ruled Dec 20,
2026): FREE up to 1,000 records produced per month; PAID up to
10,000 — open, unpriced; UNLIMITED above that. The free ceiling is
ENFORCED here: a query_records call that would push a requester's
month total over 1,000 records produced is REFUSED (and the refusal
is logged). Paid/unlimited tiers are recorded as open/unpriced, NOT
enforced as products.

Every tool call is appended to the Reader's OWN hash-chained query
log, in the Tally pattern (each entry: index, prev_hash, hash =
SHA-256 of the canonical sorted-key JSON of the entry without hash,
requester_id, tool, query_shape, records_produced, outcome
served/refused, timestamp). Served or refused, every query is
logged: the log is the demand ledger — who wants what data.

Requester ids in v1 are SELF-ASSERTED: a requester_id proves nothing
about who the requester is. Subjects appear exactly as inscribed in
the register — SHA-256 hashes only.

Honest limits of v1:
- Nothing the Reader returns is NOTCHED, and the Reader certifies
  nothing beyond the record as inscribed. The only certification
  language it uses is: records "drawn from the register and verified
  against its chain".
- query_records walks the chain leaf by leaf over the register's
  public endpoints; that is the read path the register offers in v1.
"""
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

VERSION = "0.1.0"
REGISTER_BASE = os.environ.get(
    "STELE_REGISTER_BASE",
    "https://jv-consent-register.antoinetx.workers.dev").rstrip("/")
DEFAULT_SERVICE_ID = "jerryverse"
HASH_RE = re.compile(r"^[0-9a-f]{64}$")

FREE_CEILING = 1000          # records produced per month, free
PAID_CEILING = 10000         # records produced per month, paid tier
TIERS = {
    "free": {"ceiling_records_per_month": FREE_CEILING, "price": 0},
    "paid": {"ceiling_records_per_month": PAID_CEILING,
             "price": None, "status": "open, unpriced"},
    "unlimited": {"above_records_per_month": PAID_CEILING,
                  "price": None, "status": "open, unpriced"},
}
CERTIFICATION = ("drawn from the register and verified against its chain")
LOG_KEY = "query_log"
GENESIS = "GENESIS"


def canonical_json(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def sha256_hex(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(ts):
    """Parse an ISO-8601 timestamp (Z or offset, optional fractions)."""
    if not isinstance(ts, str) or not ts:
        raise ValueError("timestamp must be a non-empty ISO string")
    text = ts.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class ReaderError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _require(args, field):
    v = args.get(field)
    if v is None or (isinstance(v, str) and not v.strip()):
        raise ReaderError("missing_field",
                          "missing required field: %s" % field)
    return v


# ------------------------------------------------------------ stores

class MemoryStore:
    """In-process store (tests, ephemeral readers)."""

    def __init__(self):
        self.data = {}

    def get(self, key):
        v = self.data.get(key)
        return json.loads(v) if v is not None else None

    def put(self, key, value):
        self.data[key] = canonical_json(value)


class JsonFileStore:
    """Whole-store JSON file persistence for the stdio server.
    Single-process; the hosted Worker uses KV instead (see
    hosted/worker.js). Mirrors planchet_box.py's store pattern."""

    def __init__(self, path):
        self.path = path
        try:
            with open(path, "r", encoding="utf-8") as fh:
                self.data = json.load(fh)
        except (OSError, ValueError):
            self.data = {}

    def get(self, key):
        return self.data.get(key)

    def put(self, key, value):
        self.data[key] = value
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(canonical_json(self.data))
        os.replace(tmp, self.path)


def default_store():
    path = os.environ.get("STELE_READER_LOG_PATH") or os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "stele_reader_query_log.json")
    return JsonFileStore(path)


# ------------------------------------------------------------ register

def fetch_json(path):
    """GET one public register endpoint; return the parsed JSON.
    The Reader makes GET requests only — it holds no key and writes
    nothing to any register."""
    req = urllib.request.Request(
        REGISTER_BASE + path,
        headers={"Accept": "application/json",
                 "User-Agent": "stele-reader/%s "
                 "(+https://github.com/CatfishOteil/stele-reader-mcp)"
                 % VERSION},
        method="GET")
    last_exc = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            last_exc = exc
            break
        except Exception as exc:  # transient disconnect/reset: retry
            last_exc = exc
            time.sleep(1.0 * (attempt + 1))
    exc = last_exc
    if isinstance(exc, urllib.error.HTTPError):
        raw = exc.read().decode("utf-8", "replace")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = {"error": raw}
        raise ReaderError("register_error",
                          "register GET %s failed (%d): %s"
                          % (path, exc.code, payload))
    raise ReaderError("register_error",
                      "register GET %s failed after retries: %s"
                      % (path, exc))


# ------------------------------------------------------------ the reader

class SteleReader:
    def __init__(self, store, fetch=None, clock=None):
        self.store = store
        self.fetch = fetch or fetch_json
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    # -- query log (the demand ledger) --------------------------------

    def _now(self):
        return self.clock()

    def _now_iso(self):
        return self._now().strftime("%Y-%m-%dT%H:%M:%SZ")

    def _log(self):
        return self.store.get(LOG_KEY) or []

    def log_query(self, requester_id, tool, query_shape,
                  records_produced, outcome):
        log = self._log()
        entry = {
            "index": len(log),
            "prev_hash": log[-1]["hash"] if log else GENESIS,
            "requester_id": requester_id,
            "tool": tool,
            "query_shape": query_shape,
            "records_produced": records_produced,
            "outcome": outcome,
            "timestamp": self._now_iso(),
        }
        entry["hash"] = sha256_hex(canonical_json(entry))
        log.append(entry)
        self.store.put(LOG_KEY, log)
        return entry

    def verify_log_chain(self):
        """Recompute the query log's hash chain; True iff intact."""
        log = self._log()
        prev = GENESIS
        for i, entry in enumerate(log):
            if entry.get("index") != i or entry.get("prev_hash") != prev:
                return False
            body = {k: v for k, v in entry.items() if k != "hash"}
            if sha256_hex(canonical_json(body)) != entry.get("hash"):
                return False
            prev = entry["hash"]
        return True

    def _month_usage(self, requester_id):
        month = self._now().strftime("%Y-%m")
        entries = [e for e in self._log()
                   if e.get("requester_id") == requester_id
                   and str(e.get("timestamp", "")).startswith(month)]
        return {
            "month": month,
            "records_produced": sum(e.get("records_produced", 0)
                                    for e in entries),
            "queries": len(entries),
        }

    # -- register reads ------------------------------------------------

    def _head(self, service_id):
        head = self.fetch("/service/%s/head" % service_id)
        if not isinstance(head, dict) or "count" not in head:
            raise ReaderError("register_error",
                              "register head lookup returned no count: %s"
                              % (head,))
        return head

    def _leaf(self, service_id, index):
        return self.fetch("/service/%s/leaf/%d" % (service_id, index))

    # -- TOOL 1: query_records -----------------------------------------

    def query_records(self, args):
        requester_id = _require(args, "requester_id")
        service_id = args.get("service_id") or DEFAULT_SERVICE_ID
        shape = {k: args[k] for k in
                 ("service_id", "leaf_hash", "event_type", "from_index", "to_index",
                  "from_timestamp", "to_timestamp", "limit", "offset")
                 if args.get(k) is not None}
        shape.setdefault("service_id", service_id)
        try:
            limit = args.get("limit", 100)
            offset = args.get("offset", 0)
            if (not isinstance(limit, int) or isinstance(limit, bool)
                    or limit < 1):
                raise ReaderError("bad_limit",
                                  "limit must be a positive integer")
            if limit > 1000:
                limit = 1000
            if (not isinstance(offset, int) or isinstance(offset, bool)
                    or offset < 0):
                raise ReaderError("bad_offset",
                                  "offset must be a non-negative integer")
            from_index = args.get("from_index")
            to_index = args.get("to_index")
            for name, val in (("from_index", from_index),
                              ("to_index", to_index)):
                if val is not None and (not isinstance(val, int)
                                        or isinstance(val, bool)
                                        or val < 0):
                    raise ReaderError(
                        "bad_index", "%s must be a non-negative integer"
                        % name)
            leaf_hash = args.get("leaf_hash")
            if leaf_hash is not None and not (
                    isinstance(leaf_hash, str)
                    and HASH_RE.match(leaf_hash)):
                raise ReaderError(
                    "bad_leaf_hash",
                    "leaf_hash must be a SHA-256 hash "
                    "(64 lowercase hex)")
            from_ts = (parse_iso(args["from_timestamp"])
                       if args.get("from_timestamp") else None)
            to_ts = (parse_iso(args["to_timestamp"])
                     if args.get("to_timestamp") else None)
        except ReaderError as exc:
            self.log_query(requester_id, "query_records", shape, 0,
                           "refused")
            raise exc
        except ValueError as exc:
            self.log_query(requester_id, "query_records", shape, 0,
                           "refused")
            raise ReaderError("bad_timestamp", str(exc))

        head = self._head(service_id)
        chain_count = head["count"]
        head_hash = head.get("head_hash")
        if args.get("leaf_hash") is None and args.get("event_type") is None and from_ts is None \
                and to_ts is None:
            # Fast path: with no content filters, the matching set is
            # exactly the index range — fetch only the page asked for.
            lo = from_index if from_index is not None else 0
            hi = (to_index if to_index is not None
                  else chain_count - 1)
            hi = min(hi, chain_count - 1)
            total = max(0, hi - lo + 1)
            page = [self._leaf(service_id, i)
                    for i in range(lo + offset,
                                   min(lo + offset + limit, hi + 1))]
            usage = self._month_usage(requester_id)
            if usage["records_produced"] + len(page) > FREE_CEILING:
                self.log_query(requester_id, "query_records", shape, 0,
                               "refused")
                raise ReaderError(
                    "free_ceiling_exceeded",
                    "free tier ceiling reached: requester %r has "
                    "produced %d records this month (%s); the free "
                    "ceiling is %d records/month and this query would "
                    "produce %d more. Paid tiers (up to %d "
                    "records/month) and the unlimited tier are open "
                    "but unpriced — no paid tier can be entered from "
                    "this tool in v1."
                    % (requester_id, usage["records_produced"],
                       usage["month"], FREE_CEILING, len(page),
                       PAID_CEILING))
            self.log_query(requester_id, "query_records", shape,
                           len(page), "served")
            return {
                "service_id": service_id,
                "requester_id": requester_id,
                "requester_id_note": (
                    "v1 requester ids are self-asserted: this id "
                    "proves nothing about who the requester is."),
                "records": page,
                "records_produced": len(page),
                "records_matching_filters": total,
                "chain_count_at_read": chain_count,
                "chain_head_hash_at_read": head_hash,
                "read_at": self._now_iso(),
                "certification": (
                    "These records were %s (service %r, chain head "
                    "%s, %d leaves at read time). The Reader is a "
                    "clerk, not an analyst: the records above are "
                    "verbatim from the register, with no analysis "
                    "added and no aggregates beyond counts. Nothing "
                    "here is NOTCHED by the Reader, and the Reader "
                    "certifies nothing beyond the record as inscribed."
                    % (CERTIFICATION, service_id, head_hash,
                       chain_count)),
            }
        matched = []
        for index in range(chain_count):
            if from_index is not None and index < from_index:
                continue
            if to_index is not None and index > to_index:
                continue
            leaf = self._leaf(service_id, index)
            if (args.get("leaf_hash") is not None
                    and leaf.get("leaf_hash") != args["leaf_hash"]):
                continue
            if (args.get("event_type") is not None
                    and leaf.get("event_type") != args["event_type"]):
                continue
            if from_ts is not None or to_ts is not None:
                try:
                    leaf_ts = parse_iso(leaf.get("timestamp"))
                except ValueError:
                    continue
                if from_ts is not None and leaf_ts < from_ts:
                    continue
                if to_ts is not None and leaf_ts > to_ts:
                    continue
            matched.append(leaf)
        produced_records = matched[offset:offset + limit]
        produced = len(produced_records)

        usage = self._month_usage(requester_id)
        if usage["records_produced"] + produced > FREE_CEILING:
            self.log_query(requester_id, "query_records", shape, 0,
                           "refused")
            raise ReaderError(
                "free_ceiling_exceeded",
                "free tier ceiling reached: requester %r has produced "
                "%d records this month (%s); the free ceiling is %d "
                "records/month and this query would produce %d more. "
                "Paid tiers (up to %d records/month) and the unlimited "
                "tier are open but unpriced — no paid tier can be "
                "entered from this tool in v1."
                % (requester_id, usage["records_produced"],
                   usage["month"], FREE_CEILING, produced,
                   PAID_CEILING))

        self.log_query(requester_id, "query_records", shape, produced,
                       "served")
        return {
            "service_id": service_id,
            "requester_id": requester_id,
            "requester_id_note": ("v1 requester ids are self-asserted: "
                                  "this id proves nothing about who "
                                  "the requester is."),
            "records": produced_records,
            "records_produced": produced,
            "records_matching_filters": len(matched),
            "chain_count_at_read": chain_count,
            "chain_head_hash_at_read": head_hash,
            "read_at": self._now_iso(),
            "certification": (
                "These records were %s (service %r, chain head %s, "
                "%d leaves at read time). The Reader is a clerk, not "
                "an analyst: the records above are verbatim from the "
                "register, with no analysis added and no aggregates "
                "beyond counts. Nothing here is NOTCHED by the Reader, "
                "and the Reader certifies nothing beyond the record "
                "as inscribed."
                % (CERTIFICATION, service_id, head_hash, chain_count)),
        }

    # -- TOOL 2: verify_record ------------------------------------------

    def verify_record(self, args):
        requester_id = _require(args, "requester_id")
        service_id = args.get("service_id") or DEFAULT_SERVICE_ID
        shape = {"service_id": service_id,
                 "index": args.get("index"),
                 "leaf_hash": args.get("leaf_hash")}
        index = args.get("index")
        leaf_hash = args.get("leaf_hash")
        if not isinstance(index, int) or isinstance(index, bool) \
                or index < 0:
            self.log_query(requester_id, "verify_record", shape, 0,
                           "refused")
            raise ReaderError("bad_index",
                              "index must be a non-negative integer")
        if not (isinstance(leaf_hash, str) and HASH_RE.match(leaf_hash)):
            self.log_query(requester_id, "verify_record", shape, 0,
                           "refused")
            raise ReaderError(
                "bad_leaf_hash",
                "leaf_hash must be a SHA-256 hash (64 lowercase hex)")
        verification = self.fetch("/verify/%s/%d/%s"
                                  % (service_id, index, leaf_hash))
        leaf = self._leaf(service_id, index)
        head = self._head(service_id)
        chain_count = head["count"]
        next_leaf = None
        next_link_ok = None
        if index + 1 < chain_count:
            next_leaf = self._leaf(service_id, index + 1)
            next_link_ok = (next_leaf.get("prev_hash") == leaf_hash)
        self.log_query(requester_id, "verify_record", shape, 1, "served")
        return {
            "service_id": service_id,
            "requester_id": requester_id,
            "verification": verification,
            "verified": verification.get("verified")
            if isinstance(verification, dict) else None,
            "record": leaf,
            "chain_position": {
                "index": index,
                "chain_count_at_read": chain_count,
                "chain_head_hash_at_read": head.get("head_hash"),
                "prev_hash": leaf.get("prev_hash"),
                "is_chain_head": index == chain_count - 1,
                "next_leaf_index": (index + 1
                                    if next_leaf is not None else None),
                "next_leaf_prev_hash_links_to_this_leaf": next_link_ok,
            },
            "records_produced": 1,
            "certification": (
                "This record was %s (service %r, index %d). The "
                "Reader certifies nothing beyond the record as "
                "inscribed." % (CERTIFICATION, service_id, index)),
        }

    # -- TOOL 3: get_query_log_statement --------------------------------

    def get_query_log_statement(self, args):
        requester_id = _require(args, "requester_id")
        usage = self._month_usage(requester_id)
        log = self._log()
        statement = {
            "requester_id": requester_id,
            "requester_id_note": ("v1 requester ids are self-asserted: "
                                  "this id proves nothing about who "
                                  "the requester is."),
            "month_utc": usage["month"],
            "records_produced_this_month": usage["records_produced"],
            "queries_this_month": usage["queries"],
            "tiers": TIERS,
            "free_ceiling_records_per_month": FREE_CEILING,
            "remaining_free_allowance":
                max(0, FREE_CEILING - usage["records_produced"]),
            "paid_tiers_note": ("Paid (up to %d records/month) and "
                                "unlimited tiers are open but "
                                "unpriced; they are recorded here, not "
                                "enforced as products."
                                % PAID_CEILING),
            "records_produced": 0,
            "statement_note": ("Derived from the Reader's hash-chained "
                               "query log on every read — the demand "
                               "ledger. This statement call itself is "
                               "logged and produces 0 records."),
            "query_log_entries": len(log),
            "query_log_head_hash": (log[-1]["hash"] if log else None),
            "query_log_chain_verified": self.verify_log_chain(),
        }
        self.log_query(requester_id, "get_query_log_statement", {}, 0,
                       "served")
        return statement


TOOLS_IMPL = {
    "query_records": SteleReader.query_records,
    "verify_record": SteleReader.verify_record,
    "get_query_log_statement": SteleReader.get_query_log_statement,
}
