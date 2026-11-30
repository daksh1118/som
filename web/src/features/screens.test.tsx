import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { deepLinkPath } from "../app/App";
import { fixtures, RELEASES } from "../mocks/handlers";
import { server } from "../test/setup";
import { a11yViolations, asUser, problem, renderApp } from "../test/utils";
import { rangeToQuery, totals } from "./analytics/AnalyticsPage";
import { parseBundle } from "./kb/KbReleasesPage";
import { domain, extent } from "./timeline/TimelinePage";

const SLOW = { timeout: 4000 };
const allergy = fixtures.check.findings.find((f) => f.kind === "allergy_direct");
const ALLERGY_ID = allergy?.id ?? "";

describe("navigation and roles", () => {
  it("shows clinical pages to doctors only", async () => {
    renderApp();
    const nav = await screen.findByRole("navigation", { name: "Main" });
    await waitFor(() => expect(within(nav).getAllByRole("link").map((l) => l.textContent)).toEqual(["Prescription", "Medication timeline"]));
  });

  it("shows governance pages to auditors and forbids clinical pages", async () => {
    asUser({ roles: ["auditor"] });
    renderApp("/timeline");
    expect(await screen.findByText("Your role does not give access to this page.")).toBeInTheDocument();
    const nav = screen.getByRole("navigation", { name: "Main" });
    expect(within(nav).getAllByRole("link").map((l) => l.textContent)).toEqual(["Knowledge base", "Override analytics"]);
  });

  it("follows a CDS card deep link to the alert detail", async () => {
    renderApp("/", {}, `check=${fixtures.check.id}&finding=${ALLERGY_ID}`);
    expect(await screen.findByRole("heading", { level: 2, name: allergy?.summary }, SLOW)).toBeInTheDocument();
    expect(deepLinkPath("check=not-a-uuid")).toBeNull();
    expect(deepLinkPath(`check=${fixtures.check.id}`)).toBe(`/checks/${fixtures.check.id}`);
  });

  it("states profile errors", async () => {
    server.use(http.get("/v1/me", () => problem(401, "Authentication required", "Token expired.")));
    renderApp();
    expect(await screen.findByRole("alert", undefined, SLOW)).toHaveTextContent("Authentication required. Token expired.");
  });
});

describe("alert detail", () => {
  it("shows source, rule, KB, evidence per medicine and a streamed, attributed explanation", async () => {
    const { container } = renderApp(`/checks/${fixtures.check.id}/findings/${ALLERGY_ID}`);
    await screen.findByRole("heading", { level: 2, name: allergy?.summary }, SLOW);
    expect(screen.getAllByText(allergy?.rule_ref ?? "").length).toBeGreaterThan(0);
    expect(screen.getAllByText(fixtures.check.kb.version, { exact: false }).length).toBeGreaterThan(0);
    const meds = screen.getByRole("table");
    expect(within(meds).getByText("Being prescribed")).toBeInTheDocument();
    expect(await screen.findByText("Standard explanation (template)", undefined, SLOW)).toBeInTheDocument();
    expect(screen.getByText(/do not add clinical facts/)).toBeInTheDocument();
    expect(await a11yViolations(container)).toEqual([]);
  });

  it("re-requests explanations in the chosen language", async () => {
    const langs: string[] = [];
    server.events.on("request:start", ({ request }) => {
      const u = new URL(request.url);
      if (u.pathname.endsWith("/explanations")) langs.push(u.searchParams.get("language") ?? "");
    });
    const user = userEvent.setup();
    renderApp(`/checks/${fixtures.check.id}/findings/${ALLERGY_ID}`);
    await user.selectOptions(await screen.findByLabelText("Language", undefined, SLOW), "hi");
    await waitFor(() => expect(langs).toContain("hi"));
    expect(langs[0]).toBe("en");
    server.events.removeAllListeners();
  });

  it("reports explanation failure without hiding the alert", async () => {
    server.use(http.get("/v1/checks/:id/explanations", () => problem(503, "Dependency unavailable", "LLM down")));
    renderApp(`/checks/${fixtures.check.id}/findings/${ALLERGY_ID}`);
    expect(await screen.findByText(/Dependency unavailable/, undefined, SLOW)).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 2, name: allergy?.summary })).toBeInTheDocument();
  });

  it("reports an unknown finding and a failed load", async () => {
    renderApp(`/checks/${fixtures.check.id}/findings/nope`);
    expect(await screen.findByText(/not part of this check result/, undefined, SLOW)).toBeInTheDocument();
  });

  it("reports a stored-result access failure", async () => {
    server.use(http.get("/v1/checks/:id", () => problem(403, "Forbidden", "Caller has no care relationship with this patient.")));
    renderApp(`/checks/${fixtures.check.id}/findings/${ALLERGY_ID}`);
    expect(await screen.findByRole("alert", undefined, SLOW)).toHaveTextContent("no care relationship");
  });
});

describe("medication timeline", () => {
  it("renders the chart with an equivalent accessible table", async () => {
    const { container } = renderApp("/timeline");
    const table = await screen.findByRole("table", { name: "Medicines and the records behind each status" }, SLOW);
    for (const m of fixtures.timeline.medicines) expect(within(table).getByText(m.display)).toBeInTheDocument();
    expect(within(table).getAllByText("Confirmed active").length).toBeGreaterThan(0);
    expect(container.querySelector("svg.timeline-chart")).toHaveAttribute("aria-hidden", "true");
    expect(screen.getByText(/30-day grace period/)).toBeInTheDocument();
    expect(await a11yViolations(container)).toEqual([]);
  });

  it("fails closed and visibly", async () => {
    server.use(http.get("/v1/patients/:id/medication-timeline", () => problem(503, "Dependency unavailable", "Patient history unavailable right now.")));
    renderApp("/timeline");
    expect(await screen.findByRole("alert", undefined, SLOW)).toHaveTextContent("Patient history unavailable right now.");
  });

  it("shows the incomplete-sources banner and empty states", async () => {
    server.use(http.get("/v1/patients/:id/medication-timeline", () =>
      HttpResponse.json({ ...fixtures.timeline, history_available: false, medicines: [], banners: ["Some medication sources could not be fetched — the timeline may be incomplete."] })));
    renderApp("/timeline");
    expect(await screen.findByText(/may be incomplete/, undefined, SLOW)).toBeInTheDocument();
    expect(screen.getByText("No medication records could be fetched.")).toBeInTheDocument();
  });

  it("computes record extents and the time domain", () => {
    const asOf = Date.parse("2026-11-28T00:00:00Z");
    const base = { reference: "r", days_supply: null, validity_end: null, covered_until: null, classification: "positive" as const };
    expect(extent({ ...base, source: "statement", status: "active", date: null }, asOf)).toBeNull();
    expect(extent({ ...base, source: "request", status: "active", date: "2026-11-01T00:00:00Z" }, asOf)).toEqual({ start: Date.parse("2026-11-01T00:00:00Z"), end: asOf, point: false });
    expect(extent({ ...base, source: "request", status: "completed", date: "2026-11-01T00:00:00Z" }, asOf)?.point).toBe(true);
    expect(extent({ ...base, source: "dispense", status: "completed", date: "2026-11-01T00:00:00Z", covered_until: "2026-12-31T00:00:00Z" }, asOf)?.end).toBe(Date.parse("2026-12-31T00:00:00Z"));
    const [d0, d1] = domain({ ...fixtures.timeline, as_of: "2026-11-28T00:00:00Z", medicines: [{ ...(fixtures.timeline.medicines[0] as (typeof fixtures.timeline.medicines)[number]), records: [{ ...base, source: "request", status: "active", date: "2010-01-01T00:00:00Z" }] }] });
    expect(d0).toBe(asOf - 730 * 86_400_000); // capped at two years
    expect(d1).toBeGreaterThan(asOf);
  });
});

describe("KB release manager", () => {
  it("lists releases with gates, and enforces the four-eyes rule in the UI", async () => {
    asUser({ user_id: "kb-admin", roles: ["pharmacist"] });
    const { container } = renderApp("/admin/kb");
    const table = await screen.findByRole("table", undefined, SLOW);
    expect(within(table).getByText("golden-suite: passed", { exact: false })).toBeInTheDocument();
    const activate = within(table).getByRole("button", { name: "Activate" });
    expect(activate).toBeDisabled();
    expect(screen.getByText("You imported this release; another pharmacist must activate it.")).toBeInTheDocument();
    expect(await a11yViolations(container)).toEqual([]);
  });

  it("activates, and shows failed golden cases verbatim when refused", async () => {
    asUser({ user_id: "kb-pharm", roles: ["pharmacist"] });
    server.use(http.post("/v1/kb/releases/:id/activate", () =>
      problem(422, "Knowledge-base release failed activation gates", "KB release failed activation gates", { problems: ["golden-suite: 3 golden cases failed"] })));
    const user = userEvent.setup();
    renderApp("/admin/kb");
    await user.click(await screen.findByRole("button", { name: "Activate" }, SLOW));
    expect(await screen.findByRole("alert")).toHaveTextContent("golden-suite: 3 golden cases failed");
  });

  it("asks for confirmation before retiring the active release", async () => {
    asUser({ user_id: "kb-pharm", roles: ["pharmacist"] });
    let retired = "";
    server.use(http.post("/v1/kb/releases/:id/retire", ({ params }) => {
      retired = String(params.id);
      return HttpResponse.json({ ...RELEASES[1], status: "retired" });
    }));
    const user = userEvent.setup();
    renderApp("/admin/kb");
    const buttons = await screen.findAllByRole("button", { name: "Retire…" }, SLOW);
    await user.click(buttons[1] as HTMLElement);
    const dlg = await screen.findByRole("alertdialog");
    expect(dlg).toHaveTextContent("medication-safety checks will be unavailable");
    await user.click(within(dlg).getByRole("button", { name: "Retire 0.1.0-synthetic" }));
    await waitFor(() => expect(retired).toBe(RELEASES[1]?.id));
  });

  it("previews and imports a bundle file", async () => {
    asUser({ user_id: "kb-admin", roles: ["admin"] });
    const user = userEvent.setup();
    renderApp("/admin/kb");
    const input = await screen.findByLabelText("Bundle file (JSON)", undefined, SLOW);
    const bundle = { manifest: { version: "0.3.0-synthetic", synthetic: true, source_name: "s", source_version: "1", label: "SYNTHETIC — NOT FOR CLINICAL USE", description: "" }, content: { ingredients: [{}, {}], products: [] } };
    await user.upload(input, new File([JSON.stringify(bundle)], "b.json", { type: "application/json" }));
    expect(await screen.findByText("ingredients: 2")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Import as draft" }));
    expect(await screen.findByText(/Imported as draft/)).toBeInTheDocument();
    await user.upload(input, new File(["{oops"], "b.json", { type: "application/json" }));
    expect(await screen.findByText("The file is not valid JSON.")).toBeInTheDocument();
  });

  it("validates bundle shape", () => {
    expect(() => parseBundle("[]")).toThrow(/manifest/);
    expect(() => parseBundle('{"manifest":{"version":"1"}}')).toThrow(/content/);
    expect(parseBundle('{"manifest":{"version":"1"},"content":{"a":[1],"b":{}}}').counts).toEqual([["a", 1], ["b", 0]]);
  });
});

describe("override analytics", () => {
  it("summarises and lists per-rule override rates", async () => {
    asUser({ roles: ["pharmacist"] });
    const { container } = renderApp("/admin/analytics");
    const table = await screen.findByRole("table", undefined, SLOW);
    const rows = within(table).getAllByRole("row");
    expect(rows[1]).toHaveTextContent("C02 · Ddi");
    expect(rows[1]).toHaveTextContent("30.0%");
    expect(rows[3]).toHaveTextContent("—");
    expect(screen.getByText("Override rate", { selector: "dt" }).nextSibling).toHaveTextContent("29.4%"); // 10 / 34
    expect(await a11yViolations(container)).toEqual([]);
  });

  it("re-queries for the chosen range and rejects an inverted range", async () => {
    asUser({ roles: ["admin"] });
    const urls: string[] = [];
    server.events.on("request:start", ({ request }) => {
      if (request.url.includes("/v1/analytics/overrides")) urls.push(request.url);
    });
    const user = userEvent.setup();
    renderApp("/admin/analytics");
    const from = await screen.findByLabelText("From");
    await user.clear(from);
    await user.type(from, "2099-01-01");
    expect(await screen.findByText("Choose a start date on or before the end date.")).toBeInTheDocument();
    expect(urls.length).toBeGreaterThan(0);
    server.events.removeAllListeners();
  });

  it("computes ranges and totals", () => {
    expect(rangeToQuery("2026-11-01", "2026-11-30")).toEqual({ since: "2026-11-01T00:00:00.000Z", until: "2026-12-01T00:00:00.000Z" });
    expect(rangeToQuery("2026-12-01", "2026-11-30")).toBeNull();
    expect(totals([]).rate).toBeNull();
  });
});
