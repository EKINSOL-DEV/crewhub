const rolesOn: Record<string, string> = {
  "rolesOn.log.title": "Put the project roles on Log",
  "rolesOn.log.what": "On Log crewhub writes down what the project roles would refuse, and refuses nothing. So you see what would change before you turn them on.",
  "rolesOn.log.go": "Put them on Log",
  "rolesOn.log.ask": "Put the project roles on Log?",
  "rolesOn.log.after": "Nothing is refused by this. You can turn it off again at any moment.",
  "rolesOn.log.done": "The project roles are on Log.",
  "rolesOn.on.title": "Turn the project roles on",
  "rolesOn.on.what": "When the project roles are on, they decide who may do what in a project.",
  "rolesOn.on.go": "Turn the roles on",
  "rolesOn.on.ask": "Turn the project roles on?",
  "rolesOn.on.after": "From then on crewhub refuses what the roles do not allow, in every project.",
  "rolesOn.on.outside": "While the roles are on, an agent from outside a project can only work on a ticket where somebody let it in, whatever the setting of the write boundary says. It can then no longer make tickets or reports there, change releases, or work or comment on a ticket where nobody let it in. You can turn the roles off at any moment; then that setting counts again.",
  "rolesOn.on.done": "The project roles are on.",
  "rolesOn.missing": "This is not possible yet. Still missing:",
  "rolesOn.peopleOne": "And 1 more thing that people still have to finish.",
  "rolesOn.people": "And {n} more things that people still have to finish.",
  "rolesOn.loadError": "What is still missing could not be loaded. Reload this page.",
  "rolesOn.changed": "Something changed since you looked, so nothing was saved. Look again at what stands here.",
  "rolesOn.unsure": "It is not certain that this was saved. Reload this page and look where the project roles stand.",
};

export default rolesOn;
