"""CL-583 / CL-584: what the picture routes of a project and of an agent answer."""

from crewhub_loops.contracts.common import Response


def image_url(kind: str, name: str, image_id: str | None) -> str | None:
    """The URL the JSON of a project or an agent carries: it names the image id, so a new picture
    is a new URL (and the browser may keep the old one for ever). None = no picture."""
    if image_id is None:
        return None
    base = f"/api/projects/{name}/image" if kind == "project" else f"/api/agents/{name}/image"
    return f"{base}?v={image_id}"


class ImageResponse(Response):
    # `/api/projects/<slug>/image?v=<image id>` (or `/api/agents/<name>/image?v=...`): the id is
    # in the URL, so a new picture is a new URL; null = no picture (the web shows the letters)
    image_url: str | None = None
