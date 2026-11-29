#pragma once
#include <iostream>
#define RUNTIME_LOG(x) do { std::cerr << x; } while (0)
#define PS2_IF_AGRESSIVE_LOGS(x) do {} while (0)
#define RUNTIME_ERROR(x) do { std::cerr << x; } while (0)
