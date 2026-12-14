/* Chip primitive (design system: Chip): the small inline token for a fact about a ticket. The base chip plus the variants
   Chip.Status, Chip.Priority, Chip.Person, Chip.Label, Chip.Waiting, Chip.Stalled, Chip.Attention, Chip.Blocked, Chip.Progress, Chip.Link, Chip.Delivery, Chip.Step and Chip.Check. Domain values use the API's spelling (in_progress,
   normal); the kit and the icon sprite spell them progress and medium, mapped here. */
import { Children, isValidElement, type ComponentPropsWithoutRef, type ReactNode } from "react";
import { Link, type LinkProps } from "react-router-dom";
import type { DeliveryOut, DeliveryState, LabelColor, PrincipalKind, Priority, ProgressKind, Resolution, Status } from "../../api/types";
import { useT } from "../../i18n";
import { Avatar } from "../Avatar";
import { Icon, type IconName } from "../Icon";
import { cx } from "./cx";

export const kitStatus = (s: Status) => (s === "in_progress" ? "progress" : s);
export const kitPriority = (p: Priority) => (p === "normal" ? "medium" : p);

type SpanProps = Omit<ComponentPropsWithoutRef<"span">, "children">;

/* An Avatar is bigger than a chip's icon slot and carries an agent dot that sticks out of its box: put flush in a base chip it
   touches the border (CL-34, CL-39). A person goes in `Chip.Person`, which sizes and insets it; the base chip refuses an Avatar
   as its `icon` or anywhere in its content (in development and in tests; a source scan test in Chip.test.tsx fails on any `<Avatar` inside a base chip). */
function holdsAvatar(node: ReactNode): boolean {
  return Children.toArray(node).some(
    (child) => isValidElement<{ children?: ReactNode }>(child) && (child.type === Avatar || holdsAvatar(child.props.children)),
  );
}
function refuseAvatar(icon: ReactNode, children: ReactNode) {
  if (import.meta.env.DEV && (holdsAvatar(icon) || holdsAvatar(children)))
    throw new Error("Chip: an Avatar does not belong in a base chip, as its icon or its content. Use <Chip.Person person={{ kind, displayName }}> (CL-39).");
}

/* With an `href` the base chip is a plain anchor (`a.chip`), e.g. a jump link to another part of the page. */
/* A chip cuts a long text with an ellipsis (kit.css `.chip`): a plain-text chip carries the whole text as its title, unless the caller gave one. */
const textTitle = (children: ReactNode) => (typeof children === "string" ? children : undefined);

/* `tone` (CL-664): the look-modifiers the kit has for the base chip, each ONE class after `chip` (then `className`): `warn` (`.chip-warn`: a fact to look at: a stale
   report, an admin key, a refused status, the repo that releases), `prepared` (`.chip-prepared`: a ticket held back for a hand-off) and `delivery` (`.chip-delivery`: the state of a
   delivery; `Chip.Delivery` uses it) and `milestone` (`.chip-milestone`: the milestone a ticket belongs to). */
export type ChipTone = "warn" | "prepared" | "delivery" | "milestone";

function ChipRoot({ children, icon, className, href, tone, ...rest }: SpanProps & { children: ReactNode; icon?: ReactNode; href?: string; tone?: ChipTone }) {
  refuseAvatar(icon, children);
  if (href !== undefined)
    return (
      <a className={cx("chip", tone && `chip-${tone}`, className)} href={href} title={textTitle(children)} {...(rest as object)}>
        {icon}
        <span>{children}</span>
      </a>
    );
  return (
    <span className={cx("chip", tone && `chip-${tone}`, className)} title={textTitle(children)} {...rest}>
      {icon}
      <span>{children}</span>
    </span>
  );
}

/** Status: icon shape first, colour second, then the label. `iconOnly` is the compact icon for dense rows; `decorative` drops
    its name where a neighbouring heading already carries it. `resolution="rejected"` (CL-89) is a Done ticket a person closed as
    won't do: same chip, variant `chip-rejected` (x icon, dashed, muted), labelled "Rejected" — every place that shows a ticket's
    status passes the ticket's `resolution`. */
function StatusChip({ value, label, iconOnly, decorative, resolution }: { value: Status; label?: string; iconOnly?: boolean; decorative?: boolean; resolution?: Resolution | null }) {
  const { t } = useT();
  const rejected = value === "done" && resolution === "rejected";
  const text = label ?? (rejected ? t("resolution.rejected") : t(`status.${value}`));
  const icon = <Icon name={rejected ? "x" : (`st-${kitStatus(value)}` as IconName)} />;
  const mark = rejected ? { "data-resolution": "rejected" } : {};
  if (iconOnly && decorative) return <span className="status-icon" data-status={kitStatus(value)} {...mark}>{icon}</span>;
  if (iconOnly)
    return (
      <span className="status-icon" data-status={kitStatus(value)} {...mark} title={text}>
        {icon}
        <span className="sr-only">{text}</span>
      </span>
    );
  return (
    <span className={cx("chip chip-status", rejected && "chip-rejected")} data-status={kitStatus(value)} {...mark}>
      {icon}
      <span>{text}</span>
    </span>
  );
}

/** Priority: a bars glyph. `bare` is the inline indicator without a chip frame; its label is for screen readers unless `showLabel`. */
function PriorityChip({ value, label, bare, showLabel }: { value: Priority; label?: string; bare?: boolean; showLabel?: boolean }) {
  const { t } = useT();
  const text = label ?? t(`priority.${value}`);
  const icon = <Icon name={`pr-${kitPriority(value)}` as IconName} />;
  if (bare)
    return (
      <span className="priority" data-priority={kitPriority(value)} title={text}>
        {icon}
        <span className={showLabel ? undefined : "sr-only"}>{text}</span>
      </span>
    );
  return (
    <span className="chip chip-priority" data-priority={kitPriority(value)}>
      {icon}
      <span>{text}</span>
    </span>
  );
}

/** A person, an agent or the system: the avatar at the size and inset the chip is built for (`.chip-person`: 4px taller than a fact
    chip, avatar inset from the border so an agent's dot stays inside it), then `children` (default: the name). `iconOnly` (CL-549, the
    variant `chip-icon`): a square box the height of the chip with the avatar centred in it and no label; the name is its accessible
    label and its tooltip. A dense row asks for it explicitly, so a chip is never squeezed into a half-empty box by its column. */
function PersonChip({ person, children, className, iconOnly, ...rest }: SpanProps & { person: { kind: PrincipalKind; displayName: string }; children?: ReactNode; iconOnly?: boolean }) {
  if (iconOnly)
    return (
      <span className={cx("chip chip-person chip-icon", className)} role="img" aria-label={person.displayName} title={person.displayName} {...rest}>
        <Avatar kind={person.kind} name={person.displayName} size="xs" />
      </span>
    );
  return (
    <span className={cx("chip chip-person", className)} {...rest}>
      <Avatar kind={person.kind} name={person.displayName} size="xs" />
      <span>{children ?? person.displayName}</span>
    </span>
  );
}

/** A dot in a palette tone, then the name. */
function LabelChip({ children, tone, title }: { children: ReactNode; tone: LabelColor; title?: string }) {
  return (
    <span className="chip chip-label" data-tone={tone} title={title ?? textTitle(children)}>
      <span>{children}</span>
    </span>
  );
}

/** Who a ticket waits on; `me` when that is the signed-in user, `human` when it is a person who is not (tangerine). */
function WaitingChip({ children, me, human }: { children: ReactNode; me?: boolean; human?: boolean }) {
  return (
    <span className="chip chip-waiting" data-me={me ? "" : undefined} data-human={human ? "" : undefined}>
      <span>{children}</span>
    </span>
  );
}

/** CL-272: an agent put questions to a person and nobody has answered yet: a playful chip with a question mark (never an alarm). `mine`: the questions are for the signed-in person (accent). */
function QuestionsChip({ children, mine, title }: { children: ReactNode; mine?: boolean; title?: string }) {
  return (
    <span className="chip chip-questions" data-mine={mine ? "" : undefined} title={title}>
      <Icon name="help" size="sm" />
      <span>{children}</span>
    </span>
  );
}

/** Watchdog: nobody has worked on an In progress ticket for a while (muted, dashed, clock icon). */
function StalledChip({ children, title }: { children: ReactNode; title?: string }) {
  return (
    <span className="chip chip-stalled" title={title}>
      <Icon name="clock" size="sm" />
      <span>{children}</span>
    </span>
  );
}

/** Watchdog: an agent is blocked on an approval dialog (coral, solid, alert icon). */
function AttentionChip({ children, title }: { children: ReactNode; title?: string }) {
  return (
    <span className="chip chip-attention" title={title}>
      <Icon name="alert" size="sm" />
      <span>{children}</span>
    </span>
  );
}

/** Blocked by another ticket until that one reaches Review (CL-44): muted, solid border, clock icon. */
function BlockedChip({ children, title }: { children: ReactNode; title?: string }) {
  return (
    <span className="chip chip-blocked" title={title}>
      <Icon name="clock" size="sm" />
      <span>{children}</span>
    </span>
  );
}

/** A progress line's kind (start, update, done, question): the label and the tint come from `kind`. */
function ProgressChip({ kind, children }: { kind: ProgressKind; children: ReactNode }) {
  return (
    <span className="chip chip-progress" data-kind={kind}>
      <span>{children}</span>
    </span>
  );
}

/* A typed link: `type` selects the tint (`data-link`); type icon, key, title and state are optional parts. An `href`
   makes it an anchor, `to` a router Link, neither a span. */
type LinkChipProps = {
  type: string;
  linkKey?: string;
  title?: ReactNode;
  state?: string;
  icon?: ReactNode;
  /** Tooltip. */
  hint?: string;
  /** The accessible name when it is more than the visible parts (a key with its title and state). */
  label?: string;
  /** `chip-link-inline`: a link chip in running text (a ticket key in a comment), never taller than its line. */
  inline?: boolean;
  testId?: string;
  /** Pointer, focus and `aria-describedby` handlers of a hover card on the link (CL-114). */
  extra?: Pick<React.AnchorHTMLAttributes<HTMLAnchorElement>, "onPointerEnter" | "onPointerLeave" | "onFocus" | "onBlur" | "aria-describedby">;
} & ({ to: LinkProps["to"]; href?: undefined } | { href: string; to?: undefined; target?: string; rel?: string } | { to?: undefined; href?: undefined });

function LinkChip(props: LinkChipProps) {
  const { type, linkKey, title, state, icon, hint, label, inline, testId, extra, to, href } = props;
  const { target, rel } = props as { target?: string; rel?: string };
  const body = (
    <>
      {icon ? <span className="link-type" aria-hidden="true">{icon}</span> : null}
      {linkKey ? <span className="link-key">{linkKey}</span> : null}
      {title ? <span className="link-title">{title}</span> : null}
      {state ? <span className="link-state">{state}</span> : null}
    </>
  );
  const common = { className: cx("chip chip-link", inline && "chip-link-inline"), "data-link": type, title: hint, "aria-label": label, "data-testid": testId };
  if (to !== undefined) return <Link {...common} {...extra} to={to}>{body}</Link>;
  if (href !== undefined) return <a {...common} href={href} target={target} rel={rel}>{body}</a>;
  return <span {...common}>{body}</span>;
}

/** Delivery variant from the kit. Chat deliveries have a null ticketId; the chip reads only state. */
function DeliveryChip({ delivery, answeredAt }: { delivery: Pick<DeliveryOut, "state" | "ticketId">; answeredAt?: string | null }) {
  const { t } = useT();
  const state = answeredAt ? "answered" : delivery.state;
  const icons: Record<DeliveryState | "answered", IconName> = {
    pending: "clock", claimed: "arrow-right", forwarded: "check", uncertain: "help",
    unroutable: "alert", obsolete: "x", answered: "check",
  };
  return (
    <ChipRoot tone="delivery" data-state={state} icon={<Icon name={icons[state]} size="sm" />}>
      {state === "answered" ? t("agents.chat.answered") : t(`delivery.${state}`)}
    </ChipRoot>
  );
}

export type StepState = "pending" | "current" | "done" | "skipped";

/** One step of a wizard, `chip-step` (O4, CL-79). Put it in an `<li>` of `<ol className="chip-steps">`. `pending` and `current` show
    `number` in a ring (the current one is `aria-current="step"`), `done` the check and `skipped` a dash; the label stays in the DOM
    as text and is the only part a phone keeps for the current step, so the state is also said to screen readers (", done"). A done
    or skipped step with `onSelect` is an anchor that goes back to it. */
function StepChip({ state, number, children, sub, onSelect, href = "#" }: { state: StepState; number: number; children: ReactNode; /** A small line after the label (`span.chip-step-sub`), before the state said to screen readers. */ sub?: ReactNode; onSelect?: () => void; href?: string }) {
  const { t } = useT();
  const said = state === "done" ? t("chip.step.done") : state === "skipped" ? t("chip.step.skipped") : "";
  const body = (
    <>
      {state === "done" ? <Icon name="check" /> : state === "skipped" ? <Icon name="dash" /> : <span className="chip-step-num" aria-hidden="true">{number}</span>}
      <span className="chip-step-label">
        {children}
        {sub === undefined ? null : <span className="chip-step-sub">{sub}</span>}
        <span className="sr-only">{said}</span>
      </span>
    </>
  );
  const common = { className: "chip chip-step", "data-state": state } as const;
  if ((state === "done" || state === "skipped") && onSelect)
    return (
      <a {...common} href={href} onClick={(e) => { e.preventDefault(); onSelect(); }}>
        {body}
      </a>
    );
  return (
    <span {...common} aria-current={state === "current" ? "step" : undefined}>
      {body}
    </span>
  );
}

export type CheckState = "ok" | "missing" | "signin" | "unknown" | "checking";

/** The result of one check on the machine, `chip-check` (O4): each state has its own icon, the text stays the plain text colour.
    `meta` is the version or the age (`.chip-meta`). */
function CheckChip({ state, children, meta }: { state: CheckState; children: ReactNode; meta?: ReactNode }) {
  const icons = { ok: "check", missing: "x", signin: "key", unknown: "help" } as const;
  return (
    <span className="chip chip-check" data-state={state}>
      {state === "checking" ? <span className="spinner" aria-hidden="true" /> : <Icon name={icons[state]} size="sm" />}
      <span>{children}</span>
      {meta ? <span className="chip-meta">{meta}</span> : null}
    </span>
  );
}

/** The label of an arrow on the Automations graph (CL-496, `.chip-edge`, a Chip variant that is a button): a state dot, the name, then the state after a rule. `step="secondary"` is a later step of the
    same automation (dashed); `master="off"` is the project's switch off (lowered). Click opens the automation. */
function EdgeChip({ state, step, selected, master, stateLabel, children, className, ...rest }: Omit<ComponentPropsWithoutRef<"button">, "children"> & { state: "on" | "off" | "draft" | "proposed"; step?: "primary" | "secondary"; selected?: boolean; master?: "on" | "off"; stateLabel?: string; children: ReactNode }) {
  return (
    <button type="button" className={cx("chip chip-edge", className)} data-state={state} data-step={step} data-selected={selected ? "" : undefined} data-master={master} {...rest}>
      <span className="state-dot" data-state={state} />
      <span>{children}</span>
      {stateLabel ? <span className="chip-edge-state">{stateLabel}</span> : null}
    </button>
  );
}

/** The tones of `Chip.Dot` (CL-695): the five states of an agent (working, idle, done, blocked, unknown) and the two of an unsent input (typed, maybe). */
export type DotTone = "working" | "idle" | "done" | "blocked" | "unknown" | "typed" | "maybe";

/** A state as a dot and a word (`.chip-dot`, CL-695): the dot's colour and the chip's tint carry the state, the label carries the words (never colour alone). The label is the chip's only text. */
function DotChip({ tone, children, className, ...rest }: SpanProps & { tone: DotTone; children: ReactNode }) {
  return (
    <span className={cx("chip chip-dot", className)} {...rest} data-tone={tone}>
      <span>{children}</span>
    </span>
  );
}

export const Chip = Object.assign(ChipRoot, {
  Dot: DotChip,
  Edge: EdgeChip,
  Step: StepChip,
  Check: CheckChip,
  Status: StatusChip,
  Priority: PriorityChip,
  Person: PersonChip,
  Label: LabelChip,
  Waiting: WaitingChip,
  Questions: QuestionsChip,
  Stalled: StalledChip,
  Attention: AttentionChip,
  Blocked: BlockedChip,
  Progress: ProgressChip,
  Link: LinkChip,
  Delivery: DeliveryChip,
});
