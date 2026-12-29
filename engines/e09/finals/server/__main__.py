"""`python -m server`: serve the API and the web app with the settings from the environment (see settings.py)."""

import uvicorn
from .settings import SETTINGS

if __name__ == "__main__":
    # access_log off: uvicorn's access lines carry client addresses; the app logs its own address-free request lines
    uvicorn.run(
        "server.app:app", host=SETTINGS.host, port=SETTINGS.port, access_log=False, timeout_graceful_shutdown=30
    )
