import { useCallback, useRef } from "react";

const MAX_POLL_DELAY_MS = 10_000;

/**
 * Whether a failed status request says nothing about the task itself.
 *
 * No response, a timeout and a server error mean the backend could not be asked.
 * Any other status is an answer, for example that it does not know the task.
 */
export function isStatusUnavailable(error: unknown): boolean {
  if (error === null || error === undefined) return false;
  const status = (error as { response?: { status?: number } }).response?.status;
  return status === undefined || status === 408 || status === 429 || status >= 500;
}

/**
 * Poll at the normal rate while answers arrive, and ever slower while they do not.
 *
 * Polling must not stop: the task keeps running, and its result is only seen by
 * asking again.
 */
export function usePollBackoff() {
  const failuresRef = useRef(0);
  const track = useCallback(async <T>(request: Promise<T>): Promise<T> => {
    try {
      const value = await request;
      failuresRef.current = 0;
      return value;
    } catch (error) {
      failuresRef.current += 1;
      throw error;
    }
  }, []);
  const pollDelay = useCallback(
    (baseMs: number) => Math.min(baseMs * 2 ** failuresRef.current, MAX_POLL_DELAY_MS),
    [],
  );
  return { track, pollDelay };
}
