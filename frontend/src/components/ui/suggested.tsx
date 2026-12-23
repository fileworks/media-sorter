/** The one mark for "the app recommends this": same colour, icon and shape everywhere. */
import { FiStar } from "react-icons/fi";

import { Badge } from "@/components/ui/badge";

export function Suggested({ label, className }: { label: string; className?: string }) {
  return (
    <Badge tone="suggest" className={className} data-suggested>
      <FiStar className="h-3 w-3" aria-hidden />
      {label}
    </Badge>
  );
}
