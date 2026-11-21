from pathlib import Path
from pydantic_settings import BaseSettings
import yaml


class Settings(BaseSettings):
    elevenlabs_api_key: str = ""
    anthropic_api_key: str = ""
    packages_dir: Path = Path("/packages")
    outputs_dir: Path = Path("/outputs")

    model_config = {"env_file": ".env", "extra": "ignore"}


def load_yaml_config() -> dict:
    cfg_path = Path(__file__).parent.parent / "config.yaml"
    if cfg_path.exists():
        return yaml.safe_load(cfg_path.read_text())
    return {}


settings = Settings()
yaml_config = load_yaml_config()
