/* CL-964: the file of the database is gone while crewhub runs. */
export default {
  "databaseFile.gone": "The database file of crewhub is gone",
  "databaseFile.replaced": "Another file stands in the place of the crewhub database",
  "databaseFile.noRestart": "Do not restart crewhub yet. It still has the database open, but only until it stops.",
  "databaseFile.copying": "crewhub is making a copy of the database now. This can take a minute.",
  "databaseFile.copy": "A copy of the database was saved {ago}, in the folder {folder}. What is changed after that is not in it. crewhub makes a newer copy every 15 minutes.",
  "databaseFile.copyDamaged": "A copy was saved {ago}, in the folder {folder}. But the database was damaged already, so this copy is too. Keep it, and look for your newest good backup.",
  "databaseFile.noNewer": "A newer copy could not be made. crewhub tries again every 5 minutes.",
  "databaseFile.todo": "What to do: let nobody work in crewhub, wait for the next copy, stop crewhub, put that copy back, and start it. The guide has the steps under \"When the database file is gone\".",
  "databaseFile.failed.full": "crewhub could not save a copy, because the disk is full. Make room on it. crewhub tries again every 5 minutes.",
  "databaseFile.failed.other": "crewhub could not save a copy. The log says why. crewhub tries again every 5 minutes.",
};
