/* A progress line as shown on the ticket's own Progress tab: the kind chip already says "done" or "question" and the
   page already says which ticket, so a leading kind word with its colon and the ticket's own key are left out.
   The raw line stays in the row's `title`. */
const KIND_WORDS = "bezig|busy|working|start|begin|klaar|done|vraag|wacht|waiting|blocked|question";
const LEADING = new RegExp(`^\\s*(?:${KIND_WORDS})\\s*:\\s*`, "i");

export function displayProgress(text: string, ticketKey: string): string {
  const own = new RegExp(`\\b${ticketKey.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\b`, "g");
  const shown = text
    .replace(LEADING, "")
    .replace(own, " ")
    .replace(/\s+/g, " ")
    .replace(/^[\s,;:–-]+/, "")
    .trim();
  return shown || text;
}
