import { cn } from "@/lib/utils";

export interface TabItem<T extends string> {
  id: T;
  label: string;
  badge?: number | string;
  badgeVariant?: "default" | "danger" | "warning";
}

interface TabsProps<T extends string> {
  items: TabItem<T>[];
  value: T;
  onValueChange: (value: T) => void;
  disabled?: boolean;
  className?: string;
}

export function Tabs<T extends string>({
  items,
  value,
  onValueChange,
  disabled = false,
  className,
}: TabsProps<T>) {
  return (
    <div role="tablist" className={cn("flex items-center gap-0.5", className)}>
      {items.map((item) => {
        const active = item.id === value;
        return (
          <button
            key={item.id}
            type="button"
            role="tab"
            aria-selected={active}
            disabled={disabled}
            onClick={() => onValueChange(item.id)}
            className={cn(
              "inline-flex items-center gap-1.5 border-b-2 px-2.5 py-1.5 text-[11px] font-medium transition-colors cursor-pointer whitespace-nowrap disabled:pointer-events-none disabled:opacity-50",
              active
                ? "border-blue-600 bg-white text-slate-950"
                : "border-transparent text-slate-600 hover:bg-slate-200/60 hover:text-slate-900",
            )}
          >
            <span>{item.label}</span>
            {item.badge !== undefined && (
              <span
                className={cn(
                  "rounded px-1 py-0 text-[10px] font-semibold tabular-nums",
                  item.badgeVariant === "danger"
                    ? "bg-red-100 text-red-800"
                    : item.badgeVariant === "warning"
                      ? "bg-amber-100 text-amber-900"
                      : "bg-blue-100 text-blue-800",
                )}
              >
                {item.badge}
              </span>
            )}
          </button>
        );
      })}
    </div>
  );
}
