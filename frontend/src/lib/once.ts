/** One at a time: a second click, tap or Enter while the first is still working is ignored.
 *
 * A disabled button alone isn't enough: two clicks can land before the page redraws to disable
 * it (a double-click, a key held down, a slow phone). The flag here is set at once, in the
 * same moment as the first click. */
import { useCallback, useRef } from "preact/hooks";

export function useOnce(): <T>(work: () => Promise<T>) => Promise<T | undefined> {
  const running = useRef(false);
  return useCallback(async <T>(work: () => Promise<T>): Promise<T | undefined> => {
    if (running.current) return undefined;
    running.current = true;
    try {
      return await work();
    } finally {
      running.current = false;
    }
  }, []);
}
