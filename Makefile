.DEFAULT_GOAL := help

.PHONY: start
start: ## Start the potpie backend (singularity)
	bash singularity/start.sh

.PHONY: stop
stop: ## Stop the potpie backend (singularity)
	bash singularity/stop.sh

.PHONY: stop-force
stop-force: ## Force-stop all potpie sessions and tear down services (singularity)
	bash singularity/stop.sh --force

.PHONY: test
test: ## Run potpie unit tests
	.venv/bin/pytest unit-tests/ -m "not integration" --durations=20

.PHONY: check-pydantic-deepagents
check-pydantic-deepagents:
	@if [ ! -f pydantic-deepagents/Makefile ]; then \
		echo "Error: pydantic-deepagents submodule is not initialized."; \
		echo "Run: git submodule update --init --recursive"; \
		exit 1; \
	fi

.PHONY: test-pydantic-deep
test-pydantic-deep: check-pydantic-deepagents ## Run pydantic-deepagents tests
	$(MAKE) -C pydantic-deepagents test

.PHONY: test-all
test-all: test test-pydantic-deep ## Run all tests (potpie + pydantic-deepagents)

.PHONY: lint
lint: ## Lint pydantic-deepagents code
	$(MAKE) -C pydantic-deepagents lint

.PHONY: format
format: ## Format pydantic-deepagents code
	$(MAKE) -C pydantic-deepagents format

.PHONY: build-dls
build-dls:
	CARGO=$$(which cargo) && cd dml-language-server && PATH="$$(dirname $$CARGO):$$PATH" cargo build --release --manifest-path ./Cargo.toml

.PHONY: help
help: ## Show this help
	@echo "Usage: make [recipe]"
	@echo "Recipes:"
	@awk '/^[a-zA-Z0-9_-]+:.*?##/ { \
		if (match($$0, /## (.*)/)) { \
			recipe = $$1; \
			sub(/:/, "", recipe); \
			printf "  \033[36m%-20s\033[0m %s\n", recipe, substr($$0, RSTART + 3, RLENGTH); \
		} \
	}' $(MAKEFILE_LIST)
