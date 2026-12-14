/* CL-474 slice 10: the pieces of a phone's step-by-step flow (setup, onboarding, the guided road).
   - `PhoneFlow` tells the shared step components that they are drawn on a phone: a shell command is NOT shown there (it cannot be run on a phone; the
     computer's own screen has it), the state of each tool is. `CommandOnly` hides what is only a command, `CommandsOnComputer` says so in one line.
   - `StepBar` is the thin bar of steps (instead of six empty boxes); `PhoneScreen` is the page chrome outside the shell (setup, the road): the kit's
     `.appbar` on top, the body, the one action at the bottom. */
import { createContext, useContext, type ReactNode } from "react";
import { useT } from "../i18n";
import "./flow.css";

const FlowContext = createContext(false);
export const PhoneFlow = FlowContext.Provider;
export const usePhoneFlow = (): boolean => useContext(FlowContext);

/** A shell command: drawn on a desktop, left out on a phone. */
export function CommandOnly({ children }: { children: ReactNode }) {
  return usePhoneFlow() ? null : <>{children}</>;
}

/** What starts, runs or installs something on a computer: drawn on a desktop, left out on a phone (a phone starts nothing on a computer; the step shows its state
    and `CommandsOnComputer` says to do it there). Pure reads (Retry, Recheck of a list) are not wrapped. */
export function ComputerOnly({ children }: { children: ReactNode }) {
  return usePhoneFlow() ? null : <>{children}</>;
}

/** One line on a phone where the commands and the buttons that start something would stand. */
export function CommandsOnComputer() {
  const { t } = useT();
  return usePhoneFlow() ? <p className="hint" data-testid="phone-commands-note">{t("flow.phone.commands")}</p> : null;
}

/** The action bar at the foot of a phone form or step flow (the builder's, the onboarding's, the forms'): one row, sticky above the menu-bar, full width. The order is the same everywhere:
    the way out or back (a default Button) on the left, the ONE primary Button on the right. `label` names the group for a screen reader. `hint` (the "what is missing" line of a form) is a first row over the full width, inside the bar, so it stays in view next to the switched-off button; with none (`undefined`) the bar is just the buttons. Styles: `.phone-flow-actions` in flow.css. */
export function FormActions({ label, children, hint }: Readonly<{ label: string; children: ReactNode; hint?: ReactNode }>) {
  if (hint === undefined) return <div className="phone-flow-actions" role="group" aria-label={label}>{children}</div>;
  return (
    <div className="phone-flow-actions phone-flow-hinted" role="group" aria-label={label}>
      <div className="phone-flow-hint">{hint}</div>
      <div className="phone-flow-row">{children}</div>
    </div>
  );
}

export type StepState = "done" | "skipped" | "current" | "pending";

/** The thin step bar: one segment per step; the state is also said in words for a screen reader. */
export function StepBar({ label, steps }: { label: string; steps: readonly { name: string; state: StepState }[] }) {
  const { t } = useT();
  return (
    <ol className="phone-stepbar" aria-label={label}>
      {steps.map((s, i) => (
        <li key={i} data-state={s.state}>
          <span className="sr-only">{t("flow.phone.stepState", { name: s.name, state: t(`flow.phone.state.${s.state}`) })}</span>
        </li>
      ))}
    </ol>
  );
}

/** A page outside the shell (no app bar of its own there): the kit's `.appbar` with a title and a small line, the body, and the one action at the bottom. */
export function PhoneScreen({ title, sub, mark, action, steps, stepLabel, children, footer }: { title: string; sub?: string; /** CL-582: the brand circle, drawn before the title of the first-start screens. */ mark?: ReactNode; action?: ReactNode; steps?: readonly { name: string; state: StepState }[]; stepLabel?: string; children: ReactNode; footer?: ReactNode }) {
  return (
    <div className="phone-screen" data-testid="phone-screen">
      <header className="appbar">
        {mark ? (
          <p className="appbar-title appbar-brand">{mark}<span>{title}{sub ? <small>{sub}</small> : null}</span></p>
        ) : (
          <p className="appbar-title">{title}{sub ? <small>{sub}</small> : null}</p>
        )}
        {action}
      </header>
      {steps ? <StepBar label={stepLabel ?? ""} steps={steps} /> : null}
      <main className="phone-screen-body">{children}</main>
      {footer ? <div className="phone-actions">{footer}</div> : null}
    </div>
  );
}
