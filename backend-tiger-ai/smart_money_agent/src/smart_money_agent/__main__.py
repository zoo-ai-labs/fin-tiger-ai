import logging
from pathlib import Path
import uvicorn
from smart_money_agent.api import create_app
from smart_money_agent.settings import Settings


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    env_file = Path(__file__).resolve().parents[2] / ".env"
    settings = Settings(_env_file=env_file if env_file.exists() else ".env")
    uvicorn.run(create_app(settings), host="127.0.0.1", port=8000, proxy_headers=False)


if __name__ == "__main__":
    main()
