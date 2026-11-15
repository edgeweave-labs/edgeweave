PY ?= /usr/bin/python3
export PYTHONPATH := $(CURDIR)
export PYTHONDONTWRITEBYTECODE := 1

.PHONY: all gen test clean

all: gen

gen:
	$(PY) contract/gen.py

test: gen
	$(PY) -m unittest discover -s tests -t . -v 2>&1 | tail -n 40

clean:
	rm -rf build out
