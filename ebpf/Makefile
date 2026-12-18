CLANG ?= clang
OUT := ../.build/ebpf
CFLAGS ?= -O2 -Wall -Wextra -Werror
all: $(OUT)/art-ebpf

$(OUT)/probe.o: probe.bpf.c types.h
	mkdir -p $(OUT)
	$(CLANG) -target bpf -O2 -g -Wall -Werror $(CPPFLAGS) -I/usr/include/$(shell $(CC) -dumpmachine) -c $< -o $@

$(OUT)/probe.h: $(OUT)/probe.o
	cd $(OUT) && xxd -i probe.o > probe.h

$(OUT)/art-ebpf: reader.c types.h $(OUT)/probe.h
	$(CC) $(CPPFLAGS) $(CFLAGS) -I$(OUT) $< -o $@ $(LDFLAGS) -lbpf
