from .database import ConnectionRepositoryMixin
from .schema import SchemaRepositoryMixin


class ConnectionSchemaRepositoryMixin(ConnectionRepositoryMixin, SchemaRepositoryMixin):
    """Compatibility mixin preserving the original ProjectStore MRO entry."""

    pass
