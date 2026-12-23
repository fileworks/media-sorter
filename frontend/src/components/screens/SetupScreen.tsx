import { useEffect, useRef, type ReactNode } from "react";

/**
 * Choose a starting point; detailed settings are optional within the same step.
 *
 * Both halves draw their own lock: while a plan exists the settings stay open to
 * read, so the way to them must not be disabled together with the presets.
 */
export function SetupScreen({
  recipe,
  settings,
  adjusting,
  onAdjustingChange,
}: {
  recipe: ReactNode;
  settings: (onBack: () => void) => ReactNode;
  adjusting: boolean;
  onAdjustingChange: (adjusting: boolean) => void;
}) {
  const content = useRef<HTMLDivElement>(null);
  const previousAdjusting = useRef(adjusting);
  useEffect(() => {
    if (previousAdjusting.current === adjusting) return;
    previousAdjusting.current = adjusting;
    // The invoking button unmounts. Keep the keyboard at the new surface's way back.
    content.current
      ?.querySelector<HTMLElement>(adjusting ? "[data-open-recipes]" : "[data-open-settings]")
      ?.focus();
  }, [adjusting]);
  return (
    <div ref={content} className="space-y-4">
      {adjusting ? settings(() => onAdjustingChange(false)) : recipe}
    </div>
  );
}
