// Load scenarios for the Ledger API (open model: requests arrive at a fixed rate,
// whether or not earlier ones have finished, so latency includes queueing).
//
// Environment: SCENARIO (uniform | hot | spike | limited), RATE (requests per second),
// DURATION (e.g. 60s), LOW_RATE and HIGH_RATE (spike), MAX_VUS, RUN_ID, BASE_URL.
// The data file comes from `uv run python bench/k6_prepare.py`.
// "limited" sends the uniform traffic at RATE to a server that has the rate limiter
// enabled; 429 is an expected answer there.
import http from "k6/http";
import execution from "k6/execution";
import { check } from "k6";
import { Counter } from "k6/metrics";

const data = JSON.parse(open("./data.json"));

const BASE_URL = __ENV.BASE_URL || "http://host.docker.internal:8000";
const SCENARIO = __ENV.SCENARIO || "uniform";
const RUN_ID = __ENV.RUN_ID || "run";
const RATE = Number(__ENV.RATE || 100);
const DURATION = __ENV.DURATION || "60s";
const LOW_RATE = Number(__ENV.LOW_RATE || 30);
const HIGH_RATE = Number(__ENV.HIGH_RATE || 250);
const MAX_VUS = Number(__ENV.MAX_VUS || 200);

if (!["uniform", "hot", "spike", "limited"].includes(SCENARIO)) {
  throw new Error(`unknown SCENARIO: ${SCENARIO}`);
}

if (SCENARIO === "limited") {
  http.setResponseCallback(http.expectedStatuses(201, 429));
}

const acceptedCount = new Counter("accepted_transfers");
const limitedCount = new Counter("rate_limited_responses");

function scenarioConfig() {
  if (SCENARIO === "spike") {
    return {
      executor: "ramping-arrival-rate",
      startRate: LOW_RATE,
      timeUnit: "1s",
      preAllocatedVUs: Math.min(50, MAX_VUS),
      maxVUs: MAX_VUS,
      stages: [
        { target: LOW_RATE, duration: "20s" },
        { target: HIGH_RATE, duration: "5s" },
        { target: HIGH_RATE, duration: "30s" },
        { target: LOW_RATE, duration: "5s" },
        { target: LOW_RATE, duration: "30s" },
      ],
      exec: "uniform",
    };
  }
  return {
    executor: "constant-arrival-rate",
    rate: RATE,
    timeUnit: "1s",
    duration: DURATION,
    preAllocatedVUs: Math.min(50, MAX_VUS),
    maxVUs: MAX_VUS,
    exec: SCENARIO,
  };
}

export const options = {
  scenarios: { [SCENARIO]: scenarioConfig() },
  // Targets to judge the run by; a failed threshold is a result, not a script error.
  thresholds: {
    http_req_failed: ["rate<0.01"],
    http_req_duration: ["p(95)<500", "p(99)<1000"],
    checks: ["rate>0.99"],
  },
  summaryTrendStats: ["avg", "min", "med", "p(90)", "p(95)", "p(99)", "max"],
};

function send(source, destination, key) {
  return http.post(
    `${BASE_URL}/v1/transfers`,
    JSON.stringify({ from_account_id: source, to_account_id: destination, amount: 1 }),
    {
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${data.api_key}`,
        "Idempotency-Key": key,
      },
      tags: { name: "POST /v1/transfers" },
    },
  );
}

function transfer(source, destination, key) {
  const response = send(source, destination, key);
  check(response, {
    "status is 201": (r) => r.status === 201,
    "not a replay": (r) => !("Idempotent-Replayed" in r.headers),
  });
}

// Every client moves money between its own two accounts: no contention between requests.
export function uniform() {
  const i = execution.scenario.iterationInTest;
  const pair = data.pairs[i % data.pairs.length];
  transfer(pair[0], pair[1], `${RUN_ID}-u-${i}`);
}

// Every request debits the same account: all of them queue on one row lock.
export function hot() {
  const i = execution.scenario.iterationInTest;
  transfer(data.hot.source, data.hot.targets[i % data.hot.targets.length], `${RUN_ID}-h-${i}`);
}

// Uniform traffic against a server with the rate limiter on.
export function limited() {
  const i = execution.scenario.iterationInTest;
  const pair = data.pairs[i % data.pairs.length];
  const response = send(pair[0], pair[1], `${RUN_ID}-l-${i}`);
  if (response.status === 201) acceptedCount.add(1);
  if (response.status === 429) limitedCount.add(1);
  check(response, {
    "201 or 429": (r) => r.status === 201 || r.status === 429,
    "429 has Retry-After": (r) => r.status !== 429 || "Retry-After" in r.headers,
    "not a replay": (r) => !("Idempotent-Replayed" in r.headers),
  });
}
