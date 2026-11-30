/**
 * SMART App Launch v2 (EHR launch and standalone launch), confidential-free public client:
 * discovery via `.well-known/smart-configuration`, authorization code + PKCE (S256 only),
 * a random `state` checked on return, and token refresh.
 *
 * Implemented directly on WebCrypto (no SMART client library) to keep the dependency
 * surface small; see ADR-0014. All I/O is injected so the flow is unit-tested.
 */

export interface SmartSettings {
  clientId: string;
  scope: string;
  redirectUri: string;
  /** FHIR base for standalone launch (used when the EHR does not pass `iss`). */
  standaloneIss?: string | undefined;
}

export interface SmartSession {
  iss: string;
  tokenEndpoint: string;
  clientId: string;
  accessToken: string;
  /** Epoch milliseconds. */
  expiresAt: number;
  refreshToken?: string | undefined;
  scope: string;
  patientId?: string | undefined;
  encounterId?: string | undefined;
  /** Query string to restore after launch (e.g. `check=…&finding=…` from a CDS card link). */
  returnTo: string;
}

interface Pending {
  iss: string;
  tokenEndpoint: string;
  clientId: string;
  redirectUri: string;
  verifier: string;
  returnTo: string;
  createdAt: number;
}

export interface SmartDeps {
  fetch: typeof fetch;
  storage: Pick<Storage, "getItem" | "setItem" | "removeItem">;
  crypto: Crypto;
  now(): number;
}

export class SmartError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "SmartError";
  }
}

const PENDING_PREFIX = "som.smart.pending.";
const SESSION_KEY = "som.smart.session";
const PENDING_TTL_MS = 10 * 60 * 1000;
/** Launch parameters that belong to SMART itself, never forwarded to the app. */
const LAUNCH_PARAMS = new Set(["iss", "launch", "code", "state", "error", "error_description"]);

export function base64Url(bytes: Uint8Array): string {
  let s = "";
  for (const b of bytes) s += String.fromCharCode(b);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function randomToken(crypto: Crypto, n = 32): string {
  return base64Url(crypto.getRandomValues(new Uint8Array(n)));
}

export async function pkceChallenge(crypto: Crypto, verifier: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  return base64Url(new Uint8Array(digest));
}

interface SmartConfiguration {
  authorization_endpoint: string;
  token_endpoint: string;
  code_challenge_methods_supported?: string[];
  capabilities?: string[];
}

async function discover(iss: string, deps: SmartDeps): Promise<SmartConfiguration> {
  const url = `${iss.replace(/\/+$/, "")}/.well-known/smart-configuration`;
  const res = await deps.fetch(url, { headers: { Accept: "application/json" } });
  if (!res.ok) throw new SmartError("The EHR's SMART configuration could not be loaded.");
  const cfg = (await res.json()) as Partial<SmartConfiguration>;
  if (typeof cfg.authorization_endpoint !== "string" || typeof cfg.token_endpoint !== "string") {
    throw new SmartError("The EHR's SMART configuration is incomplete.");
  }
  if (!cfg.code_challenge_methods_supported?.includes("S256")) {
    throw new SmartError("The EHR does not support PKCE S256; launch refused.");
  }
  return cfg as SmartConfiguration;
}

function appParams(params: URLSearchParams): string {
  const keep = new URLSearchParams();
  for (const [k, v] of params) if (!LAUNCH_PARAMS.has(k)) keep.append(k, v);
  return keep.toString();
}

/**
 * Start a launch: returns the authorization URL to navigate to.
 * EHR launch passes `iss` + `launch`; standalone launch uses `settings.standaloneIss`.
 */
export async function authorize(params: URLSearchParams, settings: SmartSettings, deps: SmartDeps): Promise<string> {
  const iss = params.get("iss") ?? settings.standaloneIss;
  if (!iss) throw new SmartError("No FHIR server (iss) was provided. Launch this app from the EHR.");
  if (!/^https:\/\//.test(iss) && !/^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?\//.test(iss)) {
    throw new SmartError("The FHIR server address must use HTTPS.");
  }
  const cfg = await discover(iss, deps);
  const launch = params.get("launch");
  const state = randomToken(deps.crypto);
  const verifier = randomToken(deps.crypto, 48);
  const pending: Pending = {
    iss,
    tokenEndpoint: cfg.token_endpoint,
    clientId: settings.clientId,
    redirectUri: settings.redirectUri,
    verifier,
    returnTo: appParams(params),
    createdAt: deps.now(),
  };
  deps.storage.setItem(PENDING_PREFIX + state, JSON.stringify(pending));
  const scope = launch ? settings.scope : settings.scope.replace(/\blaunch\b/, "launch/patient");
  const q = new URLSearchParams({
    response_type: "code",
    client_id: settings.clientId,
    redirect_uri: settings.redirectUri,
    scope,
    state,
    aud: iss,
    code_challenge: await pkceChallenge(deps.crypto, verifier),
    code_challenge_method: "S256",
  });
  if (launch) q.set("launch", launch);
  return `${cfg.authorization_endpoint}?${q.toString()}`;
}

interface TokenResponse {
  access_token?: unknown;
  token_type?: unknown;
  expires_in?: unknown;
  refresh_token?: unknown;
  scope?: unknown;
  patient?: unknown;
  encounter?: unknown;
}

async function postToken(endpoint: string, form: URLSearchParams, deps: SmartDeps): Promise<TokenResponse> {
  const res = await deps.fetch(endpoint, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded", Accept: "application/json" },
    body: form.toString(),
  });
  if (!res.ok) throw new SmartError("The EHR refused the sign-in. Relaunch the app from the EHR.");
  const body = (await res.json()) as TokenResponse;
  if (typeof body.access_token !== "string" || String(body.token_type).toLowerCase() !== "bearer") {
    throw new SmartError("The EHR returned an invalid token response.");
  }
  return body;
}

function str(v: unknown): string | undefined {
  return typeof v === "string" && v.length > 0 ? v : undefined;
}

/** Finish a launch on the redirect URI: verify `state`, exchange the code, return the session. */
export async function completeAuthorization(url: URL, deps: SmartDeps): Promise<SmartSession> {
  const error = url.searchParams.get("error");
  if (error) throw new SmartError("Sign-in was not completed in the EHR.");
  const code = url.searchParams.get("code");
  const state = url.searchParams.get("state");
  if (!code || !state) throw new SmartError("The sign-in response is incomplete.");
  const raw = deps.storage.getItem(PENDING_PREFIX + state);
  deps.storage.removeItem(PENDING_PREFIX + state); // single use
  if (!raw) throw new SmartError("The sign-in response does not match a launch from this browser tab.");
  const pending = JSON.parse(raw) as Pending;
  if (deps.now() - pending.createdAt > PENDING_TTL_MS) throw new SmartError("The sign-in took too long. Relaunch the app.");
  const tok = await postToken(
    pending.tokenEndpoint,
    new URLSearchParams({
      grant_type: "authorization_code",
      code,
      redirect_uri: pending.redirectUri,
      client_id: pending.clientId,
      code_verifier: pending.verifier,
    }),
    deps,
  );
  return {
    iss: pending.iss,
    tokenEndpoint: pending.tokenEndpoint,
    clientId: pending.clientId,
    accessToken: tok.access_token as string,
    expiresAt: deps.now() + (typeof tok.expires_in === "number" ? tok.expires_in : 300) * 1000,
    refreshToken: str(tok.refresh_token),
    scope: str(tok.scope) ?? "",
    patientId: str(tok.patient),
    encounterId: str(tok.encounter),
    returnTo: pending.returnTo,
  };
}

/** Refresh the access token; the launch context (patient, encounter) is kept. */
export async function refresh(session: SmartSession, deps: SmartDeps): Promise<SmartSession> {
  if (!session.refreshToken) throw new SmartError("Your session has expired. Relaunch the app from the EHR.");
  const tok = await postToken(
    session.tokenEndpoint,
    new URLSearchParams({ grant_type: "refresh_token", refresh_token: session.refreshToken, client_id: session.clientId }),
    deps,
  );
  return {
    ...session,
    accessToken: tok.access_token as string,
    expiresAt: deps.now() + (typeof tok.expires_in === "number" ? tok.expires_in : 300) * 1000,
    refreshToken: str(tok.refresh_token) ?? session.refreshToken,
  };
}

/** Session persistence is tab-scoped (sessionStorage): closed with the tab, never shared. */
export function saveSession(session: SmartSession, storage: SmartDeps["storage"]): void {
  storage.setItem(SESSION_KEY, JSON.stringify(session));
}

export function loadSession(storage: SmartDeps["storage"]): SmartSession | null {
  const raw = storage.getItem(SESSION_KEY);
  if (!raw) return null;
  try {
    const s = JSON.parse(raw) as SmartSession;
    return typeof s.accessToken === "string" && typeof s.tokenEndpoint === "string" ? s : null;
  } catch {
    return null;
  }
}

export function clearSession(storage: SmartDeps["storage"]): void {
  storage.removeItem(SESSION_KEY);
}

const REFRESH_MARGIN_MS = 60_000;

/** Token source over a SMART session: refreshes shortly before expiry, persists the new tokens. */
export class SessionTokens {
  private inflight: Promise<SmartSession> | null = null;

  constructor(
    private session: SmartSession,
    private readonly deps: SmartDeps,
  ) {}

  get current(): SmartSession {
    return this.session;
  }

  async getAccessToken(): Promise<string> {
    if (this.deps.now() < this.session.expiresAt - REFRESH_MARGIN_MS) return this.session.accessToken;
    this.inflight ??= refresh(this.session, this.deps).finally(() => {
      this.inflight = null;
    });
    this.session = await this.inflight;
    saveSession(this.session, this.deps.storage);
    return this.session.accessToken;
  }
}

export function browserDeps(): SmartDeps {
  return { fetch: window.fetch.bind(window), storage: window.sessionStorage, crypto: window.crypto, now: () => Date.now() };
}
