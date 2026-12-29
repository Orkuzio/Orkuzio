.PHONY: up down migrate backend frontend check check-backend check-frontend backup restore-test export-key eval build install-services update-services services-status services-logs uninstall-services

up:            ## Avvia Postgres e Qdrant
	docker compose up -d

down:
	docker compose down

migrate:       ## Applica le migrazioni Alembic
	cd backend && .venv/bin/alembic upgrade head

backend:       ## API su http://127.0.0.1:8010 (docs su /docs)
	cd backend && .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8010 --reload --reload-dir app

frontend:      ## UI su http://localhost:3010
	npm --prefix frontend run dev

backup:        ## Backup di Postgres, Qdrant e data/ in backups/ (contiene segreti)
	./scripts/backup.sh

restore-test:  ## Prova il ripristino dell'ultimo backup in container separati (l'app non viene toccata)
	./scripts/restore-test.sh

export-key:    ## Copia cifrata (gpg, con una passphrase) di secret.key da tenere fuori da questa macchina
	./scripts/export-key.sh

eval:          ## Valutazione di ricerca e memoria (evals/cases.json), con soglie e storico
	cd backend && .venv/bin/python -m app.evals ../evals/cases.json

quality-gate:  ## Come eval, più le risposte del modello: esce con errore se sotto soglia o in calo
	cd backend && .venv/bin/python -m app.evals ../evals/cases.json --answers

install-hooks: ## Hook di pre-push: valutazioni quando il push tocca ricerca, memoria o router
	ln -sf ../../scripts/pre-push .git/hooks/pre-push

check: check-backend check-frontend

check-backend:
	cd backend && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pyright && .venv/bin/pytest -q

test-postgres:  ## Migrazioni e coda dei lavori su un Postgres vero, usa e getta (serve Docker)
	./scripts/test-postgres.sh

check-frontend:
	npm --prefix frontend run check

build:         ## Compila il frontend per la produzione
	npm --prefix frontend run build

install-services:   ## Servizi systemd utente: stack, backend e frontend compilato, all'avvio
	./scripts/services.sh install

update-services:    ## Dopo un git pull: ricompila e riavvia
	./scripts/services.sh update

services-status:
	./scripts/services.sh status

services-logs:
	./scripts/services.sh logs

uninstall-services:
	./scripts/services.sh uninstall

e2e-pulito:    ## I test end-to-end su un'installazione temporanea, senza toccare i tuoi dati
	./scripts/test-e2e.sh

e2e:           ## Test end-to-end dell'interfaccia (Playwright) contro l'app su :3010
	npm --prefix frontend run e2e
