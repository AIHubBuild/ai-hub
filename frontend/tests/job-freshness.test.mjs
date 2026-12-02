import test from "node:test";
import assert from "node:assert/strict";

import { postedFreshness } from "../app/lib/job-freshness.ts";

const now = new Date("2026-12-02T12:00:00.000Z");

test("freshness labels recent publication dates", () => {
  assert.equal(postedFreshness("2026-12-02T08:00:00.000Z", now), "Posted today");
  assert.equal(postedFreshness("2026-12-01T12:00:00.000Z", now), "Posted 1 day ago");
  assert.equal(postedFreshness("2026-11-30T12:00:00.000Z", now), "Posted 2 days ago");
  assert.equal(
    postedFreshness("2026-11-26T12:00:00.000Z", now),
    "Posted within the last 7 days",
  );
  assert.equal(
    postedFreshness("2026-11-20T12:00:00.000Z", now),
    "Posted over 7 days ago",
  );
});

test("freshness labels missing and invalid dates as unavailable", () => {
  assert.equal(postedFreshness(null, now), "Date unavailable");
  assert.equal(postedFreshness(undefined, now), "Date unavailable");
  assert.equal(postedFreshness("not-a-date", now), "Date unavailable");
  assert.equal(postedFreshness("2026-12-03T12:00:00.000Z", now), "Date unavailable");
});
