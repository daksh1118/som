import { createContext, useContext, type ReactNode } from "react";
import type { ApiClient, TokenSource } from "../api/client";

export interface AppContextValue {
  api: ApiClient;
  tokens: TokenSource;
  /** Patient in launch context (SMART `patient`); undefined outside a patient launch. */
  patientId: string | undefined;
  /** Demo mode: synthetic data from in-browser mocks, never a real EHR. */
  demo: boolean;
  /** Per page-load nonce mixed into idempotency keys. */
  nonce: string;
}

const Ctx = createContext<AppContextValue | null>(null);

export function AppProvider({ value, children }: { value: AppContextValue; children: ReactNode }) {
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useApp(): AppContextValue {
  const v = useContext(Ctx);
  if (!v) throw new Error("useApp outside AppProvider");
  return v;
}
