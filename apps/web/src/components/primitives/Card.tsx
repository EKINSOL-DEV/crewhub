/* Card primitive (design system: Card): a bounded thing. Parts are Card.Header (title left, one small action right),
   Card.Body and Card.Footer. `variant="kanban"` is the compact board card (`.kcard`); `as` picks the element, so a
   board card can be the router Link that is also its drag handle. */
import { createContext, useContext, type ComponentPropsWithRef, type ElementType, type ReactNode } from "react";
import { Icon } from "../Icon";
import { cx } from "./cx";

/* `variant="checklist"` is the tutorial checklist (CL-43 O8a, `.card-checklist`: docked bottom right, collapsible).
   `variant="column-collapsed"` is a board column folded to a strip (CL-129, `.column.column-collapsed`: one button, a drop target).
   `variant="diagram"` is a Mermaid diagram in a description or comment (CL-122, `.card-diagram`: a figure with the picture, and the source on a toggle).
   `variant="peek"` is the floating latest-activity card of the board (CL-87, `.card-peek`).
   `variant="wizard"` is the New project wizard (CL-79, `.card-wizard`: a multi-step form in one Card; its parts are the `.wizard-*` classes of the kit).
   `variant="accordion"` is a card that folds (CL-115, `.card.card-accordion`): a native `<details>` with a `Card.Summary` as its one toggle,
   collapsed unless `open` is set; keyboard and screen readers come with the element (the New ticket page's "Advanced").
   `variant="chart"` (`.card-chart`, the burn-up), `"chat"` (`.card-chat`, the docked chat), `"float"` (`.card-float`, a transient floating panel that is not a dialog), `"graph-panel"` (`.card-graph-panel`),
   `"media"` (`.card-media`, a picture with its hover actions, `as="figure"`), `"node"` (`.card-node`, a node of the automations graph) and `"sheet"` (`.card-sheet`, the phone's bottom sheet) and `"state"` (`.card-state`, a Card that is one line of state) are class-only kit cards: each is `.card` plus its own class (CL-664).
   `variant="notice"` is the watchdog notice (`.card.card-notice`, with `state` = stalled | attention as `data-state`).
   A Card inside a `CardFoldContext` (CL-525: the cards of the ticket page's side column) is that same accordion without asking for it: a native `<details>`, open unless
   `folded`, whose `Card.Header` is its `Card.Summary` (chevron + the heading). Whatever sits inside the card does not inherit the fold (the context is cleared below it). */
export interface CardFold { folded: boolean; onFold: (folded: boolean) => void }
export const CardFoldContext = createContext<CardFold | null>(null);
const InFold = createContext(false); /* true in the folding card itself (its Header is the Summary), false below its Body */
type CardOwn<T extends ElementType> = { as?: T; variant?: "accordion" | "chart" | "chat" | "checklist" | "column-collapsed" | "diagram" | "float" | "graph-panel" | "kanban" | "media" | "node" | "notice" | "peek" | "sheet" | "state" | "wizard"; state?: "stalled" | "attention"; /** Edge to edge (`.card-bleed`, CL-695): square corners and no side borders, for a Card that takes the whole width of its screen. */ bleed?: boolean; /** The first and largest card of a screen (`.card-feature`, CL-695): a roomier body (`--space-6`), also in the bodies of the cards inside it. */ feature?: boolean; open?: boolean /* accordion only */ };
export type CardProps<T extends ElementType = "div"> = CardOwn<T> & Omit<ComponentPropsWithRef<T>, keyof CardOwn<T>>;

function CardRoot<T extends ElementType = "div">({ as, variant, state, bleed, feature, open, className, children, ...rest }: CardProps<T>) {
  const fold = useContext(CardFoldContext);
  if (fold && !variant) {
    const { onToggle: own, ...more } = rest as { onToggle?: (e: React.SyntheticEvent<HTMLDetailsElement>) => void };
    return (
      <details
        className={cx("card card-accordion", className as string | undefined)}
        open={!fold.folded}
        onToggle={(e) => { own?.(e); if (e.currentTarget.open === fold.folded) fold.onFold(!e.currentTarget.open); }}
        {...(more as object)}
      >
        <CardFoldContext.Provider value={null}><InFold.Provider value={true}>{children}</InFold.Provider></CardFoldContext.Provider>
      </details>
    );
  }
  const Tag: ElementType = as ?? (variant === "accordion" ? "details" : "div");
  const base = variant === "diagram" ? "card card-diagram" : variant === "column-collapsed" ? "column column-collapsed" : variant === "kanban" ? "kcard" : variant === "notice" ? "card card-notice" : variant === "peek" ? "card card-peek" : variant === "wizard" ? "card card-wizard" : variant === "checklist" ? "card card-checklist" : variant === "accordion" ? "card card-accordion" : variant === "chart" || variant === "chat" || variant === "float" || variant === "graph-panel" || variant === "media" || variant === "node" || variant === "sheet" || variant === "state" ? `card card-${variant}` : "card";
  return <Tag className={cx(base, bleed && "card-bleed", feature && "card-feature", className as string | undefined)} data-state={state} {...(variant === "accordion" ? { open } : {})} {...rest}>{children}</Tag>;
}

interface HeaderProps {
  title: ReactNode;
  /** id of the heading, for `aria-labelledby` on the card. */
  titleId?: string;
  action?: ReactNode;
  headingLevel?: 2 | 3;
  /** Extra class of the heading (the wizard's `wizard-title`). */
  titleClassName?: string;
  /** The heading can take focus by script (`tabIndex=-1`): where focus goes when the control that had it is disabled by its own action. */
  titleFocusable?: boolean;
  /** Below the heading row (the wizard's step chips). */
  children?: ReactNode;
  /** `"none"`: the header's parts WITHOUT a heading (`p.card-title` instead of `h2`/`h3`), for a card that sits at any depth of a text (a diagram in a description or a comment): a heading there would skip levels. The card is named by `aria-labelledby` pointing at `titleId`. */
  heading?: "none";
  /** With `heading="none"`: the element of the header, `header` (the default) or `div` (inside a `figure`). */
  as?: "header" | "div";
}
function Header({ title, titleId, action, headingLevel = 2, titleClassName, titleFocusable, children, heading, as }: HeaderProps) {
  const Heading = `h${headingLevel}` as "h2" | "h3";
  const inFold = useContext(InFold);
  if (heading === "none") {
    const Box = as ?? "header";
    return (
      <Box className="card-header">
        <p className="card-title" id={titleId}>{title}</p>
        {action}
        {children}
      </Box>
    );
  }
  if (inFold) {
    return (
      <Summary>
        <Heading className={cx("card-title", titleClassName)} id={titleId}>{title}</Heading>
      </Summary>
    );
  }
  return (
    <header className="card-header">
      <Heading className={cx("card-title", titleClassName)} id={titleId} tabIndex={titleFocusable ? -1 : undefined}>
        {title}
      </Heading>
      {action}
      {children}
    </header>
  );
}

/* `as="form"` is a body that IS the form (one element: a form whose fields are the card's body, `form.card-body`); the default is the `div`. */
type BodyProps = (({ as?: "div" } & ComponentPropsWithRef<"div">) | ({ as: "form" } & ComponentPropsWithRef<"form">)) & { /** A body with less room round its content (`.card-body-compact`, CL-695): `--space-2` above and below, `--space-3` at the sides, for a card that is a line or two in a small place (the pinned request, the phone's latest-activity dock). */ compact?: boolean };
/* The heading a card keeps in its BODY (an empty state, a confirmation): the same `h2`/`h3.card-title` `Card.Header` draws for its title, at `level` 2 or 3; a `ref`, `tabIndex` and the rest pass through. */
function Title({ level = 2, className, ...rest }: ComponentPropsWithRef<"h2"> & { level?: 2 | 3 }) {
  const Heading = `h${level}` as "h2" | "h3";
  return <Heading {...rest} className={cx("card-title", className)} />;
}

function Body({ as, compact, className, children, ...rest }: BodyProps) {
  const Tag = (as ?? "div") as ElementType;
  return <Tag className={cx("card-body", compact && "card-body-compact", className)} {...rest}><InFold.Provider value={false}>{children}</InFold.Provider></Tag>;
}

function Footer({ className, ...rest }: ComponentPropsWithRef<"footer">) {
  return <footer className={cx("card-footer", className)} {...rest} />;
}

/* The toggle of an accordion Card: the summary row, a chevron that turns when open, the title (`title`, or written by the caller) and what follows it (a count chip). */
function Summary({ title, children, className, ...rest }: Omit<ComponentPropsWithRef<"summary">, "title"> & { /** The title word of the toggle (`span.card-title`), before what follows it. */ title?: ReactNode }) {
  return (
    <summary className={cx("card-accordion-summary", className)} {...rest}>
      <Icon name="chevron-right" size="sm" className="card-accordion-chevron" />
      {title === undefined ? null : <span className="card-title">{title}</span>}
      {children}
    </summary>
  );
}

/* A line of state inside a card (CL-695, `.card-state`): loading, empty, failed, or the help sentence above a list. A `<p>` with the kit's padding, muted colour and small size. */
function State({ className, ...rest }: ComponentPropsWithRef<"p">) {
  return <p className={cx("card-state", className)} {...rest} />;
}

export const Card = Object.assign(CardRoot, { Header, Body, Footer, Summary, Title, State });
