/* Button primitive (design system: Button). One `.btn` with at most one variant class (`avatar` and `toolbar` are the two
   toggle looks with their own class); `to` renders a router Link and
   `href` an anchor with the same look. `avatar` is the avatar toggle variant (`.avatar-toggle`, aria-pressed). */
import type { AnchorHTMLAttributes, ButtonHTMLAttributes, ReactNode, Ref } from "react";
import { Link, type LinkProps } from "react-router-dom";
import { cx } from "./cx";

export type ButtonVariant = "default" | "primary" | "accent" | "ghost" | "danger" | "link" | "avatar" | "toolbar" | "strip" | "sort" | "segmented";

interface ButtonOwn {
  /** default: outlined. primary: ink. accent: coral, only the action that sends. ghost: toolbar. danger: destructive. link: looks like an inline text link, for a navigation action inside a message (a toast's "View archive"; usually with `to`). avatar: avatar toggle. toolbar: the editor toolbar's icon toggle (`.toolbar-btn`, use `pressed`). strip: a folded board column, the whole column as one button (`.btn-strip`, CL-129; use `expanded`). sort: the label of a sortable table header (`.btn-sort`, CL-275; inherits the header's type, shows its arrow when sorted or on hover; pass `data-sorted`). segmented: one choice of a row of toggles (`.btn-segmented`, CL-664; use `pressed`; the phone's `.segmented-scroll` rows and the milestone breakdown's switch). */
  variant?: ButtonVariant;
  /** md = 36px (default), sm = 28px. */
  size?: "md" | "sm";
  /** Leading icon element, e.g. `<Icon name="plus" size="sm" />`. */
  icon?: ReactNode;
  /** A label that may run over several lines (`.btn-wrap`, CL-695): the Button is as tall as its text needs, at least its size, and the label wraps instead of staying on one line. */
  wrap?: boolean;
  /** Keyboard hint after the label (`.btn-kbd`). */
  kbd?: string;
  /** The resize grip of a floating panel (`.btn-grip`, CL-664): a corner handle on a ghost icon button, emitted after the size and icon classes. */
  grip?: boolean;
  className?: string;
  children?: ReactNode;
  ref?: Ref<HTMLButtonElement>;
}
/* An icon-only button has no visible text, so it must carry an accessible name. */
type IconOnly = { iconOnly?: false } | { iconOnly: true; "aria-label": string };

export type ButtonProps = ButtonOwn &
  IconOnly &
  (
    | (Omit<ButtonHTMLAttributes<HTMLButtonElement>, "className" | "children"> & {
        /** aria-expanded, for a button that opens something. */
        expanded?: boolean;
        /** aria-pressed, for a toggle. */
        pressed?: boolean;
        to?: undefined;
        href?: undefined;
      })
    | (Omit<LinkProps, "className" | "children"> & { to: LinkProps["to"]; href?: undefined })
    | (Omit<AnchorHTMLAttributes<HTMLAnchorElement>, "className" | "children"> & { href: string; to?: undefined })
  );

export function Button(props: ButtonProps) {
  const { variant = "default", size = "md", icon, iconOnly, kbd, grip, wrap, className, children, ...rest } = props;
  const cls =
    variant === "avatar"
      ? cx("avatar-toggle", className)
      : variant === "toolbar"
        ? cx("toolbar-btn", className)
        : cx("btn", variant !== "default" && variant !== "segmented" && `btn-${variant}`, size === "sm" && "btn-sm", iconOnly && "btn-icon", wrap && "btn-wrap", variant === "segmented" && "btn-segmented", grip && "btn-grip", className);
  // `segmented` keeps its class after the size and icon classes, where the call sites had written it by hand (`btn btn-sm btn-segmented`): the emitted string is the same.
  const inner = (
    <>
      {icon}
      {iconOnly ? null : children}
      {kbd ? <span className="btn-kbd">{kbd}</span> : null}
    </>
  );
  if (rest.to !== undefined)
    return (
      <Link className={cls} {...(rest as LinkProps)}>
        {inner}
      </Link>
    );
  if (rest.href !== undefined)
    return (
      <a className={cls} {...(rest as AnchorHTMLAttributes<HTMLAnchorElement>)}>
        {inner}
      </a>
    );
  const { type = "button", expanded, pressed, ...button } = rest as ButtonHTMLAttributes<HTMLButtonElement> & { expanded?: boolean; pressed?: boolean };
  return (
    <button className={cls} type={type} aria-expanded={expanded} aria-pressed={pressed} {...button}>
      {inner}
    </button>
  );
}
