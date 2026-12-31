import { useEffect, useRef, useState } from "react";
import { ApiError } from "../../../lib/api";

export function useLabelAction(onError: (error: unknown) => void) {
  const request = useRef<AbortController | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => () => request.current?.abort(), []);

  async function run(action: (signal: AbortSignal) => Promise<void>, conflict?: () => string) {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setError("");
    setBusy(true);
    try {
      await action(controller.signal);
    } catch (failure) {
      if (controller.signal.aborted) return;
      onError(failure);
      const status = failure instanceof ApiError ? failure.status : undefined;
      if (status === 409) setError(conflict?.() ?? "Ce nom est déjà utilisé ou réservé.");
      else if (status === 422) setError("Vérifiez le nom et la couleur de l’étiquette.");
      else if (status === 404) setError("Cet élément n’est plus disponible.");
      else setError("Impossible d’enregistrer la modification. Réessayez.");
    } finally {
      request.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return { run, busy, error, clearError: () => setError("") };
}
