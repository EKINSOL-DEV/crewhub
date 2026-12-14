/* Field primitive (design system: Field): label + one control (input, select or textarea) + hint or error. `control="checkbox"` is
   the variant where the label wraps the box (`.label-option`) and its content can be a chip. The label is
   always present; `hideLabel` keeps it for assistive tech. An `error` is a live region (`role="alert"`): it is announced when it appears or changes. `inline` drops the column wrapper and the label style so the caller
   can lay label and control in a row; `bare` drops the control's own look (for a control that a parent frames, like quick-ask).
   `autoGrow` is the textarea variant `.textarea-grow` (a message box): one line tall at rest, it grows with its content up to
   the kit's max height and only then scrolls, so a short message never shows a scrollbar. */
import { useEffect, useId, useLayoutEffect, useRef, useState, type ChangeEvent, type ComponentPropsWithRef, type ReactNode, type Ref } from "react";
import { useT } from "../../i18n";
import { Icon } from "../Icon";
import { Button } from "./Button";
import { cx } from "./cx";

interface FieldOwn {
  label: ReactNode;
  hideLabel?: boolean;
  hint?: ReactNode;
  /** Replaces the hint, in `danger`, and marks the control aria-invalid. */
  error?: ReactNode;
  inline?: boolean;
  bare?: boolean;
  /** Textarea only: grow with the content up to the max height, then scroll. */
  autoGrow?: boolean;
  /** Input and textarea only: keep the caret when the owner stores the value late (see `useEchoValue`). Never with a normalising owner. */
  echo?: boolean;
  /** Class of the wrapper; `controlClassName` is for the control. */
  className?: string;
  controlClassName?: string;
}
/* Field variant `custom` (CL-664): the Field's column wrapper and label for content that is not one native control; the caller's `children` are the content. Each option says what it is FOR:
   `label` is the text above the content (`span.label`); no label at all is a plain field-height wrapper (`div.field`) around one child. `labelId` is the id of that label, for a composite control
   (a rich-text editor) whose own markup points at it with `aria-labelledby`. `group` is ONE label over several controls: the wrapper is `role="group"` named by the label (it needs `labelId`).
   `spacer` is an empty label, a layout aid and `aria-hidden`, so that a button lines up with the labelled Fields of its row. */
interface CustomOwn {
  control: "custom";
  label?: ReactNode;
  labelId?: string;
  group?: boolean;
  spacer?: boolean;
  className?: string;
  children?: ReactNode;
}
export type FieldProps = CustomOwn | (FieldOwn &
  (
    | ({ control?: "input"; size?: "md" | "sm" } & Omit<ComponentPropsWithRef<"input">, "className" | "size">)
    | ({ control: "file"; size?: "md" | "sm" } & Omit<ComponentPropsWithRef<"input">, "className" | "size" | "type">)
    | ({ control: "select"; size?: "md" | "sm" } & Omit<ComponentPropsWithRef<"select">, "className" | "size">)
    | ({ control: "textarea"; size?: undefined } & Omit<ComponentPropsWithRef<"textarea">, "className" | "size">)
    | ({ control: "checkbox"; size?: undefined } & Omit<ComponentPropsWithRef<"input">, "className" | "size" | "type">)
    | ({ control: "code"; size?: undefined; value: string; copyLabel?: string; copiedText?: string; refusedText?: string } & Omit<ComponentPropsWithRef<"textarea">, "className" | "size" | "value" | "readOnly">)
  ));

/* Field variant `field-code` (O4, CL-43): a command to copy, read-only. The text grows to its lines, wraps, and is selected on click and focus;
   one icon Button copies EXACTLY the text (no prompt, no newline). After the copy the hint line says so (role="status") for a few seconds and
   the icon is the check; when the clipboard is refused the hint says so, in danger, and the text stays selected for Ctrl+C.
   The three sentences (`copyLabel`, `copiedText`, `refusedText`) have defaults (CL-664: the words most command fields already passed, `onboarding.env.copy` / `.copied` / `.refused`);
   a field that says them differently passes its own. */
function CodeField(props: Extract<FieldProps, { control: "code" }>) {
  const { label, hint, hideLabel, value, copyLabel: givenCopyLabel, copiedText: givenCopiedText, refusedText: givenRefusedText, className, id: given, control: _control, size: _size, inline: _inline, bare: _bare, autoGrow: _grow, controlClassName, error: _error, ...rest } = props;
  const { t } = useT();
  const copyLabel = givenCopyLabel ?? t("onboarding.env.copy");
  const copiedText = givenCopiedText ?? t("onboarding.env.copied");
  const refusedText = givenRefusedText ?? t("onboarding.env.refused");
  const auto = useId();
  const id = given ?? auto;
  const noteId = `${id}-note`;
  const area = useRef<HTMLTextAreaElement>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const [state, setState] = useState<"idle" | "copied" | "error">("idle");
  useEffect(() => () => clearTimeout(timer.current), []);
  const select = () => area.current?.select();
  async function copy() {
    clearTimeout(timer.current);
    try {
      await navigator.clipboard.writeText(value);
      setState("copied");
    } catch {
      setState("error");
      select();
    }
    timer.current = setTimeout(() => setState("idle"), 4000);
  }
  const note = state === "copied" ? copiedText : state === "error" ? refusedText : hint;
  return (
    <div className={cx("field field-code", className)}>
      <label className={hideLabel ? "sr-only" : "label"} htmlFor={id}>{label}</label>
      <div className="field-code-row">
        <textarea {...(rest as ComponentPropsWithRef<"textarea">)} ref={area} id={id} className={cx("textarea input-code", controlClassName)} readOnly spellCheck={false} rows={Math.max(1, value.split("\n").length)} value={value} onClick={select} onFocus={select} aria-describedby={note ? noteId : undefined} />
        <Button iconOnly aria-label={copyLabel} icon={<Icon name={state === "copied" ? "check" : "copy"} size="sm" />} onClick={() => void copy()} />
      </div>
      {note ? <div className="hint" id={noteId} role="status" data-state={state === "idle" ? undefined : state}>{note}</div> : null}
    </div>
  );
}

/** The variants that are just a control (`code` has its own component and its own hooks, so a Field never changes its hook count). */
/* The hint of a field that is wrong (CL-695, CL-706): a small alert icon, then the message, in the danger colour (`.hint-error`). The icon is only decoration (aria-hidden), so a screen reader hears the message alone;
   `role="alert"` and the `id` that a control's `aria-describedby` points at pass through. The Field draws it for its own `error`; a screen that shows an error hint outside a Field (the project type page) uses it too. */
export function FieldError({ className, children, ...rest }: ComponentPropsWithRef<"div">) {
  return (
    <div className={cx("hint hint-error", className)} {...rest}>
      <Icon name="alert" />
      <span>{children}</span>
    </div>
  );
}

export function Field(props: FieldProps) {
  return props.control === "code" ? <CodeField {...props} /> : props.control === "custom" ? <CustomField {...props} /> : <PlainField {...props} />;
}

/* `echo` (opt-in, CL-119): for a controlled text control whose owner stores the value asynchronously (the chat draft is a query-cache
   entry). Such an owner rewrites the DOM value with a stale one after each keystroke, and React then puts the caret at the end.
   With `echo` the control shows a local copy, set synchronously in the change handler, so the DOM value is never behind the typed
   text. The owner's value is adopted only when it is one we did not emit (a draft restored, a thread switched, a reset after send);
   the values we did emit are remembered, and an echo older than the last acknowledged one, while newer ones are still in flight,
   is ignored, so a slow owner cannot roll the text back mid-typing. Do NOT use it for an owner that normalises the value
   (lowercase, trim, clamp): the normalised value equals what the owner already holds, so it would never be adopted. Without
   `echo` a Field is stock React. */
function useEchoValue<E extends HTMLInputElement | HTMLTextAreaElement>(on: boolean, value: unknown, onChange: ((e: ChangeEvent<E>) => void) | undefined) {
  const live = on && typeof value === "string";
  const [shown, setShown] = useState(live ? value : "");
  const [seen, setSeen] = useState(value);
  const [track, setTrack] = useState<{ list: string[]; acked: number }>({ list: [], acked: -1 });
  if (live && value !== seen) {
    setSeen(value);
    const at = track.list.lastIndexOf(value);
    const inFlight = track.list.length - 1 > track.acked;
    if (at > track.acked) setTrack({ list: track.list, acked: at });
    else if (at >= 0 && inFlight) {
      /* an echo older than one already acknowledged, with newer text in flight: stale, ignore */
    } else {
      setTrack({ list: [], acked: -1 });
      setShown(value);
    }
  }
  if (!live) return { value: value as string | undefined, onChange };
  return {
    value: shown,
    onChange: (e: ChangeEvent<E>) => {
      const next = e.target.value;
      setTrack((t) => ({ list: [...t.list, next], acked: t.acked }));
      setShown(next);
      onChange?.(e);
    },
  };
}

function EchoInput({ echo, ...props }: ComponentPropsWithRef<"input"> & { echo: boolean }) {
  const { value, onChange, ...rest } = props;
  return <input {...rest} {...useEchoValue<HTMLInputElement>(echo, value, onChange)} />;
}

function EchoTextarea({ grow, echo, ...props }: ComponentPropsWithRef<"textarea"> & { grow: boolean; echo: boolean }) {
  const { value, onChange, ...rest } = props;
  const own = useEchoValue<HTMLTextAreaElement>(echo, value, onChange);
  return grow ? <GrowingTextarea {...rest} {...own} /> : <textarea {...rest} {...own} />;
}

function CustomField({ label, labelId, group, spacer, className, children }: CustomOwn) {
  return (
    <div className={cx("field", className)} role={group ? "group" : undefined} aria-labelledby={group ? labelId : undefined}>
      {spacer ? <span className="label" aria-hidden="true">&nbsp;</span> : label !== undefined ? <span className="label" id={labelId}>{label}</span> : null}
      {children}
    </div>
  );
}

function PlainField(props: Exclude<FieldProps, { control: "code" | "custom" }>) {
  const { label, hideLabel, hint, error, size, inline, bare, autoGrow, echo = false, className, controlClassName, control = "input", ...rest } = props;
  const auto = useId();
  const id = (rest as { id?: string }).id ?? auto;
  const noteId = `${id}-note`;
  const note = error || hint;
  const grow = control === "textarea" && !!autoGrow;
  const describedBy = cx((rest as { "aria-describedby"?: string })["aria-describedby"], note ? noteId : undefined) || undefined;
  if (control === "checkbox") {
    /* The label wraps the box and carries the content (a chip, a name); no column wrapper, no `.input` look. */
    return (
      <>
        <label className={cx("label-option", className)} htmlFor={id}>
          <input {...(rest as ComponentPropsWithRef<"input">)} id={id} type="checkbox" className={controlClassName} aria-describedby={describedBy} aria-invalid={error ? true : undefined} />
          {hideLabel ? <span className="sr-only">{label}</span> : label}
        </label>
        {note ? (
          error ? <FieldError id={noteId} role="alert">{note}</FieldError> : <div className="hint" id={noteId}>{note}</div>
        ) : null}
      </>
    );
  }
  const base = bare ? undefined : control === "file" ? "input input-file" : control;
  const cls = cx(base, grow && "textarea-grow", !bare && size === "sm" && control !== "textarea" && `${control === "file" ? "input" : control}-sm`, controlClassName);
  const common = { id, className: cls || undefined, "aria-describedby": describedBy, "aria-invalid": error ? true : undefined };
  return (
    <div className={cx(!inline && "field", className)}>
      <label className={hideLabel ? "sr-only" : inline ? undefined : "label"} htmlFor={id}>
        {label}
      </label>
      {control === "select" ? (
        <select {...(rest as ComponentPropsWithRef<"select">)} {...common} />
      ) : control === "textarea" ? (
        <EchoTextarea {...(rest as ComponentPropsWithRef<"textarea">)} {...common} grow={grow} echo={echo} />
      ) : (
        control === "file" ? (
          <input {...(rest as ComponentPropsWithRef<"input">)} {...common} type="file" />
        ) : (
          <EchoInput {...(rest as ComponentPropsWithRef<"input">)} {...common} type={(rest as ComponentPropsWithRef<"input">).type} echo={echo} />
        )
      )}
      {note ? (
        error ? <FieldError id={noteId} role="alert">{note}</FieldError> : <div className="hint" id={noteId}>{note}</div>
      ) : null}
    </div>
  );
}

/* The auto-grow textarea keeps the caller's ref and onInput; an uncontrolled one is fitted on every input, and any one
   again when what decides its wrapping changes: its width (a dialog that opens, a narrower window), or its text metrics
   (a web font that finishes loading, a text-size or zoom change) at the very same width. The height is fixed and the
   overflow hidden, so a stale height would clip the text. Every trigger goes through `refit`, which only fits when the
   width or the text metrics differ from the last fit; the fit's own style write therefore cannot start a loop. The font
   events always fit: a loaded font changes the glyph metrics while the computed CSS values stay the same. */
function GrowingTextarea({ ref, onInput, ...rest }: ComponentPropsWithRef<"textarea">) {
  const own = useRef<HTMLTextAreaElement | null>(null);
  const seen = useRef("");
  const setRef = (node: HTMLTextAreaElement | null) => {
    own.current = node;
    return passRef(ref, node);
  };
  useLayoutEffect(() => {
    fitTextarea(own.current);
    seen.current = textShape(own.current);
  }, [rest.value]);
  useEffect(() => {
    const node = own.current;
    if (!node) return;
    seen.current = textShape(node);
    /* `force` is for the font events: the fallback swapped for the loaded font changes the glyph metrics but not
       the computed CSS values `textShape` reads, so the shape guard would wrongly skip the fit. */
    const refit = (force?: boolean) => {
      const shape = textShape(node);
      if (force !== true && shape === seen.current) return;
      seen.current = shape;
      fitTextarea(node);
    };
    const watched = () => refit();
    const stops: (() => void)[] = [];
    if (typeof ResizeObserver !== "undefined") {
      const watch = new ResizeObserver(watched);
      watch.observe(node);
      stops.push(() => watch.disconnect());
    }
    if (typeof MutationObserver !== "undefined") {
      const watch = new MutationObserver(watched);
      const attributes = { attributes: true, attributeFilter: ["style", "class", "lang"] };
      watch.observe(node, attributes);
      watch.observe(document.documentElement, attributes);
      stops.push(() => watch.disconnect());
    }
    const fonts = document.fonts;
    if (fonts) {
      let live = true;
      const fontsDone = () => {
        if (live) refit(true);
      };
      fonts.addEventListener?.("loadingdone", fontsDone);
      stops.push(() => {
        live = false;
        fonts.removeEventListener?.("loadingdone", fontsDone);
      });
      void fonts.ready?.then(fontsDone);
    }
    window.addEventListener("resize", watched);
    stops.push(() => window.removeEventListener("resize", watched));
    const viewport = window.visualViewport;
    viewport?.addEventListener("resize", watched);
    stops.push(() => viewport?.removeEventListener("resize", watched));
    return () => stops.forEach((stop) => stop());
  }, []);
  const input: NonNullable<ComponentPropsWithRef<"textarea">["onInput"]> = (e) => {
    fitTextarea(e.currentTarget);
    onInput?.(e);
  };
  return <textarea {...rest} ref={setRef} onInput={input} />;
}

function passRef<T>(ref: Ref<T> | undefined, node: T | null) {
  if (typeof ref === "function") return ref(node);
  if (ref) ref.current = node;
}

/* What decides where the text wraps: the box width and the font. */
function textShape(field: HTMLTextAreaElement | null) {
  if (!field) return "";
  const s = getComputedStyle(field);
  return [field.offsetWidth, s.fontFamily, s.fontSize, s.fontWeight, s.fontStretch, s.letterSpacing, s.wordSpacing, s.lineHeight, s.paddingLeft, s.paddingRight].join("|");
}

/* scrollHeight leaves the border out and the box is border-box, so the border is added back: without it the box is two
   pixels short of its content and shows a scrollbar at rest (T79). The bar is only switched on past the max height. */
function fitTextarea(field: HTMLTextAreaElement | null) {
  if (!field) return;
  const style = getComputedStyle(field);
  const edge = (parseFloat(style.borderTopWidth) || 0) + (parseFloat(style.borderBottomWidth) || 0);
  const max = parseFloat(style.maxHeight);
  field.style.height = "0px";
  const wanted = field.scrollHeight + edge;
  const over = Number.isFinite(max) && wanted > max;
  field.style.height = `${over ? max : wanted}px`;
  field.toggleAttribute("data-overflow", over);
}
