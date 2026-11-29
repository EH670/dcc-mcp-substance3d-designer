"""Close the package that owns the active Designer graph."""

from __future__ import annotations

from dcc_mcp_core.skill import skill_entry

from dcc_mcp_substance3d_designer.graph_authoring import close_package
from dcc_mcp_substance3d_designer.skill_support import typed_result


@skill_entry
def main(force: bool = False, **_kwargs):
    return typed_result("Closed Designer package", close_package, force)
