/* What the project roles would have said while they stand on Log (CL-853), for every admin: which days count, who would lose something, and what
   these days say nothing about. It only shows; the switch is RolesOn. Nothing while the roles were never on Log. Primitives only. */
import type { ReactNode } from "react";
import { useRoleCounts } from "../../api/rolesSwitch";
import type { RoleCountDay, RoleCountRow } from "../../api/types.generated";
import { useT } from "../../i18n";
import { formatLongDay } from "../../lib/time";
import { Card } from "../primitives";

type T = ReturnType<typeof useT>["t"];

/** The words for one reason; one that this page does not know yet still says something. */
const known = (t: T, key: string, other = "") => { const said = t(key); return said === key ? other : said; };
const why = (t: T, day: RoleCountDay) =>
  known(t, day.why?.startsWith("journal_") ? `watchdog.days.why.${day.why.slice(8)}` : `roleCounts.why.${day.why}`, t("roleCounts.why.unknown"));

function about(t: T, row: RoleCountRow): string {
  if (row.fault) return t("roleCounts.fault");
  if (row.apart) return `${known(t, `roleCounts.apart.${row.apart.replaceAll(": ", "_").replaceAll(" ", "_")}`, row.apart)} ${t(row.allowed ? "roleCounts.would" : "roleCounts.wouldNot")}`;
  if (row.tie) return known(t, `roleCounts.tie.${row.tie}`, row.tie);
  return row.almost ? known(t, `roleCounts.almost.${row.almost}`, row.almost) : "";
}

function Table({ label, columns, rows }: { label: string; columns: string[]; rows: { key: string; cells: ReactNode[] }[] }) {
  return (
    <div className="table-wrap">
      <table className="table table-stack" aria-label={label}>
        <thead><tr>{columns.map((name) => <th key={name}>{name}</th>)}</tr></thead>
        <tbody>{rows.map(({ key, cells }) => <tr key={key}>{cells.map((cell, i) => <td key={columns[i]} data-label={columns[i]}>{cell}</td>)}</tr>)}</tbody>
      </table>
    </div>
  );
}

function Rows({ title, what, rows }: { title: string; what: string; rows: RoleCountRow[] }) {
  const { t } = useT();
  if (rows.length === 0) return null;
  const columns = ["account", "project", "action", "roles", "about", "times"].map((name) => t(`roleCounts.${name}`));
  return (
    <Card variant="accordion">
      <Card.Summary>{title}</Card.Summary>
      <Card.Body className="stack">
        <p>{what}</p>
        <Table label={title} columns={columns} rows={rows.map((row, i) => ({
          key: String(i),
          cells: [row.account, row.project, row.action, row.roles.map((id) => known(t, `accessRole.${id}`, id)).join(", ") || t("roleCounts.roles.none"), about(t, row), row.times],
        }))} />
      </Card.Body>
    </Card>
  );
}

export function RoleCounts() {
  const { t, lang } = useT();
  const { data, isPending, isError } = useRoleCounts();
  if (isPending) return null;
  if (isError) return <Card as="section" data-testid="role-counts"><Card.Body><p role="alert">{t("roleCounts.loadError")}</p></Card.Body></Card>;
  if (data.since === null) return null;
  const days = data.days.filter((day) => day.state !== "before"), unseen = data.rolesNotSeen.length + data.actionsNotSeen.length;
  return (
    <Card as="section" aria-labelledby="role-counts-title" data-testid="role-counts">
      <Card.Header title={t("roleCounts.title")} titleId="role-counts-title" />
      <Card.Body className="stack">
        {data.unreadable ? <p role="alert">{t("roleCounts.unreadable")}</p> : null}
        {!data.counting ? <p role="alert">{t("roleCounts.stopped")}</p> : null}
        <p>{data.good >= data.needed ? t("roleCounts.good.done") : t("roleCounts.good.open")}</p>
        <p>{t("roleCounts.rule", { enough: data.enough })}</p>
        <Table label={t("roleCounts.days")} columns={["day", "questions", "refused", "tied", "faults", "result"].map((name) => t(`roleCounts.${name}`))} rows={days.map((day) => ({
          key: day.day,
          cells: [formatLongDay(day.day, lang), day.questions, day.refused, day.tied, day.faults, day.state === "broken" ? t("roleCounts.state.broken", { why: why(t, day) }) : t(`roleCounts.state.${day.state}`)],
        }))} />
        {data.refused.length === 0 ? <p>{t("roleCounts.no.none")}</p> : null}
        <Rows title={t("roleCounts.no.title", { n: data.refused.length })} what={t("roleCounts.no.what")} rows={data.refused} />
        <Rows title={t("roleCounts.tie.title", { n: data.tied.length })} what={t("roleCounts.tie.what")} rows={data.tied} />
        <Rows title={t("roleCounts.apart.title", { n: data.apart.length })} what={t("roleCounts.apart.what")} rows={data.apart} />
        {unseen > 0 ? (
          <Card variant="accordion">
            <Card.Summary>{t("roleCounts.notSeen.title", { n: unseen })}</Card.Summary>
            <Card.Body className="stack">
              <p>{t("roleCounts.notSeen.what")}</p>
              {data.rolesNotSeen.length > 0 ? <p>{t("roleCounts.notSeen.roles", { names: data.rolesNotSeen.map((id) => known(t, `accessRole.${id}`, id)).join(", ") })}</p> : null}
              {data.actionsNotSeen.length > 0 ? <p>{t("roleCounts.notSeen.actions", { names: data.actionsNotSeen.join("; ") })}</p> : null}
            </Card.Body>
          </Card>
        ) : null}
      </Card.Body>
    </Card>
  );
}
