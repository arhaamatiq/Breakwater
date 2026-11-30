cmake_minimum_required(VERSION 3.20)
project(BarrierRace CXX)

# LLVM_DIR=/usr/lib/llvm-<major>/lib/cmake/llvm
find_package(LLVM REQUIRED CONFIG)
message(STATUS "LLVM ${LLVM_PACKAGE_VERSION} from ${LLVM_DIR}")

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
separate_arguments(LLVM_DEFINITIONS_LIST NATIVE_COMMAND ${LLVM_DEFINITIONS})
add_definitions(${LLVM_DEFINITIONS_LIST})
include_directories(SYSTEM ${LLVM_INCLUDE_DIRS})
if(NOT LLVM_ENABLE_RTTI)
  set(CMAKE_CXX_FLAGS "${CMAKE_CXX_FLAGS} -fno-rtti")
endif()

# a plugin for `opt -load-pass-plugin`; LLVM symbols resolve against the opt that loads it
add_library(BarrierRace MODULE BarrierRace.cpp)
set_target_properties(BarrierRace PROPERTIES PREFIX "")
