/** Build-time configuration (Vite env). No secrets: SMART public clients have none. */
const env = import.meta.env;

/** SMART v2 scopes: read-only clinical data for the launch patient, plus identity and refresh. */
export const DEFAULT_SCOPE =
  "launch openid fhirUser offline_access patient/Patient.rs patient/MedicationRequest.rs " +
  "patient/MedicationDispense.rs patient/MedicationStatement.rs patient/AllergyIntolerance.rs " +
  "patient/Condition.rs patient/Observation.rs";

export const config = {
  clientId: (env.VITE_SMART_CLIENT_ID as string | undefined) ?? "som-polypharmacy-web",
  scope: (env.VITE_SMART_SCOPE as string | undefined) ?? DEFAULT_SCOPE,
  standaloneIss: env.VITE_SMART_ISS as string | undefined,
  /** Demo mode: in-browser mock API with synthetic data (never enabled in clinical builds). */
  demo: env.VITE_DEMO === "1",
};

export function redirectUri(): string {
  return `${window.location.origin}/`;
}
