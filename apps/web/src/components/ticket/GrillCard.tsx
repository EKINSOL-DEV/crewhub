/* CL-245 Grill, opened to every ticket by CL-272 (CL-253 piece 1: the answer box is the comment editor, an answer is rich): the questions an agent put to a person, a ROUND at a time, answered one by one. The card is the existing Card with Fields,
   Buttons and Chips (no new primitive). A question may offer choices (Buttons, the recommended one marked): a click saves THAT answer at once; a question is also answered
   through its own box ("write your own") with its own Save. An answer is a comment held back, saved as it is given and changeable until the agent is told: ONCE, when the last
   question of the round is answered, or when the person sends what they have. On an ordinary ticket the card is called "Questions" and shows only when there are questions;
   on a grill ticket it is "Grill" and always there. CL-813: a question of a WITHDRAWN round has no buttons and no box: it is marked, with who withdrew it and when
   (a saved answer that was never sent stays readable). What somebody was typing when a question was withdrawn or erased stays, to copy. */
import { useCallback, useEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import type { GrillQuestionOut, RichBody } from "../../api/types";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import RichTextEditor, { type RichDoc, type RichTextEditorHandle } from "../richtext/RichTextEditor";
import { plainWords } from "../richtext/plain";
import { Button, Card, Chip, Field } from "../primitives";
import { ticketKeys } from "../../api/keys";
import { useGrill, useGrillWrites, type AnswerSeen } from "../../api/tickets";
import { ApiError, failureKey, typedTextRefusal } from "../../api/client";
import { EraseText, ErasedLine } from "./Erase";
import { isEmptyDoc, RichView } from "./Rich";
import { formatMomentSentence } from "../../lib/time";

function StateChip({ q }: { q: GrillQuestionOut }) {
  const { t } = useT();
  if (q.withdrawnAt) return <Chip data-testid={`grill-withdrawn-${q.position}`}>{t("grill.state.withdrawn")}</Chip>;
  if (q.sent) return <Chip.Check state="ok">{t("grill.state.sent")}</Chip.Check>;
  if (q.answer !== null) return <Chip.Check state="ok">{t("grill.state.answered")}</Chip.Check>;
  return <Chip.Check state="unknown">{t("grill.state.open")}</Chip.Check>;
}

/* CL-598: the fixed answer of the "Already handled" button. It is what the agent receives (so it is not translated); the button's label is `grill.handled`. */
const HANDLED_ANSWER = "Already handled (done outside this card)";

/* A chosen option is plain `text`; the box is the editor and sends its envelope as `body` (the agent still gets the plain text of it). */
type Payload = { text: string } | { body: RichBody } | { chosen: string[]; body?: RichBody };
/* `from`: the saved answer this one began from. `done` gets the answer that is saved now; `lost` is called when another one stood there, with that one, freshly read. */
type SaveFn = (payload: Payload, from: AnswerSeen | null, done: (now: AnswerSeen | null) => void, lost: (now: AnswerSeen | null) => void) => void;
const seenOf = (q: GrillQuestionOut | undefined): AnswerSeen | null => (q && q.answer !== null && q.answerCommentId ? { answerCommentId: q.answerCommentId, editedAt: q.answerEditedAt ?? null } : null);
const sameSeen = (a: AnswerSeen | null, b: AnswerSeen | null) => a?.answerCommentId === b?.answerCommentId && a?.editedAt === b?.editedAt;

const paragraphDoc = (text: string): RichDoc => ({ v: 1, profile: "ticket", doc: { type: "doc", content: [{ type: "paragraph", content: text === "" ? [] : [{ type: "text", text }] }] } });

/* CL-253 2b: the labels of a several-choice answer are the server's LIST (`q.chosen`, a label may contain "; "), never parsed back from the text. The answer comment starts with them as ONE paragraph, then the
   person's own words: `restOf` is what follows that first paragraph (only when labels were chosen: a words-only answer keeps ALL of its text). */
const restOf = (body: RichBody | null): RichDoc | null => {
  const rest = (body?.doc.content as unknown[] | undefined)?.slice(1) ?? [];
  return rest.length === 0 ? null : { v: 1, profile: "ticket", doc: { type: "doc", content: rest } };
};
const ownWords = (q: GrillQuestionOut): RichDoc | null => ((q.chosen ?? []).length > 0 ? restOf(q.answerBody) : (q.answerBody as RichDoc | null));

/** What the box and the toggled options hold when they show the saved answer (a chosen option is a pressed Button, not a text in the box). */
function filledFrom(q: GrillQuestionOut): { draft: RichDoc | null; picked: string[] } {
  const choices = q.options ?? [];
  if (q.answer === HANDLED_ANSWER) return { draft: null, picked: [] };
  if (q.multiple === true && choices.length > 0) return { draft: ownWords(q), picked: q.chosen ?? [] };
  return { draft: q.answer !== null && choices.includes(q.answer) ? null : (q.answerBody as RichDoc | null), picked: [] };
}

/** The sentence for an answer that was not saved because another one stood there, or because the answers were sent. */
function lostKey(q: GrillQuestionOut, lost: "text" | "choice" | null, kept: boolean) {
  if (q.sent) return kept ? "grill.sentMeanwhile" : null;
  if (lost === null) return null;
  if (q.answer === null) return lost === "text" ? "grill.removedText" : "grill.removedChoice";
  return lost === "text" ? "grill.changedText" : "grill.changedChoice";
}

/* The box a person just opened by a tap takes the focus: the editor builds itself a moment after it mounts, so this looks for it for a few frames. */
function useFocusBoxWhen(open: boolean, editor: RefObject<RichTextEditorHandle | null>) {
  useEffect(() => {
    if (!open) return;
    let tries = 0;
    let frame = 0;
    const focus = () => {
      if (editor.current?.focus()) return;
      if (tries++ < 20) frame = requestAnimationFrame(focus);
    };
    frame = requestAnimationFrame(focus);
    return () => cancelAnimationFrame(frame);
  }, [open, editor]);
}

type Gone = "withdrawn" | "erased";
const goneOf = (q: GrillQuestionOut): Gone | null => (q.erased ? "erased" : q.withdrawnAt ? "withdrawn" : null);

/** The question went away while the person was typing: their own words, to copy. `text` null: they began from words that were erased with the question, so only the sentence is left. The box they
    typed in is gone, and the focus with it: it goes to what is left of it, unless the person is somewhere else by now. */
function Leftover({ position, gone, text }: { position: number; gone: Gone; text: string | null }) {
  const { t } = useT();
  const id = `grill-typed-${position}`;
  useEffect(() => {
    if (document.activeElement === null || document.activeElement === document.body) document.getElementById(id)?.focus({ preventScroll: true });
  }, [id]);
  if (text === null) return <p className="hint" role="alert" id={id} tabIndex={-1}>{t("grill.erasedTyped")}</p>;
  return (
    <>
      <p className="hint" role="alert">{t(gone === "erased" ? "grill.erasedMeanwhile" : "grill.withdrawnMeanwhile")}</p>
      <Field control="code" id={id} label={t("grill.typed")} copyLabel={t("grill.copyTyped")} value={text} />
    </>
  );
}

/** CL-967: the question and its answer were erased for good: the head stays, with who erased it and when in the place of the words. */
function ErasedQuestion({ q, children }: { q: GrillQuestionOut; children: ReactNode }) {
  const { t } = useT();
  return (
    <li className="grill-q" data-state="erased" data-testid={`grill-q-${q.position}`}>
      <div className="cluster grill-q-head">
        <span className="grill-q-n">{t("grill.question", { n: q.position })}</span>
        <StateChip q={q} />
      </div>
      {q.erased ? <ErasedLine erased={q.erased} card /> : null}
      {children}
    </li>
  );
}

function EraseQuestion({ q, ticketRef }: { q: GrillQuestionOut; ticketRef: string }) {
  if (!q.canErase) return null;
  return <div className="grill-q-actions"><EraseText kind="card" path={`/api/tickets/${encodeURIComponent(ticketRef)}/grill/${q.position}`} editedAt={q.answerEditedAt} refresh={[ticketKeys.one(ticketRef)]} /></div>;
}

/** CL-813: a question of a withdrawn round: the head, the question, who withdrew it and when, and a saved answer that was never sent. No Button, no box. */
function WithdrawnQuestion({ q, ticketRef, children }: { q: GrillQuestionOut; ticketRef: string; children: ReactNode }) {
  const { t, lang } = useT();
  return (
    <li className="grill-q" data-state="withdrawn" data-testid={`grill-q-${q.position}`}>
      <div className="cluster grill-q-head">
        <span className="grill-q-n">{t("grill.question", { n: q.position })}</span>
        <StateChip q={q} />
      </div>
      <p className="grill-q-text">{q.question}</p>
      <p className="hint">
        {t("grill.withdrawnBy", { name: q.withdrawnByName ?? q.withdrawnBy ?? "", when: formatMomentSentence(t, q.withdrawnAt ?? "", { lang }) })} {t(q.answer !== null ? "grill.withdrawnSaved" : "grill.withdrawnOpen")}
      </p>
      {q.answer !== null ? (q.answerBody ? <RichView body={q.answerBody} className="grill-q-answer prose" /> : <p className="grill-q-answer">{q.answer}</p>) : null}
      {children}
      <EraseQuestion q={q} ticketRef={ticketRef} />
    </li>
  );
}

/** `failed`: the save of THIS answer failed: the sentence to show, the server's own for a refused typed text (CL-624: the draft stays). */
function Question({ q, ticketRef, canAnswer, saving, failed, onSave, onKeep }: { q: GrillQuestionOut; ticketRef: string; canAnswer: boolean; saving: boolean; failed: string | false; onSave: SaveFn; onKeep: (position: number, keep: boolean) => void }) {
  const { t } = useT();
  const choices = q.options ?? [];
  const multiple = q.multiple === true && choices.length > 0; // several of the options may be chosen
  const handled = q.answer === HANDLED_ANSWER; // CL-598: the answer is exactly the "Already handled" sentence (so a reload shows the button pressed)
  const chosen = !multiple && q.answer !== null && (choices.includes(q.answer) || handled); // a chosen option (or "Already handled") is not the "write your own" text
  const [picked, setPicked] = useState<string[]>(() => filledFrom(q).picked); // the toggled options of THIS question
  const [draft, setDraft] = useState<RichDoc | null>(() => filledFrom(q).draft); // the draft of THIS question
  const [from, setFrom] = useState<AnswerSeen | null>(() => seenOf(q)); // the saved answer that draft began from: not the one of now, once the person filled something in
  const [borrowed, setBorrowed] = useState(draft !== null); // the draft began from the saved answer or the suggestion: words that an erase takes away
  const [touched, setTouched] = useState(false); // the person filled something in that is not saved
  const [lost, setLost] = useState<"text" | "choice" | null>(null); // the last save was refused: another answer stood there
  const touches = useRef(0);
  const [editorKey, setEditorKey] = useState(0); // a new key remounts the editor with a value set from outside (a suggestion, Cancel)
  const [changing, setChanging] = useState(false);
  const [writing, setWriting] = useState(false); // a choice question: the person opened the box behind "write your own answer"
  const answered = q.answer !== null;
  const editable = canAnswer && !q.sent;
  const showHandled = editable || handled; // an open question, a question answered and not yet sent; a sent "Already handled" stays visible (pressed)
  /* a choice question always has its own box while it can still change; a free-text one only before the first answer or after "Change" */
  const empty = (draft === null || isEmptyDoc(draft)) && (!multiple || picked.length === 0);
  const hasOwn = draft !== null && !isEmptyDoc(draft);
  const gone = goneOf(q);
  const kept = canAnswer && touched && (gone ? hasOwn : !empty); // it stays on the screen, whatever happens to the saved answer
  const form = (editable && (choices.length > 0 || !answered || changing || touched)) || kept;
  /* A choice question keeps its box folded behind one Button until it is needed (a tap on a choice already answers): it starts open when the person has typed something (a draft) or the answer holds their own words, so
     folding never hides text. A free-text question always shows its box. Several-choice: the Save button stays (the toggled options are only sent by Save). */
  const folded = form && choices.length > 0 && !writing && !hasOwn;
  const id = `grill-answer-${q.position}`;
  const fill = (doc: RichDoc | null) => { setDraft(doc); setBorrowed(doc !== null); setEditorKey((n) => n + 1); };
  const touch = () => { touches.current += 1; setTouched(true); };
  const reset = () => { const now = filledFrom(q); fill(now.draft); setPicked(now.picked); setFrom(seenOf(q)); setTouched(false); };
  if (!touched && !sameSeen(from, seenOf(q))) reset(); // nothing of the person in it: it follows the saved answer
  useEffect(() => { onKeep(q.position, kept); return () => onKeep(q.position, false); }, [onKeep, q.position, kept]);
  /* Every save says which answer it began from. After one, what was filled in while it ran is still unsaved. */
  const store = (payload: Payload, kind: "text" | "choice", saved: () => void) => {
    const at = touches.current;
    setLost(null);
    onSave(payload, from, (now) => { setFrom(now); setBorrowed("body" in payload && payload.body !== undefined); if (touches.current === at) setTouched(false); saved(); }, (now) => { setFrom(now); setLost(kind); });
  };
  const editor = useRef<RichTextEditorHandle>(null);
  useFocusBoxWhen(writing, editor);
  /* What the box and the Buttons around it are called and which of them are drawn (named here so the JSX below has no nested condition). */
  let boxLabel = t("grill.answer");
  if (choices.length > 0) boxLabel = t("grill.writeOwn");
  if (multiple) boxLabel = t("grill.addOwn");
  const showSave = editable && (!folded || multiple);
  const saveVariant = choices.length > 0 && !multiple ? "default" : "primary";
  const showCancel = changing || writing || (kept && answered);
  const cancel = () => { reset(); setLost(null); setChanging(false); setWriting(false); };
  const sentence = lostKey(q, lost, kept && !saving); // an own save that also sends them shows them as sent a moment before it is done
  const savedAbove = sentence !== null && answered; // the other answer stands above what the person filled in
  const showSaved = answered && (savedAbove || !form || (choices.length > 0 && !choices.includes(q.answer ?? "") && !handled));
  const saved = q.answerBody && !chosen ? <RichView body={q.answerBody} className="grill-q-answer prose" /> : <p className="grill-q-answer">{q.answer}</p>;
  const save = () => {
    if (saving || empty) return;
    if (!multiple) { if (draft) store({ body: draft as RichBody }, "text", () => setChanging(false)); return; }
    const own = draft && !isEmptyDoc(draft) ? (draft as RichBody) : undefined;
    const labels = choices.filter((c) => picked.includes(c)); // in the question's order; the server keeps them as a list
    store(labels.length > 0 ? { chosen: labels, ...(own ? { body: own } : {}) } : { body: own as RichBody }, "text", () => setChanging(false));
  };
  if (gone) {
    const left = kept && draft ? <Leftover key={gone} position={q.position} gone={gone} text={gone === "erased" && borrowed ? null : plainWords(draft.doc)} /> : null;
    return gone === "erased" ? <ErasedQuestion q={q}>{left}</ErasedQuestion> : <WithdrawnQuestion q={q} ticketRef={ticketRef}>{left}</WithdrawnQuestion>;
  }
  return (
    <li className="grill-q" data-state={q.sent ? "sent" : answered ? "answered" : "open"} data-testid={`grill-q-${q.position}`}>
      <div className="cluster grill-q-head">
        <span className="grill-q-n">{t("grill.question", { n: q.position })}</span>
        <StateChip q={q} />
      </div>
      <p className="grill-q-text">{q.question}</p>
      {choices.length > 0 || (q.recommended && editable && !answered) || showHandled ? (
        <div className="grill-choices" role="group" aria-label={multiple ? t("grill.choicesSeveral") : t("grill.choices")}>
          {choices.length > 0 ? choices.map((option) => (
            <Button key={option} className="grill-choice" size="sm" wrap variant={(multiple ? picked.includes(option) : q.answer === option) ? "primary" : "default"} aria-pressed={multiple ? picked.includes(option) : q.answer === option} aria-disabled={!editable || saving || undefined} onClick={() => { if (multiple) { if (editable) { touch(); setPicked((cur) => (cur.includes(option) ? cur.filter((x) => x !== option) : [...cur, option])); } return; } if (editable && !saving && q.answer !== option) store({ text: option }, "choice", () => fill(null)); }}>
              <span>{option}</span>
              {q.recommended === option ? <span className="grill-rec">{t("grill.recommended")}</span> : null}
            </Button>
          )) : q.recommended && editable && !answered ? (
            /* a free-text question with a suggestion: the same kind of button in the same place; it fills the box (the person still presses Save) */
            <Button className="grill-choice" size="sm" wrap aria-label={t("grill.suggested", { text: q.recommended ?? "" })} title={t("grill.useHint")} onClick={() => { touch(); fill(paragraphDoc(q.recommended ?? "")); }}>
              <span>{q.recommended}</span>
              <span className="grill-rec">{t("grill.recommended")}</span>
            </Button>
          ) : null}
          {showHandled ? (
            <Button className="grill-choice" size="sm" wrap variant={handled ? "primary" : "default"} aria-pressed={handled} aria-disabled={!editable || saving || undefined} onClick={() => { if (editable && !saving && !handled) store({ text: HANDLED_ANSWER }, "choice", () => { setPicked([]); fill(null); }); }}>
              <span>{t("grill.handled")}</span>
            </Button>
          ) : null}
        </div>
      ) : null}
      {savedAbove ? <><p className="hint">{t("grill.savedNow")}</p>{saved}</> : null}
      {form ? (
        <>
          {folded ? null : <div className="grill-editor" role="group" aria-label={boxLabel} data-testid={`grill-editor-${q.position}`} id={id}>
            <RichTextEditor ref={editor} key={editorKey} profile="ticket" value={draft} onChange={(doc) => { touch(); setDraft(doc); if (isEmptyDoc(doc)) setBorrowed(false); }} attachments={false} placeholder={boxLabel} />
          </div>}
          {failed !== false || sentence ? <p className="hint" role="alert">{failed !== false ? failed : sentence ? t(sentence) : null}</p> : null}
          <div className="grill-q-actions">
            {showSave ? <Button size="sm" variant={saveVariant} aria-disabled={saving || empty || undefined} onClick={save}>{t("grill.save")}</Button> : null}
            {folded ? <Button size="sm" variant="ghost" onClick={() => setWriting(true)}>{boxLabel}</Button> : null}
            {showCancel ? <Button size="sm" onClick={cancel}>{t("grill.cancel")}</Button> : null}
          </div>
        </>
      ) : null}
      {showSaved && !savedAbove ? (
        <>
          {saved}
          {editable && !form && choices.length === 0 ? <div className="grill-q-actions"><Button size="sm" onClick={() => { fill(q.answerBody as RichDoc | null); setChanging(true); }}>{t("grill.change")}</Button></div> : null}
        </>
      ) : null}
      {!form && (failed !== false || sentence) ? <p className="hint" role="alert">{failed !== false ? failed : sentence ? t(sentence) : null}</p> : null}
      <EraseQuestion q={q} ticketRef={ticketRef} />
    </li>
  );
}

/** The rounds in order, as `[round, questions]`. */
function roundsOf(questions: GrillQuestionOut[]): [number, GrillQuestionOut[]][] {
  const by = new Map<number, GrillQuestionOut[]>();
  for (const q of questions) by.set(q.round ?? 1, [...(by.get(q.round ?? 1) ?? []), q]);
  return [...by.entries()].sort((a, b) => a[0] - b[0]);
}

export function GrillCard({ ticketRef, kind }: { ticketRef: string; kind: string }) {
  const { t } = useT();
  const { principal } = useSession();
  const canAnswer = principal?.kind === "user";
  const isGrill = kind === "grill";
  const q = useGrill(ticketRef, true);
  const { answer, send } = useGrillWrites(ticketRef);
  const [failedAt, setFailedAt] = useState<{ position: number; sentence: string } | null>(null);
  const [showEarlier, setShowEarlier] = useState(false);
  const [kept, setKept] = useState<readonly number[]>([]); // the questions with something filled in that is not saved
  const onKeep = useCallback((position: number, keep: boolean) => setKept((now) => (now.includes(position) === keep ? now : keep ? [...now, position] : now.filter((n) => n !== position))), []);
  const grill = q.data?.grill;
  if (!isGrill && (!grill || grill.questions.length === 0)) return null; // an ordinary ticket shows the card only when it has questions (a withdrawn round counts: it stays visible, marked)
  const rounds = grill ? roundsOf(grill.questions) : [];
  const openRounds = rounds.filter(([, list]) => list.some((item) => (!item.sent && !item.withdrawnAt) || kept.includes(item.position))); // a round with unsaved words stays where it is; a withdrawn question is never open
  const current = openRounds.length > 0 ? openRounds : rounds.slice(-1);
  const earlier = rounds.filter((r) => !current.includes(r));
  const many = rounds.length > 1;
  const onSave = (position: number): SaveFn => (payload, from, done, lost) => {
    const at = (data: typeof q.data) => data?.grill.questions.find((item) => item.position === position);
    const failed = async (e: unknown) => {
      if (e instanceof ApiError && e.status === 409) { // the saved answer is not what this window shows: read it again first
        const fresh = await q.refetch();
        const now = fresh.isError ? undefined : at(fresh.data);
        if (now && e.code === "answer_changed") return lost(seenOf(now));
        if (now?.sent && !("text" in payload)) return; // the card says so, beside what the person filled in
      }
      const known = e instanceof ApiError && e.code === "answer_changed" ? "grill.error" : failureKey(e, "grill.error");
      setFailedAt({ position, sentence: typedTextRefusal(e) ?? t(known) });
    };
    setFailedAt(null);
    answer.mutate({ position, startedFrom: from, ...payload }, { onSuccess: (data) => done(seenOf(at(data))), onError: (e) => void failed(e) });
  };
  const renderRound = ([round, list]: [number, GrillQuestionOut[]]) => (
    <section key={round} className="grill-round" aria-label={many ? t("grill.round", { n: round }) : undefined}>
      {many ? <h3 className="grill-round-title">{t("grill.round", { n: round })}</h3> : null}
      <ol className="grill-list">
        {list.map((item) => (
          <Question key={item.questionCommentId} q={item} ticketRef={ticketRef} canAnswer={canAnswer} saving={answer.isPending} failed={failedAt?.position === item.position ? failedAt.sentence : false} onSave={onSave(item.position)} onKeep={onKeep} />
        ))}
      </ol>
    </section>
  );
  return (
    <Card as="section" aria-labelledby="grill-title" data-testid="grill-card">
      <Card.Header title={isGrill ? t("grill.title") : t("grill.titleQuestions")} titleId="grill-title" action={grill && grill.total > 0 ? <Chip>{t("grill.progress", { answered: grill.answered, total: grill.total })}</Chip> : undefined} />
      <Card.Body>
        {q.isError ? <p role="alert">{t("grill.loadError")}</p> : !grill ? <p className="hint" role="status">{t("common.loading")}</p> : grill.questions.length === 0 ? <p className="hint">{t("grill.empty")}</p> : (
          <>
            {current.map(renderRound)}
            {earlier.length > 0 ? (
              <div className="grill-earlier">
                <Button size="sm" aria-expanded={showEarlier} onClick={() => setShowEarlier((v) => !v)}>{showEarlier ? t("grill.hideEarlier") : t("grill.earlier", { n: earlier.length })}</Button>
                {showEarlier ? earlier.map(renderRound) : null}
              </div>
            ) : null}
          </>
        )}
        {grill && grill.total > 0 ? (
          grill.unsent > 0 ? (
            <div className="grill-send">
              <Button variant="primary" aria-disabled={send.isPending || !canAnswer || undefined} onClick={() => { if (!send.isPending && canAnswer) send.mutate(); }}>{t("grill.send")}</Button>
              <span className="hint">{t("grill.sendHint", { n: grill.unsent })}</span>
              {send.isError ? <span className="hint" role="alert">{t(failureKey(send.error, "grill.error"))}</span> : null}
            </div>
          ) : grill.answered === grill.total && grill.unsent === 0 ? <p className="hint" role="status">{t("grill.allSent")}</p> : null
        ) : null}
        {canAnswer && grill && grill.unsent + (grill.total - grill.answered) > 0 ? <p className="hint" data-testid="grill-change-note">{t(grill.questions.some((item) => (item.options ?? []).length > 0) ? "grill.changeNoteChoice" : "grill.changeNote")}</p> : null}
        {!canAnswer && grill && grill.total > 0 ? <p className="hint">{t("grill.personOnly")}</p> : null}
      </Card.Body>
    </Card>
  );
}
