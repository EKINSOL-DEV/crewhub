/* CL-733: a request the server closed as `expired` shows the "nobody answered" block for ten minutes counted from the expiry (a request expires 15 minutes
   or more after it was made, so counting from the click showed nothing at all). */
import { expect, it } from "vitest";
import type { LeadStartRequest } from "../../api/leadStarts";
import { startView } from "./LeadStart";

const MIN = 60_000;
const expired = (madeAgo: number, expiredAgo: number | null, now: number): LeadStartRequest => ({
  id: "lsr_1", agent: "leader", state: "answered", answer: "expired",
  requestedAt: new Date(now - madeAgo * MIN).toISOString(),
  answeredAt: expiredAgo === null ? null : new Date(now - expiredAgo * MIN).toISOString(),
});

it("counts an expired request's ten minutes from its expiry", () => {
  const now = Date.now();
  expect(startView(expired(40, 1, now), now)).toBe("unanswered");
  expect(startView(expired(40, 11, now), now)).toBe("none");
  expect(startView(expired(5, null, now), now)).toBe("unanswered"); // no answeredAt: from the click, as before
});
