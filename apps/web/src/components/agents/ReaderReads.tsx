/* CL-313: the read log of a read-only bot: its latest requests (the route, the member project, the answer, when). The server never stores a query,
   a ticket key or a body, so none can be shown. A Card with the table the settings cards already use; owner/admin only (the route is). */
import { useReaderReads } from "../../api/agents";
import { useT } from "../../i18n";
import { LoadError } from "../LoadError";
import { Card, Chip } from "../primitives";
import { Time } from "../Time";

export function ReaderReads({ agentId }: { agentId: string }) {
  const { t } = useT();
  const reads = useReaderReads(agentId);
  const rows = reads.data?.reads ?? [];
  return (
    <Card as="section" aria-labelledby="reader-reads-title" data-testid="reader-reads">
      <Card.Header title={t("agents.reader.reads.title")} titleId="reader-reads-title" />
      <Card.Body>
        <p className="subtle">{t("agents.reader.reads.text")}</p>
        <LoadError query={reads} what={t("agents.reader.reads.loadError")} />
        {reads.data && rows.length === 0 ? <p className="hint">{t("agents.reader.reads.none")}</p> : null}
        {rows.length > 0 ? (
          <div className="table-wrap">
          <table className="table reader-reads-table" aria-labelledby="reader-reads-title">
            <thead>
              <tr>
                <th scope="col">{t("agents.reader.reads.when")}</th>
                <th scope="col">{t("agents.reader.reads.route")}</th>
                <th scope="col">{t("agents.reader.reads.project")}</th>
                <th scope="col">{t("agents.reader.reads.status")}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r, i) => (
                <tr key={`${r.ts}-${i}`}>
                  <td><Time iso={r.ts} /></td>
                  <td className="cell-mono">{r.method} {r.route}</td>
                  <td>{r.project ?? "-"}</td>
                  <td>{r.status >= 400 ? <Chip tone="warn">{r.status}</Chip> : r.status}</td>
                </tr>
              ))}
            </tbody>
          </table>
          </div>
        ) : null}
      </Card.Body>
    </Card>
  );
}
