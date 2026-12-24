import { useContext, useState } from "react";
import type { IntakePolicyOut, IntakePolicyRequest, IntakeVisibilityOut } from "../api/types";
import { Button, Card, Chip, Field } from "../components/primitives";
import { useT } from "../i18n";
import { IntakeAccess } from "./Directory";
import type { Work } from "./Intake";
import { Published } from "./Published";

type Rules = IntakePolicyRequest["rules"];
const actions = ["allow", "needs_human", "refuse"] as const; // from loose to strict

export function Policies({ versions, work }: { versions: IntakePolicyOut[]; work: Work }) {
  const { t } = useT();
  const current = versions.at(-1)!;
  const [rules, setRules] = useState<Rules>(current.rules);
  const [name, setName] = useState("");
  const normalized = name.trim().toLowerCase();
  const names = Object.keys(rules);
  // Said before it is published: a refusal stays with the requests that are open then.
  const refusing = names.filter((key) => rules[key] === "refuse" && current.rules[key] !== "refuse");
  // A class without a rule asks for a person
  const strict = (from: Rules, key: string) => actions.indexOf(from[key] ?? "needs_human");
  const looser = [...new Set([...names, ...Object.keys(current.rules)])].filter((key) => strict(rules, key) < strict(current.rules, key));
  const access = useContext(IntakeAccess);
  const n = access?.held ?? 0;
  const version = (n: number) => n ? t("intake.version", { version: n }) : t("intake.defaults");
  return <>
    <Card>
      <Card.Header title={version(current.revision)} />
      <Card.Body className="stack">
        <Published version={current} />
        <p>{t("intake.policyHint")}</p>
        {names.map((key) => <div key={key} className="cluster intake-rule">
          <Field control="select" label={key} disabled={work.busy} value={rules[key]}
            onChange={(event) => {
              const action = actions.find((value) => value === event.target.value);
              if (action) setRules({ ...rules, [key]: action });
            }}>
            {actions.map((action) => <option key={action} value={action}>{t("intake." + action)}</option>)}
          </Field>
          <Button wrap disabled={work.busy} onClick={() => {
            const updated = { ...rules };
            delete updated[key];
            setRules(updated);
          }}>{t("intake.remove", { name: key })}</Button>
        </div>)}
        <form className="cluster intake-rule" onSubmit={(event) => {
          event.preventDefault();
          if (!normalized || Object.hasOwn(rules, normalized)) return;
          setRules({ ...rules, [normalized]: "needs_human" });
          setName("");
        }}>
          <Field value={name} onChange={(event) => setName(event.target.value)} label={t("intake.class")}
            disabled={work.busy} maxLength={64} required />
          <Button type="submit" disabled={work.busy || names.length >= 32 || !normalized || Object.hasOwn(rules, normalized)}>
            {t("intake.addRule")}
          </Button>
        </form>
        {looser.length > 0 && <p role="status"><Chip tone="warn" className="chip-wrap">{t("intake.looser", { names: looser.join(", "), n })}</Chip></p>}
        {access?.secondPersonMissing && <p role="status"><Chip tone="warn" className="chip-wrap">{t("intake.missing", { role: t("accessRole.sensitive_reviewer"), n })}</Chip></p>}
        {refusing.length > 0 && <p role="status"><Chip tone="warn" className="chip-wrap">{t("intake.refuseKept", { names: refusing.join(", ") })}</Chip></p>}
        <Ends />
        <div className="cluster">
          <Button disabled={work.busy || !names.length || !!normalized || JSON.stringify(rules) === JSON.stringify(current.rules)}
            variant="primary" onClick={() => work.run((api) => api.publish({ revision: current.revision, rules }))}>
            {t("intake.publish")}
          </Button>
        </div>
      </Card.Body>
    </Card>
    {versions.length > 1 && <Card>
      <Card.Header title={t("intake.history")} />
      <Card.Body className="stack">
        {versions.slice(0, -1).reverse().map((entry) => <div key={entry.revision}>
          <h3>{version(entry.revision)}</h3>
          <Published version={entry} />
          {Object.entries(entry.rules).map(([key, value]) => <p key={key}>{key} · {t("intake." + value)}</p>)}
        </div>)}
      </Card.Body>
    </Card>}
  </>;
}

/** What every publication ends, said beside each button that publishes. */
export function Ends() {
  const { t } = useT();
  const n = useContext(IntakeAccess)?.classified ?? 0;
  return n > 0 ? <p><Chip tone="warn" className="chip-wrap">{t(n === 1 ? "intake.ends.one" : "intake.ends.other", { n })}</Chip></p> : null;
}

export function Visibility({ current, work }: { current: IntakeVisibilityOut; work: Work }) {
  const { t } = useT();
  const [visibility, select] = useState(current.visibility);
  const { choose, revision, opened } = current;
  return <Card>
    {choose && <Card.Header title={t("intake.choose.title")} />}
    <Card.Body className="stack">
      {choose && <><p>{t("intake.choose.now")}</p><p>{t("intake.choose.counts", { n: choose.accepted, m: choose.comments })}</p></>}
      <Field control="select" label={t("intake.show")} value={visibility} hint={t("intake.visibilityHint")}
        disabled={work.busy} onChange={(event) => select(event.target.value === "ticket" ? "ticket" : "outcome")}>
        <option value="ticket">{t("intake.show.ticket")}</option>
        <option value="outcome">{t("intake.show.outcome")}</option>
      </Field>
      <div className="cluster">
        <Button disabled={work.busy || (!choose && visibility === current.visibility)} variant="primary"
          onClick={() => work.run((api) => api.setVisibility({ revision, visibility, opened }))}>
          {t(choose ? "intake.choose.save" : "intake.saveVisibility")}
        </Button>
      </div>
    </Card.Body>
  </Card>;
}
