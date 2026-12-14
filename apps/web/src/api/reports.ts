/* The reports router's api module (CL-498): its paths, its keys and what its writes refresh. Keys: ["reports", slug, source], ["report", slug, number], ["report-comments", slug, number];
   the event stream invalidates them (state/events.tsx). */
import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, toApiError } from "./client";
import { reportKeys } from "./keys";
import { useAuthed } from "./session";
import type {
  CreateReportCommentRequest, CreateReportRequest, ReportCommentOut, ReportCommentResponse, ReportCommentsResponse, ReportResponse,
  ReportRevisionsResponse, ReportsResponse, ReportSource,
} from "./types";

const enc = encodeURIComponent;

/** The project's reports, newest first, paged by cursor; `source` keeps one kind. */
export function useReports(slug: string, source: ReportSource | "", archived = false) {
  return useInfiniteQuery({
    queryKey: reportKeys.list(slug, source, archived),
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) =>
      api.get<ReportsResponse>(`/api/projects/${enc(slug)}/reports?limit=20${source ? `&source=${source}` : ""}${archived ? "&onlyArchived=true" : ""}${pageParam ? `&cursor=${enc(pageParam)}` : ""}`),
    getNextPageParam: (last) => last.nextCursor,
    placeholderData: keepPreviousData,
    enabled: useAuthed() && slug !== "",
  });
}

export function useReport(slug: string, number: number) {
  return useQuery({
    queryKey: reportKeys.one(slug, number),
    queryFn: () => api.get<ReportResponse>(`/api/projects/${enc(slug)}/reports/${number}`),
    enabled: useAuthed() && slug !== "" && Number.isInteger(number) && number > 0,
  });
}

/** Every comment of the report, oldest first (the API pages by whole threads; follow its cursor, at most 10 pages). */
export function useReportComments(slug: string, number: number) {
  return useQuery({
    queryKey: reportKeys.comments(slug, number),
    queryFn: async () => {
      const out: ReportCommentOut[] = [];
      let cursor: string | null = null;
      for (let page = 0; page < 10; page += 1) {
        const got: ReportCommentsResponse = await api.get<ReportCommentsResponse>(`/api/projects/${enc(slug)}/reports/${number}/comments?limit=100${cursor ? `&cursor=${enc(cursor)}` : ""}`);
        out.push(...got.comments);
        cursor = got.nextCursor;
        if (!cursor) break;
      }
      return out;
    },
    enabled: useAuthed() && slug !== "" && Number.isInteger(number) && number > 0,
  });
}

export function useCreateReport(slug: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: CreateReportRequest) => api.post<ReportResponse>(`/api/projects/${enc(slug)}/reports`, body),
    onSuccess: () => void qc.invalidateQueries({ queryKey: reportKeys.project(slug) }),
  });
}

export function usePostReportComment(slug: string, number: number) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: CreateReportCommentRequest) => api.post<ReportCommentResponse>(`/api/projects/${enc(slug)}/reports/${number}/comments`, body),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: reportKeys.comments(slug, number) });
      void qc.invalidateQueries({ queryKey: reportKeys.one(slug, number) });
      void qc.invalidateQueries({ queryKey: reportKeys.project(slug) });
    },
  });
}

/** The earlier versions of a report (the previous title, summary and text of each edit), newest first. */
export function useReportRevisions(slug: string, number: number) {
  return useQuery({
    queryKey: reportKeys.revisions(slug, number),
    queryFn: () => api.get<ReportRevisionsResponse>(`/api/projects/${enc(slug)}/reports/${number}/revisions`),
    enabled: useAuthed() && slug !== "" && Number.isInteger(number) && number > 0,
  });
}

/** Archive or restore one report (the author or an admin; the server says no to anybody else). */
export function useArchiveReport(slug: string, number: number) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (restore: boolean) => api.post<ReportResponse>(`/api/projects/${enc(slug)}/reports/${number}/${restore ? "restore" : "archive"}`, {}),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: reportKeys.one(slug, number) });
      void qc.invalidateQueries({ queryKey: reportKeys.project(slug) });
    },
  });
}

/** The export zip of a project's reports, saved by the browser (a POST: it is audited; the answer is a file, not JSON). */
export function useExportReports(slug: string) {
  return useMutation({
    mutationFn: async () => {
      const res = await fetch(`/api/projects/${enc(slug)}/reports/export`, { method: "POST", credentials: "same-origin" });
      if (!res.ok) throw await toApiError(res);
      const url = URL.createObjectURL(await res.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = `reports-${slug}.zip`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
    },
  });
}
