/* A moment as a native `<time dateTime>`: the short text of lib/time.ts and the exact moment, long, as its hover. No class, no CSS of its own (so not a primitive):
   a class passed in is the caller's. A time inside a translated sentence stays a string (formatAgo, formatMoment, formatFuture); this is for a time that stands in its own element.
   `kind`: "fresh" and "age" (how long ago, `sentence` adds "ago"), "moment" (an exact moment), "future" (until, next run) or "day" (a calendar day: `iso` may be `YYYY-MM-DD`). `zone`: an IANA zone for a moment that is defined in one (a schedule). */
import { useT } from "../i18n";
import { formatAgo, formatDay, formatFuture, formatLong, formatLongDay, formatMoment, type AgoKind } from "../lib/time";

export type TimeKind = AgoKind | "moment" | "future" | "day";

export function Time({ iso, kind = "fresh", sentence = false, zone, className }: { iso: string; kind?: TimeKind; sentence?: boolean; zone?: string; className?: string }) {
  const { t, lang } = useT();
  const text = kind === "moment" ? formatMoment(iso, { lang, zone }) : kind === "future" ? formatFuture(t, iso, { lang, sentence, zone }) : kind === "day" ? formatDay(iso, { lang }) : formatAgo(t, iso, { kind, sentence, lang });
  return (
    <time className={className} dateTime={iso} title={kind === "day" ? formatLongDay(iso, lang) : formatLong(iso, lang, zone)}>
      {text}
    </time>
  );
}
