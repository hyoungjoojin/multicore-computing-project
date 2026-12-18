export HOST_UID := $(shell id -u)
export HOST_GID := $(shell id -g)

CONFIG ?= configs/problem1.yaml
INSTALLED := third_party/.installed

.PHONY: image setup run problem2

image:
	docker compose build

setup: image
	docker compose run --rm --entrypoint scripts/install.sh simulator

$(INSTALLED): scripts/install.sh
	$(MAKE) setup

run: image $(INSTALLED)
	docker compose run --rm simulator $(CONFIG)

problem2:
	$(MAKE) run CONFIG=../problem2/configs/problem2.yaml
