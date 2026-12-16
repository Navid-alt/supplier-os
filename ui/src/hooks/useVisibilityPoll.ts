import { useEffect, useRef } from "react";

export function isAbortError(error: unknown): boolean {
  return (
    error instanceof DOMException && error.name === "AbortError"
  ) || (
    typeof error === "object"
    && error !== null
    && "name" in error
    && (error as { name?: unknown }).name === "AbortError"
  );
}

/**
 * Poll an async loader on a fixed interval while the tab is visible.
 * - Cancels in-flight requests on unmount via AbortController.
 * - Prevents overlapping ticks if a request is still running.
 * - Skips ticks while `document.hidden` and refreshes immediately on return.
 */
export function useVisibilityPoll(
  loader: (signal: AbortSignal) => Promise<void> | void,
  intervalMs: number,
  enabled = true,
): void {
  const loaderRef = useRef(loader);
  loaderRef.current = loader;

  useEffect(() => {
    if (!enabled) return;
    let activeController: AbortController | null = null;
    let inFlight = false;
    let disposed = false;

    const run = async () => {
      if (disposed || inFlight) return;
      inFlight = true;
      const controller = new AbortController();
      activeController = controller;
      try {
        await loaderRef.current(controller.signal);
      } catch (e) {
        if (!isAbortError(e)) {
          // Callers are expected to handle their own errors; avoid unhandled
          // rejections if a loader throws unexpectedly.
          console.error(e);
        }
      } finally {
        if (activeController === controller) {
          activeController = null;
        }
        inFlight = false;
      }
    };

    void run();
    const timer = window.setInterval(() => {
      if (!document.hidden) {
        void run();
      }
    }, intervalMs);

    const onVisibilityChange = () => {
      if (!document.hidden) {
        void run();
      }
    };
    document.addEventListener("visibilitychange", onVisibilityChange);

    return () => {
      disposed = true;
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisibilityChange);
      activeController?.abort();
    };
  }, [intervalMs, enabled]);
}
