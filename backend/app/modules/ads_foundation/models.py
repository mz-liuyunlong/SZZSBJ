"""Register the ads Core tables without adding dependencies to old migrations."""

from app.db.base import Base
from app.modules.ads_foundation.schema_0158 import TABLES

ADS_TABLES = {table.name: table.to_metadata(Base.metadata) for table in TABLES}
