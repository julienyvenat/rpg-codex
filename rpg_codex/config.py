from dataclasses import dataclass, field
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
    embedding_provider: str = "disabled"
    embedding_model: str = "dev-sha256-v1"
    embedding_dimensions: int = 16
    embedding_origin: str | None = None
    embedding_api_key: str | None = field(default=None, repr=False)
    membership_token_file: Path | None = field(default=None, repr=False)
    hub_secret_file: Path | None = field(default=None, repr=False)
    # rpg-media, pour écouter et remplacer les médias préparés dans le Studio (lot 3) ; exige hub_secret_file.
    media_origin: str | None = None
    # rpg-gm-agents, pour l'IA intégrée au Studio avec la clé du membre (CDC « Créer un univers par chat », lot 7).
    gm_agents_origin: str | None = None
    # Fournisseur des morceaux générés (CDC « Musique générée en local », lot 2) : `default` (PC de calcul local) ou
    # `fake-music` (piles de test sans carte graphique).
    music_provider: str = "default"
    animation_provider: str = "default"
    # Rattachement des univers en texte seul dès que rpg-rules publie leur système (CDC « Systèmes de règles
    # multiples », SR-9) : intervalle de vérification en secondes, 0 pour le couper.
    rules_attach_seconds: int = 300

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

        if self.media_origin is not None:
            from rpg_codex.core.media import MediaMaps
            MediaMaps(self.media_origin, lambda: "", development=self.development)

        if self.music_provider not in ("default", "fake-music"):
            raise ValueError("Invalid CODEX_MUSIC_PROVIDER")
        if self.animation_provider not in ("default", "fake-animation"):
            raise ValueError("Invalid CODEX_ANIMATION_PROVIDER")

        if type(self.rules_attach_seconds) is not int or not (self.rules_attach_seconds == 0 or 30 <= self.rules_attach_seconds <= 86400):
            raise ValueError("Invalid CODEX_RULES_ATTACH_SECONDS")

        if self.gm_agents_origin is not None:
            from rpg_codex.core.assistant import StudioAssistant
            StudioAssistant(self.gm_agents_origin, development=self.development)

        if self.embedding_provider not in ("disabled", "deterministic", "http"):
            raise ValueError("Invalid embedding provider")
        if self.embedding_provider == "deterministic" and not self.development:
            raise ValueError("Deterministic embeddings require development mode")
        if not isinstance(self.embedding_model, str) or not 1 <= len(self.embedding_model) <= 100 or type(self.embedding_dimensions) is not int or not 2 <= self.embedding_dimensions <= 2048:
            raise ValueError("Invalid embedding configuration")
        if self.embedding_provider == "http":
            from rpg_codex.core.embeddings import HttpEmbeddings
            HttpEmbeddings(self.embedding_origin or "", model=self.embedding_model,
                dimensions=self.embedding_dimensions, development=self.development)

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
                   os.environ.get('CODEX_RULES_ORIGIN') or None,
                   os.environ.get('CODEX_EMBEDDING_PROVIDER', 'disabled'),
                   os.environ.get('CODEX_EMBEDDING_MODEL', 'dev-sha256-v1'),
                   int(os.environ.get('CODEX_EMBEDDING_DIMENSIONS', '16')),
                   os.environ.get('CODEX_EMBEDDING_ORIGIN') or None,
                   os.environ.get('CODEX_EMBEDDING_API_KEY') or None,
                   Path(os.environ['CODEX_HUB_MEMBERSHIP_TOKEN_FILE']) if os.environ.get('CODEX_HUB_MEMBERSHIP_TOKEN_FILE') else None,
                   Path(os.environ['CODEX_HUB_SECRET_FILE']) if os.environ.get('CODEX_HUB_SECRET_FILE') else None,
                   media_origin=os.environ.get('CODEX_MEDIA_ORIGIN') or None,
                   gm_agents_origin=os.environ.get('CODEX_GM_AGENTS_ORIGIN') or None,
                   music_provider=os.environ.get('CODEX_MUSIC_PROVIDER') or 'default',
                   animation_provider=os.environ.get('CODEX_ANIMATION_PROVIDER') or 'default',
                   rules_attach_seconds=int(os.environ.get('CODEX_RULES_ATTACH_SECONDS') or '300'))
