from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# Il file .env sta nella root del repository, condiviso con docker compose.
REPO_ROOT = Path(__file__).resolve().parents[2]
ROOT_ENV = REPO_ROOT / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AIORCH_", env_file=ROOT_ENV, extra="ignore")

    database_url: str = "postgresql+asyncpg://aiorch:aiorch-dev@127.0.0.1:5452/aiorch"
    # Solo al primo avvio, per creare il provider "Ollama": poi si gestisce dalle impostazioni.
    ollama_url: str = "http://127.0.0.1:11434"
    # Come sopra, per il provider "ComfyUI" (generazione di immagini in locale).
    comfyui_url: str = "http://127.0.0.1:8188"
    default_model: str = "auto"
    cors_origins: list[str] = ["http://localhost:3010", "http://127.0.0.1:3010"]
    api_token: str = ""
    # Versione installata e modo in cui è installata («desktop», «docker»; vuoto: dal repository).
    app_version: str = ""
    install_kind: str = ""
    # Da dove arrivano gli aggiornamenti: le Releases del repository pubblico.
    update_repo: str = "emanueledemarchis/Orkuzio"
    update_api: str = "https://api.github.com"
    # Indirizzo della UI, per i link che il server MCP restituisce (tavolo, traccia).
    ui_url: str = "http://127.0.0.1:3010"
    # Condivisione dei modelli con gli host (spenta finché non la si abilita).
    share_host: str = "0.0.0.0"
    share_port: int = 8020
    # Un workspace può essere registrato solo sotto una di queste cartelle.
    workspace_roots: list[str] = ["~/Projects"]
    # Contesto per le conversazioni con strumenti (i risultati dei tool occupano spazio).
    agent_num_ctx: int = 32768
    # Rete di sicurezza alta, in chat come al tavolo: chi non fa progressi viene richiamato a
    # chiudere e poi chiamato senza strumenti (chat/stream.py). Con 12 passi 7 lavori in chat su 12
    # venivano fermati mentre andavano avanti, compresi i tre falliti.
    agent_max_steps: int = 40
    team_agent_max_steps: int = 40
    # Token letti da un compito del tavolo (somma dei passi) oltre cui gli si chiede di chiudere
    # con quello che ha: un modello locale che esplora tutto il progetto costa minuti (benchmark
    # del 16 dicembre: bonsai-2:27b 250.000 token in 185 s dove a mimo ne bastavano 46.000).
    team_task_read_tokens: int = 100_000
    # Budget di un lavoro al tavolo: token di tutti gli agenti e numero di compiti (piano, giri di
    # revisione e ripianificazione compresi). Superato, non partono compiti nuovi.
    team_run_max_tokens: int = 400_000
    team_run_max_tasks: int = 16
    # Tempo (minuti dall'inizio) e costo (dollari dei modelli a pagamento) di un lavoro.
    team_run_max_minutes: int = 90
    team_run_max_cost_usd: float = 2.0
    # Budget di un compito: tentativi complessivi (primo avvio + nuovi tentativi; le riprese
    # tecniche dopo un riavvio continuano lo stesso tentativo).
    team_task_max_attempts: int = 3
    # Sandbox dei progetti PHP: immagine con php-cli (quella di WordPress lo ha già).
    sandbox_php_image: str = "wordpress:latest"
    # Database per la prova dei plugin WordPress (immagine già presente: niente download).
    sandbox_wp_db_image: str = "mariadb:11"
    # Plugin da attivare nel WordPress di prova prima di quello del workspace (es. WooCommerce);
    # vuoto: data/wordpress-plugins.
    sandbox_wp_plugins_dir: str = ""
    # Budget esaurito: quanto si aspetta la risposta a «Continua?» prima di fermarsi (secondi).
    team_budget_wait_s: int = 600
    # Budget di un'esecuzione (un giro dell'agente): passi sopra, qui token e tempo.
    agent_max_execution_tokens: int = 150_000
    agent_max_execution_minutes: int = 20
    # Tetto ai token di **una** risposta del modello (ragionamento compreso): un modello che entra
    # in un ciclo si ferma qui invece di generare per ore e tenere occupato Ollama per tutti.
    agent_max_output_tokens: int = 12_288
    # Chiave di cifratura delle API key e file allegati.
    data_dir: str = str(REPO_ROOT / "data")
    max_attachment_mb: int = 20
    # Trascrizione della voce in chat (faster-whisper in locale, in <data_dir>/whisper).
    whisper_model: str = "small"
    # Indice dei workspace e memoria delle conversazioni (fase 2).
    qdrant_url: str = "http://127.0.0.1:6333"
    # Predefinito per gli embedding (modificabile dalle impostazioni).
    embedding_model: str = "bge-m3"


@lru_cache
def get_settings() -> Settings:
    return Settings()
