/** App shell: skip link, header (patient + user), role-based navigation, routes. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useEffect, useRef, type ReactNode } from "react";
import { BrowserRouter, MemoryRouter, NavLink, Route, Routes, useNavigate } from "react-router";
import { useMe } from "../api/queries";
import { ErrorNotice } from "../components/common";
import { AlertDetailPage } from "../features/alerts/AlertDetail";
import { AnalyticsPage } from "../features/analytics/AnalyticsPage";
import { KbReleasesPage } from "../features/kb/KbReleasesPage";
import { PrescriptionPanel } from "../features/prescribe/PrescriptionPanel";
import { TimelinePage } from "../features/timeline/TimelinePage";
import { AppProvider, useApp, type AppContextValue } from "./context";

const CLINICAL = ["doctor", "pharmacist"];
const GOVERNANCE = ["admin", "pharmacist", "auditor"];

export const INTENDED_USE =
  "Identifies potential medication-related problems and presents them, with their source and rationale, to a qualified " +
  "clinician for review. It does not diagnose, prescribe or replace clinical judgement.";

/** Path for a CDS Hooks card link (`?check=…&finding=…`), or null. */
export function deepLinkPath(query: string): string | null {
  const p = new URLSearchParams(query);
  const check = p.get("check");
  const finding = p.get("finding");
  if (!check || !/^[0-9a-f-]{36}$/i.test(check)) return null;
  return finding ? `/checks/${check}/findings/${encodeURIComponent(finding)}` : `/checks/${check}`;
}

function DeepLink({ query }: { query: string }) {
  const navigate = useNavigate();
  const done = useRef(false);
  useEffect(() => {
    if (done.current) return;
    done.current = true;
    const path = deepLinkPath(query);
    if (path) void navigate(path, { replace: true });
  }, [navigate, query]);
  return null;
}

function Forbidden() {
  return (
    <p className="notice notice-warning" role="alert">
      Your role does not give access to this page.
    </p>
  );
}

function Guard({ roles, have, children }: { roles: string[]; have: Set<string>; children: ReactNode }) {
  return roles.some((r) => have.has(r)) ? <>{children}</> : <Forbidden />;
}

function StoredCheckRedirect() {
  return (
    <p className="notice notice-info">
      This link opens a stored check. Choose an alert from the prescription panel, or open the alert link from the EHR card.
    </p>
  );
}

export function Shell() {
  const { patientId, demo } = useApp();
  const me = useMe();
  const roles = new Set(me.data?.roles ?? []);
  const isClinical = CLINICAL.some((r) => roles.has(r));
  const isGovernance = GOVERNANCE.some((r) => roles.has(r));
  return (
    <>
      <a className="skip-link" href="#main">
        Skip to main content
      </a>
      <header className="app-header">
        <div className="brand">
          <h1>SOM Medication Safety</h1>
          <span className="muted">Clinical decision support for review by a qualified clinician</span>
        </div>
        <div className="context">
          {patientId && (
            <span>
              Patient <code>{patientId}</code>
            </span>
          )}
          {me.data && (
            <span>
              {me.data.user_id} ({me.data.roles.join(", ") || "no role"})
            </span>
          )}
        </div>
        <nav aria-label="Main">
          <ul className="nav">
            {isClinical && (
              <>
                <li>
                  <NavLink to="/" end>
                    Prescription
                  </NavLink>
                </li>
                <li>
                  <NavLink to="/timeline">Medication timeline</NavLink>
                </li>
              </>
            )}
            {isGovernance && (
              <>
                <li>
                  <NavLink to="/admin/kb">Knowledge base</NavLink>
                </li>
                <li>
                  <NavLink to="/admin/analytics">Override analytics</NavLink>
                </li>
              </>
            )}
          </ul>
        </nav>
      </header>
      {demo && (
        <div className="notice notice-synthetic" role="note">
          <strong>DEMO MODE — synthetic data, no EHR connection. NOT FOR CLINICAL USE.</strong>
        </div>
      )}
      <main id="main" tabIndex={-1}>
        {me.isError ? (
          <ErrorNotice error={me.error} what="your profile" />
        ) : !me.data ? (
          <p role="status">Signing in…</p>
        ) : (
          <Routes>
            <Route path="/" element={isClinical ? <PrescriptionPanel /> : isGovernance ? <KbReleasesPage /> : <Forbidden />} />
            <Route path="/timeline" element={<Guard roles={CLINICAL} have={roles}><TimelinePage /></Guard>} />
            <Route path="/checks/:checkId" element={<StoredCheckRedirect />} />
            <Route
              path="/checks/:checkId/findings/:findingId"
              element={<Guard roles={[...CLINICAL, "auditor"]} have={roles}><AlertDetailPage /></Guard>}
            />
            <Route path="/admin/kb" element={<Guard roles={GOVERNANCE} have={roles}><KbReleasesPage /></Guard>} />
            <Route path="/admin/analytics" element={<Guard roles={GOVERNANCE} have={roles}><AnalyticsPage /></Guard>} />
            <Route path="*" element={<p>Page not found.</p>} />
          </Routes>
        )}
      </main>
      <footer className="app-footer">
        <p>{INTENDED_USE}</p>
      </footer>
    </>
  );
}

export function createQueryClient(): QueryClient {
  return new QueryClient({ defaultOptions: { queries: { refetchOnWindowFocus: false, retry: false } } });
}

export interface AppProps {
  ctx: AppContextValue;
  /** App query string from launch (deep link); empty when none. */
  returnTo?: string;
  queryClient?: QueryClient;
  /** Tests render at a path with an in-memory router. */
  initialPath?: string;
}

export function App({ ctx, returnTo = "", queryClient, initialPath }: AppProps) {
  const qc = useRef(queryClient ?? createQueryClient()).current;
  const body = (
    <>
      <DeepLink query={returnTo} />
      <Shell />
    </>
  );
  return (
    <QueryClientProvider client={qc}>
      <AppProvider value={ctx}>
        {initialPath ? <MemoryRouter initialEntries={[initialPath]}>{body}</MemoryRouter> : <BrowserRouter>{body}</BrowserRouter>}
      </AppProvider>
    </QueryClientProvider>
  );
}
