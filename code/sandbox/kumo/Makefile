CXX ?= g++
CXXFLAGS ?= -std=c++17 -O2 -I./src
LDFLAGS ?=

TARGET = kumo_experiment
SRC = src/main_experiment.cpp
HEADERS = $(shell find src -name '*.hpp')
TESTS = $(wildcard tests/*.cpp)

.PHONY: all clean test reproduce results

all: $(TARGET)

$(TARGET): $(SRC) $(HEADERS)
	$(CXX) $(CXXFLAGS) -o $(TARGET) $(SRC) $(LDFLAGS)

results:
	mkdir -p results

test:
	@set -e; \
	for t in $(TESTS); do \
		name=$$(basename $$t .cpp); \
		echo "== $$name"; \
		$(CXX) $(CXXFLAGS) -o /tmp/kumo-$$name $$t $(LDFLAGS); \
		/tmp/kumo-$$name; \
	done

clean:
	rm -f $(TARGET)

reproduce: $(TARGET)
	bash artifacts_reproduce.sh
