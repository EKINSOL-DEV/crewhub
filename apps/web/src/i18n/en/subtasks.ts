/* Subtasks (CL-111 S4): the board chip and rows, the Subtasks card, the parent line, the Done refusal, the board filter. */
const subtasks: Record<string, string> = {
  "subtasks.title": "Subtasks",
  "subtasks.count": "{done} of {total} done",
  "subtasks.progress": "Subtasks done",
  "subtasks.empty": "No subtasks yet. Split work into subtasks that can go to different agents.",
  "subtasks.loadFailed": "The subtasks could not be loaded.",
  "subtasks.retry": "Try again",
  "subtasks.list": "Subtasks of {key}",
  "subtasks.unassigned": "Unassigned",
  "subtasks.add": "New subtask",
  "subtasks.addPlaceholder": "Title of the subtask",
  "subtasks.addButton": "Add subtask",
  "subtasks.assignee": "Assignee",
  "subtasks.assigneeNone": "Unassigned",
  "subtasks.added": "Subtask {key} added",
  "subtasks.carrier": "A release's discussion ticket has no subtasks.",
  "subtasks.assigneeForbidden": "That agent is not a member of this project. Choose another assignee.",
  "subtasks.closedParent": "A Done or archived ticket takes no new subtask.",
  "subtasks.limitReached": "This ticket has the most subtasks it can have. Close some before adding more.",

  "subtasks.parent.label": "Subtask of",
  "subtasks.parent.link": "Open the parent ticket {key}",
  "subtasks.crumb.hint": "A subtask of {key}",

  "subtasks.chip": "{done}/{total}",
  "subtasks.chipHint": "{done} of {total} subtasks done",
  "subtasks.chipOf": "of {key}",
  "subtasks.expandLabel": "{done}/{total} subtasks",
  "subtasks.rowAssignee": "Assigned to {name}",

  "subtasks.refused.title": "{key} still has open subtasks",
  "subtasks.refused.one": "Close or reject {list} first.",
  "subtasks.refused.other": "Close or reject {n} subtasks first: {list}.",
  "subtasks.refused.show": "Show subtasks",
  "subtasks.refused.more": "and {n} more",
  "subtasks.doneRule": "This ticket can be Done once every subtask is closed. Reject the ones you will not do.",

  "filter.subtasks": "Subtasks",
  "filter.subtasks.include": "Show with tickets",
  "filter.subtasks.only": "Only subtasks",
};
export default subtasks;
