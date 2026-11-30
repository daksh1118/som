import { useEffect, useState } from "react";
import type { Explanation } from "../../api/client";
import { streamExplanations } from "../../api/sse";
import { useApp } from "../../app/context";

export interface ExplanationState {
  byFinding: ReadonlyMap<string, Explanation>;
  done: boolean;
  error: unknown;
}

/** Stream explanations (S8) for a stored check; restarts when the language changes. */
export function useExplanations(checkId: string | undefined, language: string, enabled: boolean): ExplanationState {
  const { tokens } = useApp();
  const [state, setState] = useState<ExplanationState>({ byFinding: new Map(), done: false, error: null });
  useEffect(() => {
    if (!checkId || !enabled) return;
    const ctrl = new AbortController();
    setState({ byFinding: new Map(), done: false, error: null });
    streamExplanations(
      checkId,
      language,
      tokens,
      {
        onExplanation: (e) => setState((s) => ({ ...s, byFinding: new Map(s.byFinding).set(e.finding_id, e) })),
        onDone: () => setState((s) => ({ ...s, done: true })),
      },
      ctrl.signal,
    ).catch((error: unknown) => {
      if (!ctrl.signal.aborted) setState((s) => ({ ...s, done: true, error }));
    });
    return () => ctrl.abort();
  }, [checkId, language, enabled, tokens]);
  return state;
}
