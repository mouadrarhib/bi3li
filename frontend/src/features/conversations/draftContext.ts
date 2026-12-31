import { createContext } from "react";
import type { TextDraft } from "./useOutbox";

export type WorkspaceDrafts = Map<string, {
  draft: TextDraft;
  resources: Map<string, { reviewId: string; resourceId: string }>;
}>;
export const DraftContext = createContext<WorkspaceDrafts | null>(null);
