"""Checks of the deployment files that need no server. CI also runs the playbook for real."""
import re
from pathlib import Path

import jinja2
import pytest

ROOT = Path(__file__).resolve().parent.parent


def render(app_env: dict) -> str:
    template = (ROOT / "deployment/templates/env.j2").read_text()
    return jinja2.Environment(trim_blocks=True).from_string(template).render(app_env=app_env)


@pytest.mark.parametrize("empty", [None, ""])
def test_empty_settings_are_left_out(empty):
    env = render({"ADMIN_PASSWORD": "pw", "TS_AUTHKEY": empty, "PUBLIC_BASE_URL": empty})
    assert "ADMIN_PASSWORD='pw'" in env
    assert "TS_AUTHKEY" not in env and "PUBLIC_BASE_URL" not in env and "COMPOSE_FILE" not in env
    assert "None" not in env


def test_tailscale_key_enables_the_sidecar():
    env = render({"TS_AUTHKEY": "tskey-x", "PORT": 8000, "ADMIN_PASSWORD": "it's"})
    assert "COMPOSE_FILE=docker-compose.yml:docker-compose.tailscale.yml" in env
    assert "PORT='8000'" in env and "ADMIN_PASSWORD='it\\'s'" in env


def test_everything_the_image_needs_is_shipped():
    playbook = (ROOT / "deployment/deploy.yaml").read_text()
    shipped = re.search(r"argv: \[tar,(.*?)\]", playbook, re.S)[1]
    shipped = {part.strip() for part in shipped.split(",")}
    dockerfile = (ROOT / "Dockerfile").read_text()
    copied = [name for line in re.findall(r"^COPY (.+)$", dockerfile, re.M) for name in line.split()[:-1]]
    assert copied
    for name in copied:
        name = name.removeprefix("./")
        assert name in shipped, name
        assert f"!{name}" in (ROOT / ".dockerignore").read_text(), name
