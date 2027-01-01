import { useEffect } from "react";

export function useWorkspaceViewport() {
  useEffect(() => {
    const viewport = window.visualViewport;
    if (!viewport) return;
    const root = document.documentElement;
    let lastRestingHeight = viewport.height;
    let lastWidth = viewport.width;
    let frame = 0;

    function update() {
      if (!viewport || viewport.scale !== 1) return;
      const focused = document.activeElement;
      const editing = focused?.matches(
        'textarea:not([readonly]), input:not([readonly]):is([type="text"], [type="search"], [type="tel"], [type="email"], [type="password"], [type="url"], [type="number"], :not([type])), [contenteditable="true"]',
      );
      if (!editing || Math.abs(lastWidth - viewport.width) > 40) lastRestingHeight = viewport.height;
      lastWidth = viewport.width;
      root.style.setProperty("--workspace-viewport", `${viewport.height}px`);
      root.toggleAttribute("data-workspace-keyboard", Boolean(editing) &&
        Math.max(window.innerHeight, lastRestingHeight) - viewport.height > 120);
    }

    function focusChanged() {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(update);
    }

    update();
    viewport.addEventListener("resize", update);
    document.addEventListener("focusin", focusChanged);
    document.addEventListener("focusout", focusChanged);
    return () => {
      cancelAnimationFrame(frame);
      viewport.removeEventListener("resize", update);
      document.removeEventListener("focusin", focusChanged);
      document.removeEventListener("focusout", focusChanged);
      root.style.removeProperty("--workspace-viewport");
      root.removeAttribute("data-workspace-keyboard");
    };
  }, []);
}
