import { useDesktopCommand } from "../../api/desktop";
import { useT } from "../../i18n";
import { CommandOnly } from "../../mobile/flow";
import { useSession } from "../../state/session";
import { Field } from "../primitives";

/** A desktop or service wrapper can belong to another installation. Only suggest it
    once verified. For a foreign or dead wrapper the API supplies a complete safe line. */
export function useDoctorCommand(enabled = true) {
  const { isDesktop, isAdmin } = useSession();
  const query = useDesktopCommand(enabled && isDesktop && isAdmin);
  const command = isDesktop && isAdmin && query.isSuccess && !query.isFetching && query.data.file === "ok" ? query.data : null;
  const line = !isDesktop ? "crewhub doctor --report"
    : command?.state === "ours" ? "~/.local/bin/crewhub doctor --report"
    : command?.line || null;
  return { command, line, loading: isDesktop && query.isFetching };
}

export function DoctorCommand({ doctor, id, label, hint }: {
  doctor: ReturnType<typeof useDoctorCommand>; id: string; label: string; hint: string;
}) {
  const { t } = useT();
  return (
    <CommandOnly>
      {doctor.line
        ? <Field control="code" id={id} label={label} value={doctor.line} hint={hint} />
        : <p className="hint" role="status">{t(doctor.loading ? "common.loading" : "onboarding.env.command.unavailable")}</p>}
    </CommandOnly>
  );
}
