import {
  BooksIcon, CameraIcon, FilePdfIcon, MicrophoneIcon, TextAlignLeftIcon, VideoCameraIcon,
} from "@phosphor-icons/react";
import type { ReactNode } from "react";
import { Button } from "../../components/ui/Button";
import { Alert } from "../../components/ui/Feedback";
import { Spinner } from "../../components/ui/Spinner";
import { kinds, languages, pageSize, visibilities, type ItemFilters, type Kind, type Language } from "./api";

export const itemIcons = {
  text: TextAlignLeftIcon, audio: MicrophoneIcon, photo: CameraIcon, video: VideoCameraIcon, document: FilePdfIcon,
};

export function contentLanguage(language: Language | null) {
  if (language === "darija") return "ary-Arab";
  if (language === "arabizi") return "ary-Latn";
  return language ?? undefined;
}

export function Options({ values }: { values: Record<string, string> }) {
  return Object.entries(values).map(([value, label]) => <option key={value} value={value}>{label}</option>);
}

export function ItemFilterFields({ filters, change }: {
  filters: ItemFilters; change: (filters: ItemFilters) => void;
}) {
  return <>
    {([
      ["kind", "Content type", "All types", kinds],
      ["language", "Language", "All languages", languages],
      ["visibility", "Visibility", "Any visibility", visibilities],
    ] as const).map(([key, label, all, values]) => (
      <label className="library-field" key={key}>
        {label}
        <select value={filters[key] ?? ""} onChange={(event) => change({ ...filters, [key]: event.target.value })}>
          <option value="">{all}</option>
          <Options values={values} />
        </select>
      </label>
    ))}
  </>;
}

export function LibraryState({ loading, error, reload, children }: {
  loading: boolean; error?: string; reload: () => void; children: ReactNode;
}) {
  if (loading) return <p className="library-loading" role="status"><Spinner /> Loading…</p>;
  if (error) return <Alert tone="error" title="Couldn’t load the library">
    <p>{error}</p><Button variant="secondary" onClick={reload}>Try again</Button>
  </Alert>;
  return children;
}

export function EmptyLibrary({ title, children }: { title: string; children: ReactNode }) {
  return <div className="library-empty">
    <BooksIcon size={28} weight="duotone" aria-hidden="true" />
    <strong>{title}</strong><p>{children}</p>
  </div>;
}

export function Pagination({ offset, more, change }: { offset: number; more: boolean; change: (offset: number) => void }) {
  if (!offset && !more) return null;
  return <div className="library-pagination">
    <Button variant="secondary" disabled={!offset} onClick={() => change(Math.max(0, offset - pageSize))}>Previous</Button>
    <span>Page {Math.floor(offset / pageSize) + 1}</span>
    <Button variant="secondary" disabled={!more} onClick={() => change(offset + pageSize)}>Next</Button>
  </div>;
}

export function ItemBadges({ kind, language, visibility, automatic = false }: {
  kind: Kind; language: Language | null; visibility: keyof typeof visibilities;
  automatic?: boolean;
}) {
  return <span className="library-badges">
    <span>{kinds[kind]}</span>
    {language && <span>{languages[language]}</span>}
    <span data-customer={visibility === "customer_facing"}>{visibilities[visibility]}</span>
    {automatic && <span data-customer="true">Auto-approved</span>}
  </span>;
}
