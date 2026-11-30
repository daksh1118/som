import { render } from "@testing-library/react";
import axe from "axe-core";
import { http, HttpResponse } from "msw";
import { createApi, type TokenSource } from "../api/client";
import { App, createQueryClient } from "../app/App";
import type { AppContextValue } from "../app/context";
import type { Schemas } from "../api/client";
import { ME_DOCTOR } from "../mocks/handlers";
import { server } from "./setup";

export const tokens: TokenSource = { getAccessToken: () => Promise.resolve("test-token") };

export function testCtx(over: Partial<AppContextValue> = {}): AppContextValue {
  return { api: createApi(tokens), tokens, patientId: "p1", demo: false, nonce: "n", ...over };
}

export function asUser(me: Partial<Schemas["Me"]>) {
  server.use(http.get("/v1/me", () => HttpResponse.json({ ...ME_DOCTOR, ...me })));
}

export function renderApp(path = "/", ctx: Partial<AppContextValue> = {}, returnTo = "") {
  return render(<App ctx={testCtx(ctx)} initialPath={path} returnTo={returnTo} queryClient={createQueryClient()} />);
}

/** axe-core over the rendered DOM. Colour contrast needs layout (not in jsdom): token pairs are checked separately. */
export async function a11yViolations(container: Element): Promise<string[]> {
  const res = await axe.run(container, { rules: { "color-contrast": { enabled: false } } });
  return res.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`);
}

export function problem(status: number, title: string, detail?: string, extra: Record<string, unknown> = {}) {
  return HttpResponse.json({ type: "https://som.health/problems/x", title, status, detail, ...extra }, {
    status,
    headers: { "Content-Type": "application/problem+json" },
  });
}
