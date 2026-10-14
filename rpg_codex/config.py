from dataclasses import dataclass
import os
from pathlib import Path
from sqlalchemy.engine import make_url

@dataclass(frozen=True)
class Settings:
    data_dir: Path = Path('./var/codex')
    development: bool = False
    issuer: str = 'https://hub.jdr.yvenat.eu'
    jwks_file: Path | None = None
    jwks_url: str = 'https://hub.jdr.yvenat.eu/.well-known/jwks.json'

    database_url: str | None = None
    rules_origin: str | None = None

    def __post_init__(self):
        if self.jwks_file and not self.development or not self.development and self.issuer.startswith('urn:rpg:dev:'):
            raise ValueError('Development identity forbidden')
        if self.database_url is not None:
            try:
                url = make_url(self.database_url)
            except Exception:
                raise ValueError('Invalid CODEX_DATABASE_URL') from None
            if url.drivername == 'sqlite':
                if not self.development:
                    raise ValueError('SQLite requires explicit development mode')
            elif url.drivername != 'postgresql+psycopg':
                raise ValueError('Use postgresql+psycopg or development sqlite')

        if self.rules_origin is not None:
            from rpg_codex.core.rules import RulesProvider
            RulesProvider(self.rules_origin, development=self.development)

    @classmethod
    def from_env(cls):
        mode = os.environ.get('CODEX_DEVELOPMENT', 'false')
        if mode not in ('true', 'false'):
            raise ValueError('Invalid development mode')
        key = os.environ.get('CODEX_JWKS_FILE')
        return cls(Path(os.environ.get('CODEX_DATA_DIR', './var/codex')), mode == 'true',
                   os.environ.get('CODEX_JWT_ISSUER', 'https://hub.jdr.yvenat.eu'), Path(key) if key else None,
                   os.environ.get('CODEX_JWKS_URL', 'https://hub.jdr.yvenat.eu/.well-known/jwks.json'),
                   os.environ.get('CODEX_DATABASE_URL') or None,
                   os.environ.get('CODEX_RULES_ORIGIN') or None)
