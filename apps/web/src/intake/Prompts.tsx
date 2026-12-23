import { useState } from "react";
import type { IntakePreviewOut, IntakePreviewRequest, IntakePromptsOut } from "../api/types";
import { Button, Card, Chip, Field } from "../components/primitives";
import { useT } from "../i18n";
import type { Work } from "./Intake";
import { Published } from "./Published";
import { Ends } from "./Settings";

const examples = ["copy", "database", "unclear"] as const;

export function Prompts({ settings, work, reload }: { settings: IntakePromptsOut; work: Work; reload: number }) {
  const { t } = useT();
  const current = settings.versions.at(-1);
  const published = current?.text ?? settings.defaultText;
  const revision = current?.revision ?? 0;
  const [text, setText] = useState(published);
  const [example, select] = useState<IntakePreviewRequest["example"]>("copy");
  // The lead or project rules can change without a new prompt revision.
  const [preview, show] = useState<{ reload: number; answer: IntakePreviewOut }>();
  const result = preview?.reload === reload ? preview.answer : undefined;
  const unavailable = work.busy || !text.trim();
  return <>
    <Card>
      <Card.Header title={revision ? t("intake.version", { version: revision }) : t("intake.defaults")} />
      <Card.Body className="stack">
        {current && <Published version={current} />}
        <h3>{t("intake.safety")}</h3>
        <p>{settings.safety}</p>
        <Field label={t("intake.draft")} control="textarea" value={text} required maxLength={4000}
          rows={4} disabled={work.busy} hint={t("intake.promptHint")} onChange={(event) => {
            setText(event.target.value);
            show(undefined);
          }} />
        <div className="intake-section">
          <div className="cluster intake-rule">
            <Field label={t("intake.example")} control="select" value={example} disabled={work.busy} onChange={(event) => {
              const next = examples.find((word) => word === event.target.value);
              if (next) select(next);
              show(undefined);
            }}>
              {examples.map((word) => <option key={word} value={word}>{t("intake.example." + word)}</option>)}
            </Field>
            <Button disabled={unavailable} onClick={() => {
              show(undefined);
              work.run(async (api) => show({ reload, answer: await api.preview({ text, example, revision }) }), undefined, "");
            }}>{t("intake.preview")}</Button>
          </div>
          <p className="muted">{t("intake.previewHint")}</p>
          {result && <div role="status" className="stack">
            <h3>{t("intake.preview." + result.result)}</h3>
            {result.evidence.map(({ name, quote }) => <div key={name} className="cluster"><Chip>{name}</Chip><q>{quote}</q></div>)}
          </div>}
        </div>
        <Ends />
        <div className="cluster">
          <Button variant="primary" disabled={unavailable || text.trim() === published}
            onClick={() => work.run((api) => api.publishPrompt({ revision, text }))}>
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
          <div className="cluster"><Button disabled={work.busy} wrap onClick={() =>
            work.run((api) => api.restorePrompt({ revision, sourceRevision: entry.revision }))}>
            {t("intake.restore")}
          </Button></div>
        </div>)}
      </Card.Body>
    </Card>}
  </>;
}
