import { useEffect, useRef, useState } from "react";
import { ApiError, isSessionLost, sessionLost } from "../api/client";
import { InconsistentPreviewError, readPermissionPreview, type PermissionReport } from "../api/permissionPreview";
import type { FirstFillingResponse, PermissionChange } from "../api/types";
import { Button, Card, Field } from "../components/primitives";
import { FirstFilling } from "../components/settings/FirstFilling";
import { FirstVersionDialog } from "../components/settings/FirstVersionDialog";
import { detailOf, useRoleWords } from "../components/settings/projects/roleWords";
import { useT } from "../i18n";

const outcomes = {
  allow: "permissionPreview.allow", conditional: "permissionPreview.conditional", deny: "permissionPreview.deny",
};
const modes = {
  off: "agents.features.boundary.off", log: "agents.features.boundary.log", on: "agents.features.boundary.on",
};

const MOVE = /^move:(\w+)>(\w+):(\w+)$/;
const CREATE = /^create:(\w+)$/;

/** The words of a row: the name of the right, or what the move does. What has no words of its own is named after the right it needs. */
function useWords(rows: PermissionChange[]) {
  const { t } = useT();
  const words = useRoleWords({ actions: [], transitions: rows.flatMap(({ rule }) => {
    const move = MOVE.exec(rule ?? "");
    return rule && move ? [{ id: rule, from: move[1], to: move[2], effect: move[3] }] : [];
  }) });
  return ({ kind, rule, name }: PermissionChange) => {
    if (kind === "action" || !rule) return name;
    const made = CREATE.exec(rule);
    if (made) return t("permissionPreview.create", { status: t(`status.${made[1]}`) });
    const said = words(rule);
    return said === rule ? name : said;
  };
}

function Changes({ title, rows, compare }: { title: string; rows: PermissionChange[]; compare: boolean }) {
  const { t } = useT();
  const words = useWords(rows);
  if (!rows.length) return null;
  return (
    <div className="table-wrap">
      <table className="table">
        <caption>{title}</caption>
        <thead><tr>
          <th scope="col">{t("permissionPreview.permission")}</th>
          <th scope="col">{t("permissionPreview.current")}</th>
          <th scope="col">{t("permissionPreview.proposed")}</th>
          {compare && <th scope="col">{t("permissionPreview.kept")}</th>}
        </tr></thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.kind + ":" + row.id}>
              <th scope="row">{words(row)}{row.kind === "action"
                ? detailOf(row) ? <div className="hint">{detailOf(row)}</div> : null
                : <div className="hint">{t("permissionPreview.move")} <bdi>{row.id}</bdi></div>}</th>
              <td>{t(outcomes[row.current])}</td>
              <td>{t(outcomes[row.proposed])}</td>
              {compare && row.retained !== null && <td>{t(outcomes[row.retained])}</td>}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Projects that an older version made. They are in none of the numbers below: they stand apart until the owner gives them a first version. */
function WithoutFirstVersion({ slugs, onGiven }: { slugs: string[]; onGiven: () => void }) {
  const { t } = useT();
  const [open, setOpen] = useState<string | null>(null);
  return (
    <section data-testid="without-first-version">
      <h3 className="help-group-title">{t("firstVersion.list")}</h3>
      <p>{t("firstVersion.blocks")}</p>
      <ul className="stack">
        {slugs.map((slug) => (
          <li key={slug} className="cluster">
            <bdi>{slug}</bdi>
            <Button size="sm" aria-label={t("firstVersion.openFor", { project: slug })} onClick={() => setOpen(slug)}>{t("firstVersion.open")}</Button>
          </li>
        ))}
      </ul>
      {open ? <FirstVersionDialog slug={open} onClose={() => setOpen(null)} onGiven={() => { setOpen(null); onGiven(); }} /> : null}
    </section>
  );
}

function Comparison({ report }: { report: PermissionReport }) {
  const { t } = useT();
  const { existing, planned, fresh, newActions, items, retainAgentWork } = report;
  const [selected, select] = useState(() => Math.max(0, items.findIndex(row => row.changes.length || row.plannedChanges.length || row.newChanges.length)));
  const item = items[selected];
  /* Before the first roles an account that is off, and a project that is archived, are compared as if they were not: the server counts what they would miss when they come back. */
  const away = report.state !== "unseeded" || !item ? null : item.enabled === false ? (item.archived ? "offArchived" : "off") : item.archived ? "inArchived" : null;
  const changes = item ? item.changes.length + item.newChanges.length + item.plannedChanges.length : 0;
  const totals = [
    [t("permissionPreview.actions"), existing.actions],
    [t("permissionPreview.moves"), existing.transitions],
    [t("permissionPreview.newActions"), fresh.actions],
    [t("permissionPreview.newMoves"), fresh.transitions],
    [t("permissionPreview.plannedActions"), planned.actions],
    [t("permissionPreview.plannedMoves"), planned.transitions],
  ] as const;
  return (
    <>
      <p className="subtle" role="status">{t(report.basis === "mapping" ? "permissionPreview.mapping" : "permissionPreview.stored")}{" "}
        {report.state === "active" ? t("permissionPreview.boundaryHeld") : t("permissionPreview.boundary", { mode: t(modes[report.agentWriteBoundary]), revision: report.agentWriteBoundaryRevision })}</p>
      {items.length === 0 ? <p>{t("permissionPreview.empty")}</p> : (
        <>
          <div className="table-wrap">
            <table className="table" aria-label={t("permissionPreview.totals")}>
              <thead><tr>
                <th scope="col">{t("permissionPreview.totals")}</th>
                <th scope="col">{t("permissionPreview.gains")}</th>
                <th scope="col">{t("permissionPreview.losses")}</th>
                <th scope="col">{t("permissionPreview.conditional")}</th>
                {retainAgentWork && <th scope="col">{t("permissionPreview.remaining")}</th>}
              </tr></thead>
              <tbody>
                {totals.map(([label, row]) => (
                  <tr key={label}>
                    <th scope="row">{label}</th>
                    <td>{row.gains}</td><td>{row.losses}</td><td>{row.conditional}</td>
                    {retainAgentWork && <td>{row.remainingLosses}</td>}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="hint">{t("permissionPreview.counts")}</p>
          {newActions.length > 0 && <p>{t("permissionPreview.newNames", { names: newActions.map((a) => a.name).join(", ") })}</p>}
          {retainAgentWork && <p className="hint">{t("permissionPreview.retention")}</p>}
          <Field control="select" label={t("permissionPreview.pair")} value={selected} onChange={(e) => select(Number(e.currentTarget.value))}>
            {items.map((pair, index) => (
              <option key={index} value={index}>
                {t("permissionPreview.option", { project: pair.project, principal: pair.principalId ?? t("permissionPreview.noAccount"), count: pair.changes.length + pair.newChanges.length + pair.plannedChanges.length })}
                {pair.archived ? t("permissionPreview.archived") : ""}
                {pair.enabled === false ? t("permissionPreview.disabled") : ""}
              </option>
            ))}
          </Field>
          {item && <>
            {away && changes > 0 && <p>{t(`permissionPreview.${away}`)}</p>}
            <Changes title={t("permissionPreview.existing")} rows={item.changes} compare={retainAgentWork} />
            <Changes title={t("permissionPreview.new")} rows={item.newChanges} compare={retainAgentWork} />
            <Changes title={t("permissionPreview.planned")} rows={item.plannedChanges} compare={retainAgentWork} />
            {changes === 0 && <p>{t(item.principalId === null ? "permissionPreview.inactive" : "permissionPreview.unchanged")}</p>}
          </>}
        </>
      )}
    </>
  );
}

// Mounted only for the current owner. Leave the comparison out of all application caches.
export default function PermissionPreview() {
  const { t } = useT();
  const active = useRef<AbortController | null>(null);
  const [pending, setPending] = useState(false);
  const [progress, setProgress] = useState<{ loaded: number; total: number } | null>(null);
  const [result, setResult] = useState<PermissionReport | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [reason, setReason] = useState(""); // of the first filling: it stays when the comparison is read again
  const [filled, setFilled] = useState<FirstFillingResponse | null>(null);
  const [changed, setChanged] = useState(false);
  useEffect(() => () => active.current?.abort(), []);
  /* It stands at the top, far above the button that was pressed. */
  const said = useRef<HTMLParagraphElement>(null);
  useEffect(() => {
    if (!filled) return;
    said.current?.focus({ preventScroll: true });
    said.current?.scrollIntoView?.({ block: "center" });
  }, [filled]);

  function clear() {
    active.current?.abort();
    active.current = null;
    setPending(false);
    setProgress(null);
    setResult(null);
    setFailure(null);
  }

  async function run(compare: boolean, since = false) {
    clear();
    setChanged(since);
    const controller = new AbortController();
    active.current = controller;
    setPending(true);
    try {
      const report = await readPermissionPreview(compare, controller.signal, (loaded, total) => {
        if (!controller.signal.aborted) setProgress({ loaded, total });
      });
      if (!controller.signal.aborted) setResult(report);
    } catch (error) {
      if (controller.signal.aborted) return;
      if (isSessionLost(error)) sessionLost();
      const incomplete = error instanceof InconsistentPreviewError || (error instanceof ApiError && error.code === "stale");
      /* The one refusal that says itself what to do: a project that no agent leads. */
      const led = error instanceof ApiError && (error.detail as { reason?: unknown } | null)?.reason === "lead_is_no_agent";
      setFailure(led ? error.message : t(incomplete ? "permissionPreview.stale" : "permissionPreview.failed"));
    } finally {
      if (active.current === controller) {
        setPending(false);
        active.current = null;
      }
    }
  }

  return (
    <Card as="section" aria-labelledby="access-preview-title" className="permission-preview">
      <Card.Header title={t("permissionPreview.title")} titleId="access-preview-title" />
      <Card.Body className="stack">
        <p>{t("permissionPreview.description")}</p>
        <div className="cluster">
          {pending ? <>
            <Button onClick={clear}>{t("common.cancel")}</Button>
            <span role="status">{t("permissionPreview.loading")}</span>
            {progress && <span className="subtle">{t("permissionPreview.progress", progress)}</span>}
          </> : <>
            <Button variant="primary" wrap onClick={() => void run(false)}>{t(result || failure ? "permissionPreview.restart" : "permissionPreview.start")}</Button>
            {result?.state === "unseeded" && !result.retainAgentWork &&
              <Button wrap onClick={() => void run(true)}>{t("permissionPreview.retain")}</Button>}
            {result && <Button variant="ghost" onClick={clear}>{t("permissionPreview.dismiss")}</Button>}
          </>}
        </div>
        {failure && <p role="alert">{failure}</p>}
        {filled && <p role="status" ref={said} tabIndex={-1}>{t("firstFilling.done")} {t("firstFilling.copy", { name: filled.copyName })}</p>}
        {changed && result && <p role="alert">{t("firstFilling.changedSince")}</p>}
        {result?.state === "unseeded" && !result.retainAgentWork && <FirstFilling key={`filling:${result.version}`} report={result} reason={reason} onReason={setReason}
          onDone={(done) => { setFilled(done); void run(false); }} onChanged={() => void run(false, true)} />}
        {result && result.withoutFirstVersion.length > 0 && <WithoutFirstVersion slugs={result.withoutFirstVersion} onGiven={() => void run(false)} />}
        {result && <Comparison key={result.version} report={result} />}
      </Card.Body>
    </Card>
  );
}
