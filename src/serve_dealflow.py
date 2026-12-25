"""Windows launcher for the local API. Bind before opening the database."""
import os
from pathlib import Path
import socket
import sys
from threading import Thread

import uvicorn


def main():
    import _winapi

    owner = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, int(sys.argv[1]))
    marker = Path(os.environ["DEALFLOW_LAUNCH_FILE"])
    config = uvicorn.Config("api.app:create_app_with_db", factory=True,
                            host="127.0.0.1", port=8000, access_log=False)
    server = uvicorn.Server(config)

    def watch_launcher():
        # The Windows venv executable is a shim. Its child can outlive it.
        try:
            while marker.exists():
                if _winapi.WaitForSingleObject(owner, 500) != _winapi.WAIT_TIMEOUT:
                    break
        finally:
            server.should_exit = True
            _winapi.CloseHandle(owner)
            marker.unlink(missing_ok=True)

    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind((config.host, config.port))
        listener.listen()
        Thread(target=watch_launcher, daemon=True).start()
        server.run(sockets=[listener])


if __name__ == "__main__":
    main()
