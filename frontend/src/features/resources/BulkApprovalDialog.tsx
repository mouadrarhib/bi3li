import { useState } from "react";
import {
  approveLibraryItems, automaticUses, isOption, kinds, loadApprovalGroups,
  type ApprovalChoice, type AutomaticUse,
} from "./api";
import { LibraryState } from "./LibraryControls";
import { LibraryForm } from "./LibraryDialog";
import { useLibraryQuery } from "./useLibraryQuery";

export function BulkApprovalDialog({ close, onExpired, approved }: {
  close: () => void;
  onExpired: () => void;
  approved: (count: number) => void;
}) {
  const groups = useLibraryQuery(loadApprovalGroups, onExpired);
  const [uses, setUses] = useState<Partial<Record<string, AutomaticUse | "">>>({});
  const rows = (groups.data ?? []).map((group) => {
    const key = `${group.resource_id}:${group.kind}`;
    const use = uses[key] ?? (group.uses.length === 1 ? group.uses[0] : "");
    return { group, key, use };
  });
  const choices = rows.flatMap<ApprovalChoice>(({ group, use }) => use
    ? [{ resource_id: group.resource_id, kind: group.kind, use }]
    : []);
  const count = rows.reduce((total, { group, use }) => total + (use ? group.item_count : 0), 0);

  return <LibraryForm title="Bulk approve for automatic replies" close={close}
    action={count === 1 ? "Approve 1 item" : `Approve ${count} items`}
    disabled={choices.length === 0}
    submit={async (_fields, signal) => {
      const changed = await approveLibraryItems(choices, signal);
      if (!signal.aborted) approved(changed);
    }}>
    <p>Review the intended use for each group. This covers the entire library, regardless of filters.
      Internal, archived, and already approved items are excluded. Nothing is sent now.</p>
    <LibraryState {...groups}>
      {rows.length === 0 && <p>No eligible items to approve.</p>}
      {rows.length > 0 && <ul className="library-approval-groups">
        {rows.map(({ group, key, use }) => <li key={key}>
          <label className="library-field">
            <span><bdi>{group.title}</bdi> · {kinds[group.kind]} ({group.item_count})</span>
            <select value={use} onChange={(event) => {
              const next = event.target.value;
              setUses((current) => ({ ...current, [key]: isOption(next, automaticUses) ? next : "" }));
            }}>
              <option value="">Skip this group</option>
              {group.uses.map((option) => <option key={option} value={option}>{automaticUses[option]}</option>)}
            </select>
          </label>
        </li>)}
      </ul>}
    </LibraryState>
  </LibraryForm>;
}
