config: web/script.js web/privacy.html web/terms.html config-web

config-web:
	sudo cp -r web $(WEB_PUBLISH_DIR)

web/script.js: script.js.tpt
	cp script.js.tpt web/script.js
	sed -i 's#FILL_IN_HOSTNAME#$(shell cat nudge_hostname)#g' web/script.js

# regenerate web/icons.js after changing the Android ic_ctx_* / art_* drawables
icons:
	python3 gen_icons.py

clean:
	rm -f web/script.js

.PHONY: config config-web icons clean
