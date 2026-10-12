from dataclasses import dataclass
import os
from pathlib import Path

@dataclass(frozen=True)
class Settings:
    data_dir: Path = Path('./var/codex')
    development: bool = False
    issuer: str = 'https://hub.jdr.yvenat.eu'
    jwks_file: Path | None = None
    jwks_url: str = 'https://hub.jdr.yvenat.eu/.well-known/jwks.json'

    def __post_init__(self):
        if self.jwks_file and not self.development or not self.development and self.issuer.startswith('urn:rpg:dev:'):
            raise ValueError('Development identity forbidden')

    @classmethod
    def from_env(cls):
        mode = os.environ.get('CODEX_DEVELOPMENT', 'false')
        if mode not in ('true', 'false'):
            raise ValueError('Invalid development mode')
        key = os.environ.get('CODEX_JWKS_FILE')
        return cls(Path(os.environ.get('CODEX_DATA_DIR', './var/codex')), mode == 'true',
                   os.environ.get('CODEX_JWT_ISSUER', 'https://hub.jdr.yvenat.eu'), Path(key) if key else None,
                   os.environ.get('CODEX_JWKS_URL', 'https://hub.jdr.yvenat.eu/.well-known/jwks.json'))
