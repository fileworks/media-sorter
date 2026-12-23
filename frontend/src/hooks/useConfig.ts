import { useCallback, useMemo, useSyncExternalStore } from "react";
import { useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { api } from "@/services/api";
import type { Config, ConfigIssue } from "@/types/api";
import { isStatusUnavailable } from "@/hooks/usePollBackoff";
import { useI18n } from "@/i18n/I18nContext";
import { ConfigSaveQueue } from "@/lib/configSaveQueue";

/** Group issues by the config field they target (dropping field-less ones). */
function byField(
  issues: ConfigIssue[],
  translate: (key: string, params?: Record<string, string | number>, fallback?: string) => string,
): Map<string, string[]> {
  const map = new Map<string, string[]>();
  for (const issue of issues) {
    if (!issue.field) continue;
    const existing = map.get(issue.field);
    const message = translate(issue.message_key, issue.params, issue.message);
    if (existing) existing.push(message);
    else map.set(issue.field, [message]);
  }
  return map;
}

const CONFIG_KEY = ["config"] as const;
const VALIDATION_KEY = ["config", "validate"] as const;

/** One queue per client: every screen that reads settings sees the same changes. */
const saveQueues = new WeakMap<QueryClient, ConfigSaveQueue>();

function saveQueueFor(queryClient: QueryClient): ConfigSaveQueue {
  let queue = saveQueues.get(queryClient);
  if (queue === undefined) {
    queue = new ConfigSaveQueue({
      send: (patch) => api.saveConfig(patch),
      isTransient: isStatusUnavailable,
      onSaved: (updated, patch) => {
        queryClient.setQueryData(CONFIG_KEY, updated);
        if (patch.update_check_enabled !== undefined) {
          void queryClient.invalidateQueries({ queryKey: ["update"] });
        }
        void queryClient.invalidateQueries({ queryKey: VALIDATION_KEY });
      },
    });
    saveQueues.set(queryClient, queue);
  }
  return queue;
}

export function useConfig() {
  const { t } = useI18n();
  const queryClient = useQueryClient();

  const {
    data: savedConfig,
    isLoading,
    error,
  } = useQuery({
    queryKey: CONFIG_KEY,
    queryFn: () => api.getConfig(),
  });

  const saves = saveQueueFor(queryClient);
  const {
    unsaved,
    saving: isSaving,
    error: saveError,
  } = useSyncExternalStore(saves.subscribe, saves.getState);
  // What the user set, confirmed or not. Reading only confirmed values made a
  // second quick edit to a list start from the list before the first one.
  const config = useMemo(
    () => (savedConfig === undefined ? undefined : { ...savedConfig, ...unsaved }),
    [savedConfig, unsaved],
  );

  const { data: validationResult } = useQuery({
    queryKey: VALIDATION_KEY,
    queryFn: () => api.validateConfig(),
    enabled: !!config,
  });

  const updateConfig = useCallback((patch: Partial<Config>) => saves.save(patch), [saves]);
  const retrySave = useCallback(() => saves.retry(), [saves]);

  /**
   * Wait until the backend holds every change, then return what it says about them.
   *
   * Null means some change is not saved or could not be checked. A scan or preview
   * reads the settings on the backend, so starting one before this answers would
   * use the old ones.
   */
  const settleConfig = useCallback(async (): Promise<ConfigIssue[] | null> => {
    if (!(await saves.flush())) return null;
    try {
      const result = await queryClient.fetchQuery({
        queryKey: VALIDATION_KEY,
        queryFn: () => api.validateConfig(),
        staleTime: 0,
      });
      return result.errors;
    } catch {
      return null;
    }
  }, [queryClient, saves]);

  const resetConfig = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: CONFIG_KEY });
  }, [queryClient]);

  // Field-keyed view so a section/input can flag itself without re-scanning the
  // flat error list. Keyed off the stable react-query result so it only
  // recomputes when validation actually changes.
  const fieldErrors = useMemo(
    () => byField(validationResult?.errors ?? [], t),
    [validationResult, t],
  );

  return {
    config,
    isLoading,
    // Deliberately no aggregate `valid` flag: the flow gates Sources and
    // Configure separately, and one boolean for the whole config is what let a
    // settings error present itself as a folder error. Route the errors through
    // `splitValidation` instead.
    validationErrors: validationResult?.errors ?? [],
    validationWarnings: validationResult?.warnings ?? [],
    fieldErrors,
    error,
    saveError,
    isSaving,
    updateConfig,
    retrySave,
    settleConfig,
    resetConfig,
  };
}
