import { Users } from "lucide-react";
import { guestLabel, tableLabel, type GuestCount, type TableId } from "@/types/restaurant";
import { cn } from "@/utils/cn";

export function TableChipContent({ tableId, guestCount, className }: { tableId: TableId; guestCount: GuestCount; className?: string }) {
  return (
    <span className={cn("inline-flex items-center gap-1.5 whitespace-nowrap text-sm font-semibold", className)}>
      <Users className="size-4 text-brand" aria-hidden="true" />
      <span>
        {tableLabel(tableId)} <span className="text-muted">·</span> {guestLabel(guestCount)}
      </span>
    </span>
  );
}
