# PCLink-NG H: handler. Needs MADS (https://github.com/tebe6502/Mad-Assembler) on PATH,
# or: make MADS=/path/to/mads
MADS ?= mads
PYTHON ?= python3
SRC = src/hng.asm src/atari.inc

all: build/hng.boot build/hng.xex build/hng.atr build/menu.xex build/AUTORUN.SYS

build/hng.boot: $(SRC)
	mkdir -p build
	$(MADS) src/hng.asm -o:$@ -l:build/hng.lst -t:build/hng.lab

build/hng.xex: $(SRC)
	mkdir -p build
	$(MADS) src/hng.asm -d:XEX=1 -o:$@ -l:build/hng-xex.lst

build/AUTORUN.SYS: $(SRC)
	mkdir -p build
	$(MADS) src/hng.asm -d:AUTORUN=1 -o:$@ -l:build/autorun.lst

build/menu.xex: src/menu.asm src/atari.inc
	mkdir -p build
	$(MADS) src/menu.asm -o:$@ -l:build/menu.lst

build/hng.atr: build/hng.boot
	PYTHONPATH=../server/src $(PYTHON) -m pclink_ng.bootdisk $< $@

clean:
	rm -rf build

.PHONY: all clean
