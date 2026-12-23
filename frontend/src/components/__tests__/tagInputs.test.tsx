// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AiTagsInput } from "@/components/config/fields/AiTagsInput";
import { CategoryTagsInput } from "@/components/config/fields/CategoryTagsInput";
import { ExcludePatternTags } from "@/components/config/fields/ExcludePatternTags";
import { I18nProvider } from "@/i18n/I18nContext";

afterEach(cleanup);

describe.each([
  [
    "exclude pattern",
    (add: (value: string) => void) => (
      <ExcludePatternTags patterns={[]} onAdd={add} onRemove={vi.fn()} />
    ),
  ],
  [
    "label",
    (add: (value: string) => void) => (
      <AiTagsInput labels={[]} onCommit={(next) => next.forEach((value) => add(value))} />
    ),
  ],
  [
    "category",
    (add: (value: string) => void) => (
      <CategoryTagsInput categories={[]} onChange={(next) => next.forEach((value) => add(value))} />
    ),
  ],
])("a typed %s", (_, field) => {
  it.each([
    ["leaving the field", (input: HTMLElement) => fireEvent.blur(input)],
    ["Enter", (input: HTMLElement) => fireEvent.keyDown(input, { key: "Enter" })],
    ["a comma", (input: HTMLElement) => fireEvent.keyDown(input, { key: "," })],
  ])("is added once by %s", (_name, finish) => {
    const add = vi.fn();
    render(<I18nProvider initialLocale="en">{field(add)}</I18nProvider>);
    const input = screen.getByRole<HTMLInputElement>("textbox");
    fireEvent.change(input, { target: { value: " drafts " } });
    finish(input);
    fireEvent.blur(input);
    expect(add.mock.calls).toEqual([["drafts"]]);
    expect(input.value).toBe("");
  });
});
