/** Search and filters of the two Review tabs, and the question before recalculating. */

import { useState } from "react";
import { FiX } from "react-icons/fi";

import { ConfirmDialog } from "@/components/ConfirmDialog";
import { Button } from "@/components/ui/button";
import { FilterSelect } from "@/components/ui/filter-select";
import { SearchField } from "@/components/ui/search-field";
import { Tooltip } from "@/components/ui/tooltip";
import { useI18n } from "@/i18n/I18nContext";
import {
  MEDIA_FILTERS,
  SET_KINDS,
  SET_STATES,
  SHOW_FILTERS,
  type MediaFilter,
  type SetKind,
  type SetState,
  type ShowFilter,
} from "@/lib/reviewFilters";

export function PaneFilters({
  media,
  onMedia,
  show,
  onShow,
  onReset,
}: {
  media: MediaFilter;
  onMedia: (media: MediaFilter) => void;
  show: ShowFilter;
  onShow: (show: ShowFilter) => void;
  /** Present while anything is narrowed. */
  onReset?: () => void;
}) {
  const { t } = useI18n();
  return (
    <>
      <FilterSelect
        label={t("review.filter.media")}
        value={media}
        onChange={onMedia}
        options={MEDIA_FILTERS.map((value) => ({
          value,
          label: t(`review.filter.media.${value}`),
        }))}
      />
      <FilterSelect
        label={t("review.filter.show")}
        value={show}
        onChange={onShow}
        options={SHOW_FILTERS.map((value) => ({ value, label: t(`review.filter.show.${value}`) }))}
      />
      {onReset && (
        <Tooltip label={t("filter.reset")}>
          <Button size="sm" variant="ghost" className="w-8 px-0" onClick={onReset}>
            <FiX className="h-4 w-4" aria-hidden />
          </Button>
        </Tooltip>
      )}
    </>
  );
}

export function SetFilters({
  search,
  onSearch,
  state,
  onState,
  kind,
  onKind,
  shown,
  total,
  onReset,
}: {
  search: string;
  onSearch: (search: string) => void;
  state: SetState;
  onState: (state: SetState) => void;
  kind: SetKind;
  onKind: (kind: SetKind) => void;
  shown: number;
  total: number;
  onReset?: () => void;
}) {
  const { t, formatNumber } = useI18n();
  return (
    <div className="space-y-2">
      <SearchField value={search} onChange={onSearch} label={t("review.filter.setSearch")} />
      <div className="grid grid-cols-2 gap-1">
        <FilterSelect
          label={t("review.filter.state")}
          value={state}
          onChange={onState}
          options={SET_STATES.map((value) => ({ value, label: t(`review.filter.state.${value}`) }))}
        />
        <FilterSelect
          label={t("review.filter.kind")}
          value={kind}
          onChange={onKind}
          options={SET_KINDS.map((value) => ({ value, label: t(`review.filter.kind.${value}`) }))}
        />
      </div>
      {onReset && (
        <div className="flex items-center justify-between gap-2 text-3xs text-muted-foreground">
          <span role="status">
            {t("report.shown", { shown: formatNumber(shown), total: formatNumber(total) })}
          </span>
          <button
            type="button"
            onClick={onReset}
            className="min-h-6 rounded-control font-semibold text-primary hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            {t("filter.reset")}
          </button>
        </div>
      )}
    </div>
  );
}

/** Calculating again keeps every answer that still fits, unless asked not to. */
export function RecalculateDialog({
  open,
  decided,
  onClose,
  onConfirm,
}: {
  open: boolean;
  decided: number;
  onClose: () => void;
  onConfirm: (reset: boolean) => void;
}) {
  const { t, tCount } = useI18n();
  const [reset, setReset] = useState(false);
  const close = (then: () => void) => {
    setReset(false);
    then();
  };
  return (
    <ConfirmDialog
      open={open}
      title={t("review.recalculate.title")}
      description={
        decided > 0
          ? tCount("review.recalculate.description", decided)
          : t("review.recalculate.tagsOnly")
      }
      confirmLabel={t("plan.recalculate")}
      variant="default"
      onClose={() => close(onClose)}
      onConfirm={() => close(() => onConfirm(reset))}
    >
      <label className="flex cursor-pointer items-start gap-2 text-sm text-foreground">
        <input
          type="checkbox"
          checked={reset}
          onChange={(event) => setReset(event.target.checked)}
          className="mt-0.5 h-4 w-4 rounded-control border-border text-primary focus-visible:ring-2 focus-visible:ring-ring"
        />
        {t("review.recalculate.reset")}
      </label>
    </ConfirmDialog>
  );
}
