/** A dropdown that narrows a list. Its first option is "everything"; any other one shows. */

import { Select, SelectItem } from "@/components/ui/select";
import { cn } from "@/lib/utils";

export function FilterSelect<T extends string>({
  label,
  value,
  options,
  onChange,
  className,
}: {
  label: string;
  value: T;
  options: readonly { value: T; label: string }[];
  onChange: (value: T) => void;
  className?: string;
}) {
  const active = value !== options[0]?.value;
  return (
    <Select
      size="sm"
      aria-label={label}
      value={value}
      onValueChange={(next) => onChange(next as T)}
      className={cn(
        "shrink-0",
        active && "[&>select]:border-primary [&>select]:bg-tint-primary [&>select]:text-primary",
        className,
      )}
    >
      {options.map((option) => (
        <SelectItem key={option.value} value={option.value}>
          {option.label}
        </SelectItem>
      ))}
    </Select>
  );
}
