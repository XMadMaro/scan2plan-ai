import { cva, type VariantProps } from "class-variance-authority";
import * as React from "react";
import { cn } from "@/lib/utils";

const buttonVariants = cva(
  "inline-flex shrink-0 items-center justify-center gap-1.5 whitespace-nowrap rounded border text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 focus-visible:ring-offset-1 disabled:pointer-events-none disabled:opacity-45 cursor-pointer",
  {
    variants: {
      variant: {
        default: "border-blue-700 bg-blue-600 text-white hover:bg-blue-700",
        secondary: "border-slate-300 bg-white text-slate-800 hover:bg-slate-100",
        graphite: "border-slate-700 bg-slate-800 text-slate-100 hover:bg-slate-700",
        ghost: "border-transparent bg-transparent text-slate-700 hover:bg-slate-200/70",
        ghostDark: "border-transparent bg-transparent text-slate-200 hover:bg-slate-700 hover:text-white",
        destructive: "border-red-700 bg-red-600 text-white hover:bg-red-700",
        outlineDanger: "border-red-300 bg-red-50 text-red-700 hover:bg-red-100",
      },
      size: {
        default: "h-7 px-2.5",
        sm: "h-6 px-2 text-[11px]",
        lg: "h-8 px-3.5 text-xs",
        icon: "h-7 w-7 p-0",
      },
    },
    defaultVariants: {
      variant: "secondary",
      size: "default",
    },
  },
);

export interface ButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {}

export const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant, size, type = "button", ...props }, ref) => (
    <button
      ref={ref}
      type={type}
      className={cn(buttonVariants({ variant, size }), className)}
      {...props}
    />
  ),
);
Button.displayName = "Button";
