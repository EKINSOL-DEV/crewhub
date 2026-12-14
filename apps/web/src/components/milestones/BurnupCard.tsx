/* The burn-up card (CL-37 M4b): the Card variant `card-chart` of design/kit.css. The legend carries today's numbers, the plot
   the three series (scope, started or done, completed) over the days (of the install's zone) the server counted, the strip under it the
   hand-off and target-date markers. The plot is one image to a screen reader; the numbers of the last 14 days are in a
   visually hidden table next to it. A milestone that never had a ticket has no plot. */
import type { CSSProperties } from "react";
import type { BurnupDay, BurnupMarker, BurnupResponse } from "../../api/types";
import { useT } from "../../i18n";
import { Card } from "../primitives";
import { burnupArea, burnupMax, burnupPath, burnupTicks, burnupTop, hasPlot, placeMarkers, SERIES, tableDays, valueY, type PlacedMarker, type Series } from "./burnup";
import { formatDay } from "../../lib/time";
import { Time } from "../Time";

/* The strings by series and by marker kind, spelled out: a key built from a value is not checked against the table. */
const SERIES_NAME: Record<Series, string> = { scope: "burnup.series.scope", started: "burnup.series.started", completed: "burnup.series.completed" };
const MARKER_NAME: Record<BurnupMarker["kind"], string> = { handoff: "burnup.marker.handoff", target: "burnup.marker.target" };

const position = (vars: Record<string, number>) => vars as CSSProperties;

function Legend({ last }: { last: BurnupDay }) {
  const { t } = useT();
  return (
    <dl className="stat-list" data-testid="burnup-legend">
      {SERIES.map((series) => (
        <div key={series}>
          <dt>
            <span className="chart-key" data-series={series} aria-hidden="true" />
            {t(SERIES_NAME[series])}
          </dt>
          <dd data-testid={`burnup-${series}`}>{last[series]}</dd>
        </div>
      ))}
    </dl>
  );
}

function Plot({ days, markers, milestoneKey }: { days: BurnupDay[]; markers: PlacedMarker[]; milestoneKey: string }) {
  const { t } = useT();
  const first = days[0];
  const last = days[days.length - 1];
  const max = burnupMax(days);
  const top = burnupTop(max);
  const numbers = { from: formatDay(first.day), to: formatDay(last.day), scope: last.scope, started: last.started, completed: last.completed };
  const completed = days.map((d) => d.completed);
  return (
    <div className="chart-plot">
      <svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" aria-labelledby="burnup-plot-title" aria-describedby="burnup-plot-desc" data-testid="burnup-plot">
        <title id="burnup-plot-title">{t("burnup.chart.title", { key: milestoneKey })}</title>
        <desc id="burnup-plot-desc">{t(days.length > 1 ? "burnup.chart.desc" : "burnup.chart.descOneDay", numbers)}</desc>
        {burnupTicks(max).map((v) => (
          <line key={v} className="chart-gridline" x1={0} x2={100} y1={valueY(v, top)} y2={valueY(v, top)} />
        ))}
        <path className="chart-area" d={burnupArea(completed, top)} />
        <path className="chart-line" data-series="scope" d={burnupPath(days.map((d) => d.scope), top)} />
        <path className="chart-line" data-series="started" d={burnupPath(days.map((d) => d.started), top)} />
        <path className="chart-line" data-series="completed" d={burnupPath(completed, top)} />
        {markers.filter((m) => m.kind === "target").map((m) => (
          <line key={m.day} className="chart-target-line" x1={m.x} x2={m.x} y1={0} y2={100} />
        ))}
      </svg>
      {/* today's completed, where the line ends */}
      <span className="chart-dot" aria-hidden="true" style={position({ "--x": 100, "--y": 100 - valueY(last.completed, top) })} />
    </div>
  );
}

/* The numbers behind the plot, for who cannot see it: the markers and one row per day. */
function HiddenTable({ days, markers, milestoneKey }: { days: BurnupDay[]; markers: PlacedMarker[]; milestoneKey: string }) {
  const { t } = useT();
  const rows = tableDays(days);
  return (
    <div className="sr-only">
      {markers.length > 0 ? (
        <ul aria-label={t("burnup.markers")}>
          {markers.map((m) => (
            <li key={`${m.kind} ${m.day}`}>{t("burnup.marker.on", { kind: t(MARKER_NAME[m.kind]), day: formatDay(m.day) })}</li>
          ))}
        </ul>
      ) : null}
      <table data-testid="burnup-table">
        <caption>{rows.length > 1 ? t("burnup.table.caption", { key: milestoneKey, count: rows.length }) : t("burnup.table.captionOne", { key: milestoneKey })}</caption>
        <thead>
          <tr>
            <th scope="col">{t("burnup.table.day")}</th>
            {SERIES.map((series) => (
              <th key={series} scope="col">
                {t(SERIES_NAME[series])}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((d) => (
            <tr key={d.day}>
              <th scope="row">
                <Time iso={d.day} kind="day" />
              </th>
              {SERIES.map((series) => (
                <td key={series}>{d[series]}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Chart({ data, milestoneKey }: { data: BurnupResponse; milestoneKey: string }) {
  const { t } = useT();
  const { days } = data;
  const markers = placeMarkers(days, data.markers);
  const kinds = (["handoff", "target"] as const).filter((kind) => markers.some((m) => m.kind === kind));
  return (
    <Card.Body>
      <Legend last={days[days.length - 1]} />
      <div className="chart">
        <Plot days={days} markers={markers} milestoneKey={milestoneKey} />
        <div className="chart-markers" aria-hidden="true">
          {markers.map((m) => (
            <span key={`${m.kind} ${m.day}`} className="chart-marker" data-kind={m.kind} data-day={m.day} title={t("burnup.marker.on", { kind: t(MARKER_NAME[m.kind]), day: formatDay(m.day) })} style={position({ "--x": m.x })} />
          ))}
        </div>
        <div className="chart-axis" data-testid="burnup-axis">
          <span>{days.length > 1 ? formatDay(days[0].day) : ""}</span>
          <span>{formatDay(days[days.length - 1].day)}</span>
        </div>
        <HiddenTable days={days} markers={markers} milestoneKey={milestoneKey} />
      </div>
      <p className="cluster hint" style={{ "--gap": "var(--space-1) var(--space-4)", margin: 0 } as CSSProperties} data-testid="burnup-notes">
        {kinds.map((kind) => (
          <span key={kind} className="chart-marker-key">
            <span className="chart-marker" data-kind={kind} aria-hidden="true" />
            {t(MARKER_NAME[kind])}
          </span>
        ))}
        <span>{t("burnup.days", { tz: data.tz })}</span>
      </p>
    </Card.Body>
  );
}

export function BurnupCard({ milestoneKey, data, loading, failed }: { milestoneKey: string; data: BurnupResponse | null | undefined; loading: boolean; failed: boolean }) {
  const { t } = useT();
  /* No burn-up on this server: no card, and no placeholder for one. */
  if (data === null) return null;
  return (
    <Card variant="chart" aria-labelledby="burnup-title" data-testid="burnup-card">
      <Card.Header title={t("burnup.title")} titleId="burnup-title" />
      {data && hasPlot(data.days) ? (
        <Chart data={data} milestoneKey={milestoneKey} />
      ) : data ? (
        <Card.State data-testid="burnup-empty">
          {t("burnup.empty")}
        </Card.State>
      ) : failed ? (
        <Card.State role="alert">
          {t("burnup.loadError")}
        </Card.State>
      ) : loading ? (
        <Card.State>{t("burnup.loading")}</Card.State>
      ) : null}
    </Card>
  );
}
