/* The edit state of a rich-text block that one person saves as a whole with a compare-and-swap on a revision: a milestone's description and a release's notes (CL-687).
   `editing`, the `draft`, the revision the edit STARTED from (a save sends it, never the current one, so a change that arrived meanwhile answers 409), the notice of a
   409 and the one-line problem of a refusal the person can fix. The page keeps its markup, its request and its own "reload" (it has the setters below). */
import { useState } from "react";
import { ApiError } from "../../api/client";
import { isConflict } from "../../api/errors";
import type { RichBody } from "../../api/types";
import { useToast } from "../Toast";
import { isEmptyDoc } from "../ticket/Rich";
import { EMPTY_RICH_DOC, type RichDoc } from "./RichTextEditor";

export interface DescriptionEditOptions {
  /** The saved text and the revision it has now. */
  saved: RichBody | null;
  revision: number;
  /** The page's sentences: the toast after a save, and the two refusals a person can fix. */
  words: { saved: string; tooLong: string; noAttachments: string };
  /** The page's own request: the body to save, the revision the edit started from, and the handlers of the mutation. */
  send: (body: RichDoc, revision: number, handlers: { onSuccess: () => void; onError: (e: unknown) => void }) => void;
}

export function useDescriptionEdit({ saved, revision, words, send }: DescriptionEditOptions) {
  const { toast, toastError } = useToast();
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<RichDoc | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [startRevision, setStartRevision] = useState(revision);
  const [conflict, setConflict] = useState(false);
  const empty = isEmptyDoc(saved);
  const changed = !(empty && (draft === null || isEmptyDoc(draft))) && JSON.stringify(draft?.doc ?? null) !== JSON.stringify(saved?.doc ?? null);
  const start = () => {
    setDraft(saved ? (saved as RichDoc) : null);
    setConflict(false);
    setProblem(null);
    setStartRevision(revision);
    setEditing(true);
  };
  const save = () => {
    setProblem(null);
    send(draft && !isEmptyDoc(draft) ? draft : EMPTY_RICH_DOC, startRevision, {
      onSuccess: () => {
        setEditing(false);
        toast(words.saved);
      },
      onError: (e) => {
        if (isConflict(e)) setConflict(true);
        else if (e instanceof ApiError && e.code === "richtext_invalid" && (e.detail as { reason?: string } | null)?.reason === "size") setProblem(words.tooLong);
        else if (e instanceof ApiError && e.code === "attachment_foreign") setProblem(words.noAttachments);
        else toastError(e);
      },
    });
  };
  return { editing, setEditing, draft, setDraft, problem, conflict, setConflict, setStartRevision, empty, changed, start, save };
}
