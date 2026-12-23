/** The presets as one radio list: the marked one is the one in force. */

import { FiTrash2 } from "react-icons/fi";

import { Suggested } from "@/components/ui/suggested";
import { Tooltip } from "@/components/ui/tooltip";
import { useI18n } from "@/i18n/I18nContext";
import { recipeName, type ConfigRecipe } from "@/lib/configRecipes";
import { cn } from "@/lib/utils";

interface RecipeGridProps {
  recipes: readonly ConfigRecipe[];
  /** The preset the current settings correspond to, if any. */
  selectedId: string | null;
  onSelect: (recipe: ConfigRecipe) => void;
  onDelete: (recipe: ConfigRecipe) => void;
  disabled?: boolean;
}

export function RecipeGrid({
  recipes,
  selectedId,
  onSelect,
  onDelete,
  disabled = false,
}: RecipeGridProps) {
  const { t } = useI18n();
  return (
    <ul
      role="radiogroup"
      aria-labelledby="setup-presets"
      className="overflow-hidden rounded-window border border-border bg-card"
    >
      {recipes.map((recipe) => {
        const active = selectedId === recipe.id;
        const name = recipeName(recipe, t);
        return (
          <li
            key={recipe.id}
            role="presentation"
            className="relative border-b border-border last:border-b-0"
          >
            <label
              className={cn(
                "flex cursor-pointer items-start gap-3 px-4 py-3 focus-within:ring-2 focus-within:ring-inset focus-within:ring-ring",
                active ? "bg-tint-primary" : "hover:bg-muted",
                recipe.custom && "pr-12",
                disabled && "cursor-not-allowed",
              )}
            >
              <input
                type="radio"
                name="setup-preset"
                checked={active}
                disabled={disabled}
                onChange={() => onSelect(recipe)}
                aria-label={name}
                aria-describedby={`preset-${recipe.id}`}
                className="mt-0.5"
              />
              <span className="min-w-0">
                <span className="flex flex-wrap items-center gap-2 text-sm font-medium text-foreground">
                  {name}
                  {recipe.recommended && (
                    <span data-recipe-recommendation>
                      <Suggested label={t("recipes.recommended")} />
                    </span>
                  )}
                </span>
                <span
                  id={`preset-${recipe.id}`}
                  className="mt-0.5 block text-xs text-muted-foreground"
                >
                  {t(recipe.descriptionKey)}
                </span>
              </span>
            </label>
            {recipe.custom && !disabled && (
              <Tooltip label={t("recipes.delete", { name })}>
                <button
                  type="button"
                  aria-label={t("recipes.delete", { name })}
                  onClick={() => onDelete(recipe)}
                  className="absolute right-2 top-2 grid h-8 w-8 place-items-center rounded-control text-muted-foreground hover:bg-muted hover:text-error focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                >
                  <FiTrash2 className="h-3.5 w-3.5" aria-hidden />
                </button>
              </Tooltip>
            )}
          </li>
        );
      })}
    </ul>
  );
}
