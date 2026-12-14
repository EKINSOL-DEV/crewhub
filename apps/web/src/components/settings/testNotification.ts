/* The "Send a test notification" button (CL-17): a test that tells the truth. Each test has its own tag (a fixed tag lets
   the OS replace the last one silently), and the answer comes from the browser (`onshow`, `onerror`) and from the person
   (did you see it?): a browser can report a notification shown that the OS then hides. */
import { useCallback, useEffect, useRef, useState } from "react";

/** How long to wait for `onshow` before the test counts as not shown. */
export const SHOW_TIMEOUT_MS = 3000;

export type TestPhase = "idle" | "sending" | "asking" | "seen" | "trouble";
export type TestTrouble = "no-show" | "error" | "refused" | "hidden";

export type Platform = "mac" | "windows";

/** The system the browser runs on, from `navigator.userAgentData?.platform ?? navigator.platform`; null when unknown. */
export function detectPlatform(platform: string | undefined): Platform | null {
  const p = (platform ?? "").toLowerCase();
  if (p.startsWith("mac") || p.includes("iphone") || p.includes("ipad")) return "mac";
  if (p.startsWith("win")) return "windows";
  return null;
}

export function currentPlatform(): Platform | null {
  const nav = navigator as Navigator & { userAgentData?: { platform?: string } };
  return detectPlatform(nav.userAgentData?.platform ?? nav.platform);
}

export function testTag(now: number = Date.now()): string {
  return `chl-test-${now}`;
}

interface Copy {
  title: string;
  body: string;
}

/** Shows one test notification and reports how it went; returns a cancel. */
export function sendTestNotification(copy: Copy, on: { shown(): void; failed(why: TestTrouble): void }, timeoutMs = SHOW_TIMEOUT_MS): () => void {
  let done = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const finish = () => {
    done = true;
    clearTimeout(timer);
  };
  try {
    const n = new Notification(copy.title, { body: copy.body, tag: testTag(), icon: "/icon-192.png", requireInteraction: false });
    n.onclick = () => n.close();
    n.onshow = () => {
      if (done) return;
      finish();
      on.shown();
    };
    n.onerror = () => {
      if (done) return;
      finish();
      on.failed("error");
    };
    timer = setTimeout(() => {
      if (done) return;
      finish();
      on.failed("no-show");
    }, timeoutMs);
  } catch {
    /* some browsers (mobile Chrome) only allow notifications through a service worker */
    finish();
    on.failed("refused");
  }
  return finish;
}

export function useTestNotification(copy: Copy) {
  const [phase, setPhase] = useState<TestPhase>("idle");
  const [trouble, setTrouble] = useState<TestTrouble | null>(null);
  const cancel = useRef<() => void>(() => undefined);
  useEffect(() => () => cancel.current(), []);
  const send = useCallback(() => {
    cancel.current();
    setTrouble(null);
    setPhase("sending");
    cancel.current = sendTestNotification(copy, {
      shown: () => setPhase("asking"),
      failed: (why) => {
        setTrouble(why);
        setPhase("trouble");
      },
    });
  }, [copy]);
  const answer = useCallback((seen: boolean) => {
    setTrouble(seen ? null : "hidden");
    setPhase(seen ? "seen" : "trouble");
  }, []);
  return { phase, trouble, send, answer };
}
