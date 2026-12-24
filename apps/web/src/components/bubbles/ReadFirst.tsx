import { useLayoutEffect, useRef, useState } from "react";
import { useT } from "../../i18n";
import { Button } from "../primitives";
import type { useReadToEnd } from "./useReadToEnd";

/* CL-949: the sentence beside the buttons of a card that was not read to its end yet. It keeps its place once it stood there, so no button moves under a finger; the focus stays in the card.
   `shown`: false on a card that can only be declined. `spoken`: its end is said to a screen reader also when the sentence was not used. */
export function ReadFirst({ reading, shown, spoken = false, done }: { reading: ReturnType<typeof useReadToEnd>; shown: boolean; spoken?: boolean; done: "agents.request.readDone" | "owner.readDone" }) {
  const { t } = useT();
  const waits = !reading.read && shown;
  const sentence = useRef<HTMLSpanElement>(null);
  const { card, actions } = reading;
  const [asked, setAsked] = useState(false); /* the sentence was used: then its end is said too */
  /* Read with the sentence: the two buttons come into view, also where they stand at the end of the card. */
  useLayoutEffect(() => { if (asked && !waits) actions.current?.scrollIntoView?.({ block: "nearest" }); }, [asked, waits, actions]);
  useLayoutEffect(() => {
    if (!waits && sentence.current?.contains(document.activeElement)) card.current?.focus({ preventScroll: true });
  }, [waits, card]);
  return (
    <>
      {reading.waited && shown ? <span ref={sentence} className="request-read" data-done={waits ? undefined : ""}><Button size="sm" variant="link" onClick={() => { setAsked(true); reading.further(); }}>{t(reading.off ? "agents.request.tooLarge" : reading.onlyCut ? "agents.request.openFirst" : "agents.request.readFirst")}</Button></span> : null}
      <span className="sr-only" role="status">{(asked || spoken) && reading.waited && reading.ready && shown ? t(done) : ""}</span>
    </>
  );
}
