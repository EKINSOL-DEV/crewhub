# Intake: erasing a request and removing a file

A request can hold something that should never have been sent: a password, or details of a person. An admin of the project, or a human admin of the installation, can then erase the text or remove a file. The button **Erase or remove…** stands with the request on the Intake page, and on the ticket when the request was accepted. An admin of the installation has it on the ticket; on the Intake page only with the role of project admin or triager in that project. It also stands under the line that says that a request cannot be read: a damaged request can be erased too. It works in your own web session only: never for an agent, a key or a plugin. It also works after Intake was switched off in the project. In an archived project nobody can erase: take the project out of the archive first.

An admin of the project who is no triager can open the Intake page too, only for this. They read the messages, the internal notes and the files, so that they can choose what has to go. They decide nothing about a request. The reasons and what the lead quoted go too, but they do not see those there.

Are you admin of the project and triager, and does the Intake page not open? Then Intake refuses its work here, for example because its approval does not count any more. A request that became a ticket you erase on the ticket. For a request that is no ticket yet, ask an admin of the installation to switch Intake off in this project: the page opens again and you can erase. After it is switched on again, requesters see only the outcome, until somebody chooses what they see.

**Erase before you take Intake itself out of the installation.** Without the package of Intake nobody can erase any more, while the texts stay in the database and the files on the disk. Is it out already? Put the same version of the package back, restart crewhub, and erase then. To stop using Intake, switch it off in the project: then you can still erase.

**Erasing cannot be undone.**

## What goes

- The title, the text, every message and internal note, the reasons, and what the lead quoted. All of it at once, up to the message you read.
- A file: its name and its content. Another file with the same content stays.

Nobody can open it from that moment, also not with an old link.

## What stays

- Who did what and when, the classes, and the decision. The checks of a second person work out exactly as before.
- One line: who erased the text or removed a file, and when. It never says what it was. The requester reads "a person" instead of a name, unless that person wrote to them before.
- **How long each text was.** A text is overwritten with as many blanks, so its length can still be seen in the database.
- **The copy on the ticket.** An accepted request became a ticket with its own title and text. You can change those on the ticket, but the old ones stay in its history and nobody can take them out. Comments, reports and releases that repeat them stay too. Deleting a comment on the ticket only hides it. Its text stays in the database, and its first 500 characters in the history of the ticket.
- **A reply that became a request of its own.** Its text stands in both requests, and each is erased by itself. The question before erasing names the other one.
- **Every older copy of the database**: your backups, the copy that an update makes, and the copy of a trial start. If an older backup is put back, the text is back too: erase it again. The steps after a backup are in the guide of your installation: [from source](install-source.md#putting-a-backup-back) or [with Docker](compose.md#putting-a-backup-back).
- **Copies made earlier still hold what you erased.** crewhub removes its own old copies by number, not by time: a new copy takes the place of the oldest one. With the service that is after about a week. From source, with Docker and in the Mac app it is only after later updates, and that can take months. These stay until a person removes them: copies of an earlier database (when crewhub once started with a new, empty one), a copy that is damaged or cannot be read, a copy that you made in another way than with crewhub, and every folder `set-aside-…`, `replaced-…`, `before-anew-…` (also one inside the uploads folder) or `crewhub-rescued-…` (made when the database file was gone; it stands beside the database, or in your home folder). Look here after you erased something, and remove what you no longer need:
  - from source: `data/state/backup`, `set-aside-…` in `data/state`, and `crewhub-before-….db` and `damaged-….db` in `data`. Only the database is in these copies, not the uploaded files.
  - with Docker: `state/backup` in your `CHL_STATE_HOME`, and `set-aside-…` in `state`. Also only the database.
  - as a service: `~/.local/state/crewhub-loops/backup`. Uploaded files are in `uploads-….tar`, in `crewhub-backup-….tar` (made by an update, never removed by crewhub) and in `replaced-…` (made by `crewhub service restore`). An uploads file goes only after three newer ones, and a new one is made only when your uploaded files changed, so that can take longer. An older one can stay for good when uploaded files are missing in newer ones, or when your uploads folder became less than half as big: remove it yourself, together with its `.sha256` file, when it must go.
  - the Mac app: `~/Library/Application Support/be.ekinsol.crewhub/backup`. Each copy holds the uploaded files too.
- **Keep at least one good copy.** Make a new one after you erased, before you remove the old ones.
- The kind and the size of a removed file can still be found in the database file. Its name and its content cannot.
- A file that somebody chose but never sent is not part of a request, so there is no button for it. crewhub sets it aside after a day and deletes it about a month later.
- What somebody downloaded, and what a lead has already read.

## When it is really gone

crewhub overwrites the text in the database file, and then empties the log file beside it (`crewhub.db-wal`). Usually that takes a few seconds. While another program reads the database, such as a backup, it has to wait. Until it is done the page says **that is not finished yet**. If it takes longer than a day, the admins get a notice: close that program, or restart the server. If the server stops halfway, it goes on at the next start.

A file counts as removed only after crewhub looked at the disk and it is not there. If the folder of the files is not there, for example because its disk is not connected, or if a file cannot be deleted, the page keeps saying that it is not finished, and what has to be done: connect the disk, check that crewhub may write there, and restart crewhub or wait for the next try. It tries again every hour. The log says what went wrong, without the name of the file. Keep the folder on a disk of the server itself: while crewhub looks at a network disk that does not answer, everything else that has to be saved waits. While that folder is missing crewhub takes no new files for Intake.

crewhub knows the folder by an empty file in it, `intake/.crewhub-files`, or, when that is missing, by all other files of Intake: each must be there with its own size. A backup of the uploads takes that file along, and a restore puts it back. If you put the files back in another way and leave it out, while another file is missing too or none is left, crewhub cannot tell whether it is the right folder. It then keeps saying that it is not finished. Put the whole folder back. Only if you are sure that it is the right folder, make that empty file yourself.

crewhub cannot promise anything about the disk itself. An SSD, a file system with snapshots or a synchronised folder can keep an older version of a block. If that matters to you, encrypt the disk, and count snapshots as backups.

If a password was in the text, change the password as well.

## When the database is damaged

A request that cannot be read can be erased too. If the damage took away a message itself, crewhub cannot erase the text or the file that came with it. The page then says that something stayed, and which kind: a text, a file, or a file of which crewhub does not know the request any more. Only whoever runs the server can take that away, in the database itself.

### What an erase cannot see when the database was damaged

crewhub checks that every message still has its own text and its own file. If one is missing, the page says that something stayed. Two things it cannot see:

- **A file that came to stand with another request of the same person.** crewhub sees that only when the two messages were sent more than a minute apart, or have another place in their request. If not, it thinks that the file belongs there. You then find it with that other request, and can remove it there.
- **Two damages at once.** If a message was lost, and its text came to stand with another request too, nothing shows any more where it came from.

This only happens when the database file itself was damaged or changed by hand, never by using crewhub. If you are not sure, whoever runs the server can search the database for the words.

## An open request

Without its text nobody can accept a request any more. It can still be declined, and the requester can withdraw it. After an accepted request the requester can write again, and that can be erased again.
