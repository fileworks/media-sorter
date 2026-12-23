// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { clampFileSize, numberInRange } from "@/components/config/constants";
import { NumberInput } from "@/components/ui/number-input";

afterEach(cleanup);

describe("NumberInput", () => {
  function renderNumber(value: number | null = 20) {
    const onCommit = vi.fn();
    const onClear = vi.fn();
    const view = render(
      <NumberInput
        aria-label="size"
        value={value}
        parse={clampFileSize}
        onCommit={onCommit}
        onClear={onClear}
      />,
    );
    const field = screen.getByLabelText<HTMLInputElement>("size");
    const type = (raw: string) => fireEvent.change(field, { target: { value: raw } });
    return { onCommit, onClear, field, type, unmount: view.unmount };
  }

  it("saves nothing while a number is typed, and once when the field is left", () => {
    const { onCommit, onClear, field, type } = renderNumber();
    for (const raw of ["", "5", "50", "500"]) type(raw);
    expect(field.value).toBe("500");
    expect(onCommit).not.toHaveBeenCalled();
    expect(onClear).not.toHaveBeenCalled();
    fireEvent.blur(field);
    expect(onCommit.mock.calls).toEqual([[500]]);
  });

  it("saves on Enter, once", () => {
    const { onCommit, field, type } = renderNumber();
    type("30");
    fireEvent.keyDown(field, { key: "Enter" });
    fireEvent.blur(field);
    expect(onCommit.mock.calls).toEqual([[30]]);
  });

  it("saves what was typed when the field disappears", () => {
    const { onCommit, type, unmount } = renderNumber();
    type("30");
    unmount();
    expect(onCommit.mock.calls).toEqual([[30]]);
  });

  it("returns to the saved value on Escape", () => {
    const { onCommit, field, type } = renderNumber();
    type("30");
    fireEvent.keyDown(field, { key: "Escape" });
    fireEvent.blur(field);
    expect(field.value).toBe("20");
    expect(onCommit).not.toHaveBeenCalled();
  });

  it("clears an emptied optional field", () => {
    const { onCommit, onClear, field, type } = renderNumber();
    type("");
    fireEvent.blur(field);
    expect(onClear).toHaveBeenCalledTimes(1);
    expect(onCommit).not.toHaveBeenCalled();
  });
});

it("brings numbers into range and refuses anything else", () => {
  const parse = numberInRange(0.1, 30);
  expect(["", "x", "0", "2.5", "99"].map(parse)).toEqual([null, null, 0.1, 2.5, 30]);
  expect(numberInRange(1, 50, true)("4.6")).toBe(5);
});
