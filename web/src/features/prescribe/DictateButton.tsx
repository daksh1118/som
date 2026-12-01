/**
 * Record button for doctor dictation (optional; shown only when the site has a self-hosted
 * speech server). Audio is recorded in the browser, sent once for transcription, and dropped.
 * The transcript lands in the text box for the doctor to read and correct, and the drafts
 * still need explicit confirmation, exactly as for typed text.
 */
import { useEffect, useId, useRef, useState } from "react";
import { Button } from "react-aria-components";
import type { Schemas } from "../../api/client";
import { useDictate } from "../../api/queries";
import { ErrorNotice } from "../../components/common";

/** Long enough for a full prescription; keeps uploads under the server's size limit. */
export const MAX_RECORDING_S = 120;

const PREFERRED_TYPES = ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/webm", "audio/mp4"];

export function dictationSupported(): boolean {
  // mediaDevices is undefined outside secure contexts (plain http), whatever the DOM types say.
  const devices = navigator.mediaDevices as MediaDevices | undefined;
  return typeof window !== "undefined" && "MediaRecorder" in window && typeof devices?.getUserMedia === "function";
}

function pickMimeType(): string | undefined {
  return PREFERRED_TYPES.find((t) => MediaRecorder.isTypeSupported(t));
}

function micProblem(err: unknown): string {
  const name = err instanceof DOMException ? err.name : "";
  if (name === "NotAllowedError" || name === "SecurityError") return "Microphone access is blocked. Allow it in the browser, or type the order instead.";
  if (name === "NotFoundError") return "No microphone was found. Type the order instead.";
  return "The microphone could not be started. Type the order instead.";
}

function clock(s: number): string {
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

type Phase = "idle" | "starting" | "recording" | "sending";

export function DictateButton({ onResult }: { onResult: (r: Schemas["DictationResult"]) => void }) {
  const [phase, setPhase] = useState<Phase>("idle");
  const [seconds, setSeconds] = useState(0);
  const [micError, setMicError] = useState<string | null>(null);
  const [language, setLanguage] = useState<"" | "en" | "hi">("");
  const dictate = useDictate();
  const recorder = useRef<MediaRecorder | null>(null);
  const stream = useRef<MediaStream | null>(null);
  const chunks = useRef<Blob[]>([]);
  const discard = useRef(false);
  const langId = useId();

  function releaseMic() {
    stream.current?.getTracks().forEach((t) => t.stop());
    stream.current = null;
  }

  // Leaving the screen mid-recording discards the audio and frees the microphone.
  useEffect(
    () => () => {
      discard.current = true;
      if (recorder.current?.state === "recording") recorder.current.stop();
      releaseMic();
    },
    [],
  );

  useEffect(() => {
    if (phase !== "recording") return undefined;
    const started = Date.now();
    const timer = window.setInterval(() => {
      const s = Math.floor((Date.now() - started) / 1000);
      setSeconds(s);
      if (s >= MAX_RECORDING_S) stop();
    }, 250);
    return () => window.clearInterval(timer);
  }, [phase]);

  async function start() {
    setMicError(null);
    dictate.reset();
    setPhase("starting");
    try {
      stream.current = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (err) {
      setMicError(micProblem(err));
      setPhase("idle");
      return;
    }
    const mimeType = pickMimeType();
    const rec = new MediaRecorder(stream.current, mimeType ? { mimeType } : undefined);
    chunks.current = [];
    discard.current = false;
    rec.ondataavailable = (e) => {
      if (e.data.size > 0) chunks.current.push(e.data);
    };
    rec.onstop = () => {
      releaseMic();
      const audio = new Blob(chunks.current, { type: rec.mimeType || mimeType || "audio/webm" });
      chunks.current = [];
      if (discard.current) {
        setPhase("idle");
        return;
      }
      setPhase("sending");
      dictate.mutate(
        { audio, language: language || undefined },
        { onSuccess: onResult, onSettled: () => setPhase("idle") },
      );
    };
    recorder.current = rec;
    setSeconds(0);
    rec.start();
    setPhase("recording");
  }

  function stop() {
    if (recorder.current?.state === "recording") recorder.current.stop();
  }

  function cancel() {
    discard.current = true;
    stop();
  }

  return (
    <div className="dictate">
      <div className="dictate-controls">
        {phase === "recording" ? (
          <>
            <Button className="btn btn-primary" onPress={stop}>
              Stop and read ({clock(seconds)})
            </Button>
            <Button className="btn" onPress={cancel}>
              Cancel recording
            </Button>
          </>
        ) : (
          <Button className="btn" isDisabled={phase !== "idle"} onPress={() => void start()}>
            {phase === "sending" ? "Listening to recording…" : phase === "starting" ? "Starting microphone…" : "Record dictation"}
          </Button>
        )}
        <label htmlFor={langId} className="muted">
          Spoken language
        </label>
        <select
          id={langId}
          className="input input-inline"
          value={language}
          disabled={phase !== "idle"}
          onChange={(e) => setLanguage(e.target.value as "" | "en" | "hi")}
        >
          <option value="">Automatic (mixed)</option>
          <option value="en">English</option>
          <option value="hi">Hindi</option>
        </select>
      </div>
      <p role="status" className="muted">
        {phase === "recording"
          ? `Recording. Speak the orders, then press stop. Stops by itself after ${MAX_RECORDING_S / 60} minutes.`
          : ""}
      </p>
      {micError && <p className="notice notice-warning">{micError}</p>}
      {dictate.isError && (
        <>
          <ErrorNotice error={dictate.error} what="the dictation" />
          <p className="muted">Nothing was added. Type the order in the box instead.</p>
        </>
      )}
    </div>
  );
}
