"""Every tool declaration Gemini gets lists each argument it requires (Phase 7).

Gemini refuses a whole request when a declaration's "required" names an argument its
"properties" do not hold: calendar_create's "title" was once stripped together with
pydantic's labels, and every message failed.
"""

import json
from typing import Any, cast

from app.agent.tools import default_registry
from app.agent.tools.calendar import CalendarAccess
from app.agent.tools.gmail import MailAccess
from app.agent.tools.vault import VaultAccess
from app.agent.tools.web import WebAccess


def test_every_required_argument_is_declared_even_one_named_title() -> None:
    anything = cast(Any, object())
    registry = default_registry(
        anything,
        web=cast(WebAccess, anything),
        calendar=CalendarAccess(anything),
        mail=MailAccess(anything, anything),
        vault=VaultAccess("https://x.example", 10, 5, anything),
    )
    specs = registry.specs()
    assert {"calendar_create", "calendar_delete", "gmail_send", "web_search"} <= {
        s.name for s in specs
    }
    for spec in specs:
        properties = spec.parameters.get("properties", {})
        assert set(spec.parameters.get("required", [])) <= set(properties), spec.name
        labels = {k: v for k, v in spec.parameters.items() if k not in ("properties", "required")}
        assert '"title"' not in json.dumps(labels), spec.name
        for name, schema in properties.items():
            assert "title" not in schema, f"{spec.name}.{name} keeps pydantic's label"
    create = next(s for s in specs if s.name == "calendar_create")
    assert "title" in create.parameters["properties"]
