# Open WebUI

Maintained Compose and inference gateway live here. Runtime data and private `.env` stay outside the checkout (default `/opt/open-webui`). No credentials belong in this repository.

Copy `.env.example` to the runtime directory as `.env`, chmod 600, generate a unique secret and configure the existing isolated inference network, UID/GID and model context limits. Relative data paths resolve inside the runtime directory. Never change an existing secret during migration. The network must provide the Ollama DNS name `ollama`; only the relay joins it. The web interface binds localhost only. Authentication and a trusted reverse proxy remain required for remote access.

Run `./manage.sh build-relay` to build the gateway from the same source used by restricted workspaces. Use `./manage.sh status`, `start`, `stop`, `check-update`, or `update`; append `--state-dir /path/to/private-runtime` to override the standard runtime location. These commands do not execute `.env` as shell code. Existing installations start/stop without rebuilding or pulling.

For initial creation, use Docker Compose with this `compose.yml`, `--project-name open-webui`, `--project-directory` pointing to the private runtime directory and `--env-file` pointing to its `.env`, then `up -d`. Build the relay first. Legacy Compose 1 may fail to recreate containers on modern Docker; prefer Compose 2. Back up the database before upgrades; automatic rollback is not provided.

The inference relay denies model management routes. Docker permissions themselves grant powerful host access: this launcher is for a trusted local operator, not a sandbox for untrusted scripts. The example image tag is an explicit update choice; pin a reviewed digest for reproducible deployments.
