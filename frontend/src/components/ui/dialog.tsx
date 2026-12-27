import { X } from "lucide-react";
import * as React from "react";
import { cn } from "@/lib/utils";

interface DialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description?: string;
  disableDismiss?: boolean;
  children: React.ReactNode;
  className?: string;
  bodyClassName?: string;
}

export function Dialog({
  open,
  onOpenChange,
  title,
  description,
  disableDismiss = false,
  children,
  className,
  bodyClassName,
}: DialogProps) {
  React.useEffect(() => {
    if (!open || disableDismiss) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        onOpenChange(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, disableDismiss, onOpenChange]);

  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/45 p-4"
      onMouseDown={(e) => {
        if (!disableDismiss && e.target === e.currentTarget) onOpenChange(false);
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label={title}
        className={cn(
          "w-full max-w-md rounded border border-slate-300 bg-white shadow-lg",
          className,
        )}
      >
        <div className="flex items-start justify-between border-b border-slate-200 px-4 py-3">
          <div>
            <h2 className="text-sm font-semibold text-slate-900">{title}</h2>
            {description && <p className="mt-0.5 text-xs text-slate-600">{description}</p>}
          </div>
          <button
            type="button"
            aria-label="Zamknij okno"
            disabled={disableDismiss}
            onClick={() => onOpenChange(false)}
            className="rounded p-1 text-slate-500 hover:bg-slate-100 hover:text-slate-900 disabled:opacity-40 disabled:pointer-events-none cursor-pointer"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
        <div className={cn("p-4", bodyClassName)}>{children}</div>
      </div>
    </div>
  );
}
