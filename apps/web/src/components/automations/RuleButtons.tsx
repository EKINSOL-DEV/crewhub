/* CL-686 step 5: the two pieces of logic the Automations and the Scheduled desktop cards both wrote, WITHOUT their layout. They render only what sits inside the page's own
   `div.automation-confirm` / `div.scheduled-confirm` (the Delete and Keep buttons) and inside its `div.*-controls` (the Open and Decline buttons): the page keeps its card shell, its
   class names, its test ids and its words, and passes them in. The write is the page's own request hook (`del`, `open`, `decline`); `fail` is the page's error rule (`useConflictFail`). */
import { useState } from "react";
import { useToast } from "../Toast";
import { Button } from "../primitives";

export interface Write<V, R = unknown> { mutate: (vars: V, options: { onSuccess?: (r: R) => void; onError?: (e: unknown) => void; onSettled?: () => void }) => void; isPending: boolean }
export interface Version { id: string; version: number }

/** The "Delete <name>?" row: the red Delete (the version read, a toast, the page's error rule, and the row closes when it settles) and Keep. */
export function DeleteConfirm({ className, ask, testId, words, del, target, fail, onClose }: {
  className: string; ask: string; testId: string; words: { confirm: string; cancel: string; deleted: string };
  del: Write<Version>; target: Version; fail: (e: unknown) => void; onClose: () => void;
}) {
  const { toast } = useToast();
  return (
    <div className={className} role="group" aria-label={ask}>
      <span>{ask}</span>
      <Button variant="danger" size="sm" disabled={del.isPending} data-testid={testId}
        onClick={() => del.mutate(target, { onSuccess: () => toast(words.deleted), onError: fail, onSettled: onClose })}>{words.confirm}</Button>
      <Button size="sm" onClick={onClose}>{words.cancel}</Button>
    </div>
  );
}

/** A proposal's Open (the version read, then the page's own `opened` step with the answer) and Decline (the version read, a toast). Both are disabled while either runs. */
export function ProposalButtons<R>({ target, testIds, words, open, decline, opened, fail }: {
  target: Version; testIds: { open: string; decline: string }; words: { open: string; decline: string; declined: string };
  open: Write<Version, R>; decline: Write<Version>; opened: (r: R) => void; fail: (e: unknown) => void;
}) {
  const { toast } = useToast();
  const busy = open.isPending || decline.isPending;
  return (
    <>
      <Button size="sm" variant="primary" disabled={busy} data-testid={testIds.open}
        onClick={() => open.mutate({ id: target.id, version: target.version }, { onSuccess: opened, onError: fail })}>{words.open}</Button>
      <Button size="sm" variant="ghost" disabled={busy} data-testid={testIds.decline}
        onClick={() => decline.mutate({ id: target.id, version: target.version }, { onSuccess: () => toast(words.declined), onError: fail })}>{words.decline}</Button>
    </>
  );
}

/** CL-952, CL-953: a rule that names an agent that was removed. Switching it on asks first who does it now. */
export function useSwitchOn(removed: object | null | undefined, write: (on: boolean) => void) {
  const [asking, setAsking] = useState(false);
  return {
    asking: asking && !!removed,
    toggle: (on: boolean) => (on && removed ? setAsking(true) : write(on)),
    answer: (yes: boolean) => { setAsking(false); if (yes) write(true); },
  };
}

/** The question of `useSwitchOn`, in the place of `DeleteConfirm`. `edit` is where another agent is chosen; without `confirm` that is the only way to switch it on. */
export function SwitchOnConfirm({ className, words, edit, testId, answer }: { className: string; words: { ask: string; confirm?: string; choose: string; cancel: string }; edit: string; testId: string; answer: (yes: boolean) => void }) {
  return (
    <div className={className} role="group" aria-label={words.ask}>
      <span>{words.ask}</span>
      <Button variant="primary" size="sm" to={edit} data-testid={`${testId}-choose`}>{words.choose}</Button>
      {words.confirm ? <Button size="sm" data-testid={testId} onClick={() => answer(true)}>{words.confirm}</Button> : null}
      <Button size="sm" onClick={() => answer(false)}>{words.cancel}</Button>
    </div>
  );
}
