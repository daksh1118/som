/**
 * Typed client for the agent API (types generated from the backend OpenAPI document).
 *
 * Every error becomes an {@link ApiError} built from the RFC 9457 problem document, so the
 * UI can always say *what* failed. Callers must never treat an error as "no findings".
 */
import createClient, { type Client, type Middleware } from "openapi-fetch";
import type { components, paths } from "./schema";

export type Schemas = components["schemas"];
export type CheckResponse = Schemas["CheckResponse"];
export type CheckRequest = Schemas["CheckRequest"];
export type DraftOrder = Schemas["DraftOrder"];
export type Finding = Schemas["Finding"];
export type Alert = Schemas["Alert"];
export type CheckResult = Schemas["CheckResult"];
export type Severity = Schemas["Severity"];
export type Tier = Schemas["Tier"];
export type ActivityLabel = Schemas["ActivityLabel"];
export type MedicineView = Schemas["MedicineView"];
export type UIConfig = Schemas["UIConfig"];
export type Me = Schemas["Me"];
export type MedicationTimeline = Schemas["MedicationTimeline"];
export type ReleaseView = Schemas["ReleaseView"];
export type OverrideAnalytics = Schemas["OverrideAnalytics"];
export type ExtractionResult = Schemas["ExtractionResult"];
export type Candidate = Schemas["Candidate"];

/** One explanation event from the SSE stream (not in OpenAPI: it is a stream payload). */
export interface Explanation {
  finding_id: string;
  source: "llm" | "template";
  language: "en" | "hi" | "hinglish";
  summary: string;
  rationale: string;
  management: string;
  verifier_rejections: string[];
}

/** A failed API call, carrying the problem document's non-PHI fields. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly title: string,
    readonly detail: string | undefined,
    readonly type: string | undefined,
    readonly problems: readonly string[] = [],
  ) {
    super(detail ?? title);
    this.name = "ApiError";
  }

  /** The service (or something it depends on) could not answer: show "check unavailable". */
  get unavailable(): boolean {
    return this.status === 0 || this.status === 502 || this.status === 503 || this.status === 504;
  }
}

/** Supplies a current access token (refreshing it when needed). */
export interface TokenSource {
  getAccessToken(): Promise<string>;
}

export type ApiClient = Client<paths>;

export function createApi(tokens: TokenSource, baseUrl = window.location.origin): ApiClient {
  const client = createClient<paths>({ baseUrl });
  const auth: Middleware = {
    async onRequest({ request }) {
      request.headers.set("Authorization", `Bearer ${await tokens.getAccessToken()}`);
      return request;
    },
  };
  client.use(auth);
  return client;
}

function isRecord(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null;
}

/** Build an ApiError from a response body (problem+json when available). */
export function problemFrom(status: number, body: unknown): ApiError {
  if (isRecord(body) && typeof body.title === "string") {
    const problems = Array.isArray(body.problems) ? body.problems.filter((p): p is string => typeof p === "string") : [];
    return new ApiError(
      status,
      body.title,
      typeof body.detail === "string" ? body.detail : undefined,
      typeof body.type === "string" ? body.type : undefined,
      problems,
    );
  }
  return new ApiError(status, status >= 500 ? "Service error" : "Request failed", undefined, undefined);
}

interface FetchResult<T> {
  data?: T;
  error?: unknown;
  response: Response;
}

/** Await an openapi-fetch call: data, or a thrown {@link ApiError} (network failures → status 0). */
export async function call<T>(pending: Promise<FetchResult<T>>): Promise<T> {
  let result: FetchResult<T>;
  try {
    result = await pending;
  } catch (e) {
    if (e instanceof ApiError) throw e;
    throw new ApiError(0, "Service unreachable", "The medication-safety service could not be reached.", undefined);
  }
  if (!result.response.ok || result.data === undefined) {
    throw problemFrom(result.response.status, result.error);
  }
  return result.data;
}
