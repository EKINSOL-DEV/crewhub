/* CL-686 step 6: the phone's Automations and Scheduled pages open the same two sheets (a row's actions with its delete question, and a proposal). `useRowSheets` is the state both wrote (which
   sheet, the element that opened it, the open ones found by id in the CURRENT list); `RowSheet` and `ProposalSheet` are the two sheets with the page's choices, class-less words, test ids and request
   hooks passed in. The page keeps its rows, its words and its requests; nothing here has a class of its own (`phone-sheet-text` is the page stylesheets' own). */
import { useCallback, useState, type MouseEvent, type ReactNode } from "react";
import { useToast } from "../components/Toast";
import { Button } from "../components/primitives";
import type { Version, Write } from "../components/automations/RuleButtons";
import { CardSheet, ChoiceList, type Choice } from "./CardSheet";

type Sheet = { kind: "row"; id: string; asking: boolean } | { kind: "proposal"; id: string } | null;

export function useRowSheets<R extends { id: string }, P extends { id: string }>(rows: readonly R[], proposals: readonly P[]) {
  /* Which sheet: a row's actions (and its delete question), or a proposal; and the element that opened it (the sheet gives it the focus back). */
  const [sheet, setSheet] = useState<Sheet>(null);
  const [opener, setOpener] = useState<HTMLElement | null>(null);
  const onMore = useCallback((id: string, el: HTMLElement) => { setOpener(el); setSheet({ kind: "row", id, asking: false }); }, []);
  const openProposal = useCallback((e: MouseEvent<HTMLElement>, id: string) => { setOpener(e.currentTarget); setSheet({ kind: "proposal", id }); }, []);
  /* The open row or proposal is found by its id in the CURRENT list on every render: a removal meanwhile closes its sheet (`closeStale`, called where the page had the line). */
  const rowSheet = sheet?.kind === "row" ? rows.find((a) => a.id === sheet.id) : undefined;
  const proposalSheet = sheet?.kind === "proposal" ? proposals.find((p) => p.id === sheet.id) : undefined;
  const closeStale = (loaded: boolean) => { if (sheet && !rowSheet && !proposalSheet && loaded) setSheet(null); };
  const close = () => setSheet(null);
  const ask = (id: string) => setSheet({ kind: "row", id, asking: true });
  return { sheet, opener, onMore, openProposal, rowSheet, proposalSheet, closeStale, close, ask };
}

/** A row's sheet: its choices, or (after Delete) the question with the red Delete and Keep. */
export function RowSheet({ title, opener, onClose, asking, ask, choices, onPick, testId, words, del, target, fail }: {
  title: string; opener: HTMLElement | null; onClose: () => void; asking: boolean; ask: string; choices: readonly Choice[]; onPick: (value: string) => void;
  testId: string; words: { confirm: string; cancel: string; deleted: string }; del: Write<Version>; target: Version; fail: (e: unknown) => void;
}) {
  const { toast } = useToast();
  return (
    <CardSheet
      title={title}
      opener={opener}
      onClose={onClose}
      footer={asking ? (
        <>
          <Button variant="danger" disabled={del.isPending} data-testid={testId}
            onClick={() => del.mutate(target, { onSuccess: () => toast(words.deleted), onError: fail, onSettled: onClose })}>{words.confirm}</Button>
          <Button onClick={onClose}>{words.cancel}</Button>
        </>
      ) : undefined}
    >
      {asking ? (
        <p className="phone-sheet-text" role="group" aria-label={ask}>{ask}</p>
      ) : (
        <ChoiceList title={title} choices={choices} value="" onPick={onPick} />
      )}
    </CardSheet>
  );
}

/** A proposal's sheet: the page's body as children, and (for a writer) Open and Decline in the footer. */
export function ProposalSheet<R>({ title, opener, onClose, writable, target, testIds, words, open, decline, opened, fail, children }: {
  title: string; opener: HTMLElement | null; onClose: () => void; writable: boolean; target: Version; testIds: { open: string; decline: string };
  words: { open: string; decline: string; declined: string }; open: Write<Version, R>; decline: Write<Version>; opened: (r: R) => void; fail: (e: unknown) => void; children: ReactNode;
}) {
  const { toast } = useToast();
  const busy = open.isPending || decline.isPending;
  return (
    <CardSheet
      title={title}
      opener={opener}
      onClose={onClose}
      footer={writable ? (
        <>
          <Button variant="primary" disabled={busy} data-testid={testIds.open}
            onClick={() => open.mutate({ id: target.id, version: target.version }, { onSuccess: opened, onError: fail })}>{words.open}</Button>
          <Button disabled={busy} data-testid={testIds.decline}
            onClick={() => decline.mutate({ id: target.id, version: target.version }, { onSuccess: () => { toast(words.declined); onClose(); }, onError: fail })}>{words.decline}</Button>
        </>
      ) : undefined}
    >
      {children}
    </CardSheet>
  );
}
