import { afterEach, describe, expect, it, vi } from "vitest";
import { request, retryDelay, shouldRetry } from "./client";

afterEach(() => vi.unstubAllGlobals());

/** What the query client asks after a failed call: retry now? */
async function retriesAfter(method: string, status: number): Promise<boolean> {
  vi.stubGlobal("fetch", async () => new Response("bad gateway", { status }));
  const err = await request(method, "/api/x").catch((e: unknown) => e);
  return shouldRetry(0, err);
}

describe("retry through a deploy's API gap (CL-449)", () => {
  it("retries a GET after a 502 (twice, 1 s then 2 s), and never a POST", async () => {
    expect(await retriesAfter("GET", 502)).toBe(true);
    expect(await retriesAfter("POST", 502)).toBe(false);
    expect(await retriesAfter("PATCH", 503)).toBe(false); // the roles cannot be read: said once
    expect(await retriesAfter("GET", 404)).toBe(false);
    expect(retryDelay(0)).toBe(1000);
    expect(retryDelay(1)).toBe(2000);
  });
});
