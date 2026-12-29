#!/usr/bin/env python3
"""Tests for the Stele Reader MCP server.

Runs against a FAKE register (stubbed fetch) and a MemoryStore — no
network, no live register reads, no live query log.

Run: python3 -m unittest discover -s tests -v
     (or: python3 tests/test_mcp.py)
"""
import hashlib
import json
import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import stele_reader as sr  # noqa: E402
import stele_reader_mcp as mcp  # noqa: E402

FIXED_NOW = datetime(2026, 12, 20, 18, 0, 0, tzinfo=timezone.utc)


def make_leaf(index, event_type, timestamp):
    leaf = {
        "index": index,
        "service_id": "jerryverse",
        "event_type": event_type,
        "subject_hash": hashlib.sha256(
            ("subject-%d" % index).encode()).hexdigest(),
        "terms_version": "2026-12-19-v2.1",
        "offer_hash": None,
        "step": None,
        "context": None,
        "timestamp": timestamp,
        "prev_hash": ("0" * 64 if index == 0
                      else hashlib.sha256(
                          ("leaf-%d" % (index - 1)).encode()).hexdigest()),
        "leaf_hash": hashlib.sha256(
            ("leaf-%d" % index).encode()).hexdigest(),
    }
    return leaf


LEAVES = [
    make_leaf(0, "genesis", "2026-12-20T10:00:00.000Z"),
    make_leaf(1, "pending_issued", "2026-12-20T11:00:00.000Z"),
    make_leaf(2, "conversion", "2026-12-20T12:00:00.000Z"),
    make_leaf(3, "pending_issued", "2026-12-20T13:00:00.000Z"),
    make_leaf(4, "conversion", "2026-12-20T14:00:00.000Z"),
]
HEAD = {"service_id": "jerryverse", "count": len(LEAVES),
        "head_hash": LEAVES[-1]["leaf_hash"],
        "updated_at": "2026-12-20T14:00:00.000Z"}


def fake_fetch(path):
    if path == "/service/jerryverse/head":
        return dict(HEAD)
    if path.startswith("/service/jerryverse/leaf/"):
        return dict(LEAVES[int(path.rsplit("/", 1)[1])])
    if path.startswith("/verify/jerryverse/"):
        _, _, _, index, leaf_hash = path.split("/")
        leaf = LEAVES[int(index)]
        return {"verified": leaf["leaf_hash"] == leaf_hash,
                "service_id": "jerryverse", "index": int(index),
                "leaf_hash": leaf_hash, "chain_count": len(LEAVES),
                "current_head_hash": HEAD["head_hash"]}
    raise AssertionError("unexpected fetch: " + path)


def make_reader():
    return sr.SteleReader(sr.MemoryStore(), fetch=fake_fetch,
                          clock=lambda: FIXED_NOW)


class QueryRecordsFilters(unittest.TestCase):
    def setUp(self):
        self.reader = make_reader()

    def test_all_records_verbatim(self):
        out = self.reader.query_records({"requester_id": "tester"})
        self.assertEqual(out["records_produced"], 5)
        self.assertEqual(out["records"], LEAVES)
        self.assertEqual(out["chain_count_at_read"], 5)
        self.assertEqual(out["chain_head_hash_at_read"],
                         HEAD["head_hash"])
        self.assertIn("drawn from the register and verified against "
                      "its chain", out["certification"])

    def test_event_type_filter(self):
        out = self.reader.query_records(
            {"requester_id": "tester", "event_type": "conversion"})
        self.assertEqual([r["index"] for r in out["records"]], [2, 4])
        self.assertEqual(out["records_produced"], 2)

    def test_leaf_hash_filter_produces_one_record(self):
        out = self.reader.query_records(
            {"requester_id": "tester",
             "leaf_hash": LEAVES[2]["leaf_hash"], "limit": 1})
        self.assertEqual([r["index"] for r in out["records"]], [2])
        self.assertEqual(out["records_produced"], 1)
        self.assertEqual(out["records_matching_filters"], 1)

    def test_leaf_hash_filter_not_found_produces_zero(self):
        out = self.reader.query_records(
            {"requester_id": "tester", "leaf_hash": "a" * 64,
             "limit": 1})
        self.assertEqual(out["records"], [])
        self.assertEqual(out["records_produced"], 0)

    def test_bad_leaf_hash_filter_refused(self):
        with self.assertRaises(sr.ReaderError):
            self.reader.query_records(
                {"requester_id": "tester", "leaf_hash": "not-a-hash"})

    def test_index_range_filter(self):
        out = self.reader.query_records(
            {"requester_id": "tester", "from_index": 1, "to_index": 3})
        self.assertEqual([r["index"] for r in out["records"]], [1, 2, 3])

    def test_timestamp_range_filter(self):
        out = self.reader.query_records(
            {"requester_id": "tester",
             "from_timestamp": "2026-12-20T11:30:00Z",
             "to_timestamp": "2026-12-20T13:30:00Z"})
        self.assertEqual([r["index"] for r in out["records"]], [2, 3])

    def test_limit_and_offset(self):
        out = self.reader.query_records(
            {"requester_id": "tester", "limit": 2, "offset": 1})
        self.assertEqual([r["index"] for r in out["records"]], [1, 2])
        self.assertEqual(out["records_matching_filters"], 5)

    def test_missing_requester_refused_and_logged(self):
        with self.assertRaises(sr.ReaderError):
            self.reader.query_records({})
        log = self.reader._log()
        self.assertEqual(len(log), 0)  # no requester to log against


class MeteringCeiling(unittest.TestCase):
    def setUp(self):
        self.reader = make_reader()
        # Seed the month to 999 records produced for "heavy".
        self.reader.log_query("heavy", "query_records", {}, 999, "served")

    def test_ceiling_refusal_at_1000(self):
        with self.assertRaises(sr.ReaderError) as ctx:
            self.reader.query_records(
                {"requester_id": "heavy", "limit": 3})
        msg = str(ctx.exception)
        self.assertIn("999", msg)
        self.assertIn("1000", msg)
        self.assertIn("open but unpriced", msg)
        # The refusal itself is logged, producing 0.
        last = self.reader._log()[-1]
        self.assertEqual(last["outcome"], "refused")
        self.assertEqual(last["records_produced"], 0)
        self.assertEqual(last["tool"], "query_records")

    def test_exactly_at_ceiling_is_served(self):
        out = self.reader.query_records(
            {"requester_id": "heavy", "limit": 1})
        self.assertEqual(out["records_produced"], 1)
        stmt = self.reader.get_query_log_statement(
            {"requester_id": "heavy"})
        self.assertEqual(stmt["records_produced_this_month"], 1000)
        self.assertEqual(stmt["remaining_free_allowance"], 0)

    def test_other_requester_unaffected(self):
        out = self.reader.query_records(
            {"requester_id": "light", "limit": 3})
        self.assertEqual(out["records_produced"], 3)


class QueryLogChain(unittest.TestCase):
    def test_hash_chain_integrity_recompute(self):
        reader = make_reader()
        reader.query_records({"requester_id": "a", "limit": 2})
        reader.verify_record({"requester_id": "a", "index": 0,
                              "leaf_hash": LEAVES[0]["leaf_hash"]})
        reader.get_query_log_statement({"requester_id": "a"})
        self.assertTrue(reader.verify_log_chain())
        log = reader._log()
        self.assertEqual(len(log), 3)
        # Independent recompute, entry by entry.
        prev = "GENESIS"
        for i, entry in enumerate(log):
            self.assertEqual(entry["index"], i)
            self.assertEqual(entry["prev_hash"], prev)
            body = {k: v for k, v in entry.items() if k != "hash"}
            expect = hashlib.sha256(json.dumps(
                body, sort_keys=True,
                separators=(",", ":")).encode()).hexdigest()
            self.assertEqual(entry["hash"], expect)
            prev = entry["hash"]
        self.assertEqual([e["records_produced"] for e in log], [2, 1, 0])

    def test_tamper_breaks_chain(self):
        reader = make_reader()
        reader.query_records({"requester_id": "a", "limit": 1})
        log = reader._log()
        log[0]["records_produced"] = 500
        reader.store.put(sr.LOG_KEY, log)
        self.assertFalse(reader.verify_log_chain())


class VerifyRecord(unittest.TestCase):
    def setUp(self):
        self.reader = make_reader()

    def test_verify_passthrough_and_position(self):
        out = self.reader.verify_record(
            {"requester_id": "tester", "index": 1,
             "leaf_hash": LEAVES[1]["leaf_hash"]})
        self.assertTrue(out["verified"])
        self.assertEqual(out["verification"]["chain_count"], 5)
        self.assertEqual(out["record"], LEAVES[1])
        pos = out["chain_position"]
        self.assertEqual(pos["prev_hash"], LEAVES[1]["prev_hash"])
        self.assertTrue(pos["next_leaf_prev_hash_links_to_this_leaf"])
        self.assertFalse(pos["is_chain_head"])
        self.assertEqual(out["records_produced"], 1)

    def test_verify_head_leaf_has_no_next(self):
        out = self.reader.verify_record(
            {"requester_id": "tester", "index": 4,
             "leaf_hash": LEAVES[4]["leaf_hash"]})
        pos = out["chain_position"]
        self.assertTrue(pos["is_chain_head"])
        self.assertIsNone(pos["next_leaf_index"])
        self.assertIsNone(pos["next_leaf_prev_hash_links_to_this_leaf"])

    def test_bad_leaf_hash_refused(self):
        with self.assertRaises(sr.ReaderError):
            self.reader.verify_record(
                {"requester_id": "tester", "index": 0,
                 "leaf_hash": "not-a-hash"})


class Statement(unittest.TestCase):
    def test_statement_derived_from_log(self):
        reader = make_reader()
        reader.query_records({"requester_id": "s", "limit": 3})
        reader.verify_record({"requester_id": "s", "index": 0,
                              "leaf_hash": LEAVES[0]["leaf_hash"]})
        stmt = reader.get_query_log_statement({"requester_id": "s"})
        self.assertEqual(stmt["records_produced_this_month"], 4)
        self.assertEqual(stmt["queries_this_month"], 2)
        self.assertEqual(stmt["free_ceiling_records_per_month"], 1000)
        self.assertEqual(stmt["remaining_free_allowance"], 996)
        self.assertEqual(stmt["tiers"]["paid"]["ceiling_records_per_month"],
                         10000)
        self.assertEqual(stmt["records_produced"], 0)
        self.assertTrue(stmt["query_log_chain_verified"])


class StdioRoundTrip(unittest.TestCase):
    def setUp(self):
        mcp.set_reader(make_reader())

    def tearDown(self):
        mcp.set_reader(None)
        mcp._reader = None

    def test_initialize_and_tools_list(self):
        r = mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                        "params": {"protocolVersion": "2025-06-18"}})
        self.assertEqual(r["result"]["serverInfo"]["name"], "stele-reader")
        r = mcp.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = [t["name"] for t in r["result"]["tools"]]
        self.assertEqual(names, ["query_records", "verify_record",
                                 "get_query_log_statement"])

    def test_one_call_round_trip(self):
        r = mcp.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                        "params": {"name": "query_records",
                                   "arguments": {"requester_id": "rt",
                                                 "limit": 2}}})
        self.assertFalse(r["result"]["isError"])
        self.assertEqual(
            r["result"]["structuredContent"]["records_produced"], 2)

    def test_ceiling_refusal_is_tool_error(self):
        reader = mcp.get_reader()
        reader.log_query("rt", "query_records", {}, 1000, "served")
        r = mcp.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                        "params": {"name": "query_records",
                                   "arguments": {"requester_id": "rt",
                                                 "limit": 1}}})
        self.assertTrue(r["result"]["isError"])
        self.assertIn("free tier ceiling", r["result"]["content"][0]["text"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
