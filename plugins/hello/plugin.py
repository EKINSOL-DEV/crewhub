"""The hello-world plugin (CL-259): a greeting per project, kept in its own table, and one button
that adds a comment to a ticket through the comment function. It shows the whole shape of a
plugin in one small file:

- `ctx.router` routes live under `/api/plugins/hello/...`; a path with `{slug}` or `{ref}` is
  checked by the core against the project's switch (409 `plugin_off`), so nothing here repeats it;
- `ctx.write()` changes only `p_hello_*` tables; `ctx.read` reads anything;
- `ctx.comment()` is the only way to write a comment (never a table write).
"""

from typing import Annotated, Any

from fastapi import Depends
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

DEFAULT_GREETING = "Hello, world"


class GreetingIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class GreetingOut(BaseModel):
    text: str
    updatedAt: str | None = Field(default=None)
    updatedBy: str | None = Field(default=None)


def register(ctx: Any) -> None:
    def greeting_of(project_id: str) -> GreetingOut:
        row = ctx.read.query_one(
            "SELECT text, updated_at, updated_by FROM p_hello_greetings WHERE project_id = ?",
            (project_id,),
        )
        if row is None:
            return GreetingOut(text=DEFAULT_GREETING)
        return GreetingOut(
            text=row["text"], updatedAt=row["updated_at"], updatedBy=row["updated_by"]
        )

    @ctx.router.get("/projects/{slug}/greeting")
    def read_greeting(slug: str) -> GreetingOut:
        return greeting_of(str(ctx.project(slug)["id"]))

    @ctx.router.put("/projects/{slug}/greeting")
    def write_greeting(
        slug: str, body: GreetingIn, principal: Annotated[Any, Depends(ctx.person)]
    ) -> GreetingOut:
        project_id = str(ctx.project(slug)["id"])
        ctx.active_project(project_id)
        with ctx.write() as tx:
            # only for the plugins of crewhub itself: leave this line out of a copy
            tx.ask(principal.id, "project.configure", project_id)
            tx.execute(
                "INSERT INTO p_hello_greetings (project_id, text, updated_at, updated_by)"
                " VALUES (?, ?, ?, ?)"
                " ON CONFLICT (project_id) DO UPDATE SET text = excluded.text,"
                " updated_at = excluded.updated_at, updated_by = excluded.updated_by",
                (project_id, body.text, ctx.now(), principal.id),
            )
        return greeting_of(project_id)

    @ctx.router.post("/tickets/{ref}/say-hello", status_code=201)
    def say_hello(ref: str, principal: Annotated[Any, Depends(ctx.person)]) -> dict[str, str]:
        project_id = str(ctx.ticket(ref)["project_id"])
        ctx.active_project(project_id)
        row = ctx.comment(
            ref,
            actor_id=principal.id,
            text=f"Hello from the hello plugin: {greeting_of(project_id).text}",
            copied=True,
        )
        return {"commentId": str(row["id"])}
