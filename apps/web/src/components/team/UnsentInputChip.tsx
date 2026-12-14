/* "Possible unsent input" on a lane: `Chip.Dot` (`chip-dot`). The probe reports ids, a hash and a length only,
   so the chip says that something may be waiting, never what. */
import { useT } from "../../i18n";
import { Chip } from "../primitives";

const TEXT = {
  typed: { label: "team.input.typed", hint: "team.input.typedHint" },
  unknown: { label: "team.input.unknown", hint: "team.input.unknownHint" },
} as const;

export function UnsentInputChip({ kind }: { kind: "typed" | "unknown" }) {
  const { t } = useT();
  return (
    <Chip.Dot tone={kind === "typed" ? "typed" : "maybe"} data-testid="team-unsent-input" title={t(TEXT[kind].hint)}>{t(TEXT[kind].label)}</Chip.Dot>
  );
}
