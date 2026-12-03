"""Request-scoped NetBox branch activation for synchronization routes."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Query

from proxbox_api.dependencies import NetBoxSessionDep


async def activate_netbox_branch_for_sync(
    netbox_session: NetBoxSessionDep,
    netbox_branch_schema_id: Annotated[
        str | None,
        Query(
            description=(
                "Optional netbox-branching schema_id (X-NetBox-Branch). When set, all "
                "NetBox writes performed by this synchronization request carry the branch "
                "header, including writes produced while an SSE response is streaming."
            ),
        ),
    ] = None,
) -> AsyncIterator[None]:
    """Keep the NetBox SDK branch header active for the complete response cycle."""
    if not netbox_branch_schema_id:
        yield
        return
    async with netbox_session.activate_branch(netbox_branch_schema_id):
        yield


NETBOX_BRANCH_SCOPE_DEPENDENCY = Depends(
    activate_netbox_branch_for_sync,
    scope="request",
)
