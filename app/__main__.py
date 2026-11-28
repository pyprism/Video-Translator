"""`python -m app`: start the server using HOST/PORT from .env."""
import uvicorn

from . import config

if __name__ == "__main__":
    config.require_password()
    print(f"Open http://{config.HOST}:{config.PORT}  (Ollama: {config.OLLAMA_URL}, model: {config.OLLAMA_MODEL})")
    uvicorn.run("app.main:app", host=config.HOST, port=config.PORT,
                forwarded_allow_ips=config.FORWARDED_ALLOW_IPS)
