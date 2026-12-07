"""Every setting the bot reads, in one place: environment variables and SSM secrets.

Settings are read from the environment on each call to get(). That is a handful
of dictionary lookups, and it means a changed variable (a test, a script that
sets TABLE_NAME) is always seen. Secrets come from SSM once per Lambda container.
"""

import os
from dataclasses import dataclass

import boto3

# Parameter names under PARAM_PREFIX (PLAN.md §1.5).
SECRET_NAMES = ("telegram-token", "anthropic-key", "webhook-secret")
DEFAULT_MODEL = "claude-haiku-5-5"
DEFAULT_HOME_CURRENCY = "SGD"

_secrets = None  # pylint: disable=invalid-name  # read once per Lambda container


@dataclass(frozen=True)
class Settings:
    """The bot's configuration. Defaults match template.yaml."""

    table_name: str = ""
    param_prefix: str = ""
    allowed_chat_ids: frozenset = frozenset()
    claude_model: str = DEFAULT_MODEL
    # The currency a plain "$" price is in (PLAN.md §3). Every event records it.
    home_currency: str = DEFAULT_HOME_CURRENCY
    # Whether free-text lines go to the AI fallback (PLAN.md §5.4).
    free_text_ai: bool = True

    @classmethod
    def from_env(cls, environ=None) -> "Settings":
        environ = os.environ if environ is None else environ
        raw_chats = environ.get("ALLOWED_CHAT_IDS", "")
        return cls(
            table_name=environ.get("TABLE_NAME", ""),
            param_prefix=environ.get("PARAM_PREFIX", "").rstrip("/"),
            allowed_chat_ids=frozenset(
                int(part) for part in raw_chats.split(",") if part.strip()
            ),
            claude_model=environ.get("CLAUDE_MODEL", DEFAULT_MODEL),
            home_currency=environ.get("HOME_CURRENCY", DEFAULT_HOME_CURRENCY),
            # On unless FREE_TEXT_AI is "off".
            free_text_ai=environ.get("FREE_TEXT_AI", "on").strip().lower() != "off",
        )


def get() -> Settings:
    """The current settings, read from the environment."""
    return Settings.from_env()


def secret(name: str) -> str:
    """Return one secret by its short name, e.g. secret("webhook-secret")."""
    global _secrets  # pylint: disable=global-statement  # cached per Lambda container
    if _secrets is None:
        _secrets = _load_secrets()
    return _secrets[name]


def use_secrets(values: dict):
    """Use these secrets instead of reading SSM: for scripts run on a laptop."""
    global _secrets  # pylint: disable=global-statement
    _secrets = dict(values)


def _load_secrets() -> dict:
    prefix = os.environ["PARAM_PREFIX"].rstrip("/")
    response = boto3.client("ssm").get_parameters(
        Names=[f"{prefix}/{name}" for name in SECRET_NAMES],
        WithDecryption=True,
    )
    missing = response.get("InvalidParameters")
    if missing:
        raise RuntimeError(f"Missing SSM parameters: {', '.join(missing)}")
    return {p["Name"].rsplit("/", 1)[-1]: p["Value"] for p in response["Parameters"]}
