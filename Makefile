include common.mk
include secure.mk

.PHONY: test deps job all

all: config.yaml
	make -C store reminders.yaml

config.yaml:
	cp config.yaml.tpt config.yaml

test:
	PYTHONPATH=$(PYTHONPATH) make -C data test
	PYTHONPATH=$(PYTHONPATH) make -C actions test
	PYTHONPATH=$(PYTHONPATH) make -C job test
	PYTHONPATH=$(PYTHONPATH) make -C auth test
	PYTHONPATH=$(PYTHONPATH) make -C spell test
	PYTHONPATH=$(PYTHONPATH) ./agent_api_test.py

clean:
	PYTHONPATH=$(PYTHONPATH) make -C data clean
	PYTHONPATH=$(PYTHONPATH) make -C actions clean
	PYTHONPATH=$(PYTHONPATH) make -C job clean
	PYTHONPATH=$(PYTHONPATH) make -C spell clean
	PYTHONPATH=$(PYTHONPATH) make -C auth clean
	PYTHONPATH=$(PYTHONPATH) make -C client/android clean
	PYTHONPATH=$(PYTHONPATH) make -C client/web clean

job:
	DEFAULT_USERS_PATH=$(DEFAULT_USERS_PATH) NUDGE_STORE_PATH=$(NUDGE_STORE_PATH) NUDGE_CONFIG_PATH=$(NUDGE_CONFIG_PATH) NUDGE_EMAIL_PASSWD=$(NUDGE_EMAIL_PASSWD) PYTHONPATH=$(PYTHONPATH) make -C job run

job-all:
	DEFAULT_USERS_PATH=$(DEFAULT_USERS_PATH) NUDGE_STORE_PATH=$(NUDGE_STORE_PATH) NUDGE_CONFIG_PATH=$(NUDGE_CONFIG_PATH) NUDGE_EMAIL_PASSWD=$(NUDGE_EMAIL_PASSWD) PYTHONPATH=$(PYTHONPATH) make -C job run-all

job-dry:
	DEFAULT_USERS_PATH=$(DEFAULT_USERS_PATH) NUDGE_STORE_PATH=$(NUDGE_STORE_PATH) NUDGE_CONFIG_PATH=$(NUDGE_CONFIG_PATH) NUDGE_EMAIL_PASSWD=$(NUDGE_EMAIL_PASSWD) PYTHONPATH=$(PYTHONPATH) make -C job dryrun

job-dry-all:
	DEFAULT_USERS_PATH=$(DEFAULT_USERS_PATH) NUDGE_STORE_PATH=$(NUDGE_STORE_PATH) NUDGE_CONFIG_PATH=$(NUDGE_CONFIG_PATH) NUDGE_EMAIL_PASSWD=$(NUDGE_EMAIL_PASSWD) PYTHONPATH=$(PYTHONPATH) make -C job dryrun-all

config:
	touch /tmp/pass
	make -C client/android config
	make -C client/web config

config-web:
	touch /tmp/pass
	make -C client/web config

backup:
	./backup.sh # create one
