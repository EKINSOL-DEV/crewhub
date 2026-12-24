/* L1 (CrewHub World, chat): the two ways another page asks the dock to open one agent's chat. In-page, the window event `crewhub:open-chat`
   (CL-281 B, `openChat(agentId)` in queries.ts). From an address, the query parameter `?chat=<agent id>`: a page that frames the web app (the
   world's Chat panel) has no way to send the event, so it names the agent in the address instead. Both go through the dock's one rule: only an
   agent of the dock's own list opens. The event can also name a request card to bring into view (CL-958); the address cannot. The parameter is read once the list is known and then removed from the address
   (a reload or a bookmark never reopens the chat); an unknown name does nothing and says nothing. */
import { useEffect, type MutableRefObject } from "react";
import { useSearchParams } from "react-router-dom";
import { OPEN_CHAT_EVENT } from "./queries";

export const OPEN_CHAT_PARAM = "chat";

/** The agent the address asks for, if it is one of `availableIds`; null otherwise (no parameter, or a name the dock does not have). */
export function chatParamOf(params: URLSearchParams, availableIds: readonly string[]): string | null {
  const wanted = params.get(OPEN_CHAT_PARAM);
  return wanted !== null && availableIds.includes(wanted) ? wanted : null;
}

/** The dock's listener: the window event, and the address once per change of the list. `availableIds` is the comma-joined list (one string, so the
    effect runs when the list changes and not on every render); `openRef.current` is the dock's own `open`. */
export function useOpenChatRequests(availableIds: string, openRef: MutableRefObject<(id: string, requestId?: string) => void>) {
  const [params, setParams] = useSearchParams();
  const asked = params.get(OPEN_CHAT_PARAM);
  useEffect(() => {
    const ids = availableIds === "" ? [] : availableIds.split(",");
    const onOpen = (e: Event) => {
      const { agentId: id, requestId } = (e as CustomEvent<{ agentId?: unknown; requestId?: unknown } | null>).detail ?? {};
      if (typeof id === "string" && ids.includes(id)) openRef.current(id, typeof requestId === "string" ? requestId : undefined);
    };
    window.addEventListener(OPEN_CHAT_EVENT, onOpen);
    if (asked !== null && ids.length > 0) {
      const id = chatParamOf(new URLSearchParams([[OPEN_CHAT_PARAM, asked]]), ids);
      if (id !== null) openRef.current(id);
      setParams((now) => { const next = new URLSearchParams(now); next.delete(OPEN_CHAT_PARAM); return next; }, { replace: true });
    }
    return () => window.removeEventListener(OPEN_CHAT_EVENT, onOpen);
  }, [availableIds, asked, openRef, setParams]);
}
