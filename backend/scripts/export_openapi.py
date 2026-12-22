"""Print the API contract without starting the application or connecting to PostgreSQL."""

import json
import sys

from fastapi.openapi.utils import get_openapi

from technocraft_backend.api import create_app
from technocraft_backend.config import Settings

app = create_app(
    Settings(
        database_url="postgresql://localhost/unused",
        api_token="offline-contract-generation",
        simulation_id="openapi-replay" if "--replay" in sys.argv[1:] else "",
    )
)
print(json.dumps(get_openapi(title=app.title, version=app.version, routes=app.routes)))
