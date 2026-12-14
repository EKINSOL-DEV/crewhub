/* Milestone burn-up and breakdowns (CL-37 M4b): the chart card, its legend, markers and hidden table, and the breakdown by
   assignee or by label. The names of the series are the API's (scope, started, completed). */
const burnup: Record<string, string> = {
  "burnup.title": "Burn-up",
  "burnup.series.scope": "Scope",
  "burnup.series.started": "Started or done",
  "burnup.series.completed": "Completed",
  "burnup.days": "{tz} days",
  "burnup.loading": "Loading the burn-up…",
  "burnup.loadError": "Could not load the burn-up.",
  "burnup.empty": "Nothing to plot yet. The chart starts with the first ticket.",
  "burnup.chart.title": "Burn-up of {key}",
  "burnup.chart.desc": "{from} to {to}. On {to}: scope {scope}, started or done {started}, completed {completed}.",
  "burnup.chart.descOneDay": "{to}: scope {scope}, started or done {started}, completed {completed}.",
  "burnup.marker.handoff": "Assigned to agents",
  "burnup.marker.target": "Target date",
  "burnup.marker.on": "{kind}: {day}",
  "burnup.markers": "Markers",
  "burnup.table.caption": "Burn-up of {key}, the last {count} days",
  "burnup.table.captionOne": "Burn-up of {key}, today",
  "burnup.table.day": "Day",

  "breakdown.title": "Breakdown",
  "breakdown.by": "Break down by",
  "breakdown.assignees": "Assignees",
  "breakdown.labels": "Labels",
  "breakdown.list.assignees": "Progress by assignee",
  "breakdown.list.labels": "Progress by label",
  "breakdown.noAssignee": "No assignee",
  "breakdown.noLabel": "No label",
  "breakdown.progress": "{name} progress",
  "breakdown.empty": "No tickets to break down yet.",
  "breakdown.loadError": "Could not load the breakdown.",
};

export default burnup;
