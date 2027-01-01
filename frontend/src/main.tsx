import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "@fontsource-variable/plus-jakarta-sans";
import "@fontsource-variable/cairo/wght.css";
import "./app/tokens.css";
import "./components/ui/ui.css";
import { AppProviders } from "./app/providers";
import { router } from "./app/router";
import { pushNavigation, registerBi3LiWorker } from "./features/notifications/pwa";

void registerBi3LiWorker()?.catch(() => undefined);
if ("serviceWorker" in navigator) {
  navigator.serviceWorker.addEventListener("message", (event: MessageEvent<unknown>) => {
    if (event.source !== navigator.serviceWorker.controller) return;
    const path = pushNavigation(event.data);
    if (path) void router.navigate(path);
  });
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <AppProviders />
  </StrictMode>,
);
