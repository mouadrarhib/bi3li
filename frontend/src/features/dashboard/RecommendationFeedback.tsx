import { Button } from "../../components/ui/Button";
import { Card } from "../../components/ui/Feedback";
import { Spinner } from "../../components/ui/Spinner";
import { ApiContractError, isRecord, requestJson } from "../../lib/api";
import { useAuth } from "../auth/hooks/authContext";
import { isId } from "../resources/api";
import { useLibraryQuery } from "../resources/useLibraryQuery";

const percent = new Intl.NumberFormat(undefined, { style: "percent", maximumFractionDigits: 1 });

function count(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function loadSummary(signal: AbortSignal) {
  return requestJson("/api/v1/conversations/recommendation-feedback/summary", (value) => {
    if (!isRecord(value) || !count(value.accepted) || !count(value.dismissed) || !count(value.replaced)
      || !Array.isArray(value.corrections) || value.corrections.length > 5) throw new ApiContractError();
    const rate = value.acceptance_rate;
    if (rate !== null && (typeof rate !== "number" || !Number.isFinite(rate) || rate < 0 || rate > 1)) {
      throw new ApiContractError();
    }
    const corrections = (value.corrections as unknown[]).map((entry) => {
      if (!isRecord(entry) || !isId(entry.suggested_resource_id) || !isId(entry.selected_resource_id)
        || (entry.suggested_title !== null && typeof entry.suggested_title !== "string")
        || (entry.selected_title !== null && typeof entry.selected_title !== "string")
        || !count(entry.count) || entry.count < 1) throw new ApiContractError();
      return {
        suggestedId: entry.suggested_resource_id, suggestedTitle: entry.suggested_title,
        selectedId: entry.selected_resource_id, selectedTitle: entry.selected_title, count: entry.count,
      };
    });
    return { rate, accepted: value.accepted, dismissed: value.dismissed, replaced: value.replaced, corrections };
  }, { signal });
}

export function RecommendationFeedback() {
  const { expireSession } = useAuth();
  const { data, error, loading, reload } = useLibraryQuery(loadSummary, expireSession);
  return <section className="dashboard-section" aria-labelledby="dashboard-recommendation-feedback">
    <header className="dashboard-section-heading">
      <h2 id="dashboard-recommendation-feedback">Recommendation feedback</h2>
      <p>Resource suggestions from the last 30 days. The acceptance rate uses reviewed suggestions.</p>
    </header>
    <Card className="dashboard-card">
      <div className="dashboard-feedback-body">
        {loading && <p role="status"><Spinner /> Loading feedback…</p>}
        {error && <div className="dashboard-feedback-error">
          <p role="status">Couldn’t load recommendation feedback.</p>
          <Button variant="secondary" onClick={reload}>Retry feedback</Button>
        </div>}
        {data && <>
          {data.rate === null ? <p>No suggestions reviewed yet.</p> : <>
            <dl className="dashboard-feedback-metrics">
            <div className="dashboard-feedback-rate"><dt>Acceptance rate</dt><dd>{percent.format(data.rate)}</dd></div>
              <div><dt>Accepted</dt><dd>{data.accepted}</dd></div>
              <div><dt>Dismissed</dt><dd>{data.dismissed}</dd></div>
              <div><dt>Replaced</dt><dd>{data.replaced}</dd></div>
            </dl>
            <div className="dashboard-feedback-corrections">
              <h3>Frequently corrected suggestions</h3>
              {data.corrections.length === 0 ? <p>No replacement patterns yet.</p> : <ul>
                {data.corrections.map((entry) => <li key={`${entry.suggestedId}:${entry.selectedId}`}>
                  <span><bdi>{entry.suggestedTitle ?? "Deleted resource"}</bdi>
                    {" replaced with "}<bdi>{entry.selectedTitle ?? "Deleted resource"}</bdi></span>
                  <strong>{entry.count} {entry.count === 1 ? "time" : "times"}</strong>
                </li>)}
              </ul>}
            </div>
          </>}
        </>}
      </div>
    </Card>
  </section>;
}
