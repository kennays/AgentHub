import type { AnchorHTMLAttributes, ButtonHTMLAttributes, ReactNode } from "react";
import { Loader2 } from "lucide-react";

export type ButtonVariant = "secondary" | "primary" | "ghost" | "danger" | "active-soft";
export type ButtonSize = "sm" | "md";

interface BaseProps {
  variant?: ButtonVariant;
  size?: ButtonSize;
  icon?: ReactNode;
  loading?: boolean;
}

function buildBtnClass(variant: ButtonVariant = "secondary", size: ButtonSize = "md", extra?: string): string {
  const classes = ["ui-btn", size === "sm" ? "ui-btn-sm" : "ui-btn-md"];
  if (variant === "primary") classes.push("ui-btn-primary");
  else if (variant === "ghost") classes.push("ui-btn-ghost");
  else if (variant === "danger") classes.push("ui-btn-danger");
  else if (variant === "active-soft") classes.push("ui-btn-active-soft");
  if (extra) classes.push(extra);
  return classes.join(" ");
}

export function Button({
  variant = "secondary",
  size = "md",
  icon,
  loading = false,
  className,
  disabled,
  children,
  type = "button",
  ...rest
}: ButtonHTMLAttributes<HTMLButtonElement> & BaseProps) {
  return (
    <button
      type={type}
      className={buildBtnClass(variant, size, className)}
      disabled={disabled || loading}
      {...rest}
    >
      {loading ? <Loader2 size={13} className="spin" /> : icon}
      {children}
    </button>
  );
}

export function LinkButton({
  variant = "secondary",
  size = "md",
  icon,
  className,
  children,
  ...rest
}: AnchorHTMLAttributes<HTMLAnchorElement> & Omit<BaseProps, "loading">) {
  return (
    <a className={buildBtnClass(variant, size, className)} {...rest}>
      {icon}
      {children}
    </a>
  );
}
