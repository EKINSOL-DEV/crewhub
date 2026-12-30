/* CL-315: the agents that wrote in a project they are not a member of, for the owner before the write boundary goes on. A POST that writes nothing: only that carries
   the Origin that the owner's own session is asked for. Never cached: the mark belongs to what stands on the page now. */
import { useMutation } from "@tanstack/react-query";
import { api } from "./client";
import type { BoundaryListResponse } from "./types";

export const useBoundaryList = () => useMutation({ mutationFn: () => api.post<BoundaryListResponse>("/api/write-boundary/before-on", {}) });
