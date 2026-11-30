import { http, HttpResponse } from "msw";
import { fixtures } from "../mocks/handlers";
import { server } from "../test/setup";
import { problem, tokens } from "../test/utils";
import { ApiError, call, createApi, problemFrom, type Explanation } from "./client";
import { SseParser, streamExplanations } from "./sse";

describe("SseParser", () => {
  it("assembles events split across chunks and CRLF", () => {
    const p = new SseParser();
    expect(p.push("event: explanation\r\ndata: {\"a\"")).toEqual([]);
    expect(p.push(":1}\r\n\r\n: comment\n\nevent: done\ndata: x\ndata: y\n\n")).toEqual([
      { event: "explanation", data: "{\"a\":1}" },
      { event: "done", data: "x\ny" },
    ]);
  });
});

describe("problem+json mapping", () => {
  it("keeps title, detail and problems", () => {
    const e = problemFrom(422, { title: "Bad", detail: "d", type: "t", problems: ["p1", 2] });
    expect(e).toMatchObject({ status: 422, title: "Bad", detail: "d", problems: ["p1"] });
    expect(e.unavailable).toBe(false);
    expect(problemFrom(503, "html").unavailable).toBe(true);
  });

  it("turns network failures into an 'unreachable' error, never data", async () => {
    server.use(http.get("/v1/me", () => HttpResponse.error()));
    const err = await call(createApi(tokens).GET("/v1/me")).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(0);
    expect((err as ApiError).unavailable).toBe(true);
  });

  it("sends the bearer token", async () => {
    let auth: string | null = null;
    server.use(http.get("/v1/me", ({ request }) => {
      auth = request.headers.get("Authorization");
      return problem(401, "Unauthorised");
    }));
    await expect(call(createApi(tokens).GET("/v1/me"))).rejects.toMatchObject({ status: 401, title: "Unauthorised" });
    expect(auth).toBe("Bearer test-token");
  });
});

describe("streamExplanations", () => {
  it("delivers each explanation and the done event", async () => {
    const got: Explanation[] = [];
    let done = false;
    await streamExplanations(fixtures.check.id, "en", tokens, { onExplanation: (e) => got.push(e), onDone: () => (done = true) }, new AbortController().signal);
    expect(got.length).toBe(fixtures.check.alerts.filter((a) => a.primary && a.tier !== "suppressed").length);
    expect(done).toBe(true);
  });

  it("rejects with the server's problem", async () => {
    server.use(http.get("/v1/checks/:id/explanations", () => problem(503, "Dependency unavailable", "Check results store unavailable.")));
    await expect(
      streamExplanations("x", "en", tokens, { onExplanation: () => undefined, onDone: () => undefined }, new AbortController().signal),
    ).rejects.toMatchObject({ status: 503, detail: "Check results store unavailable." });
  });

  it("is silent when aborted", async () => {
    const c = new AbortController();
    c.abort();
    await expect(streamExplanations("x", "en", tokens, { onExplanation: () => undefined, onDone: () => undefined }, c.signal)).resolves.toBeUndefined();
  });
});
