"""Main-project reviewed API extension point; intentionally outside the SCF artifact.

Discovery spreadsheet entries are not permissions. Add only reviewed definitions
with explicit wire profiles and store-scoped independent policy publication.
"""

from app.integrations.walmart.contracts import Operation


def reviewed_public_operations() -> tuple[Operation, ...]:
    return ()
