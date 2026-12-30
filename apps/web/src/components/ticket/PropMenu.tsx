/* A chip that opens a choice menu: the Menu primitive with its `chip` trigger and radio rows. */
import type { ReactNode } from "react";
import { Menu, type MenuChipTone } from "../primitives";

export interface PropMenuItem {
  value: string;
  icon?: ReactNode;
  text: string;
  checked: boolean;
}

interface Props {
  label: string;
  /** The current value in words; it joins the button name so a screen reader hears "Set status: Review". */
  current: string;
  trigger: ReactNode;
  /** The look of the chip trigger (Menu's typed `tone`); none = the plain chip. */
  tone?: MenuChipTone;
  triggerData?: Record<string, string>;
  /** A long value goes on over a second line instead of being cut off (the kit's `chip-wrap`). */
  wrap?: boolean;
  items: PropMenuItem[];
  onSelect: (value: string) => void;
  disabled?: boolean;
}

export function PropMenu({ label, current, trigger, tone, triggerData, wrap, items, onSelect, disabled }: Props) {
  return (
    <Menu
      name={label}
      initialFocus="checked"
      trigger={{
        variant: "chip",
        label: trigger,
        tone,
        data: triggerData,
        className: wrap ? "chip-wrap" : undefined,
        ariaLabel: `${label}: ${current}`,
        disabled,
      }}
      items={items.map((it) => ({ value: it.value, label: it.text, icon: it.icon, checked: it.checked }))}
      onSelect={(it) => {
        if ("value" in it && it.value !== undefined && !it.checked) onSelect(it.value);
      }}
    />
  );
}
