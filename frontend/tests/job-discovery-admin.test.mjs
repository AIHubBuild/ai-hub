import test from "node:test";
import assert from "node:assert/strict";

import {
  normalizeScanSources,
  scanDetailState,
} from "../app/admin/job-discovery/scan-detail.ts";

const source = {
  scan_source_id: "source-1",
  career_source_id: "career-1",
  company_id: "company-1",
  company_name: "Example",
  provider: "greenhouse",
  identifier: "example",
  region: "global",
  status: "success",
  http_status: 200,
  postings_fetched: 1,
  postings_created: 1,
  postings_updated: 0,
  postings_unchanged: 0,
  duplicates_detected: 0,
  error_code: null,
  error_message: null,
  started_at: null,
  finished_at: null,
};

test("scan sources normalize populated collections", () => {
  assert.deepEqual(normalizeScanSources([source]), [source]);
});

test("scan sources normalize empty collections", () => {
  assert.deepEqual(normalizeScanSources([]), []);
});

test("scan sources normalize a missing field", () => {
  assert.deepEqual(normalizeScanSources(undefined), []);
});

test("scan sources normalize null", () => {
  assert.deepEqual(normalizeScanSources(null), []);
});

test("scan sources normalize non-array values", () => {
  assert.deepEqual(normalizeScanSources({ sources: [source] }), []);
  assert.deepEqual(normalizeScanSources("invalid"), []);
});

test("scan detail state handles no selected scan", () => {
  assert.equal(
    scanDetailState({ selectedScan: null, loading: false, error: null }),
    "none",
  );
});

test("scan detail state handles loading", () => {
  assert.equal(
    scanDetailState({ selectedScan: null, loading: true, error: null }),
    "loading",
  );
});

test("scan detail state handles failed detail requests", () => {
  assert.equal(
    scanDetailState({
      selectedScan: null,
      loading: false,
      error: "Scan details could not be loaded",
    }),
    "error",
  );
});

test("scan detail state handles a ready detail", () => {
  assert.equal(
    scanDetailState({
      selectedScan: { scan_id: "scan-1", sources: [source] },
      loading: false,
      error: null,
    }),
    "ready",
  );
});
