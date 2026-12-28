const rolesOff: Record<string, string> = {
  "rolesOff.title": "Turn the project roles off",
  "rolesOff.on": "The project roles are on. They decide who may do what in a project.",
  "rolesOff.log": "The project roles are on Log. They refuse nothing.",
  "rolesOff.unreadable": "crewhub cannot read whether the project roles are on. Until it can, it refuses what the roles decide, except to an admin in their own browser session. You can turn them off here.",
  "rolesOff.unknown": "This page could not ask crewhub whether the project roles are on. You can turn them off here anyway.",
  "rolesOff.go": "Turn the roles off",
  "rolesOff.confirmTitle": "Turn the project roles off?",
  "rolesOff.confirm": "Then the project roles decide nothing any more, in any project. The roles that people have stay stored.",
  "rolesOff.after": "The write boundary for agents then counts as its own setting stands.",
  "rolesOff.after.off": "The write boundary for agents then counts as its own setting stands, and that is Off: it no longer refuses an agent anything.",
  "rolesOff.after.log": "The write boundary for agents then counts as its own setting stands, and that is Log: it writes down what it would refuse, and refuses nothing.",
  "rolesOff.after.on": "The write boundary for agents then counts as its own setting stands, and that is On: it keeps refusing.",
  "rolesOff.after.stoodOnLog": "On Log the project roles refused nothing yet. The write boundary for agents keeps following its own setting.",
  "rolesOff.intake": "Where Intake is on, its pages close until the project roles are on again: nobody can send or answer a request. The requests stay stored, and one that became a ticket can still be read there.",
  "rolesOff.checks": "Where the owner allowed a plugin to refuse changes, that stops too, until the project roles are on again.",
  "rolesOff.again": "Turning them on again takes a few steps: put them on Log, turn the agent write boundary on, and then give a reason not to wait for a whole day on Log. Waiting works too, but a day counts only when agents asked crewhub at least 150 times.",
  "rolesOff.yes": "Turn off",
  "rolesOff.done": "The project roles are off.",
  "rolesOff.unsure": "It is not certain that the project roles are off. Reload this page and look again.",
};

export default rolesOff;
