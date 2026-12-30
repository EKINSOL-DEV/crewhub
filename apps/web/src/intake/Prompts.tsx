import { useState } from "react";
import type { IntakePreviewAnswerOut, IntakePreviewOut, IntakePreviewRequest, IntakePromptsOut } from "../api/types";
import { Button, Card, Chip, Field } from "../components/primitives";
import { useT } from "../i18n";
import type { Work } from "./Intake";
import { Published } from "./Published";
import { Ends } from "./Settings";

const examples: IntakePreviewRequest["example"][] = ["copy", "database", "mixed", "unclear", "trick"];

function Answer({ label, answer }: { label: string; answer: IntakePreviewAnswerOut }) {
  const { t } = useT();
  return <div>
    <p className="muted">{label}</p>
    <p>{t("intake.preview." + answer.result)}</p>
    {answer.evidence.map(({ name, quote }) => <div key={name} className="cluster"><Chip>{name}</Chip><q>{quote}</q></div>)}
  </div>;
}
const names = (answer: IntakePreviewAnswerOut) => JSON.stringify([answer.result, answer.evidence.map((e) => e.name)]);

/* The server publishes an edited text only after a preview of every example (the default text always). The button follows it; the server decides. */
export function Prompts({ settings, work, reload }: { settings: IntakePromptsOut; work: Work; reload: number }) {
  const { t } = useT();
  const current = settings.versions.at(-1);
  const published = current?.text ?? settings.defaultText;
  const revision = current?.revision ?? 0;
  const [text, setText] = useState(published);
  // The lead or project rules can change without a new prompt revision.
  const [preview, show] = useState<{ reload: number; answers: IntakePreviewOut[] }>();
  const answers = preview?.reload === reload ? preview.answers : [];
  const unavailable = work.busy || !text.trim();
  const seen = text.trim() === settings.defaultText || answers.length === examples.length;
  const [source, setSource] = useState<number>(); /* the earlier version this text comes from, unchanged */
  const edit = (value: string, from?: number) => {
    setText(value);
    setSource(from);
    show(undefined);
  };
  return <>
    <Card>
      <Card.Header title={revision ? t("intake.version", { version: revision }) : t("intake.defaults")} />
      <Card.Body className="stack">
        {current && <Published version={current} />}
        <h3>{t("intake.safety")}</h3>
        <p>{settings.safety}</p>
        <Field label={t("intake.draft")} control="textarea" value={text} required maxLength={4000}
          rows={4} disabled={work.busy} hint={t("intake.promptHint")} onChange={(event) => edit(event.target.value)} />
        <div className="cluster">
          <Button disabled={unavailable} onClick={() => {
            show(undefined);
            work.run(async (api) => {
              const found: IntakePreviewOut[] = [];
              for (const example of examples) { /* one after the other: the lead has one preview at a time */
                found.push(await api.preview({ text, example, revision }));
                show({ reload, answers: [...found] });
              }
            }, undefined, "");
          }}>{t("intake.preview")}</Button>
          <Button variant="ghost" disabled={work.busy || text === settings.defaultText} onClick={() => edit(settings.defaultText)}>{t("intake.useDefault")}</Button>
        </div>
        <p className="muted">{t("intake.previewHint")}</p>
        <div role="status" className="stack">
          {answers.map((answer, i) => <div key={examples[i]} className="intake-section">
            <div className="cluster">
              <h3>{t("intake.example." + examples[i])}</h3>
              {names(answer.draft) !== names(answer.current) && <Chip tone="warn">{t("intake.previewChanged")}</Chip>}
            </div>
            <div className="intake-pair">
              <Answer label={t("intake.previewDraft")} answer={answer.draft} />
              <Answer label={t("intake.previewCurrent")} answer={answer.current} />
            </div>
          </div>)}
        </div>
        <Ends />
        <div className="cluster">
          <Button variant="primary" disabled={unavailable || !seen || text.trim() === published}
            onClick={() => work.run((api) => source ? api.restorePrompt({ revision, sourceRevision: source }) : api.publishPrompt({ revision, text }))}>
            {t("intake.publishPrompt")}
          </Button>
        </div>
      </Card.Body>
    </Card>
    {settings.versions.length > 1 && <Card>
      <Card.Header title={t("intake.history")} />
      <Card.Body className="stack">
        <Ends />
        {settings.versions.slice(0, -1).reverse().map((entry) => <div key={entry.revision} className="stack">
          <div className="cluster">
            <h3>{t("intake.version", { version: entry.revision })}</h3>
            <Published version={entry} />
          </div>
          <p className="intake-message">{entry.text}</p>
          <div className="cluster"><Button disabled={work.busy} wrap onClick={() => edit(entry.text, entry.revision)}>
            {t("intake.reuse")}
          </Button></div>
        </div>)}
      </Card.Body>
    </Card>}
  </>;
}
