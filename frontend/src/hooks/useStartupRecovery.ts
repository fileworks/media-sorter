/**
 * What an interrupted run left behind, and whether it stops new work.
 *
 * Owns the diagnostics poll because the two change together: while leftovers
 * are being checked the backend refuses every media change, so the poll is
 * faster until it says otherwise.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo } from "react";

import { useToast } from "@/context/toast-context";
import { useI18n } from "@/i18n/I18nContext";
import { extractErrorMessage } from "@/lib/errorUtils";
import { startBlock } from "@/lib/startupRecovery";
import { api } from "@/services/api";

export function useStartupRecovery(enabled: boolean) {
  const { t, tCount } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const { data: diagnostics, isError: diagnosticsError } = useQuery({
    queryKey: ["diagnostics"],
    queryFn: () => api.diagnostics(),
    enabled,
    refetchInterval: (query) =>
      query.state.data?.recovery?.blocks_mutations === true ? 1_500 : 10_000,
  });
  const { mutate, isPending } = useMutation({
    mutationFn: (operationId: string) => api.acknowledgeRecovery(operationId),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["diagnostics"] }),
    onError: (error) =>
      toast(extractErrorMessage(error, t("recovery.acknowledgeFailed")).message, "error"),
  });

  const recoveryOperations = useMemo(() => diagnostics?.recovery_operations ?? [], [diagnostics]);
  const leftovers = startBlock(recoveryOperations);
  const checking = diagnostics?.recovery?.blocks_mutations === true;
  const recoveryReason = leftovers.headlineKey
    ? tCount(leftovers.headlineKey, leftovers.decisionCount)
    : checking
      ? t("recovery.running")
      : null;

  return {
    diagnostics,
    diagnosticsError,
    recoveryOperations,
    workBlocked: leftovers.blocked || checking,
    recoveryReason,
    acknowledgeRecovery: mutate,
    acknowledging: isPending,
  };
}
