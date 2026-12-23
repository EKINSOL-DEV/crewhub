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

/** CL-952: a rule that is not on and names an agent that was removed. When there is an agent of that name again, switching it on asks first: it is another one. */
export function useSwitchOn(removed: { again: boolean } | null | undefined, write: (on: boolean) => void) {
  const [asking, setAsking] = useState(false);
  return {
    asking: asking && !!removed?.again,
    toggle: (on: boolean) => (on && removed?.again ? setAsking(true) : write(on)),
    answer: (yes: boolean) => { setAsking(false); if (yes) write(true); },
  };
}

/** The question of `useSwitchOn`, in the place of `DeleteConfirm`. */
export function SwitchOnConfirm({ className, words, testId, answer }: { className: string; words: { ask: string; confirm: string; cancel: string }; testId: string; answer: (yes: boolean) => void }) {
  return (
    <div className={className} role="group" aria-label={words.ask}>
      <span>{words.ask}</span>
      <Button variant="primary" size="sm" data-testid={testId} onClick={() => answer(true)}>{words.confirm}</Button>
      <Button size="sm" onClick={() => answer(false)}>{words.cancel}</Button>
    </div>
  );
}
