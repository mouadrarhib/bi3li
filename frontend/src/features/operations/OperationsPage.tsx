import { useEffect, useState } from "react";
import { Link } from "react-router";
import { Button } from "../../components/ui/Button";
import { Alert, Card } from "../../components/ui/Feedback";
import { Spinner } from "../../components/ui/Spinner";
import { WorkspaceSidebar } from "../../components/workspace/WorkspaceSidebar";
import { ApiError } from "../../lib/api";
import { useAuth } from "../auth/hooks/authContext";
import { approveRecovery, readOperations, reviewSend } from "./api";
import type { OperationsStatus } from "./api";
import "../dashboard/dashboard.css";
import "./operations.css";

const labels = {
  ok: "Healthy", warning: "Needs attention", critical: "Critical", unavailable: "Unavailable", disabled: "Disabled",
};
const dateFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

function errorMessage(error: unknown): string {
  return error instanceof ApiError && error.detail ? error.detail : "Could not connect to Operations.";
}

export function OperationsPage() {
  const { state, expireSession } = useAuth();
  const [data, setData] = useState<OperationsStatus>();
  const [error, setError] = useState("");
  const [readError, setReadError] = useState("");
  const [page, setPage] = useState(1);
  const [revision, setRevision] = useState(0);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [confirmation, setConfirmation] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function refresh() {
      try {
        const status = await readOperations(page, controller.signal);
        if (controller.signal.aborted) return;
        setData(status);
        setReadError("");
      } catch (reason) {
        if (controller.signal.aborted) return;
        if (reason instanceof ApiError && reason.status === 401) {
          expireSession();
          return;
        }
        setData(undefined);
        setReadError(errorMessage(reason));
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
      if (!controller.signal.aborted) timer = setTimeout(() => void refresh(), 15_000);
    }
    void refresh();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [page, revision, expireSession]);

  if (state.status !== "authenticated") return null;
  const critical = data?.checks.filter((check) => check.state === "critical") ?? [];

  function load(next: number) {
    setError("");
    setLoading(true);
    setPage(next);
    setRevision((current) => current + 1);
  }

  async function update(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await action();
      setConfirmation("");
      load(page);
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 401) expireSession();
      setError(errorMessage(reason));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="dashboard workspace-shell">
      <WorkspaceSidebar name={state.user.full_name} active="operations" />
      <main className="dashboard-main">
        <div className="dashboard-content operations">
          <header className="dashboard-heading operations-heading">
            <div>
              <Link to="/administration" className="operations-back">Administration</Link>
              <h1>Operations</h1>
              <p>Check service health, backup freshness, and sends that need operator review.</p>
            </div>
            <Button variant="secondary" disabled={loading || busy} onClick={() => load(page)}>Refresh</Button>
          </header>
          {error && <Alert tone="error">{error}</Alert>}
          {readError && <Alert tone="error">{readError}</Alert>}
          {critical.length > 0 && <Alert tone="error">
            Storage needs immediate attention: {critical.map((check) => check.name).join(", ")}.
          </Alert>}
          {loading && <Spinner label="Loading operations" />}
          {data && (
            <>
              {data.recovery_hold && (
                <Card className="operations-card operations-hold">
                  <h2>Outbound dispatch is paused</h2>
                  <p>Reconcile the restored period against provider records and review all unconfirmed sends before release.</p>
                  <p>Only proceed after the media audit and any recorded customer erasures have been reconciled.</p>
                  <p>This releases the recovery hold. Deployment settings still control whether sending is enabled.</p>
                  <form className="operations-actions" onSubmit={(event) => {
                    event.preventDefault();
                    if (confirmation === "RECONCILED" && !data.unknown_unreviewed && !busy && !loading) {
                      void update(approveRecovery);
                    }
                  }}>
                    <label>Type RECONCILED <input value={confirmation} onChange={(event) => setConfirmation(event.target.value)} /></label>
                    <Button type="submit" disabled={busy || loading || data.unknown_unreviewed > 0 || confirmation !== "RECONCILED"}>
                      Authorize dispatch
                    </Button>
                  </form>
                </Card>
              )}
              <section className="operations-section" aria-labelledby="operations-sends">
                <header><h2 id="operations-sends">Unconfirmed WhatsApp sends</h2>
                  <p>{data.unknown_unreviewed} awaiting review. Recording a review never retries a send or changes its provider status.</p>
                </header>
                {data.sends.length === 0 ? <p>No unconfirmed sends on this page.</p> : (
                  <ul className="operations-list">
                    {data.sends.map((send) => (
                      <li key={send.message_id}>
                        <Card className="operations-card">
                          <strong>{dateFormat.format(new Date(send.created_at))}</strong>
                          <p className="operations-reference">Message {send.message_id}</p>
                          <p className="operations-reference">Conversation {send.conversation_id}</p>
                          <p>{send.status === "sent" ? "Provider accepted · no delivery receipt" : "Provider acceptance unknown"}</p>
                          {send.disposition
                            ? <p>{send.disposition === "provider_checked" ? "Reviewed against provider records" : "Unresolved · do not resend"}</p>
                            : <div className="operations-actions">
                              <Button variant="secondary" disabled={busy || loading}
                                onClick={() => void update(() => reviewSend(send.message_id, "provider_checked"))}>Record provider check</Button>
                              <Button variant="secondary" disabled={busy || loading}
                                onClick={() => void update(() => reviewSend(send.message_id, "unresolved_do_not_resend"))}>Record do not resend</Button>
                            </div>}
                        </Card>
                      </li>
                    ))}
                  </ul>
                )}
                {(page > 1 || data.has_more_sends) && (
                  <nav className="operations-actions" aria-label="Unconfirmed sends pages">
                    <Button variant="secondary" disabled={page === 1 || loading || busy} onClick={() => load(page - 1)}>Previous</Button>
                    <Button variant="secondary" disabled={!data.has_more_sends || loading || busy} onClick={() => load(page + 1)}>Next</Button>
                  </nav>
                )}
              </section>
              <section className="operations-section" aria-labelledby="operations-health">
                <header><h2 id="operations-health">Service health and backups</h2>
                  <p>Storage, worker and backup checks refresh every 15 seconds.</p>
                </header>
                <ul className="operations-list operations-checks">
                  {data.checks.map((check) => (
                    <li key={check.name}>
                      <Card className="operations-card">
                        <div className="operations-check-heading">
                          <strong>{check.name}</strong><span data-state={check.state}>{labels[check.state]}</span>
                        </div>
                        <p>{check.detail}</p>
                      </Card>
                    </li>
                  ))}
                </ul>
              </section>
            </>
          )}
        </div>
      </main>
    </div>
  );
}
