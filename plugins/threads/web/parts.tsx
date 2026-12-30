/* What the three pages of Threads (CL-969) share: the project's bar around them, the two fields of a message, and why a message was not sent. */
import {
  ApiError, ArchivedBanner, Button, FeatureOff, Field, type ProjectOut, ProjectLookupError, ProjectNotFound, ProjectTabs, type ReactNode, usePageLayout, useProjectBar, useProjectState, useRef, useState, useT,
} from "@crewhub/plugin-sdk/pages";
import { isOff } from "./api";

const SPOKEN_MAX = 300; // the server's own maximum (`domain/threads.py`), which also refuses what is longer

/** The page around the content. `end`: the action in the phone's bar (a stable node). `error`: of the page's own reading; that Threads is off is said here. */
export function Frame({ slug, testId, end, error, page, children }: Readonly<{ slug: string; page?: string; testId: string; end: ReactNode; error: unknown; children: (archived: ProjectOut | null) => ReactNode }>) {
  const { t } = useT();
  const phone = usePageLayout();
  const project = useProjectState(slug);
  const off = isOff(error);
  useProjectBar({ slug, current: "threads", archived: project.archived, search: "", end, page });
  return (
    <main data-testid={testId}>
      <div className={phone ? "phone-page phone-project phone-threads" : "page"}>
        {project.state === "missing" ? <ProjectNotFound text={t("project.missing")} /> : project.state === "error" ? <ProjectLookupError onRetry={project.retry} /> : (
          <>
            {phone ? null : <ProjectTabs slug={slug} search="" current="threads" archived={project.archived} />}
            {project.archived ? <ArchivedBanner project={project.archived} /> : null}
            <div className="threads-column">
              {off ? <FeatureOff slug={slug} title={t("off.title")} text={t("off.text")} testId="threads-off" /> : children(project.archived)}
            </div>
          </>
        )}
      </div>
    </main>
  );
}

/** Said wherever a person writes, when an outside agent reads along. */
export function OutsideNote({ on }: Readonly<{ on: boolean }>) {
  const { t } = useT();
  return on ? <p className="hint" data-testid="threads-outside">{t("outside")}</p> : null;
}

/** The text of a message, and the id under which it goes: the same text sent again keeps its id, so it is saved once. */
export function useMessage() {
  const [spoken, setSpoken] = useState("");
  const [longer, setLonger] = useState("");
  const [more, setMore] = useState(false);
  const sent = useRef({ text: "", id: "" });
  return {
    spoken, setSpoken, longer, setLonger, more: more || longer !== "", setMore,
    empty: spoken.trim() === "",
    body: (title = "") => {
      const text = JSON.stringify([title, spoken, longer]);
      if (sent.current.text !== text) sent.current = { text, id: crypto.randomUUID() };
      return { spoken, longer, clientId: sent.current.id };
    },
    /** `gone` was saved: only that leaves the fields. What was typed behind it meanwhile, after a space or on a new line, stays; any other text may be another one and stays whole. */
    clear: (gone: { spoken: string; longer: string }) => {
      const rest = (was: string) => (now: string) => (now === was ? "" : was !== "" && now.startsWith(was) && /^\s/.test(now.slice(was.length)) ? now.slice(was.length).trimStart() : now);
      setSpoken(rest(gone.spoken));
      setLonger(rest(gone.longer));
      setMore((now) => now && !more); // opened meanwhile: it stays open
      sent.current = { text: "", id: "" };
    },
  };
}
export type Message = ReturnType<typeof useMessage>;

/** The longer text beside the message, only when somebody asks for it. */
export function Details({ m, readOnly }: Readonly<{ m: Message; readOnly?: boolean }>) {
  const { t } = useT();
  return m.more
    ? <Field control="textarea" rows={4} label={t("form.details")} value={m.longer} onChange={(e) => m.setLonger(e.target.value)} readOnly={readOnly} autoFocus data-testid="thread-details" />
    : <Button variant="ghost" size="sm" className="thread-add-details" onClick={() => m.setMore(true)} data-testid="thread-details-add">{t("form.details.add")}</Button>;
}

export const messageField = (m: Message) => ({ value: m.spoken, maxLength: SPOKEN_MAX, onChange: (e: { target: { value: string } }) => m.setSpoken(e.target.value) });

/** Why it was not sent: the server's own sentence where it has one for people ("Not saved. ..."), or that there is no connection. The text stays in the field. */
export function useFailure(error: unknown): string | undefined {
  const { t } = useT();
  if (!error) return undefined;
  if (!(error instanceof ApiError)) return t("failed.other");
  if (error.code === "network") return t("failed.network");
  return error.message.startsWith("Not saved.") ? error.message : t("failed.other");
}
