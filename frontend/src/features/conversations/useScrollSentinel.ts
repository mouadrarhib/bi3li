import { useEffect, useRef, type RefObject } from "react";

export function useScrollSentinel(
  root: RefObject<HTMLElement | null>,
  enabled: boolean,
  load: () => void,
) {
  const sentinel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!enabled || !root.current || !sentinel.current || !window.IntersectionObserver) return;
    const observer = new IntersectionObserver(
      (entries) => { if (entries.some((entry) => entry.isIntersecting)) load(); },
      { root: root.current, rootMargin: "120px 0px" },
    );
    observer.observe(sentinel.current);
    return () => observer.disconnect();
  }, [enabled, load, root]);
  return sentinel;
}
