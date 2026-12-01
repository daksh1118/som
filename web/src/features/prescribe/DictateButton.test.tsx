import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import uiConfig from "../../test/fixtures/ui-config.json";
import { server } from "../../test/setup";
import { a11yViolations, problem, renderApp } from "../../test/utils";

const SLOW = { timeout: 4000 };

/** Minimal MediaRecorder: emits one chunk of fake audio when stopped. */
class FakeRecorder {
  static isTypeSupported = (t: string) => t === "audio/webm;codecs=opus";
  state: "inactive" | "recording" = "inactive";
  mimeType: string;
  ondataavailable: ((e: { data: Blob }) => void) | null = null;
  onstop: (() => void) | null = null;
  constructor(_s: MediaStream, opts?: { mimeType?: string }) {
    this.mimeType = opts?.mimeType ?? "";
  }
  start() {
    this.state = "recording";
  }
  stop() {
    this.state = "inactive";
    this.ondataavailable?.({ data: new Blob(["fake-audio"], { type: this.mimeType }) });
    this.onstop?.();
  }
}

const track = { stop: vi.fn() };
let getUserMedia: ReturnType<typeof vi.fn>;

beforeEach(() => {
  track.stop.mockClear();
  getUserMedia = vi.fn().mockResolvedValue({ getTracks: () => [track] });
  vi.stubGlobal("MediaRecorder", FakeRecorder);
  Object.defineProperty(navigator, "mediaDevices", { value: { getUserMedia }, configurable: true });
  server.use(http.get("/v1/config/ui", () => HttpResponse.json({ ...uiConfig, dictation: true })));
});

afterEach(() => {
  vi.unstubAllGlobals();
  server.events.removeAllListeners();
});

const RESULT = {
  transcript: "Tab Synthamol 500 1-1-1 for 5 days",
  extraction: {
    source: "rule_based", requires_confirmation: true, warnings: [], rejected_orders: [],
    drafts: [{
      order: { drug_text: "Synthamol", strength_value: "500", strength_unit: "mg", dose_value: "1", dose_unit: "{tablet}", frequency: 3,
        period: "1", period_unit: "d", route: "oral", duration_days: 5, as_needed: false },
      normalisation: { status: "resolved", method: "brand_exact", confidence: "1", product_id: "prd.synthamol-500", candidates: [], components: [], notes: [] },
      rejected_fields: [],
    }],
  },
};

describe("dictation record button", () => {
  it("records, shows the transcript for correction, and still needs confirmation", async () => {
    const sent: { type: string | null; language: string | null; size: number }[] = [];
    server.use(
      http.post("/v1/extract/medication-orders/audio", async ({ request }) => {
        sent.push({
          type: request.headers.get("content-type"),
          language: new URL(request.url).searchParams.get("language"),
          size: (await request.arrayBuffer()).byteLength,
        });
        return HttpResponse.json(RESULT);
      }),
    );
    const user = userEvent.setup();
    const { container } = renderApp();
    await user.selectOptions(await screen.findByLabelText("Spoken language", undefined, SLOW), "en");
    await user.click(screen.getByRole("button", { name: "Record dictation" }));
    expect(await screen.findByText(/Recording\. Speak the orders/)).toBeInTheDocument();
    expect(await a11yViolations(container)).toEqual([]);
    await user.click(screen.getByRole("button", { name: /Stop and read/ }));

    const region = await screen.findByRole("region", { name: "Orders read from text" });
    expect(sent).toEqual([{ type: "audio/webm", language: "en", size: "fake-audio".length }]);
    expect(track.stop).toHaveBeenCalled(); // microphone released
    expect(screen.getByLabelText("Paste or dictate orders")).toHaveValue(RESULT.transcript);
    expect(region).toHaveTextContent("Read from your recording");
    expect(within(region).getByRole("button", { name: /Add/ })).toBeDisabled(); // nothing added automatically
    await user.click(within(region).getByRole("checkbox"));
    await user.click(within(region).getByRole("button", { name: "Add 1 confirmed order" }));
    await waitFor(() =>
      expect(screen.getAllByLabelText("Medicine").map((i) => (i as HTMLInputElement).value)).toEqual(["Synthamol 500 mg"]),
    );
  });

  it("cancel discards the recording without sending it", async () => {
    let calls = 0;
    server.use(http.post("/v1/extract/medication-orders/audio", () => { calls += 1; return HttpResponse.json(RESULT); }));
    const user = userEvent.setup();
    renderApp();
    await user.click(await screen.findByRole("button", { name: "Record dictation" }, SLOW));
    await user.click(await screen.findByRole("button", { name: "Cancel recording" }));
    expect(await screen.findByRole("button", { name: "Record dictation" })).toBeEnabled();
    expect(calls).toBe(0);
    expect(track.stop).toHaveBeenCalled();
  });

  it("says to type instead when the microphone is blocked", async () => {
    getUserMedia.mockRejectedValue(new DOMException("denied", "NotAllowedError"));
    const user = userEvent.setup();
    renderApp();
    await user.click(await screen.findByRole("button", { name: "Record dictation" }, SLOW));
    expect(await screen.findByText(/Microphone access is blocked/)).toHaveTextContent("type the order instead");
  });

  it("shows a visible error when the speech server is down", async () => {
    server.use(http.post("/v1/extract/medication-orders/audio", () =>
      problem(503, "Dictation unavailable", "Speech recognition timed out.")));
    const user = userEvent.setup();
    renderApp();
    await user.click(await screen.findByRole("button", { name: "Record dictation" }, SLOW));
    await user.click(await screen.findByRole("button", { name: /Stop and read/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Speech recognition timed out.");
    expect(screen.getByText(/Type the order in the box instead/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Record dictation" })).toBeEnabled();
  });

  it("is hidden when the site has dictation switched off", async () => {
    server.use(http.get("/v1/config/ui", () => HttpResponse.json({ ...uiConfig, dictation: false })));
    renderApp();
    expect(await screen.findByLabelText("Paste or dictate orders", undefined, SLOW)).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("button", { name: "Record dictation" })).not.toBeInTheDocument());
  });

  it("is hidden when the browser cannot record", async () => {
    vi.stubGlobal("MediaRecorder", undefined);
    // @ts-expect-error simulate a browser without MediaRecorder
    delete window.MediaRecorder;
    renderApp();
    expect(await screen.findByLabelText("Paste or dictate orders", undefined, SLOW)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Record dictation" })).not.toBeInTheDocument();
  });
});
