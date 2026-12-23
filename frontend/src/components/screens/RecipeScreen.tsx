/**
 * Step 2 — how the files should be organised.
 *
 * Choosing a preset *is* applying it, and Undo puts the previous settings back.
 * A preset that rewrites or removes originals asks first. The right-hand side
 * states the resulting settings in words and opens each one for editing, so
 * nobody has to read a settings diff to know what will happen.
 */

import { useMemo, useState } from "react";

import { ConfirmDialog } from "@/components/ConfirmDialog";
import { RecipeGrid } from "@/components/screens/RecipeGrid";
import { ScreenHeader } from "@/components/screens/ScreenHeader";
import { Button } from "@/components/ui/button";
import { useI18n } from "@/i18n/I18nContext";
import { configFieldLabel } from "@/lib/configDiff";
import {
  CAPABILITY_FIELDS,
  unauthorizedCapabilities,
  contentRewrites,
  needsConsent,
} from "@/lib/configGates";
import { ContentConsent } from "@/components/config/ContentConsent";
import {
  activeRecipeId,
  allRecipes,
  applyRecipe,
  recipeChanges,
  recipeName,
  type ConfigRecipe,
} from "@/lib/configRecipes";
import {
  INVENTED_SAMPLES,
  exampleFilename,
  exampleSegments,
  summariesFor,
} from "@/lib/configSummary";
import type { Config, SavedRecipe } from "@/types/api";

interface RecipeScreenProps {
  config: Config;
  savedRecipes: SavedRecipe[];
  onApply: (patch: Partial<Config>) => void;
  onDelete: (recipeId: string) => void;
  /** Open the full settings, at one setting when given. */
  onOpenSetting: (anchorId?: string) => void;
  disabled?: boolean;
}

const SUMMARY: readonly { anchor: string; labelKey: string }[] = [
  { anchor: "setting-transfer", labelKey: "setup.summary.originals" },
  { anchor: "setting-structure", labelKey: "setup.summary.folders" },
  { anchor: "setting-naming", labelKey: "setup.summary.names" },
  { anchor: "setting-duplicates", labelKey: "setup.summary.duplicates" },
  { anchor: "setting-junk", labelKey: "setup.summary.junk" },
  { anchor: "setting-conversion", labelKey: "setup.summary.formats" },
];

export function RecipeScreen({
  config,
  savedRecipes,
  onApply,
  onDelete,
  onOpenSetting,
  disabled = false,
}: RecipeScreenProps) {
  const { t, tCount, locale } = useI18n();
  const recipes = useMemo<ConfigRecipe[]>(() => allRecipes(savedRecipes), [savedRecipes]);
  const selectedId = activeRecipeId(config, recipes);
  const summaries = useMemo(() => summariesFor(config, t, tCount), [config, t, tCount]);

  const [undo, setUndo] = useState<{ name: string; patch: Partial<Config> } | null>(null);
  const [confirming, setConfirming] = useState<ConfigRecipe | null>(null);
  const [deleting, setDeleting] = useState<ConfigRecipe | null>(null);
  const [refused, setRefused] = useState<string | null>(null);

  const apply = (recipe: ConfigRecipe) => {
    const patch = applyRecipe(config, recipe);
    const result = { ...config, ...patch } as Config;
    // A saved preset is user data and may ask for something the backend refuses.
    const blocked = unauthorizedCapabilities(result)
      .flatMap((capability) => CAPABILITY_FIELDS[capability])
      .filter((field) => Boolean(result[field]));
    if (blocked.length > 0) {
      setRefused(
        t("recipes.wouldNotValidate", {
          settings: [...new Set(blocked)]
            .map((field) => configFieldLabel(field, locale))
            .join(", "),
        }),
      );
      return;
    }
    setRefused(null);
    const before = Object.fromEntries(
      (Object.keys(patch) as (keyof Config)[]).map((key) => [key, config[key]]),
    ) as Partial<Config>;
    setUndo({ name: recipeName(recipe, t), patch: before });
    onApply(patch);
  };

  const choose = (recipe: ConfigRecipe) => {
    if (recipeChanges(config, applyRecipe(config, recipe)).length === 0) return;
    const next = { ...config, ...applyRecipe(config, recipe) } as Config;
    if (recipe.irreversible || needsConsent(config, next)) setConfirming(recipe);
    else apply(recipe);
  };

  const sample = INVENTED_SAMPLES[0];
  const example =
    config.run_mode === "deduplicate_only"
      ? null
      : [...exampleSegments(config, t, locale), exampleFilename(config, sample)];

  return (
    <div>
      <ScreenHeader title={t("recipes.title")} subtitle={t("recipes.help")} />

      <div className="grid min-w-0 items-start gap-x-8 gap-y-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
        <section aria-labelledby="setup-presets" className="min-w-0">
          <h2 id="setup-presets" className="mb-2 text-sm font-semibold text-foreground">
            {t("recipes.presets")}
          </h2>
          <RecipeGrid
            recipes={recipes}
            selectedId={selectedId}
            onSelect={choose}
            onDelete={setDeleting}
            disabled={disabled}
          />
          <div className="mt-2 min-h-8 text-xs text-muted-foreground" role="status">
            {refused && <p className="py-2 text-error">{refused}</p>}
            {undo ? (
              <p className="flex items-center gap-2">
                {t("recipes.applied", { name: undo.name })}
                <Button
                  size="sm"
                  variant="ghost"
                  className="text-primary"
                  disabled={disabled}
                  onClick={() => {
                    onApply(undo.patch);
                    setUndo(null);
                  }}
                >
                  {t("common.undo")}
                </Button>
              </p>
            ) : selectedId === null && !refused ? (
              <p className="py-2">{t("recipes.customActive")}</p>
            ) : null}
          </div>
        </section>

        <section aria-labelledby="setup-summary" className="min-w-0">
          <div className="mb-2 flex min-h-5 items-baseline justify-between gap-2">
            <h2 id="setup-summary" className="text-sm font-semibold text-foreground">
              {t("setup.summary.title")}
            </h2>
          </div>
          <div className="overflow-hidden rounded-window border border-border bg-card">
            <dl>
              {SUMMARY.map(({ anchor, labelKey }) => (
                <div
                  key={anchor}
                  className="grid grid-cols-[7.5rem_minmax(0,1fr)_auto] items-center gap-3 border-b border-border py-2 pl-4 pr-2"
                >
                  <dt className="text-xs text-muted-foreground">{t(labelKey)}</dt>
                  <dd className="min-w-0 text-xs font-medium text-foreground">
                    {anchor === "setting-transfer"
                      ? t(
                          config.copy_instead_of_move
                            ? "setup.keepOriginals"
                            : "setup.moveOriginals",
                        )
                      : summaries[anchor]}
                  </dd>
                  <dd>
                    <Button
                      size="sm"
                      variant="ghost"
                      className="text-primary"
                      aria-label={t("setup.changeNamed", { setting: t(labelKey) })}
                      onClick={() => onOpenSetting(anchor)}
                    >
                      {t("setup.change")}
                    </Button>
                  </dd>
                </div>
              ))}
            </dl>
            <div className="px-4 py-3">
              <p className="text-xs text-muted-foreground">{t("setup.example")}</p>
              <p className="mt-1 break-all font-mono text-xs text-foreground">
                {example === null ? t("config.folder.previewStaysInPlace") : example.join(" / ")}
              </p>
            </div>
          </div>
          <Button
            data-open-settings
            variant="outline"
            size="sm"
            className="mt-3"
            onClick={() => onOpenSetting()}
          >
            {t("setup.adjustSettings")}
          </Button>
        </section>
      </div>

      <ConfirmDialog
        open={confirming !== null}
        title={confirming ? t("recipes.confirm.title", { name: recipeName(confirming, t) }) : ""}
        description={
          confirming && (
            <>
              <span className="block">{t(confirming.consequenceKey)}</span>
              {confirming.irreversible && confirming.custom && (
                <span className="mt-2 block">{t("recipes.custom.moves")}</span>
              )}
              {contentRewrites({ ...config, ...applyRecipe(config, confirming) }).length > 0 && (
                <span className="mt-2 block">
                  <ContentConsent config={{ ...config, ...applyRecipe(config, confirming) }} />
                </span>
              )}
            </>
          )
        }
        confirmLabel={t("recipes.confirm.action")}
        cancelLabel={t("common.cancel")}
        variant="default"
        onClose={() => setConfirming(null)}
        onConfirm={() => {
          if (confirming) apply(confirming);
          setConfirming(null);
        }}
      />
      <ConfirmDialog
        open={deleting !== null}
        title={deleting ? t("recipes.delete", { name: recipeName(deleting, t) }) : ""}
        description={t("recipes.delete.description")}
        confirmLabel={t("recipes.delete.confirm")}
        cancelLabel={t("common.cancel")}
        onClose={() => setDeleting(null)}
        onConfirm={() => {
          if (deleting) onDelete(deleting.id);
          setDeleting(null);
        }}
      />
    </div>
  );
}
