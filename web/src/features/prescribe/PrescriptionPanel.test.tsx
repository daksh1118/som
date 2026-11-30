import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import type { CheckRequest } from "../../api/client";
import { findingRowId } from "../../lib/format";
import { fixtures } from "../../mocks/handlers";
import { server } from "../../test/setup";
import { a11yViolations, problem, renderApp } from "../../test/utils";

const SLOW = { timeout: 4000 };

function captureChecks(): CheckRequest[] {
  const seen: CheckRequest[] = [];
  server.events.on("request:start", ({ request }) => {
    if (request.method === "POST" && new URL(request.url).pathname === "/v1/checks") {
      void request.clone().json().then((b) => seen.push(b as CheckRequest));
    }
  });
  return seen;
}

afterEach(() => server.events.removeAllListeners());

describe("prescription panel", () => {
  it("runs a check on open and shows tiered alerts, the incompleteness warning and the check list", async () => {
    const { container } = renderApp();
    const headline = await screen.findByTestId("headline", undefined, SLOW);
    expect(headline).toHaveTextContent("6 potential problems for review (2 high priority)");
    expect(headline).toHaveTextContent("Check incomplete: 13 of 14 checks were not fully performed");
    expect(screen.getByText(/SYNTHETIC KNOWLEDGE BASE — NOT FOR CLINICAL USE\./)).toBeInTheDocument();
    const high = screen.getByRole("region", { name: "High priority (2)" });
    expect(within(high).getAllByRole("article")).toHaveLength(2);
    expect(within(high).getAllByRole("article")[0]).toHaveTextContent("Contraindicated");
    expect(screen.getByRole("region", { name: "For review (4)" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Information (1)" })).toBeInTheDocument();
    expect(screen.getByText(/Checks run:/)).toHaveTextContent("1 performed · 13 partly performed · 0 not performed");
    expect(await a11yViolations(container)).toEqual([]);
  });

  it("asks the clinician to choose an ambiguous medicine and sends the choice as a code", async () => {
    const seen = captureChecks();
    const user = userEvent.setup();
    renderApp();
    await screen.findByTestId("headline", undefined, SLOW);
    await user.type(await screen.findByLabelText("Medicine"), "synprazol");
    const choose = await screen.findByRole("group", { name: /Which medicine did you mean/ }, SLOW);
    await user.click(within(choose).getByRole("button", { name: "Synprazole 20" }));
    await waitFor(() => expect(seen.at(-1)?.draft_orders[0]).toMatchObject({ text: "synprazol", code: "prd.synprazole-20" }), SLOW);
    expect(await screen.findByText(/Recognised \(your selection\)/, undefined, SLOW)).toBeInTheDocument();
  });

  it("says plainly when a medicine is not recognised", async () => {
    const user = userEvent.setup();
    renderApp();
    await user.type(await screen.findByLabelText("Medicine"), "unknownium");
    expect(await screen.findByText(/Not recognised in the knowledge base — this medicine is not checked/, undefined, SLOW)).toBeInTheDocument();
  });

  it("does not send a row with an invalid dose, and shows why", async () => {
    const seen = captureChecks();
    const user = userEvent.setup();
    renderApp();
    await user.type(await screen.findByLabelText("Medicine"), "Synfarin 5");
    await user.type(screen.getByLabelText("Dose"), "1/2");
    expect(screen.getByText("Enter the dose as a number, e.g. 1 or 0.5.")).toBeInTheDocument();
    expect(screen.getByLabelText("Dose")).toHaveAttribute("aria-invalid", "true");
    await new Promise((r) => setTimeout(r, 900));
    expect(seen.every((b) => b.draft_orders.length === 0)).toBe(true);
  });

  it("shows 'check unavailable' (never 'no problems') when the service fails, without blocking", async () => {
    server.use(http.post("/v1/checks", () => problem(503, "Medication safety check unavailable", "The knowledge base is not loaded.")));
    renderApp();
    const alert = await screen.findByRole("alert", undefined, SLOW);
    expect(alert).toHaveTextContent("Medication safety check unavailable. No check was performed for the current orders.");
    expect(alert).toHaveTextContent("Prescribing is not blocked");
    expect(screen.queryByTestId("headline")).not.toBeInTheDocument();
    expect(screen.queryByText(/no potential medication problems/i)).not.toBeInTheDocument();
  });

  it("shows the drafts-only banner when patient history is unavailable", async () => {
    server.use(http.post("/v1/checks", () => HttpResponse.json(fixtures.degraded)));
    renderApp();
    expect(await screen.findByText("Patient history unavailable — only the draft orders were checked.", undefined, SLOW)).toBeInTheDocument();
    expect(screen.getByTestId("headline")).not.toHaveTextContent(/no potential medication problems/i);
  });

  it("disables actions for an unrecorded result", async () => {
    server.use(http.post("/v1/checks", () => HttpResponse.json({ ...fixtures.check, persisted: false })));
    renderApp();
    await screen.findByTestId("headline", undefined, SLOW);
    expect(screen.getAllByRole("button", { name: "Accept" })[0]).toBeDisabled();
    expect(screen.getAllByText("This result was not recorded, so actions cannot be saved.").length).toBeGreaterThan(0);
    expect(screen.getByText(/not recorded/, { selector: "strong" })).toBeInTheDocument();
  });

  it("records an override with a coded reason, requiring a comment for 'other'", async () => {
    const posted: { url: string; key: string | null; body: unknown }[] = [];
    server.use(http.post("/v1/findings/:id/actions", async ({ request, params }) => {
      posted.push({ url: String(params.id), key: request.headers.get("Idempotency-Key"), body: await request.json() });
      return HttpResponse.json({ action_id: "a1", finding_id: String(params.id), action: "override" });
    }));
    const user = userEvent.setup();
    const { baseElement } = renderApp();
    await screen.findByTestId("headline", undefined, SLOW);
    const high = screen.getByRole("region", { name: "High priority (2)" });
    const card = within(high).getAllByRole("article")[0] as HTMLElement;
    await user.click(within(card).getByRole("button", { name: "Override…" }));
    const dialog = await screen.findByRole("dialog");
    expect(await a11yViolations(baseElement)).toEqual([]);
    await user.click(within(dialog).getByRole("button", { name: "Record override" }));
    expect(within(dialog).getByRole("alert")).toHaveTextContent("Choose a reason for the override.");
    await user.click(within(dialog).getByRole("radio", { name: "Other (comment required)" }));
    await user.click(within(dialog).getByRole("button", { name: "Record override" }));
    expect(within(dialog).getByRole("alert")).toHaveTextContent("A comment is required for this reason.");
    expect(posted).toHaveLength(0);
    await user.type(within(dialog).getByRole("textbox"), "  discussed with cardiology  ");
    await user.click(within(dialog).getByRole("button", { name: "Record override" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    const allergy = fixtures.check.findings.find((f) => f.kind === "allergy_direct");
    expect(posted).toEqual([{
      url: findingRowId(fixtures.check.id, allergy?.id ?? ""),
      key: expect.stringMatching(/^[0-9a-f-]{36}$/) as unknown,
      body: { action: "override", override_reason_code: "other", comment: "discussed with cardiology" },
    }]);
    expect(within(card).getByRole("status")).toHaveTextContent("Overridden: Other (comment required).");
  });

  it("records accept and modify-order intents (the order itself is never changed)", async () => {
    const actions: string[] = [];
    server.use(http.post("/v1/findings/:id/actions", async ({ request, params }) => {
      const b = (await request.json()) as { action: string };
      actions.push(b.action);
      return HttpResponse.json({ action_id: "a1", finding_id: String(params.id), action: b.action });
    }));
    const user = userEvent.setup();
    renderApp();
    await screen.findByTestId("headline", undefined, SLOW);
    const cards = within(screen.getByRole("region", { name: "High priority (2)" })).getAllByRole("article");
    await user.click(within(cards[0] as HTMLElement).getByRole("button", { name: "Modify order" }));
    expect(await within(cards[0] as HTMLElement).findByRole("status")).toHaveTextContent("Marked for order change.");
    await user.click(within(cards[1] as HTMLElement).getByRole("button", { name: "Accept" }));
    expect(await within(cards[1] as HTMLElement).findByRole("status")).toHaveTextContent("Accepted.");
    expect(actions).toEqual(["modify", "accept"]);
  });

  it("adds orders read from free text only after explicit confirmation", async () => {
    const seen = captureChecks();
    const user = userEvent.setup();
    renderApp();
    await user.type(await screen.findByLabelText("Paste or dictate orders"), "tab synthamol 500 1-1-1 x5d");
    await user.click(screen.getByRole("button", { name: "Read orders from text" }));
    const region = await screen.findByRole("region", { name: "Orders read from text" });
    expect(region).toHaveTextContent("rule-based fallback reader");
    const add = within(region).getByRole("button", { name: /Add/ });
    expect(add).toBeDisabled();
    await user.click(within(region).getByRole("checkbox"));
    await user.click(within(region).getByRole("button", { name: "Add 1 confirmed order" }));
    expect(screen.getAllByLabelText("Medicine").map((i) => (i as HTMLInputElement).value)).toEqual(["Synthamol 500 mg"]);
    await waitFor(() => expect(seen.at(-1)?.draft_orders[0]).toMatchObject({ code: "prd.synthamol-500", timing: { frequency: 3 } }), SLOW);
  });

  it("asks for a patient when launched without one", async () => {
    renderApp("/", { patientId: undefined });
    expect(await screen.findByText(/No patient is selected/)).toBeInTheDocument();
  });
});
