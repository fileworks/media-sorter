import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback } from "react";
import { api } from "@/services/api";
import type { HistoryFilter, OperationListResponse, OperationReport } from "@/types/api";

export function useReportHistory(limit = 20, offset = 0, search = "", filter: HistoryFilter = {}) {
  const queryClient = useQueryClient();

  const { data, isLoading, isPlaceholderData, error, refetch } = useQuery<OperationListResponse>({
    queryKey: ["reports", limit, offset, search, filter],
    queryFn: () => api.listReports(limit, offset, search, filter),
    // Typing must not replace the panel, and its search field, with a skeleton.
    placeholderData: keepPreviousData,
    staleTime: 30_000,
  });

  const fetchReport = useCallback(
    async (operationId: string): Promise<OperationReport> => {
      const cached = queryClient.getQueryData<OperationReport>(["report", operationId]);
      if (cached) return cached;
      const fresh = await api.getReport(operationId);
      queryClient.setQueryData(["report", operationId], fresh);
      return fresh;
    },
    [queryClient],
  );

  return {
    operations: data?.operations ?? [],
    total: data?.total ?? 0,
    totals: data?.totals,
    isLoading,
    isPlaceholderData,
    error,
    refetch,
    fetchReport,
  };
}
