"""Load .env before any submodule reads os.environ."""
from pathlib import Path

from dotenv import load_dotenv

# Variables already set in the real environment take precedence over .env.
load_dotenv(Path(__file__).resolve().parent.parent / ".env")
