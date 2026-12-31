import { createContext } from "react";

export const NotificationContext = createContext<{
  unread: number | undefined;
  open: () => void;
} | null>(null);
