SHELL := /bin/bash
COMPOSE ?= docker compose
FUNCTION_IMAGE ?= kumo-fn:latest

.PHONY: all images build up down preflight smoke calibrate bench bench-quick sim real summarize test test-kumo test-python logs logs-files clean clean-logs clean-results

all: up

images:
	docker build -t $(FUNCTION_IMAGE) ./spawner/functions

build: images
	$(COMPOSE) build kumo spawner bench

up: build
	-$(COMPOSE) rm -sf preflight
	$(COMPOSE) up -d

down:
	$(COMPOSE) down -v

preflight:
	-$(COMPOSE) rm -sf preflight
	$(COMPOSE) run --rm preflight

smoke: build
	@mkdir -p logs/sim
	@set -o pipefail; $(COMPOSE) run --rm kumo ./kumo_experiment configs/smoke.cfg | tee logs/sim/smoke_$$(date +%Y%m%dT%H%M%S).log

calibrate: up
	$(COMPOSE) run --rm bench python calibrate.py \
		--spawner-url http://spawner:8080 \
		--results-dir /results \
		--repeats 10

bench: up
	@test -f results/calibration.json || $(MAKE) calibrate
	$(COMPOSE) run --rm bench python run_bench.py \
		--mode both --configs e1,e2,e3,e4,e5 --scenarios e1,e2

bench-quick: up
	@test -f results/calibration.json || $(MAKE) calibrate
	$(COMPOSE) run --rm bench python run_bench.py \
		--mode both --configs e1,e2 --scenarios e1,e2 --quick

sim: build
	$(COMPOSE) run --rm --no-deps bench python run_bench.py \
		--mode sim --configs e1,e2,e3,e4,e5

real: up
	@test -f results/calibration.json || $(MAKE) calibrate
	$(COMPOSE) run --rm bench python run_bench.py \
		--mode real --scenarios e1,e2

summarize: build
	$(COMPOSE) run --rm --no-deps bench python summarize.py --results-dir /results

test: test-kumo test-python

test-kumo:
	$(MAKE) -C kumo test

test-python:
	python3 -m pytest -q spawner/tests

logs:
	$(COMPOSE) logs -f spawner

logs-files:
	@mkdir -p logs
	@tail -n +1 -f logs/*.log logs/sim/*.log 2>/dev/null || true

clean: down
	rm -f kumo/kumo_experiment
	rm -rf spawner/__pycache__ spawner/tests/__pycache__
	rm -rf bench/__pycache__

clean-logs:
	find logs -mindepth 1 ! -name .gitkeep -exec rm -rf {} +

clean-results:
	find results -mindepth 1 ! -name .gitkeep ! -name Benchmarks -exec rm -rf {} +
	find kumo/results -mindepth 1 ! -name .gitkeep -exec rm -rf {} +
