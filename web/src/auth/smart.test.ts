import { webcrypto } from "node:crypto";
import {
  authorize,
  base64Url,
  completeAuthorization,
  loadSession,
  pkceChallenge,
  saveSession,
  SessionTokens,
  SmartError,
  type SmartDeps,
  type SmartSession,
} from "./smart";

const ISS = "https://ehr.example/fhir";
const SETTINGS = { clientId: "som-web", scope: "launch openid fhirUser patient/Patient.rs", redirectUri: "https://app.example/" };
const SMART_CFG = {
  authorization_endpoint: "https://auth.example/authorize",
  token_endpoint: "https://auth.example/token",
  code_challenge_methods_supported: ["S256"],
};

function memStorage() {
  const m = new Map<string, string>();
  return { getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => void m.set(k, v), removeItem: (k: string) => void m.delete(k), m };
}

interface Call { url: string; init?: RequestInit | undefined }

function deps(responses: Record<string, () => Response>, now = 1_000_000) {
  const calls: Call[] = [];
  const storage = memStorage();
  const d: SmartDeps = {
    storage,
    crypto: webcrypto as unknown as Crypto,
    now: () => now,
    fetch: (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
      calls.push({ url, init });
      const r = responses[url];
      return Promise.resolve(r ? r() : new Response("nope", { status: 404 }));
    },
  };
  return { d, calls, storage };
}

const json = (b: unknown, status = 200) => () => new Response(JSON.stringify(b), { status, headers: { "Content-Type": "application/json" } });

describe("PKCE", () => {
  it("computes the RFC 7636 S256 challenge", async () => {
    // RFC 7636 appendix B test vector
    expect(await pkceChallenge(webcrypto as unknown as Crypto, "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk")).toBe(
      "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM",
    );
    expect(base64Url(new Uint8Array([251, 255]))).toBe("-_8");
  });
});

describe("EHR launch", () => {
  it("discovers, stores pending state and builds the authorize URL with PKCE and launch", async () => {
    const { d, storage } = deps({ [`${ISS}/.well-known/smart-configuration`]: json(SMART_CFG) });
    const url = new URL(await authorize(new URLSearchParams({ iss: ISS, launch: "L1", check: "c1", finding: "f1" }), SETTINGS, d));
    expect(url.origin + url.pathname).toBe(SMART_CFG.authorization_endpoint);
    const q = url.searchParams;
    expect(q.get("response_type")).toBe("code");
    expect(q.get("client_id")).toBe("som-web");
    expect(q.get("aud")).toBe(ISS);
    expect(q.get("launch")).toBe("L1");
    expect(q.get("code_challenge_method")).toBe("S256");
    expect(q.get("scope")).toBe(SETTINGS.scope);
    const state = q.get("state") ?? "";
    expect(state.length).toBeGreaterThanOrEqual(43);
    const pending = JSON.parse(storage.getItem(`som.smart.pending.${state}`) ?? "{}") as { verifier: string; returnTo: string };
    expect(await pkceChallenge(webcrypto as unknown as Crypto, pending.verifier)).toBe(q.get("code_challenge"));
    expect(pending.returnTo).toBe("check=c1&finding=f1"); // app params kept, SMART params dropped
  });

  it("standalone launch asks for a patient picker", async () => {
    const { d } = deps({ [`${ISS}/.well-known/smart-configuration`]: json(SMART_CFG) });
    const url = new URL(await authorize(new URLSearchParams(), { ...SETTINGS, standaloneIss: ISS }, d));
    expect(url.searchParams.get("scope")).toContain("launch/patient");
    expect(url.searchParams.has("launch")).toBe(false);
  });

  it.each([
    ["no iss", new URLSearchParams(), {}, /No FHIR server/],
    ["plain http", new URLSearchParams({ iss: "http://ehr.example/fhir" }), {}, /HTTPS/],
    ["no S256", new URLSearchParams({ iss: ISS }), { code_challenge_methods_supported: ["plain"] }, /S256/],
  ])("refuses: %s", async (_n, params, cfg, msg) => {
    const { d } = deps({ [`${ISS}/.well-known/smart-configuration`]: json({ ...SMART_CFG, ...cfg }) });
    await expect(authorize(params, SETTINGS, d)).rejects.toThrow(msg);
  });

  it("refuses when discovery fails", async () => {
    const { d } = deps({});
    await expect(authorize(new URLSearchParams({ iss: ISS }), SETTINGS, d)).rejects.toBeInstanceOf(SmartError);
  });
});

describe("redirect", () => {
  async function started() {
    const env = deps({
      [`${ISS}/.well-known/smart-configuration`]: json(SMART_CFG),
      [SMART_CFG.token_endpoint]: json({ access_token: "AT", token_type: "Bearer", expires_in: 600, refresh_token: "RT", scope: "s", patient: "p1" }),
    });
    const auth = new URL(await authorize(new URLSearchParams({ iss: ISS, launch: "L1" }), SETTINGS, env.d));
    return { ...env, state: auth.searchParams.get("state") ?? "" };
  }

  it("exchanges the code with the verifier and returns the launch context", async () => {
    const { d, calls, state, storage } = await started();
    const s = await completeAuthorization(new URL(`https://app.example/?code=C1&state=${state}`), d);
    expect(s).toMatchObject({ accessToken: "AT", refreshToken: "RT", patientId: "p1", iss: ISS, expiresAt: 1_000_000 + 600_000 });
    const body = new URLSearchParams(calls.at(-1)?.init?.body as string);
    expect(body.get("grant_type")).toBe("authorization_code");
    expect(body.get("code")).toBe("C1");
    expect(body.get("code_verifier")?.length).toBeGreaterThanOrEqual(43);
    expect(storage.m.size).toBe(0); // pending state is single-use
  });

  it("rejects an unknown or replayed state", async () => {
    const { d, state } = await started();
    await expect(completeAuthorization(new URL("https://app.example/?code=C1&state=forged"), d)).rejects.toThrow(/does not match/);
    await completeAuthorization(new URL(`https://app.example/?code=C1&state=${state}`), d);
    await expect(completeAuthorization(new URL(`https://app.example/?code=C1&state=${state}`), d)).rejects.toThrow(/does not match/);
  });

  it("rejects errors, missing params, stale launches and bad token responses", async () => {
    const { d, state } = await started();
    await expect(completeAuthorization(new URL("https://app.example/?error=access_denied"), d)).rejects.toThrow(/not completed/);
    await expect(completeAuthorization(new URL("https://app.example/?code=C1"), d)).rejects.toThrow(/incomplete/);
    const late = { ...d, now: () => 1_000_000 + 11 * 60_000 };
    await expect(completeAuthorization(new URL(`https://app.example/?code=C1&state=${state}`), late)).rejects.toThrow(/too long/);

    const bad = deps({
      [`${ISS}/.well-known/smart-configuration`]: json(SMART_CFG),
      [SMART_CFG.token_endpoint]: json({ access_token: "AT", token_type: "mac" }),
    });
    const st = new URL(await authorize(new URLSearchParams({ iss: ISS }), SETTINGS, bad.d)).searchParams.get("state") ?? "";
    await expect(completeAuthorization(new URL(`https://app.example/?code=C&state=${st}`), bad.d)).rejects.toThrow(/invalid token/);
  });
});

describe("SessionTokens", () => {
  const session: SmartSession = {
    iss: ISS, tokenEndpoint: SMART_CFG.token_endpoint, clientId: "som-web", accessToken: "AT", expiresAt: 1_000_000 + 30_000,
    refreshToken: "RT", scope: "s", patientId: "p1", returnTo: "",
  };

  it("refreshes near expiry once, keeps launch context and persists", async () => {
    const { d, calls, storage } = deps({ [SMART_CFG.token_endpoint]: json({ access_token: "AT2", token_type: "bearer", expires_in: 300 }) });
    const t = new SessionTokens(session, d);
    const [a, b] = await Promise.all([t.getAccessToken(), t.getAccessToken()]);
    expect([a, b]).toEqual(["AT2", "AT2"]);
    expect(calls).toHaveLength(1);
    expect(t.current).toMatchObject({ patientId: "p1", refreshToken: "RT" });
    expect(loadSession(storage)?.accessToken).toBe("AT2");
  });

  it("uses the current token when fresh, and fails clearly without a refresh token", async () => {
    const { d } = deps({});
    expect(await new SessionTokens({ ...session, expiresAt: 9_999_999 }, d).getAccessToken()).toBe("AT");
    await expect(new SessionTokens({ ...session, refreshToken: undefined }, d).getAccessToken()).rejects.toThrow(/expired/);
  });

  it("round-trips the session and ignores corrupt storage", () => {
    const s = memStorage();
    saveSession(session, s);
    expect(loadSession(s)).toEqual(session);
    s.setItem("som.smart.session", "{not json");
    expect(loadSession(s)).toBeNull();
  });
});
