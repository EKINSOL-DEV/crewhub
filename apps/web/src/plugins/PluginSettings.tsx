/* CL-854: the settings a plugin declares, on its card in Settings > Plugins, for a human admin (the server refuses anybody else, the reading too). Per section: what is live, the draft with what it changes,
   and the earlier versions. Only Publish and going back change what the plugin gets; both ask a reason. Every change names the draft and the version that was on the screen, so a page that is behind is
   refused, reads again and says so; what was typed stays. Primitives only. */
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { ApiError, faultOf } from "../api/client";
import { isConflict } from "../api/errors";
import { useChangePluginSettings, usePluginSettings, type PluginSettingChange } from "../api/plugins";
import { usePrincipals } from "../api/principals";
import type { PluginSettingRevisionOut, PluginSettingSectionOut } from "../api/types";
import { AgentDialog } from "../components/agents/ActionDialog";
import { Button, Card, Chip, Field } from "../components/primitives";
import { ConfirmRow, useConfirm } from "../components/settings/confirm";
import { useToast } from "../components/Toast";
import { useT } from "../i18n";
import { formatDay } from "../lib/time";
import type { PluginOut } from "./types";

type SettingField = PluginSettingSectionOut["fields"][number];
type Values = PluginSettingSectionOut["values"];
type Typed = Record<string, string | boolean>; // a number is text until it is saved
type Change = ReturnType<typeof useChangePluginSettings>;
const LONG = 200; // a longer text gets a box of more lines
const REASON_MAX = 300;

/** The values of a version as the server publishes them again: a field it did not have yet gets its default. */
const asPublished = (fields: SettingField[], stored: Values): Values => Object.fromEntries(fields.map((f) => [f.name, stored[f.name] ?? f.default]));
const changed = (fields: SettingField[], from: Values, to: Values) => fields.filter((f) => from[f.name] !== to[f.name]);
const fieldOf = (error: unknown) => (error instanceof ApiError ? (error.detail as { field?: string } | null)?.field : undefined);

/** Why a change did not happen, in words: somebody was first, a fault (then it may have happened), or the server's own sentence. */
function useWhyNot() {
  const { t } = useT();
  return (error: unknown, conflict: string) => {
    const fault = faultOf(error);
    return isConflict(error) ? t(conflict) : fault ? t(`error.${fault}`) : (error as ApiError).message;
  };
}

function useShown() {
  const { t } = useT();
  return (value: Values[string] | undefined) => (typeof value === "boolean" ? t(value ? "plugins.on" : "plugins.off.chip") : value === "" || value === undefined ? t("plugins.settings.empty") : String(value));
}

/** A value on the page; the word for an empty text is muted, so it is not read as a text. */
function Value({ of }: { of: Values[string] | undefined }) {
  const shown = useShown();
  return <span className={of === "" || of === undefined ? "muted" : undefined}>{shown(of)}</span>;
}

function useWho() {
  const people = usePrincipals().data?.principals ?? [];
  return (id: string) => people.find((p) => p.id === id)?.displayName ?? id;
}

function Differences({ fields, from, to, same }: { fields: SettingField[]; from: Values; to: Values; same: string }) {
  const { t } = useT();
  const list = changed(fields, from, to);
  if (list.length === 0) return <p>{same}</p>;
  return (
    <dl className="plugin-settings-diff">
      {list.map((f) => (
        <div key={f.name}>
          <dt>{f.title}</dt>
          <dd><span className="muted">{t("plugins.settings.now")}</span><Value of={from[f.name]} /></dd>
          <dd><span className="muted">{t("plugins.settings.new")}</span><Value of={to[f.name]} /></dd>
        </div>
      ))}
    </dl>
  );
}

/** The reason of a published version, and which version it brought back. */
function Why({ version }: { version: PluginSettingRevisionOut }) {
  const { t } = useT();
  return (
    <div className="hint">
      <p>{t("plugins.settings.why", { reason: version.reason })}</p>
      {version.backTo === null ? null : <p>{t("plugins.settings.broughtBack", { n: version.backTo })}</p>}
    </div>
  );
}

function Live({ section }: { section: PluginSettingSectionOut }) {
  const { t } = useT();
  const who = useWho();
  const live = section.history[0];
  const noFit = live ? section.fields.filter((f) => f.name in live.values && live.values[f.name] !== section.values[f.name]) : [];
  return (
    <>
      <p>{live ? t("plugins.settings.live", { n: live.revision, who: who(live.publishedBy), date: formatDay(live.publishedAt) }) : t("plugins.settings.live.none")}</p>
      {live ? <Why version={live} /> : null}
      <dl className="plugin-settings-values">
        {section.fields.map((f) => (
          <div key={f.name} className="plugin-settings-value"><dt>{f.title}</dt><dd><Value of={section.values[f.name]} /></dd></div>
        ))}
      </dl>
      {noFit.map((f) => <p key={f.name} role="status">{t("plugins.settings.noFit", { field: f.title })}</p>)}
    </>
  );
}

function Input({ field, value, error, onChange }: { field: SettingField; value: string | boolean; error?: string; onChange: (value: string | boolean) => void }) {
  const { t } = useT();
  const shown = useShown();
  const usual = t("plugins.settings.default", { value: shown(field.default) });
  const own = { label: field.title, error };
  const text = String(value);
  if (field.type === "switch") return <div><Field {...own} control="checkbox" hint={usual} checked={value === true} onChange={(e) => onChange(e.target.checked)} /></div>;
  if (field.type === "number") {
    const hint = t("plugins.settings.range", { min: field.min, max: field.max, value: shown(field.default) });
    return <Field {...own} inputMode={field.min < 0 ? undefined : "numeric"} autoComplete="off" hint={hint} value={text} onChange={(e) => onChange(e.target.value)} />;
  }
  if (field.type === "choice") {
    return (
      <Field {...own} control="select" hint={usual} value={text} onChange={(e) => onChange(e.target.value)}>
        {field.choices.map((choice) => <option key={choice} value={choice}>{choice}</option>)}
      </Field>
    );
  }
  // a field of one line would drop the line breaks of a default that has them, without a word
  return field.maxLength > LONG || text.includes("\n") || String(field.default).includes("\n")
    ? <Field {...own} control="textarea" rows={4} hint={usual} value={text} onChange={(e) => onChange(e.target.value)} />
    : <Field {...own} autoComplete="off" hint={usual} value={text} onChange={(e) => onChange(e.target.value)} />;
}

const typedOf = (field: SettingField, values: Values): string | boolean => {
  const value = values[field.name] ?? field.default;
  return typeof value === "number" ? String(value) : value;
};

function Form({ section, change, onDone }: { section: PluginSettingSectionOut; change: Change; onDone: () => void }) {
  const { t } = useT();
  const { toast } = useToast();
  const whyNot = useWhyNot();
  const [typed, setTyped] = useState<Typed>(() => Object.fromEntries(section.fields.map((f) => [f.name, typedOf(f, section.draft?.values ?? section.values)])));
  const [seen, setSeen] = useState({ draftRev: section.draftRev, revision: section.revision }); // what the person saw: another state is refused, and shown before it can be saved over
  const [wrong, setWrong] = useState<Record<string, string>>({});
  const [failed, setFailed] = useState<string>();
  const now = (f: SettingField) => typed[f.name] ?? typedOf(f, section.values);
  const form = useRef<HTMLFormElement>(null);
  useEffect(() => form.current?.querySelector<HTMLElement>("input, select, textarea")?.focus(), []); // the button that opened it is gone; the name of the form is read with the field

  function save(e: FormEvent) {
    e.preventDefault();
    if (change.isPending) return;
    const values: Values = {};
    const bad: Record<string, string> = {};
    for (const f of section.fields) {
      const value = now(f);
      if (typeof value === "string" && /[\r\n]/.test(value)) bad[f.name] = t("plugins.settings.oneLine"); // the server refuses it too, without saying which character
      else if (f.type !== "number") values[f.name] = value;
      else {
        const text = String(value).trim();
        const number = Number(text);
        if (/^-?\d+$/.test(text) && number >= f.min && number <= f.max) values[f.name] = number;
        else bad[f.name] = t("plugins.settings.badNumber", { min: f.min, max: f.max });
      }
    }
    setWrong(bad);
    setFailed(undefined);
    if (Object.keys(bad).length > 0) return;
    change.mutate({ what: "draft", section: section.id, body: { ...seen, values } }, {
      onSuccess: () => { toast(t("plugins.settings.saved")); onDone(); },
      onError: (error) => {
        // the page was read again: from here a save counts from what stands there now, so it is said when that is not what was sent
        const latest = change.latest(section.id);
        const moved = latest !== undefined && (latest.draftRev !== seen.draftRev || latest.revision !== seen.revision);
        if (moved && (isConflict(error) || faultOf(error))) setSeen({ draftRev: latest.draftRev, revision: latest.revision });
        const mine = moved && latest.revision === seen.revision && latest.draft !== null && changed(latest.fields, latest.draft.values, values).length === 0; // a fault can come after the save
        const at = fieldOf(error);
        const text = faultOf(error) && moved && !mine ? t("plugins.settings.fault.typed") : whyNot(error, "plugins.settings.conflict.typed");
        if (at && section.fields.some((f) => f.name === at)) setWrong({ [at]: text });
        else setFailed(text);
      },
    });
  }

  return (
    <form ref={form} className="stack" aria-label={t("plugins.settings.form", { section: section.title })} noValidate onSubmit={save}>
      {section.fields.map((f) => <Input key={f.name} field={f} value={now(f)} error={wrong[f.name]} onChange={(value) => setTyped((old) => ({ ...old, [f.name]: value }))} />)}
      {failed ? <p role="alert" className="hint-error">{failed}</p> : null}
      <div className="cluster">
        <Button type="submit" variant="primary" disabled={change.isPending}>{t("plugins.settings.save")}</Button>
        <Button disabled={change.isPending} onClick={onDone}>{t("common.cancel")}</Button>
      </div>
    </form>
  );
}

/** What a dialog asks about, as it was on the screen when it opened: the answer goes back with those numbers. */
type Asking = { section: PluginSettingSectionOut; back?: PluginSettingRevisionOut };

function Ask({ asking, change, onClose, onRefused, onLate, onDone }: { asking: Asking; change: Change; onClose: () => void; onRefused: (text: string) => void; onLate: (text: string) => void; onDone: () => void }) {
  const { t } = useT();
  const { toast } = useToast();
  const whyNot = useWhyNot();
  const [reason, setReason] = useState("");
  const [failed, setFailed] = useState<{ text: string; atReason: boolean }>();
  const open = useRef(false);
  useEffect(() => { open.current = true; return () => { open.current = false; }; }, []);
  const { section, back } = asking;
  const to = back ? asPublished(section.fields, back.values) : (section.draft?.values ?? section.values);
  const send = () => {
    const body = { draftRev: section.draftRev, revision: section.revision, reason: reason.trim() };
    const one: PluginSettingChange = back ? { what: "back", section: section.id, body: { ...body, to: back.revision } } : { what: "publish", section: section.id, body };
    setFailed(undefined);
    change.mutate(one, {
      onSuccess: (saved) => { toast(t("plugins.settings.published", { n: saved.revision })); if (open.current) onDone(); },
      onError: (error) => {
        const text = whyNot(error, "plugins.settings.conflict");
        const atReason = fieldOf(error) === "reason";
        if (!open.current) onLate(text); // closed before the answer: the page says it
        else if (atReason || faultOf(error)) setFailed({ text, atReason }); // the window stays, with the reason
        else onRefused(text);
      },
    });
  };
  return (
    <AgentDialog title={back ? t("plugins.settings.back.title", { n: back.revision }) : t("plugins.settings.publish.title", { section: section.title })} onClose={onClose}>
      <div className="stack plugin-settings-ask">
        <p>{t(back ? "plugins.settings.back.text" : "plugins.settings.publish.text")}</p>
        {back && section.draft ? <p>{t("plugins.settings.back.draft")}</p> : null}
        <Differences fields={section.fields} from={section.values} to={to} same={back ? t("plugins.settings.back.same", { n: back.revision }) : t("plugins.settings.draft.same")} />
        <Field label={t("plugins.settings.reason")} hint={t("plugins.settings.reason.hint")} error={failed?.atReason ? failed.text : undefined} value={reason} maxLength={REASON_MAX} onChange={(e) => setReason(e.target.value)} />
        {failed && !failed.atReason ? <p role="alert" className="hint-error">{failed.text}</p> : null}
        <div className="notice-actions">
          <Button variant="primary" disabled={!reason.trim() || change.isPending} onClick={send}>{back ? t("plugins.settings.back.name", { n: back.revision }) : t("plugins.settings.publish")}</Button>
          <Button onClick={onClose}>{t("common.cancel")}</Button>
        </div>
      </div>
    </AgentDialog>
  );
}

function Draft({ section, children }: { section: PluginSettingSectionOut; children: ReactNode }) {
  const { t } = useT();
  const who = useWho();
  if (!section.draft) return null;
  return (
    <div className="stack plugin-settings-draft" data-testid={`plugin-draft-${section.id}`}>
      <div className="cluster"><h5>{t("plugins.settings.draft")}</h5><Chip tone="warn">{t("plugins.settings.draft.chip")}</Chip></div>
      <p className="hint">{t("plugins.settings.draft.by", { who: who(section.draft.savedBy), date: formatDay(section.draft.savedAt) })}</p>
      {section.draft.basedOn < section.revision ? <p role="status">{t("plugins.settings.draft.behind", { n: section.revision })}</p> : null}
      <Differences fields={section.fields} from={section.values} to={section.draft.values} same={t("plugins.settings.draft.same")} />
      {children}
    </div>
  );
}

function Earlier({ section, busy, onBack }: { section: PluginSettingSectionOut; busy: boolean; onBack: (version: PluginSettingRevisionOut) => void }) {
  const { t } = useT();
  const who = useWho();
  const earlier = section.history.slice(1);
  if (earlier.length === 0) return null;
  return (
    <Card variant="accordion" data-testid={`plugin-history-${section.id}`}>
      <Card.Summary>{t("plugins.settings.history")}</Card.Summary>
      <Card.Body className="stack">
        <ul className="stack plugin-settings-history">
          {earlier.map((version) => (
            <li key={version.revision} className="stack">
              <p>{t("plugins.settings.version", { n: version.revision, who: who(version.publishedBy), date: formatDay(version.publishedAt) })}</p>
              <Why version={version} />
              <div><Button size="sm" disabled={busy} aria-label={t("plugins.settings.back.name", { n: version.revision })} onClick={() => onBack(version)}>{t("plugins.settings.back")}</Button></div>
            </li>
          ))}
        </ul>
        {earlier[earlier.length - 1].revision > 1 ? <p className="hint">{t("plugins.settings.history.more")}</p> : null}
      </Card.Body>
    </Card>
  );
}

function Section({ pluginId, section }: { pluginId: string; section: PluginSettingSectionOut }) {
  const { t } = useT();
  const { toast } = useToast();
  const whyNot = useWhyNot();
  const change = useChangePluginSettings(pluginId);
  const discard = useConfirm();
  const heading = useRef<HTMLHeadingElement>(null);
  const [editing, setEditing] = useState(false);
  const [asking, setAsking] = useState<Asking | null>(null);
  const [failed, setFailed] = useState<string>();
  const [dropping, setDropping] = useState<PluginSettingSectionOut>(section); // the draft the question was asked about
  const [landed, setLanded] = useState(0);
  useEffect(() => { if (landed > 0) heading.current?.focus(); }, [landed]); // the button that was pressed is gone or cannot be used; after the window has closed, for nothing behind it takes the focus
  const id = `plugin-${pluginId}-settings-${section.id}`;
  const start = (what: () => void) => { setFailed(undefined); discard.close(); what(); }; // an open question of Discard was about what stood there before
  const land = () => setLanded((n) => n + 1);
  const settle = () => { setEditing(false); setAsking(null); land(); };
  const drop = () => change.mutate({ what: "discard", section: section.id, body: { draftRev: dropping.draftRev, revision: dropping.revision } }, {
    onSuccess: () => { toast(t("plugins.settings.discarded")); settle(); },
    onError: (error) => { setFailed(whyNot(error, "plugins.settings.conflict")); land(); },
  });
  return (
    <section className="stack plugin-settings-section" aria-labelledby={id} data-testid={`plugin-settings-${pluginId}-${section.id}`}>
      <h4 id={id} ref={heading} tabIndex={-1}>{section.title}</h4>
      <Live section={section} />
      <Draft section={section}>
        {editing ? null : (
          <div className="cluster">
            <Button variant="primary" disabled={change.isPending} onClick={() => start(() => setAsking({ section }))}>{t("plugins.settings.publish")}</Button>
            <Button disabled={change.isPending} onClick={() => start(() => setEditing(true))}>{t("plugins.settings.changeDraft")}</Button>
            {discard.open
              ? <ConfirmRow confirm={discard} question={t("plugins.settings.discard.ask")} onConfirm={drop} disabled={change.isPending} />
              : <Button variant="ghost" ref={discard.trigger} disabled={change.isPending} onClick={() => start(() => { setDropping(section); discard.ask(); })}>{t("plugins.settings.discard")}</Button>}
          </div>
        )}
      </Draft>
      {failed ? <p role="alert" className="hint-error">{failed}</p> : null}
      {editing ? <Form section={section} change={change} onDone={settle} /> : (
        <>
          {section.draft ? null : <div><Button disabled={change.isPending} onClick={() => start(() => setEditing(true))}>{t("plugins.settings.change")}</Button></div>}
          <Earlier section={section} busy={change.isPending} onBack={(back) => start(() => setAsking({ section, back }))} />
        </>
      )}
      {asking ? <Ask asking={asking} change={change} onClose={() => { setAsking(null); if (change.isPending) land(); }} onRefused={(text) => { setAsking(null); setFailed(text); land(); }} onLate={setFailed} onDone={settle} /> : null}
    </section>
  );
}

export function PluginSettings({ plugin }: { plugin: PluginOut }) {
  const { t } = useT();
  const settings = usePluginSettings(plugin.id);
  const id = `plugin-${plugin.id}-settings`;
  return (
    <section className="stack plugin-settings" aria-labelledby={id} data-testid={`plugin-settings-${plugin.id}`}>
      <h3 id={id}>{t("plugins.settings.title")}</h3>
      <p className="muted">{t("plugins.settings.intro")}</p>
      {settings.data ? settings.data.sections.map((s) => <Section key={s.id} pluginId={plugin.id} section={s} />) : settings.isError ? (
        <div className="cluster">
          <p role="alert">{t("plugins.settings.loadFailed")}</p>
          <Button disabled={settings.isFetching} onClick={() => void settings.refetch()}>{t("pageError.reload")}</Button>
        </div>
      ) : <p role="status">{t("common.loading")}</p>}
    </section>
  );
}
