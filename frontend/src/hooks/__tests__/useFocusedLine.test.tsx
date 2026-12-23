// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";

import { useFocusedLine } from "@/hooks/useFocusedLine";

function List({ keys }: { keys: string[] }) {
  const { pinnedIndex, trackFocus } = useFocusedLine(keys.map((key) => ({ key })));
  return (
    <div {...trackFocus} data-testid="list" data-pinned={pinnedIndex ?? "none"}>
      {keys.map((key, index) => (
        <button key={key} data-virtual-index={index}>
          {key}
        </button>
      ))}
    </div>
  );
}

afterEach(cleanup);

it("follows the focused line by its key and lets go when focus leaves", () => {
  const { rerender } = render(<List keys={["a", "b", "c"]} />);
  const pinned = () => screen.getByTestId("list").dataset.pinned;
  expect(pinned()).toBe("none");
  fireEvent.focus(screen.getByText("b"));
  expect(pinned()).toBe("1");
  rerender(<List keys={["new", "a", "b", "c"]} />);
  expect(pinned()).toBe("2");
  fireEvent.blur(screen.getByText("b"), { relatedTarget: document.body });
  expect(pinned()).toBe("none");
});
