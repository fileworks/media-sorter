// @vitest-environment jsdom

/** Presets are one radio list: choosing applies at once, and can be undone at once. */

import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import { RecipeScreen } from "@/components/screens/RecipeScreen";
import { I18nProvider, translate } from "@/i18n/I18nContext";
import { TEST_CONFIG } from "@/lib/__tests__/configFixture";
import { CONFIG_RECIPES, applyRecipe } from "@/lib/configRecipes";
import type { Config } from "@/types/api";

afterEach(cleanup);

const consolidate = CONFIG_RECIPES.find((recipe) => recipe.id === "consolidate")!;
const nameOf = (recipe: (typeof CONFIG_RECIPES)[number]) => translate("en", recipe.labelKey);

function renderRecipes(config: Config = TEST_CONFIG, onApply = vi.fn(), disabled = false) {
  const onOpenSetting = vi.fn();
  render(
    <I18nProvider initialLocale="en">
      <RecipeScreen
        config={config}
        savedRecipes={[]}
        onApply={onApply}
        onDelete={() => undefined}
        onOpenSetting={onOpenSetting}
        disabled={disabled}
      />
    </I18nProvider>,
  );
  return { onApply, onOpenSetting };
}

describe("choosing a preset", () => {
  it("applies exactly its patch and offers the way back", () => {
    const { onApply } = renderRecipes();
    fireEvent.click(screen.getByRole("radio", { name: nameOf(consolidate) }));

    const patch = applyRecipe(TEST_CONFIG, consolidate);
    expect(onApply).toHaveBeenCalledWith(patch);

    fireEvent.click(screen.getByRole("button", { name: translate("en", "common.undo") }));
    expect(onApply).toHaveBeenLastCalledWith(
      Object.fromEntries(Object.keys(patch).map((key) => [key, TEST_CONFIG[key as keyof Config]])),
    );
  });

  it("marks the preset in force and says when none is", () => {
    renderRecipes({ ...TEST_CONFIG, ...applyRecipe(TEST_CONFIG, consolidate) });
    expect(screen.getByRole<HTMLInputElement>("radio", { name: nameOf(consolidate) }).checked).toBe(
      true,
    );
    expect(screen.queryByText(translate("en", "recipes.customActive"))).toBeNull();

    cleanup();
    renderRecipes({ ...TEST_CONFIG, duplicate_perceptual_threshold: 71 });
    expect(screen.getAllByRole<HTMLInputElement>("radio").some((radio) => radio.checked)).toBe(
      false,
    );
    expect(screen.getByText(translate("en", "recipes.customActive"))).toBeTruthy();
  });

  it("asks before a preset that rewrites or removes originals", () => {
    const risky = CONFIG_RECIPES.find((recipe) => recipe.irreversible)!;
    const { onApply } = renderRecipes();
    fireEvent.click(screen.getByRole("radio", { name: nameOf(risky) }));
    expect(onApply).not.toHaveBeenCalled();
    expect(screen.getByRole("dialog")).toBeTruthy();
  });

  it("keeps the settings open to read while a plan locks the presets", () => {
    const { onOpenSetting } = renderRecipes(TEST_CONFIG, vi.fn(), true);
    for (const radio of screen.getAllByRole<HTMLInputElement>("radio")) {
      expect(radio.disabled).toBe(true);
    }
    const all = screen.getByRole("button", { name: translate("en", "setup.adjustSettings") });
    expect(all.matches(":disabled")).toBe(false);
    fireEvent.click(all);
    expect(onOpenSetting).toHaveBeenCalledOnce();
  });
});
