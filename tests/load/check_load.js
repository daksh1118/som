// k6 load test for the synchronous check (specification §PERFORMANCE AND SCALE TARGETS):
//   POST /v1/checks  p95 ≤ 300 ms, p99 ≤ 600 ms at 200 req/s per pod (LLM excluded).
//
// Open model (constant arrival rate): requests keep arriving at RATE/s even when the service
// slows down, so latency under overload is measured honestly (no coordinated omission).
//
// Environment:
//   BASE_URL   agent API (one pod, or the service in front of PODS pods)
//   TOKENS     path to a JSON array of bearer tokens (minted by tests/load/run_local.py or CI)
//   PATIENTS   number of synthetic patients served by the FHIR fake (ids p0..pN-1)
//   RATE       requests per second (default 200)   DURATION  (default 2m)   PODS (default 1)
//   SUMMARY    where to write the JSON summary (default reports/load/k6-summary.json)
import http from 'k6/http';
import { check } from 'k6';
import { Trend, Rate } from 'k6/metrics';

const BASE_URL = __ENV.BASE_URL || 'http://127.0.0.1:8000';
const TOKENS = JSON.parse(open(__ENV.TOKENS || 'tokens.json'));
const PATIENTS = parseInt(__ENV.PATIENTS || '500', 10);
const PODS = parseInt(__ENV.PODS || '1', 10);
const RATE = parseInt(__ENV.RATE || String(200 * PODS), 10);
const DURATION = __ENV.DURATION || '2m';
const PANELS = JSON.parse(open(__ENV.PANELS || 'panels.json'));

const checkDuration = new Trend('som_check_duration', true);
const incompleteClaimedSafe = new Rate('som_incomplete_claimed_safe');

export const options = {
  discardResponseBodies: false,
  scenarios: {
    checks: {
      executor: 'constant-arrival-rate',
      rate: RATE,
      timeUnit: '1s',
      duration: DURATION,
      preAllocatedVUs: Math.max(50, RATE),
      maxVUs: RATE * 4,
    },
  },
  thresholds: {
    // Targets from the specification; the run fails if either is missed.
    'http_req_duration{endpoint:check}': ['p(95)<300', 'p(99)<600'],
    http_req_failed: ['rate<0.001'],
    // Safety invariant under load: never "no problems" for an incomplete check.
    som_incomplete_claimed_safe: ['rate==0'],
    checks: ['rate>0.999'],
  },
  summaryTrendStats: ['min', 'med', 'avg', 'p(90)', 'p(95)', 'p(99)', 'max'],
};

export default function () {
  const n = __ITER;
  const body = JSON.stringify({
    patient_ref: `Patient/p${n % PATIENTS}`,
    draft_orders: PANELS[n % PANELS.length],
    options: {},
  });
  const res = http.post(`${BASE_URL}/v1/checks`, body, {
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${TOKENS[n % TOKENS.length]}`,
      'Idempotency-Key': `k6-${__VU}-${n}-${Date.now()}`,
    },
    tags: { endpoint: 'check' },
  });
  checkDuration.add(res.timings.duration);
  let parsed = null;
  try {
    parsed = res.json();
  } catch (_) {
    parsed = null;
  }
  const incomplete = parsed && parsed.status !== 'complete';
  incompleteClaimedSafe.add(Boolean(incomplete && parsed.may_state_no_problems));
  check(res, {
    'status 200': (r) => r.status === 200,
    'all 14 checks reported': () => parsed !== null && parsed.checks.length === 14,
  });
}

export function handleSummary(data) {
  const out = __ENV.SUMMARY || 'reports/load/k6-summary.json';
  return { [out]: JSON.stringify(data, null, 2), stdout: '\n' };
}
