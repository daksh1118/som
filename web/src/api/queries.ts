/** TanStack Query hooks over the typed client. Errors are always {@link ApiError}s. */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { v4 as uuidv4 } from "uuid";
import { useApp } from "../app/context";
import { findingRowId, sha256Hex } from "../lib/format";
import { call, type CheckRequest, type CheckResponse, type Schemas } from "./client";

export const keys = {
  me: ["me"] as const,
  config: ["config"] as const,
  check: (fingerprint: string) => ["check", fingerprint] as const,
  storedCheck: (id: string) => ["storedCheck", id] as const,
  timeline: (patientId: string) => ["timeline", patientId] as const,
  releases: ["releases"] as const,
  analytics: (since: string, until: string) => ["analytics", since, until] as const,
};

/** Clinical results must never be served from a stale cache. */
const NO_CACHE = { staleTime: 0, gcTime: 5 * 60_000, retry: false } as const;

export function useMe() {
  const { api } = useApp();
  return useQuery({ queryKey: keys.me, queryFn: () => call(api.GET("/v1/me")), staleTime: Infinity, retry: 1 });
}

export function useUiConfig() {
  const { api } = useApp();
  return useQuery({ queryKey: keys.config, queryFn: () => call(api.GET("/v1/config/ui")), staleTime: Infinity, retry: 1 });
}

/**
 * Live check: re-runs whenever the request changes (callers debounce). The idempotency key
 * is derived from the request, so a repeated identical request replays instead of re-running.
 */
export function useLiveCheck(request: CheckRequest | null) {
  const { api, nonce } = useApp();
  const qc = useQueryClient();
  const body = request ? JSON.stringify(request) : "";
  return useQuery({
    queryKey: keys.check(body),
    enabled: request !== null,
    placeholderData: keepPreviousData,
    ...NO_CACHE,
    queryFn: async (): Promise<CheckResponse> => {
      const key = `ui-${(await sha256Hex(`${nonce}\u001f${body}`)).slice(0, 40)}`;
      const res = await call(
        api.POST("/v1/checks", { body: request as CheckRequest, params: { header: { "Idempotency-Key": key } } }),
      );
      qc.setQueryData(keys.storedCheck(res.id), res); // alert detail opens without a re-read
      return res;
    },
  });
}

export function useStoredCheck(id: string) {
  const { api } = useApp();
  return useQuery({
    queryKey: keys.storedCheck(id),
    ...NO_CACHE,
    staleTime: Infinity, // a stored result is immutable
    queryFn: () => call(api.GET("/v1/checks/{check_id}", { params: { path: { check_id: id } } })),
  });
}

export function useTimeline(patientId: string | undefined) {
  const { api } = useApp();
  return useQuery({
    queryKey: keys.timeline(patientId ?? ""),
    enabled: patientId !== undefined,
    ...NO_CACHE,
    queryFn: () =>
      call(api.GET("/v1/patients/{patient_id}/medication-timeline", { params: { path: { patient_id: patientId ?? "" } } })),
  });
}

export type ActionKind = "accept" | "override" | "modify";

export interface ActionInput {
  checkId: string;
  findingId: string;
  action: ActionKind;
  reasonCode?: string | undefined;
  comment?: string | undefined;
  /** Stable per user intent (one dialog submission), so retries do not double-record. */
  idempotencyKey: string;
}

export function newIdempotencyKey(): string {
  return uuidv4();
}

export function useFindingAction() {
  const { api } = useApp();
  return useMutation({
    mutationFn: (i: ActionInput) =>
      call(
        api.POST("/v1/findings/{finding_id}/actions", {
          params: { path: { finding_id: findingRowId(i.checkId, i.findingId) }, header: { "Idempotency-Key": i.idempotencyKey } },
          body: {
            action: i.action,
            override_reason_code: i.action === "override" ? (i.reasonCode ?? null) : null,
            comment: i.comment?.trim() ? i.comment.trim() : null,
          },
        }),
      ),
  });
}

export function useExtract() {
  const { api } = useApp();
  return useMutation({ mutationFn: (text: string) => call(api.POST("/v1/extract/medication-orders", { body: { text } })) });
}

export interface DictationInput {
  audio: Blob;
  language?: "en" | "hi" | undefined;
}

/** Blob → bytes via FileReader (available in every browser and in the test DOM). */
function readBytes(blob: Blob): Promise<Uint8Array<ArrayBuffer>> {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(new Uint8Array(r.result as ArrayBuffer));
    r.onerror = () => reject(r.error ?? new Error("Could not read the recording."));
    r.readAsArrayBuffer(blob);
  });
}

/** Recorded audio → transcript + draft orders. The audio is sent once and never kept by the app. */
export function useDictate() {
  const { api } = useApp();
  return useMutation({
    mutationFn: async ({ audio, language }: DictationInput) => {
      const bytes = await readBytes(audio);
      return call(
        api.POST("/v1/extract/medication-orders/audio", {
          params: { query: language ? { language } : {} },
          body: bytes as unknown as string, // binary body; typed as string by OpenAPI ("format: binary")
          bodySerializer: (b: unknown) => b as Uint8Array<ArrayBuffer>,
          headers: { "Content-Type": audio.type.split(";")[0] || "audio/webm" },
        }),
      );
    },
  });
}

export function useReleases() {
  const { api } = useApp();
  return useQuery({ queryKey: keys.releases, ...NO_CACHE, queryFn: () => call(api.GET("/v1/kb/releases")) });
}

export function useImportRelease() {
  const { api } = useApp();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (bundle: Schemas["ReleaseImport"]) => call(api.POST("/v1/kb/releases", { body: bundle })),
    onSettled: () => qc.invalidateQueries({ queryKey: keys.releases }),
  });
}

export function useActivateRelease() {
  const { api } = useApp();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => call(api.POST("/v1/kb/releases/{release_id}/activate", { params: { path: { release_id: id } } })),
    onSettled: () => qc.invalidateQueries({ queryKey: keys.releases }), // failed gates are recorded too
  });
}

export function useRetireRelease() {
  const { api } = useApp();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => call(api.POST("/v1/kb/releases/{release_id}/retire", { params: { path: { release_id: id } } })),
    onSettled: () => qc.invalidateQueries({ queryKey: keys.releases }),
  });
}

export function useOverrideAnalytics(since: string, until: string) {
  const { api } = useApp();
  return useQuery({
    queryKey: keys.analytics(since, until),
    ...NO_CACHE,
    queryFn: () => call(api.GET("/v1/analytics/overrides", { params: { query: { since, until } } })),
  });
}
