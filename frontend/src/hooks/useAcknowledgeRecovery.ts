/** Confirm that an interrupted run has been checked, which lets new work start. */

import { useMutation, useQueryClient } from "@tanstack/react-query";

import { api } from "@/services/api";

export function useAcknowledgeRecovery(onFailed: (error: unknown) => void) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (operationId: string) => api.acknowledgeRecovery(operationId),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["diagnostics"] }),
    onError: onFailed,
  });
}
