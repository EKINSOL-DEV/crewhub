/* A labelled single choice (colour, icon) as a chip menu: the Menu primitive's `chip` trigger with radio rows, and a "None" row
   when the value may be empty. The trigger's name says what it is and what is chosen ("Colour: Coral"). */
import type { ReactNode } from "react";
import { useT } from "../../../i18n";
import { Menu } from "../../primitives";

export interface Choice {
  value: string;
  label: string;
  icon?: ReactNode;
}

export function ChoiceMenu({ label, value, choices, onChange, disabled, id }: {
  label: string; value: string | null; choices: Choice[]; onChange: (value: string | null) => void; disabled?: boolean; id?: string;
}) {
  const { t } = useT();
  const current = choices.find((c) => c.value === value);
  const shown = current?.label ?? t("projects.choice.none");
  return (
    <div className="project-choice">
      <span className="project-choice-label muted text-sm" id={id}>{label}</span>
      <Menu
        name={label}
        initialFocus="checked"
        trigger={{
          variant: "chip",
          label: <>{current?.icon}<span>{shown}</span></>,
          ariaLabel: t("projects.choice.current", { label, value: shown }),
          disabled,
          data: { testid: `choice-${label.toLowerCase()}` },
        }}
        items={[
          { value: "", label: t("projects.choice.none"), checked: value === null },
          ...choices.map((c) => ({ value: c.value, label: c.label, icon: c.icon, checked: value === c.value })),
        ]}
        onSelect={(item) => {
          if ("value" in item && item.value !== undefined && !item.checked) onChange(item.value === "" ? null : item.value);
        }}
      />
    </div>
  );
}
