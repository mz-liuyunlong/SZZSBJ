PYTHON ?= python3
.DEFAULT_GOAL := release-help
.PHONY: release-help release-plan release-prepare release-status
release-help:
	@echo 'release-plan | release-prepare | release-status  TARGET=<full main SHA>'

release-plan release-prepare release-status:
	$(PYTHON) -B infra/deploy/release.py $(@:release-%=%)
