.PHONY: setup sample api worker expire entities

setup:
	python scripts/run_00_setup_all.py

sample:
	python scripts/run_01_load_and_index_all.py

api:
	python scripts/run_20_api.py

worker:
	python scripts/run_21_worker.py

expire:
	python scripts/run_60_expire_softlinks.py

entities:
	python scripts/run_70_build_entity_indexes.py

eval:
	python scripts/run_90_eval.py

entity_ingest:
	python scripts/run_80_ingest_entities_from_csv.py

reset:
	RESET_CONFIRM=YES python scripts/run_02_reset_all.py

audit:
	python scripts/run_96_index_audit.py
