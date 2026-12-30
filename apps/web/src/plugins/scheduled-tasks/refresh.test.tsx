/* CL-960: an open list asks again by itself; a form does not, so nothing changes under what somebody types. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import { expect, it, vi } from "vitest";

const get = vi.hoisted(() => vi.fn(() => Promise.resolve({ tasks: [] })));
vi.mock("../../api/client", async (orig) => { const real = await orig<typeof import("../../api/client")>(); return { ...real, api: { ...real.api, get } }; });
vi.mock("../../state/session", async (orig) => ({ ...((await orig()) as object), useAuthed: () => true, useSession: () => ({ status: "authed" }) }));

import { BuiltinContext } from "../builtinPage";
import { useScheduledTasks } from "@plugins/scheduled-tasks/web/api";

it.each([[true, 2], [false, 1]])("live: %s", async (live, times) => {
  vi.useFakeTimers();
  get.mockClear();
  const client = new QueryClient();
  const view = renderHook(() => useScheduledTasks("alpha", live), { wrapper: ({ children }) => <BuiltinContext.Provider value="scheduled-tasks"><QueryClientProvider client={client}>{children}</QueryClientProvider></BuiltinContext.Provider> });
  await act(() => vi.advanceTimersByTimeAsync(31_000));
  expect(get).toHaveBeenCalledTimes(times);
  view.unmount();
  vi.useRealTimers();
});
