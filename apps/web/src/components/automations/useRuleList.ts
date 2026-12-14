/* CL-686 step 4: the state the four lists of rules share (the Automations and the Scheduled page, each on the desktop and on the phone): the "someone else changed this" flag, the ONE rule for an error of a
   write (a 409 `version_conflict` raises the flag; anything else is a toast), and the project switch's writer (it sends the version that was read). `useConflictFail` is the same rule for a card or a row
   that is told to raise the flag by its page. Each page keeps its own markup, its own request hooks and its own words. */
import { useState } from "react";
import { isConflict } from "../../api/errors";
import { useToast } from "../Toast";

export function useConflictFail(onConflict: () => void): (e: unknown) => void {
  const { toastError } = useToast();
  return (e) => (isConflict(e) ? onConflict() : toastError(e));
}

interface SettingsWriter { mutate: (body: { enabled: boolean; version: number }, options: { onError: (e: unknown) => void }) => void }

export function useRuleList({ putSettings, settings }: { putSettings: SettingsWriter; settings: { version: number } | undefined }) {
  const { toastError } = useToast();
  const [conflict, setConflict] = useState(false);
  const fail = (e: unknown) => (isConflict(e) ? setConflict(true) : toastError(e));
  function setEnabled(next: boolean) {
    if (!settings) return;
    setConflict(false);
    putSettings.mutate({ enabled: next, version: settings.version }, { onError: fail });
  }
  return { conflict, setConflict, fail, setEnabled };
}
