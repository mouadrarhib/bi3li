import { StopCircleIcon } from "@phosphor-icons/react";
import { useEffect, useRef, useState } from "react";
import { stopAutomaticSending } from "./automaticSending";

export function StopAutomaticSending({ onError }: { onError: (error: unknown) => void }) {
  const request = useRef<AbortController | null>(null);
  const [state, setState] = useState<"idle" | "stopping" | "stopped" | "failed">("idle");
  useEffect(() => () => request.current?.abort(), []);

  async function stop() {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setState("stopping");
    try {
      await stopAutomaticSending(controller.signal);
      if (!controller.signal.aborted) setState("stopped");
    } catch (error: unknown) {
      if (controller.signal.aborted) return;
      onError(error);
      setState("failed");
    } finally {
      request.current = null;
    }
  }

  return <>
    <button type="button" className="ui-icon-button" title="Stop automatic sending"
      aria-label="Stop automatic sending" disabled={state === "stopping"} onClick={() => void stop()}>
      <StopCircleIcon size={22} aria-hidden="true" />
    </button>
    {state === "stopped" && <span className="ui-visually-hidden" role="status">Automatic sending stopped.</span>}
    {state === "failed" && <span className="inbox-auto-stop-error" role="alert">Stop failed. Try again.</span>}
  </>;
}
