import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import * as data from "../app/apps/job-discovery/job-discovery-data.ts";
import { DEFAULT_COUNTRY } from "../app/apps/job-discovery/job-discovery-data.ts";
import {
  JOB_DISCOVERY_EMPTY_MESSAGE,
  jobDiscoveryState,
} from "../app/apps/job-discovery/job-discovery-state.ts";
import {
  classifyLanguage,
  matchesLanguageFilter,
} from "../app/lib/job-language.ts";
import { buildJobSearchParams } from "../app/lib/job-search-params.ts";

function readSource(relativePath) {
  return readFileSync(new URL(relativePath, import.meta.url), "utf8");
}

test("job discovery defaults to Germany without mock listings", () => {
  assert.equal(DEFAULT_COUNTRY, "DE");
  assert.deepEqual(Object.keys(data), ["DEFAULT_COUNTRY"]);
});

test("production Job Discovery source contains no mock jobs or match scores", () => {
  const dataSource = readSource(
    "../app/apps/job-discovery/job-discovery-data.ts",
  );
  const workspaceSource = readSource(
    "../app/apps/job-discovery/job-discovery-workspace.tsx",
  );

  for (const source of [dataSource, workspaceSource]) {
    assert.doesNotMatch(source, /MOCK_JOBS/);
    assert.doesNotMatch(source, /filterMockJobs/);
    assert.doesNotMatch(source, /matchScore/);
    assert.doesNotMatch(source, /Northstar Labs/);
    assert.doesNotMatch(source, /Rhein Data Works/);
    assert.doesNotMatch(source, /Kite & Compass/);
    assert.doesNotMatch(source, /Hafen Cloud/);
    assert.doesNotMatch(source, /Mittelstand Growth/);
    assert.doesNotMatch(source, /Example listing/i);
  }
});

test("only API-returned jobs appear in a ready result", () => {
  const apiJobs = [
    { job_id: "api-job-1", title: "Backend Engineer" },
    { job_id: "api-job-2", title: "Support Engineer" },
  ];

  const state = jobDiscoveryState({
    loading: false,
    error: null,
    jobs: apiJobs,
  });

  assert.equal(state.status, "ready");
  assert.deepEqual(state.jobs, apiJobs);
  assert.equal(state.jobs.length, apiJobs.length);
});

test("an empty API response produces the required empty state", () => {
  const state = jobDiscoveryState({
    loading: false,
    error: null,
    jobs: [],
  });

  assert.equal(state.status, "empty");
  assert.equal(state.message, JOB_DISCOVERY_EMPTY_MESSAGE);
  assert.equal(
    state.message,
    "No job opportunities available yet. Check back when new vacancies have been added.",
  );
});

test("an API failure produces a retryable error state", () => {
  const state = jobDiscoveryState({
    loading: false,
    error: "Job opportunities could not be loaded.",
    jobs: [{ job_id: "stale-job", title: "Should not be rendered" }],
  });

  assert.equal(state.status, "error");
  assert.equal(state.retryable, true);
  assert.equal(state.message, "Job opportunities could not be loaded.");
});

test("loading takes precedence over empty or error states", () => {
  const state = jobDiscoveryState({
    loading: true,
    error: "ignored while loading",
    jobs: [],
  });

  assert.equal(state.status, "loading");
});

test("language classifier separates mandatory, preferred and unspecified", () => {
  const englishOnly = classifyLanguage(
    "English is required. German is not required.",
  );
  assert.deepEqual(englishOnly.mandatory, ["English"]);
  assert.deepEqual(englishOnly.optional, ["German"]);
  assert.equal(englishOnly.working_language, "English");

  const germanOnly = classifyLanguage("Fluent German is required.");
  assert.deepEqual(germanOnly.mandatory, ["German"]);
  assert.equal(germanOnly.working_language, "German");

  const englishWithGermanPreferred = classifyLanguage(
    "English is required. German is a plus.",
  );
  assert.deepEqual(englishWithGermanPreferred.mandatory, ["English"]);
  assert.deepEqual(englishWithGermanPreferred.preferred, ["German"]);
  assert.equal(englishWithGermanPreferred.working_language, "English");

  const unspecified = classifyLanguage("We build reliable software.");
  assert.deepEqual(unspecified.mandatory, []);
  assert.deepEqual(unspecified.preferred, []);
  assert.deepEqual(unspecified.optional, []);
  assert.equal(unspecified.working_language, "Not specified");
  assert.equal(unspecified.requirements_specified, false);
});

test("a language mention alone is not a mandatory requirement", () => {
  const info = classifyLanguage(
    "We serve German customers from our Berlin office.",
  );

  assert.deepEqual(info.mandatory, []);
  assert.deepEqual(info.preferred, []);
  assert.deepEqual(info.optional, []);
  assert.equal(info.working_language, "Not specified");
});

test("language filters keep English roles when German is only preferred", () => {
  const info = classifyLanguage("English is required. German is a plus.");

  assert.equal(matchesLanguageFilter(info, "english"), true);
  assert.equal(matchesLanguageFilter(info, "german"), false);
  assert.equal(matchesLanguageFilter(info, "english_or_german"), true);
});

test("language filters handle fixture descriptions without production mocks", () => {
  const fixtures = [
    {
      id: "english-fixture",
      description: "English is required. German is not required.",
    },
    {
      id: "german-fixture",
      description: "Fluent German is required.",
    },
    {
      id: "unspecified-fixture",
      description: "We build reliable software.",
    },
  ];

  const englishIds = fixtures
    .filter((fixture) =>
      matchesLanguageFilter(
        classifyLanguage(fixture.description),
        "english",
      ),
    )
    .map((fixture) => fixture.id);
  const germanIds = fixtures
    .filter((fixture) =>
      matchesLanguageFilter(
        classifyLanguage(fixture.description),
        "german",
      ),
    )
    .map((fixture) => fixture.id);

  assert.deepEqual(englishIds.sort(), [
    "english-fixture",
    "unspecified-fixture",
  ]);
  assert.deepEqual(germanIds.sort(), [
    "german-fixture",
    "unspecified-fixture",
  ]);
});


test("global search params default to worldwide and active jobs", () => {
  const params = buildJobSearchParams();
  assert.equal(params.get("status"), "active");
  assert.equal(params.get("sort"), "posted");
  assert.equal(params.get("page"), "1");
  assert.equal(params.get("page_size"), "25");
  assert.equal(params.get("country_code"), null);
  assert.deepEqual(params.getAll("country_codes"), []);
});

test("global search params combine workplace, country, language and category filters", () => {
  const params = buildJobSearchParams({
    countryCodes: ["DE", "US"],
    languages: ["english", "german"],
    languageStatus: "preferred",
    workplaceTypes: ["remote", "hybrid"],
    remoteScope: "location_restricted",
    categories: ["software_development", "healthcare"],
    experienceLevel: "senior",
    hasSalary: true,
    visaSponsorship: true,
    relocationAssistance: true,
    postedAfter: "2026-01-01T00:00:00.000Z",
    page: 2,
    pageSize: 10,
  });

  assert.deepEqual(params.getAll("country_codes"), ["DE", "US"]);
  assert.deepEqual(params.getAll("languages"), ["english", "german"]);
  assert.equal(params.get("language_status"), "preferred");
  assert.deepEqual(params.getAll("workplace_types"), ["remote", "hybrid"]);
  assert.equal(params.get("remote_scope"), "location_restricted");
  assert.deepEqual(params.getAll("categories"), [
    "software_development",
    "healthcare",
  ]);
  assert.equal(params.get("experience_level"), "senior");
  assert.equal(params.get("has_salary"), "true");
  assert.equal(params.get("visa_sponsorship"), "true");
  assert.equal(params.get("relocation_assistance"), "true");
  assert.equal(params.get("posted_after"), "2026-01-01T00:00:00.000Z");
  assert.equal(params.get("page"), "2");
  assert.equal(params.get("page_size"), "10");
});
