/**
 * Bootstrap: complete the SMART authorization (or restore the tab's session), then render.
 * Demo mode (VITE_DEMO=1) uses an in-browser mock API with synthetic data instead.
 */
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { createApi } from "./api/client";
import { App } from "./app/App";
import { browserDeps, completeAuthorization, loadSession, saveSession, SessionTokens, SmartError, type SmartSession } from "./auth/smart";
import { base64Url } from "./auth/smart";
import "./styles/app.css";

const root = createRoot(document.getElementById("root") as HTMLElement);
const nonce = base64Url(crypto.getRandomValues(new Uint8Array(16)));

function message(text: string) {
  root.render(
    <main className="launch-message">
      <h1>SOM Medication Safety</h1>
      <p role="alert">{text}</p>
    </main>,
  );
}

async function boot(): Promise<void> {
  // Statically replaced at build time, so clinical builds contain no mock code at all.
  if (import.meta.env.VITE_DEMO === "1") {
    const { worker } = await import("./mocks/browser");
    await worker.start({ onUnhandledRequest: "bypass" });
    const tokens = { getAccessToken: () => Promise.resolve("demo") };
    root.render(
      <StrictMode>
        <App ctx={{ api: createApi(tokens), tokens, patientId: "p1", demo: true, nonce }} />
      </StrictMode>,
    );
    return;
  }
  const deps = browserDeps();
  const url = new URL(window.location.href);
  let session: SmartSession | null;
  if (url.searchParams.has("code") || url.searchParams.has("error")) {
    window.history.replaceState(null, "", url.pathname); // drop the code from the address bar
    session = await completeAuthorization(url, deps);
    saveSession(session, deps.storage);
  } else {
    session = loadSession(deps.storage);
  }
  if (!session) {
    message("Open this app from a patient's record in the EHR.");
    return;
  }
  const tokens = new SessionTokens(session, deps);
  root.render(
    <StrictMode>
      <App ctx={{ api: createApi(tokens), tokens, patientId: session.patientId, demo: false, nonce }} returnTo={session.returnTo} />
    </StrictMode>,
  );
}

boot().catch((e: unknown) => message(e instanceof SmartError ? e.message : "The app could not start. Relaunch it from the EHR."));
