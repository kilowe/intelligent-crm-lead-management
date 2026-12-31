COMPOSE := docker compose
TOOLS := $(COMPOSE) run --rm --user $(shell id -u):$(shell id -g) tools

.PHONY: env up down destroy logs status test lint demo benchmark report requeue \
        hubspot-discover hubspot-setup hubspot-smoke hubspot-demo

env: .env

.env:
	@sed -e "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=$$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')/" \
	     -e "s/^OPERATOR_API_KEY=.*/OPERATOR_API_KEY=$$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')/" \
	     .env.example > .env
	@chmod 600 .env
	@echo "Created .env with random local secrets"

up: env          ## Build, migrate and start the API and the worker
	$(COMPOSE) up -d --build --wait api worker

down:            ## Stop the services and keep the data
	$(COMPOSE) --profile tools down

destroy:         ## Stop the services and delete the local database
	$(COMPOSE) --profile tools down --volumes

logs:
	$(COMPOSE) logs --tail 100 api worker

status:
	$(COMPOSE) ps

test: env        ## All tests, in containers, on a throwaway database
	$(COMPOSE) run --rm --build tests

lint: env
	$(COMPOSE) run --rm --no-deps tests ruff check --no-cache .

demo: up         ## Send the synthetic data set, wait for the sync, print and write the report
	$(TOOLS) python -m scripts.run_demo

benchmark: up
	$(TOOLS) python -m scripts.benchmark

report:          ## Rebuild the HTML dashboard and CSV files in reports/
	$(TOOLS) python -m dashboard.build

requeue:         ## Put failed synchronisations back in the queue
	$(COMPOSE) run --rm tools python -m app.worker --requeue-failed

hubspot-discover:  ## Read-only: show the account type, pipelines and stage IDs
	$(COMPOSE) run --rm --no-deps tools python -m scripts.hubspot_setup discover

hubspot-setup:   ## Create the two unique key properties in the test account
	$(COMPOSE) run --rm --no-deps tools python -m scripts.hubspot_setup create-properties

hubspot-smoke:   ## Opt-in: write three fictional leads to the test account
	$(COMPOSE) run --rm --no-deps tools python -m scripts.hubspot_smoke_test --confirm-portal $(PORTAL)

hubspot-demo: env  ## Opt-in: send a small fictional batch through the whole application to the test account
	CRM_BACKEND=hubspot $(COMPOSE) up -d --build --wait api worker
	CRM_BACKEND=hubspot $(TOOLS) python -m scripts.hubspot_demo --confirm-portal $(PORTAL)
