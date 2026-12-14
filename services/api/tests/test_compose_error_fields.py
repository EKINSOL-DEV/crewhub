"""CL-750 (kept by CL-491 A2 when the boot unit went): when compose fails on the host it names an image, a port or a bind or secret source in
its own message. The files production reads at every deploy (compose.yaml and the overlay) interpolate exactly four variables of the env
file into those fields (the port and three folders), and no image field takes a variable; the secrets are files, mounted by path. So no
secret value of the env file can land in such a message. Read as TEXT; nothing is run."""

import re

from public_copy import IS_PRIVATE_COPY, REPO, private_path


def test_only_the_port_and_three_folders_of_the_env_file_reach_the_fields_up_names_in_its_errors() -> (
    None
):
    """Compose names an image, a port or a bind or secret source when the host fails it. The variables interpolated into those fields
    are exactly these four (no image is interpolated); the secrets are files, mounted by path."""
    named: set[str] = set()
    paths = [REPO / "compose.yaml"]
    if IS_PRIVATE_COPY:
        paths.append(private_path("compose.omarchy.yaml"))
    for path in paths:
        for line in path.read_text().splitlines():
            field = line.split("#")[0].strip()
            if field.startswith(("image:", "source:", "file:", '- "127.0.0.1:')) or re.match(
                r'- "?\$\{', field
            ):
                named |= set(re.findall(r"\$\{(\w+)", field))
            if field.startswith("image:"):
                assert "${" not in field, line
    if not IS_PRIVATE_COPY:
        assert named == {"CHL_HTTP_PORT", "CHL_HOST_SOCKET_DIR"}, sorted(named)
        return
    assert named == {"CHL_HTTP_PORT", "CHL_DATA_DIR", "CHL_HOST_SOCKET_DIR", "CHL_SECRETS_DIR"}, (
        sorted(named)
    )
