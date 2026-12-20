PYTHON ?= python
IMAGE ?= synaps-programplan:0.1.0
DEMO_DIR ?= out/demo

.PHONY: help install check lint types test test-signed evidence claims links site site-check \
	demo demo-check wheelhouse hashes delivery os-check image image-smoke hooks clean

help:
	@echo "make install       the product with the dev, api and mpp extras (Java 17 for MPP)"
	@echo "make check         everything the ci workflow checks, in the same order"
	@echo "make demo          the demonstration in $(DEMO_DIR), then demo-check against evidence.json"
	@echo "make wheelhouse    the offline wheelhouse for Linux, Python 3.11 and 3.12, hashes checked"
	@echo "make hashes        a new delivery: requirements-hashed.txt for Linux and Windows, 3.11 and 3.12"
	@echo "make os-check      offline install on Astra Linux SE 1.8 and RED OS (Docker, wheelhouse)"
	@echo "make image         the container image on Astra Linux SE 1.8 (wheelhouse)"
	@echo "make image-smoke   the image without network, read-only: doctor and the demonstration"
	@echo "make hooks         run make evidence claims before every git push"

install:
	$(PYTHON) -m pip install -e ".[dev,api,mpp]"

# The order of .github/workflows/ci.yml, job test.
check: test test-signed evidence claims site lint types

test:
	$(PYTHON) -m pytest tests -q

# The whole suite again with every plan signed (a test value, not a secret).
test-signed:
	SYNAPS_PROGRAMPLAN_TEST_PLAN_KEY=make-signing-check $(PYTHON) -m pytest tests -q

evidence:
	$(PYTHON) scripts/build_evidence.py --check

claims: links
	$(PYTHON) scripts/lint_claims.py

links:
	$(PYTHON) scripts/check_links.py

site:
	$(PYTHON) scripts/build_site.py _site

# The built site in Chromium at seven widths (pip install playwright first).
site-check: site
	$(PYTHON) scripts/check_site.py _site

lint:
	ruff check src tests scripts
	ruff format --check src tests scripts

types:
	mypy src

demo:
	SynAPS-ProgramPlan demo --projects 4 --time-limit 8 --risk-runs 1000 --out-dir $(DEMO_DIR)
	$(MAKE) demo-check

demo-check:
	SynAPS-ProgramPlan doctor --demo $(DEMO_DIR)
	$(PYTHON) scripts/build_evidence.py --check --demo-dir $(DEMO_DIR)

# The offline wheelhouse for Linux, Python 3.11 and 3.12: every wheel must carry a hash already in
# requirements-hashed.txt and requirements-pip.txt, which stay as they are.
wheelhouse:
	$(PYTHON) scripts/fetch_wheelhouse.py --target linux-cp311 --target linux-cp312 --check

# A new delivery: rewrite requirements-hashed.txt and requirements-pip.txt for all four targets.
hashes:
	$(PYTHON) scripts/fetch_wheelhouse.py

# requirements.lock and sbom.cdx.json from the installed product (docs/admin-guide.md, section 5).
delivery:
	$(PYTHON) scripts/write_delivery.py

os-check:
	$(PYTHON) scripts/check_os_install.py --out benchmarks/os_install.json

image:
	docker build --tag $(IMAGE) .

# The customer's flow in the container: no network, read-only root, no capabilities, uid 10001.
# The demonstration is compared with evidence.json inside the image: the host needs only Docker.
SMOKE = docker run --rm --read-only --tmpfs /tmp --network none --cap-drop ALL \
	--security-opt no-new-privileges -v "$(CURDIR)/out/image-smoke:/work" -v "$(CURDIR):/src:ro"

image-smoke:
	test "$$(docker run --rm --entrypoint id $(IMAGE) -u)" = "10001"
	mkdir -p out/image-smoke && chmod 0777 out/image-smoke
	# Files of an earlier run belong to uid 10001: the image removes them itself.
	docker run --rm -v "$(CURDIR)/out/image-smoke:/work" --entrypoint rm $(IMAGE) -rf /work/demo
	$(SMOKE) $(IMAGE) doctor
	$(SMOKE) $(IMAGE) demo --projects 4 --time-limit 8 --risk-runs 1000 --out-dir /work/demo
	$(SMOKE) $(IMAGE) doctor --demo /work/demo
	$(SMOKE) --entrypoint python $(IMAGE) /src/scripts/check_os_install.py --compare /work/demo

hooks:
	git config core.hooksPath .githooks

clean:
	rm -rf out _site build dist .pytest_cache .ruff_cache .mypy_cache *.egg-info
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
