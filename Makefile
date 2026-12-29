PYTHON ?= python3
.DEFAULT_GOAL := release-help
.PHONY: release-help release-plan release-prepare release-status release-verify release-resume deploy-prod
release-help:
	@echo 'release-plan | release-prepare | deploy-prod | release-status | release-verify | release-resume   TARGET=<full main SHA>'

release-plan release-prepare release-status release-verify release-resume:
	$(PYTHON) -B infra/deploy/release.py $(@:release-%=%)

deploy-prod:
	$(PYTHON) -B infra/deploy/release.py deploy
