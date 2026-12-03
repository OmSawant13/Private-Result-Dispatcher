"""Start the portal:  python -m result_portal   (http://localhost:8000)"""

from pathlib import Path

import uvicorn


def main() -> None:
    # Bound to this machine only. Put a reverse proxy with HTTPS in front before exposing it.
    uvicorn.run("result_portal.web.app:app", host="127.0.0.1", port=8000,
                reload=True, reload_dirs=[str(Path(__file__).resolve().parent)])


if __name__ == "__main__":
    main()
