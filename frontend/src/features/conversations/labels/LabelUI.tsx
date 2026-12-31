import { HeadsetIcon } from "@phosphor-icons/react";
import { Button } from "../../../components/ui/Button";
import { LibraryDialog } from "../../resources/LibraryDialog";
import type { ReactNode } from "react";
import type { CatalogLabel, Label } from "../api";
import "../../resources/resources.css";
import "./labels.css";

export type CatalogView = { data?: CatalogLabel[]; loading: boolean; error?: string; reload: () => void };

export const colorNames: Record<Label["color"], string> = {
  slate: "Ardoise", red: "Rouge", orange: "Orange", amber: "Ambre",
  green: "Vert", teal: "Turquoise", blue: "Bleu",
};

export function ColorDot({ color }: { color: Label["color"] }) {
  return <span className="label-dot" data-color={color} aria-hidden="true" />;
}

export function LabelChip({ label }: { label: Label }) {
  return <span className="label-chip" data-system={label.kind === "system"} title={label.name}>
    {label.kind === "system" ? <HeadsetIcon size={14} aria-hidden="true" /> : <ColorDot color={label.color} />}
    <span dir="auto">{label.name}</span>
  </span>;
}

export function CustomChips({ labels, limit }: { labels: Label[]; limit: number }) {
  const custom = labels.filter((label) => label.kind === "custom");
  if (!custom.length) return null;
  return <span className="label-chips">
    {custom.slice(0, limit).map((label) => <LabelChip key={label.id} label={label} />)}
    {custom.length > limit && <span className="label-overflow"
      title={custom.slice(limit).map(({ name }) => name).join(", ")}
      aria-label={`${custom.length - limit} autres étiquettes`}>+{custom.length - limit}</span>}
  </span>;
}

export function LabelDialog({ title, close, busy, children }: {
  title: string; close: () => void; busy?: boolean; children: ReactNode;
}) {
  return <LibraryDialog title={title} close={close} busy={busy} className="label-dialog"
    closeLabel="Fermer" lang="fr">{children}</LibraryDialog>;
}

export function CatalogStatus({ catalog }: { catalog: CatalogView }) {
  if (catalog.error) return <div className="label-load-error">
    <p role="alert">Impossible de charger les étiquettes.</p>
    <Button variant="quiet" onClick={catalog.reload}>Réessayer</Button>
  </div>;
  return catalog.loading ? <p role="status">Chargement des étiquettes…</p> : null;
}
