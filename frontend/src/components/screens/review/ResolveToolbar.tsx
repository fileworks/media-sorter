/**
 * The strip above the queue: which rule makes the suggestions, taking them all,
 * and — once sets are ticked — what to do with exactly those. The rule stays
 * visible in both states, because every bulk action uses it.
 */
import { Button } from "@/components/ui/button";
import { SelectedSetActions } from "@/components/screens/review/SelectedSetActions";
import type { SetEntry } from "@/lib/reviewBrowse";
import { Select, SelectItem } from "@/components/ui/select";
import { useI18n } from "@/i18n/I18nContext";
import { cn } from "@/lib/utils";
import { SELECTABLE_KEEPER_POLICIES, type KeeperPolicyId } from "@/types/api";

/**
 * Both states occupy one cell, so neither can resize the band.
 *
 * Its own row under the rule on a narrow screen, and beside it from `md` up.
 * The rule owns row 1 column 1 unconditionally: that is what stops a selection
 * from taking it off the screen.
 */
const STATE_CLASS =
  "col-start-1 row-start-2 xl:col-start-2 xl:row-start-1 flex min-h-8 flex-wrap items-center gap-x-3 gap-y-2";

export function ResolveToolbar({
  rule,
  onRule,
  decidedCount,
  totalSets,
  proposalCount,
  onAcceptAllProposals,
  selectableSetIds,
  onSelectSets,
  selectedSets,
  onClearDecisions,
  onOpenBulk,
  onClearSelection,
}: {
  rule: KeeperPolicyId;
  onRule: (rule: KeeperPolicyId) => void;
  decidedCount: number;
  totalSets: number;
  /** Sets the rule ranks that nobody has answered — what "accept all" covers. */
  proposalCount: number;
  onAcceptAllProposals: () => void;
  selectableSetIds: readonly string[];
  onSelectSets: (ids: readonly string[]) => void;
  /** Above zero, the strip becomes the way into the bulk actions. */
  selectedSets: readonly SetEntry[];
  onClearDecisions?: (ids: readonly string[]) => void;
  onOpenBulk: () => void;
  onClearSelection: () => void;
}) {
  const { t, tCount } = useI18n();
  const selecting = selectedSets.length > 0;

  return (
    <div
      data-resolve-toolbar={selecting ? "selection" : "default"}
      className="grid gap-x-3 gap-y-2 border-b border-border bg-card px-4 py-2 xl:grid-cols-[auto_minmax(0,1fr)] xl:items-center"
    >
      {/* The rule, never swapped out. Everything that decides a set in bulk —
          this strip's apply button, and both bulk dialogs — runs this rule, so
          it has to be legible at the moment those are reached for. */}
      <div className="col-start-1 row-start-1 flex min-h-8 flex-wrap items-center gap-x-3 gap-y-2">
        <label
          htmlFor="review-keep-rule"
          className="whitespace-nowrap text-xs text-muted-foreground"
        >
          {t("review.keepRule")}
        </label>
        <Select
          id="review-keep-rule"
          size="sm"
          value={rule}
          onValueChange={(value) => onRule(value as KeeperPolicyId)}
          className="min-w-[11rem]"
        >
          {SELECTABLE_KEEPER_POLICIES.map((policy) => (
            <SelectItem key={policy} value={policy}>
              {t(`config.keeper.${policy}`)}
            </SelectItem>
          ))}
        </Select>
        <Button
          size="sm"
          variant="suggest"
          disabled={proposalCount === 0}
          aria-describedby={
            proposalCount === 0
              ? "review-no-proposals review-keep-rule-help"
              : "review-keep-rule-help"
          }
          onClick={onAcceptAllProposals}
        >
          {proposalCount === 0
            ? t("review.keepRule.nothingToApply")
            : tCount("review.keepRule.applyToOpen", proposalCount)}
        </Button>
      </div>

      {/* `inert` as well as `invisible`: a hidden control that is still tabbable
          is a keyboard trap nobody can see, and `inert` takes a real boolean —
          React 19 reads an empty string as `false`. */}
      <div
        className={cn(STATE_CLASS, "justify-end", selecting && "hidden xl:invisible xl:flex")}
        inert={selecting || undefined}
      >
        <span className="text-xs tabular-nums text-muted-foreground">
          {t("review.resolve.decidedCount", { decided: decidedCount, total: totalSets })}
        </span>
        <Button
          size="sm"
          variant="ghost"
          disabled={selectableSetIds.length === 0}
          aria-describedby={selectableSetIds.length === 0 ? "review-nothing-open" : undefined}
          onClick={() => onSelectSets(selectableSetIds)}
        >
          {tCount("review.setSelection.selectAll", selectableSetIds.length)}
        </Button>
      </div>

      <div
        className={cn(
          STATE_CLASS,
          !selecting && "hidden xl:invisible xl:flex xl:h-8 xl:overflow-hidden",
        )}
        inert={!selecting || undefined}
      >
        <SelectedSetActions
          sets={selectedSets}
          onDecide={onOpenBulk}
          onClearDecisions={onClearDecisions}
          onClearSelection={onClearSelection}
        />
      </div>

      <p id="review-keep-rule-help" className="sr-only">
        {t("review.keepRule.explains")}
      </p>
    </div>
  );
}
